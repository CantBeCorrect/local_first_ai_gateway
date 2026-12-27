using System.Buffers.Binary;
using System.Diagnostics;
using System.Globalization;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.AudioTse;

public sealed class VoxLockSessionState(
    string sessionId,
    List<(float[] Data, int[] Dims)> voiceTensors,
    int stateLength,
    DateTimeOffset createdUtc)
{
    public string SessionId { get; } = sessionId;
    public List<(float[] Data, int[] Dims)> VoiceTensors { get; } = voiceTensors;
    public float[] H { get; set; } = new float[stateLength];
    public float[] C { get; set; } = new float[stateLength];
    public List<float> Head { get; } = new(512);
    public List<float> Buffer { get; } = new(8192);
    public List<float> OverlapAdd { get; } = new(8192);
    public List<float> WindowSum { get; } = new(8192);
    public int Offset { get; set; }
    public int NumToDrop { get; set; }
    public bool Started { get; set; }
    public DateTimeOffset CreatedUtc { get; } = createdUtc;
    public DateTimeOffset LastUsedUtc { get; set; } = createdUtc;
    /// <summary>
    /// Full cleaned 16 kHz session audio (pre-seeded with onset anchor + every emitted VoxLock chunk,
    /// capped at 35 s / 560,000 floats) so Desktop Smart Turn and Desktop Whisper need zero audio re-upload.
    /// </summary>
    public List<float> CleanedAudio { get; } = new(16_000 * 16);
}

/// <summary>
/// 16 kHz native, causal streaming Target Speaker Extraction engine backed by VoxLock ONNX
/// (voxlock_enroll.onnx + voxlock_chunk_int8.onnx).
/// Runs natively on CPU AVX2/AVX-512 (~33-36 ms per 250 ms chunk) with 0 MiB GPU VRAM usage,
/// eliminating VRAM contention with local LLMs and desktop apps while preserving full 0-8 kHz
/// wideband fidelity for Whisper STT.
/// </summary>
public sealed class TseEngine : IDisposable
{
    private const int MaxSessionCleanedSamples = 16_000 * 35; // 35 seconds @ 16 kHz
    private const int MaxConcurrentSessions = 8;
    private static readonly TimeSpan SessionIdleTtl = TimeSpan.FromSeconds(45);

    private readonly object gate = new();
    private InferenceSession? enrollSession;
    private InferenceSession? chunkSession;
    private string[] chunkInputNames = [];
    private string enrollInputName = "wav";

    private int sampleRate = 16000;
    private int nFft = 512;
    private int hopLength = 128;
    private int windowLength = 512;
    private int pad = 256;
    private int voiceSampleSeconds = 3;
    private int framesPerChunk = 100;
    private float outputGain = -0.5f;
    private int[] stateShape = [6, 32, 256];
    private int stateLength = 6 * 32 * 256;
    private float[] windowSquare = [];

    private string provider = "unloaded";
    private string? adapterName;
    private readonly Dictionary<string, VoxLockSessionState> sessions = new(StringComparer.Ordinal);
    private bool disposed;

    public bool IsModelLoaded { get { lock (gate) return enrollSession is not null && chunkSession is not null; } }
    public string Provider { get { lock (gate) return provider; } }
    public string? AdapterName { get { lock (gate) return adapterName; } }

    public bool TryLoadVoxLock(string enrollPath, string chunkPath)
    {
        lock (gate)
        {
            if (disposed) return false;
            if (enrollSession is not null && chunkSession is not null) return true;
            if (!File.Exists(enrollPath) || !File.Exists(chunkPath)) return false;

            InferenceSession? newEnroll = null;
            InferenceSession? newChunk = null;
            try
            {
                int threads = Math.Clamp(Environment.ProcessorCount / 2, 1, 4);
                var opts = new Microsoft.ML.OnnxRuntime.SessionOptions
                {
                    IntraOpNumThreads = threads,
                    InterOpNumThreads = 1,
                    GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL
                };

                var sw = Stopwatch.StartNew();
                newEnroll = new InferenceSession(enrollPath, opts);
                newChunk = new InferenceSession(chunkPath, opts);

                var meta = newChunk.ModelMetadata.CustomMetadataMap;
                sampleRate = ParseIntMeta(meta, "sample_rate", 16000);
                nFft = ParseIntMeta(meta, "n_fft", 512);
                hopLength = ParseIntMeta(meta, "hop_length", 128);
                windowLength = ParseIntMeta(meta, "window_length", 512);
                string winType = meta.TryGetValue("window_type", out var wt) ? wt : "hann";
                voiceSampleSeconds = ParseIntMeta(meta, "voice_sample_seconds", 3);
                framesPerChunk = ParseIntMeta(meta, "frames_per_chunk", 100);
                outputGain = meta.TryGetValue("output_gain", out var og) && float.TryParse(og, NumberStyles.Float, CultureInfo.InvariantCulture, out var parsedGain)
                    ? parsedGain
                    : -0.5f;
                if (meta.TryGetValue("state_shape", out var ss))
                    stateShape = ss.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
                        .Select(s => int.Parse(s, CultureInfo.InvariantCulture))
                        .ToArray();
                else
                    stateShape = [6, 32, 256];

                stateLength = stateShape.Aggregate(1, (a, b) => a * b);
                pad = nFft / 2;
                windowSquare = MakeWindow(winType, windowLength).Select(w => w * w).ToArray();
                enrollInputName = newEnroll.InputMetadata.Keys.First();
                chunkInputNames = newChunk.InputMetadata.Keys.ToArray();

                enrollSession = newEnroll;
                chunkSession = newChunk;
                newEnroll = null;
                newChunk = null;

                WarmupLocked();
                sw.Stop();

                provider = "VoxLock-CPU";
                adapterName = $"CPU-INT8 ({threads} threads, 16kHz)";
                Console.WriteLine($"AudioTse VoxLock 16kHz initialized [{adapterName}] in {sw.ElapsedMilliseconds}ms (n_fft={nFft}, hop={hopLength}, voiceSec={voiceSampleSeconds}).");
                return true;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"AudioTse VoxLock load failed ({ex.GetType().Name}): {ex.Message}");
                try { newEnroll?.Dispose(); } catch { }
                try { newChunk?.Dispose(); } catch { }
                provider = "load_failed";
                adapterName = null;
                return false;
            }
        }
    }

    public string? StartSession(byte[] anchorPcm16, float[]? anchorEmbedding, CancellationToken ct = default)
    {
        if (ct.IsCancellationRequested) return null;
        var anchor16k = Pcm16ToFloat32(anchorPcm16);

        lock (gate)
        {
            if (ct.IsCancellationRequested || disposed || enrollSession is null || chunkSession is null)
                return null;

            var now = DateTimeOffset.UtcNow;
            PruneSessionsLocked(now);
            var voice = EnrollLocked(anchor16k);
            var id = Guid.NewGuid().ToString("N");
            var sess = new VoxLockSessionState(id, voice, stateLength, now);
            // Pre-prime the causal STFT ring buffer and LSTM states (h, c) on the anchor audio so
            // the very first post-anchor chunk at t=anchor_ms has warm speaker context and zero
            // cold-start transient right in the middle of a word!
            if (anchor16k.Length > 0)
            {
                AppendCleanedLocked(sess, anchor16k);
                var discard = new List<float>(anchor16k.Length);
                PushSamplesLocked(sess, anchor16k, discard);
            }
            sessions[id] = sess;
            return id;
        }
    }

    private void PruneSessionsLocked(DateTimeOffset now)
    {
        if (sessions.Count == 0) return;
        List<string>? expired = null;
        foreach (var (sid, st) in sessions)
        {
            if ((now - st.LastUsedUtc) > SessionIdleTtl)
                (expired ??= []).Add(sid);
        }
        if (expired is not null)
        {
            foreach (var sid in expired)
                sessions.Remove(sid);
        }
        while (sessions.Count >= MaxConcurrentSessions)
        {
            string? oldestId = null;
            DateTimeOffset oldestUtc = DateTimeOffset.MaxValue;
            foreach (var (sid, st) in sessions)
            {
                if (st.LastUsedUtc < oldestUtc)
                {
                    oldestUtc = st.LastUsedUtc;
                    oldestId = sid;
                }
            }
            if (oldestId is null) break;
            sessions.Remove(oldestId);
        }
    }

    public byte[]? ProcessChunk(string sessionId, byte[] mixedPcm16, CancellationToken ct = default, bool flush = false)
    {
        if (mixedPcm16.Length == 0 || (mixedPcm16.Length % 2) != 0) return null;
        if (ct.IsCancellationRequested) return null;

        lock (gate)
        {
            if (ct.IsCancellationRequested) return null;
            if (disposed || !sessions.TryGetValue(sessionId, out var sess))
                return null;
            if (chunkSession is null)
                return null;
            sess.LastUsedUtc = DateTimeOffset.UtcNow;

            var samples = Pcm16ToFloat32(mixedPcm16);
            var output = new List<float>(samples.Length + nFft);
            PushSamplesLocked(sess, samples, output);

            if (flush && sess.Started)
            {
                int end = sess.Buffer.Count;
                for (int i = 0; i < pad; i++)
                    sess.Buffer.Add(sess.Buffer[Math.Max(0, end - 2 - i)]);
                RunChunksLocked(sess, output);
                int tailCount = Math.Min(nFft, sess.OverlapAdd.Count);
                for (int i = 0; i < tailCount; i++)
                    output.Add(NormalizedSample(sess, i));
                sess.Started = false;
                sess.Buffer.Clear();
                sess.OverlapAdd.Clear();
                sess.WindowSum.Clear();
                sess.Offset = 0;
            }

            // If a very small chunk (< 16 ms) hasn't completed reflect-pad priming yet, return raw bytes
            // so the caller never treats a tiny tail packet as invalid_pcm.
            if (output.Count == 0)
            {
                AppendCleanedLocked(sess, samples);
                return mixedPcm16;
            }

            AppendCleanedLocked(sess, output);
            return Float32ToPcm16(output);
        }
    }

    public float[]? GetTrailingCleanedAudio(string sessionId, int maxSamples, int trimTrailingSamples = 0)
    {
        if (string.IsNullOrEmpty(sessionId) || maxSamples <= 0) return null;
        lock (gate)
        {
            if (disposed || !sessions.TryGetValue(sessionId, out var sess))
                return null;
            sess.LastUsedUtc = DateTimeOffset.UtcNow;
            int total = sess.CleanedAudio.Count;
            if (total == 0) return [];
            int trim = Math.Clamp(trimTrailingSamples, 0, Math.Max(0, total - 512));
            int effectiveTotal = total - trim;
            int take = Math.Min(effectiveTotal, maxSamples);
            var slice = new float[take];
            sess.CleanedAudio.CopyTo(effectiveTotal - take, slice, 0, take);
            return slice;
        }
    }

    public float[]? FlushAndGetSessionAudio(string sessionId)
    {
        if (string.IsNullOrEmpty(sessionId)) return null;
        lock (gate)
        {
            if (disposed || !sessions.TryGetValue(sessionId, out var sess))
                return null;
            sessions.Remove(sessionId);

            if (sess.Started && chunkSession is not null)
            {
                var tailOutput = new List<float>(nFft * 2);
                int end = sess.Buffer.Count;
                for (int i = 0; i < pad; i++)
                    sess.Buffer.Add(sess.Buffer[Math.Max(0, end - 2 - i)]);
                RunChunksLocked(sess, tailOutput);
                int tailCount = Math.Min(nFft, sess.OverlapAdd.Count);
                for (int i = 0; i < tailCount; i++)
                    tailOutput.Add(NormalizedSample(sess, i));
                sess.Started = false;
                sess.Buffer.Clear();
                sess.OverlapAdd.Clear();
                sess.WindowSum.Clear();
                sess.Offset = 0;

                if (tailOutput.Count > 0)
                    AppendCleanedLocked(sess, tailOutput);
            }

            return sess.CleanedAudio.ToArray();
        }
    }

    private static void AppendCleanedLocked(VoxLockSessionState sess, IReadOnlyList<float> samples)
    {
        int remaining = MaxSessionCleanedSamples - sess.CleanedAudio.Count;
        if (remaining <= 0) return;
        int toCopy = Math.Min(remaining, samples.Count);
        for (int i = 0; i < toCopy; i++)
            sess.CleanedAudio.Add(samples[i]);
    }

    private void PushSamplesLocked(VoxLockSessionState sess, float[] samples, List<float> output)
    {
        if (!sess.Started)
        {
            sess.Head.AddRange(samples);
            if (sess.Head.Count > pad)
            {
                // Reflect padding at start, matching torch.stft(center=True).
                for (int i = pad; i >= 1; i--)
                    sess.Buffer.Add(sess.Head[i]);
                sess.Buffer.AddRange(sess.Head);
                sess.Head.Clear();
                sess.NumToDrop = pad;
                sess.Started = true;
                RunChunksLocked(sess, output);
            }
        }
        else
        {
            sess.Buffer.AddRange(samples);
            RunChunksLocked(sess, output);
        }
    }

    public void Unload()
    {
        lock (gate)
        {
            sessions.Clear();
            if (enrollSession is not null)
            {
                try { enrollSession.Dispose(); } catch { }
                enrollSession = null;
            }
            if (chunkSession is not null)
            {
                try { chunkSession.Dispose(); } catch { }
                chunkSession = null;
            }
            provider = "unloaded";
            adapterName = null;
        }
    }

    private List<(float[] Data, int[] Dims)> EnrollLocked(float[] rawAnchor16k)
    {
        int need = voiceSampleSeconds * sampleRate;
        var buf = new float[need];
        if (rawAnchor16k.Length >= need)
        {
            Array.Copy(rawAnchor16k, 0, buf, 0, need);
        }
        else if (rawAnchor16k.Length > 0)
        {
            // Tile the speech-only onset anchor cleanly with a 20 ms cosine taper to fill voiceSampleSeconds.
            int fade = Math.Min(320, rawAnchor16k.Length / 4);
            var tile = (float[])rawAnchor16k.Clone();
            for (int i = 0; i < fade; i++)
            {
                float w = 0.5f * (1f - MathF.Cos(MathF.PI * i / fade));
                tile[i] *= w;
                tile[tile.Length - 1 - i] *= w;
            }
            int dst = 0;
            while (dst < need)
            {
                int cp = Math.Min(tile.Length, need - dst);
                Array.Copy(tile, 0, buf, dst, cp);
                dst += cp;
            }
        }

        using var results = enrollSession!.Run([
            NamedOnnxValue.CreateFromTensor(enrollInputName, new DenseTensor<float>(buf, [1, need]))
        ]);
        var voice = new List<(float[], int[])>(results.Count);
        foreach (var r in results)
        {
            var t = r.AsTensor<float>();
            voice.Add((t.ToArray(), t.Dimensions.ToArray()));
        }
        return voice;
    }

    private void RunChunksLocked(VoxLockSessionState sess, List<float> output)
    {
        while (sess.Buffer.Count - sess.Offset >= nFft)
        {
            int avail = sess.Buffer.Count - sess.Offset;
            int numFrames = Math.Min(framesPerChunk, 1 + (avail - nFft) / hopLength);
            int numSamples = (numFrames - 1) * hopLength + nFft;
            var wavSlice = new float[numSamples];
            sess.Buffer.CopyTo(sess.Offset, wavSlice, 0, numSamples);

            var inputs = new List<NamedOnnxValue>(1 + sess.VoiceTensors.Count + 2)
            {
                NamedOnnxValue.CreateFromTensor(chunkInputNames[0], new DenseTensor<float>(wavSlice, [1, numSamples]))
            };
            for (int v = 0; v < sess.VoiceTensors.Count; v++)
                inputs.Add(NamedOnnxValue.CreateFromTensor(chunkInputNames[1 + v], new DenseTensor<float>(sess.VoiceTensors[v].Data, sess.VoiceTensors[v].Dims)));
            inputs.Add(NamedOnnxValue.CreateFromTensor(chunkInputNames[1 + sess.VoiceTensors.Count], new DenseTensor<float>(sess.H, stateShape)));
            inputs.Add(NamedOnnxValue.CreateFromTensor(chunkInputNames[2 + sess.VoiceTensors.Count], new DenseTensor<float>(sess.C, stateShape)));

            using var res = chunkSession!.Run(inputs);
            var arr = res.ToArray();
            var frames = arr[0].AsTensor<float>().ToArray();
            sess.H = arr[1].AsTensor<float>().ToArray();
            sess.C = arr[2].AsTensor<float>().ToArray();

            int done = numFrames * hopLength;
            while (sess.OverlapAdd.Count < nFft + done)
            {
                sess.OverlapAdd.Add(0f);
                sess.WindowSum.Add(0f);
            }

            for (int j = 0; j < numFrames; j++)
            {
                int baseIdx = j * hopLength;
                int srcBase = j * nFft;
                for (int i = 0; i < nFft; i++)
                {
                    sess.OverlapAdd[baseIdx + i] += frames[srcBase + i];
                    sess.WindowSum[baseIdx + i] += windowSquare[i];
                }
            }

            int cut = Math.Min(sess.NumToDrop, done);
            sess.NumToDrop -= cut;
            for (int i = cut; i < done; i++)
                output.Add(NormalizedSample(sess, i));

            sess.OverlapAdd.RemoveRange(0, done);
            sess.WindowSum.RemoveRange(0, done);
            sess.Offset += done;
        }

        if (sess.Offset > sess.Buffer.Count / 2)
        {
            sess.Buffer.RemoveRange(0, sess.Offset);
            sess.Offset = 0;
        }
    }

    private void WarmupLocked()
    {
        try
        {
            var voice = EnrollLocked(new float[1600]);
            var dummySess = new VoxLockSessionState("warmup", voice, stateLength, DateTimeOffset.UtcNow);
            dummySess.Buffer.AddRange(new float[nFft + hopLength * 4]);
            dummySess.Started = true;
            RunChunksLocked(dummySess, new List<float>());
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"AudioTse VoxLock warmup warning ({ex.GetType().Name}): {ex.Message}");
        }
    }

    private float NormalizedSample(VoxLockSessionState sess, int i)
    {
        float w = sess.WindowSum[i];
        if (w < 1e-4f) return 0f;
        float sample = (sess.OverlapAdd[i] / w) * outputGain;
        return float.IsFinite(sample) ? Math.Clamp(sample, -1f, 1f) : 0f;
    }

    private static int ParseIntMeta(IReadOnlyDictionary<string, string> meta, string key, int fallback) =>
        meta.TryGetValue(key, out var raw) && int.TryParse(raw, NumberStyles.Integer, CultureInfo.InvariantCulture, out var val) && val > 0
            ? val
            : fallback;

    private static float[] MakeWindow(string type, int len)
    {
        var w = new float[len];
        for (int i = 0; i < len; i++)
        {
            float h = 0.5f - 0.5f * MathF.Cos(2f * MathF.PI * i / len);
            w[i] = type == "hann_sqrt" ? MathF.Sqrt(h) : h;
        }
        return w;
    }

    public static float[] Pcm16ToFloat32(ReadOnlySpan<byte> pcm)
    {
        int n = pcm.Length / 2;
        var res = new float[n];
        const float scale = 1.0f / 32768.0f;
        for (int i = 0; i < n; i++)
            res[i] = BinaryPrimitives.ReadInt16LittleEndian(pcm.Slice(i * 2, 2)) * scale;
        return res;
    }

    private static byte[] Float32ToPcm16(IList<float> samples)
    {
        var res = new byte[samples.Count * 2];
        for (int i = 0; i < samples.Count; i++)
        {
            short val = (short)Math.Round(Math.Clamp(samples[i], -1f, 1f) * 32767f);
            BinaryPrimitives.WriteInt16LittleEndian(res.AsSpan(i * 2, 2), val);
        }
        return res;
    }

    public void Dispose()
    {
        lock (gate)
        {
            disposed = true;
        }
        Unload();
    }
}
