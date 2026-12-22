using System.Buffers.Binary;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.AudioTse;

public sealed record TseSessionInfo(string SessionId, float[] AnchorAudio, float[]? AnchorEmbedding, DateTimeOffset CreatedUtc);

/// <summary>
/// DirectML GPU-accelerated Target Speaker Extraction ONNX inference engine.
/// Disposing or calling Unload() immediately releases the ONNX DirectML session so VRAM is freed.
/// </summary>
public sealed class TseEngine : IDisposable
{
    private readonly object gate = new();
    private InferenceSession? session;
    private string provider = "unloaded";
    private TseSessionInfo? activeSession;
    private bool disposed;

    public bool IsModelLoaded { get { lock (gate) return session is not null; } }
    public string Provider { get { lock (gate) return provider; } }

    public bool TryLoad(string modelPath, bool allowCpuFallback = false)
    {
        lock (gate)
        {
            if (disposed) return false;
            if (session is not null) return true;
            if (!File.Exists(modelPath)) return false;

            try
            {
                var dmlOpts = new Microsoft.ML.OnnxRuntime.SessionOptions
                {
                    EnableMemoryPattern = false,
                    ExecutionMode = ExecutionMode.ORT_SEQUENTIAL,
                    GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL
                };
                dmlOpts.AppendExecutionProvider_DML(0);
                session = new InferenceSession(modelPath, dmlOpts);
                provider = "DirectML";
                return true;
            }
            catch (Exception dmlEx)
            {
                Console.Error.WriteLine($"AudioTse DirectML load failed ({dmlEx.GetType().Name}): {dmlEx.Message}");
                if (!allowCpuFallback)
                {
                    provider = "directml_unavailable";
                    return false;
                }
                try
                {
                    var cpuOpts = new Microsoft.ML.OnnxRuntime.SessionOptions
                    {
                        IntraOpNumThreads = Math.Clamp(Environment.ProcessorCount / 2, 1, 4),
                        GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL
                    };
                    session = new InferenceSession(modelPath, cpuOpts);
                    provider = "CPU";
                    return true;
                }
                catch (Exception cpuEx)
                {
                    Console.Error.WriteLine($"AudioTse CPU fallback load failed ({cpuEx.GetType().Name}): {cpuEx.Message}");
                    provider = "load_failed";
                    return false;
                }
            }
        }
    }

    public string StartSession(byte[] anchorPcm16, float[]? anchorEmbedding)
    {
        var id = Guid.NewGuid().ToString("N");
        var floats = Pcm16ToFloat32(anchorPcm16);
        lock (gate)
        {
            activeSession = new TseSessionInfo(id, floats, anchorEmbedding, DateTimeOffset.UtcNow);
        }
        return id;
    }

    public byte[]? ProcessChunk(string sessionId, byte[] mixedPcm16)
    {
        if (mixedPcm16.Length == 0 || (mixedPcm16.Length % 2) != 0) return null;

        lock (gate)
        {
            if (disposed || activeSession is null || !string.Equals(activeSession.SessionId, sessionId, StringComparison.Ordinal))
                return null;
            if (session is null)
                return null;

            var mixture = Pcm16ToFloat32(mixedPcm16);
            var inputs = BuildInputs(session, mixture, activeSession.AnchorAudio, activeSession.AnchorEmbedding);
            using var results = session.Run(inputs);
            var separated = results.First().AsEnumerable<float>().ToArray();
            if (separated.Length == 0) return null;

            // Match output sample length to input chunk length.
            var aligned = new float[mixture.Length];
            Array.Copy(separated, aligned, Math.Min(separated.Length, aligned.Length));
            return Float32ToPcm16(aligned);
        }
    }

    public void Unload()
    {
        lock (gate)
        {
            activeSession = null;
            if (session is not null)
            {
                try { session.Dispose(); } catch { }
                session = null;
            }
            provider = "unloaded";
        }
    }

    private static List<NamedOnnxValue> BuildInputs(
        InferenceSession session,
        float[] mixture,
        float[] anchorAudio,
        float[]? anchorEmbedding)
    {
        var inputs = new List<NamedOnnxValue>(session.InputMetadata.Count);
        var metaList = session.InputMetadata.ToArray();

        for (int i = 0; i < metaList.Length; i++)
        {
            var (name, meta) = metaList[i];
            if (i == 0 || name.Contains("mix", StringComparison.OrdinalIgnoreCase) || name.Contains("audio", StringComparison.OrdinalIgnoreCase))
            {
                var shape = meta.Dimensions.Length == 3 ? new[] { 1, 1, mixture.Length } : new[] { 1, mixture.Length };
                inputs.Add(NamedOnnxValue.CreateFromTensor(name, new DenseTensor<float>(mixture, shape)));
            }
            else if (name.Contains("emb", StringComparison.OrdinalIgnoreCase) || name.Contains("spk", StringComparison.OrdinalIgnoreCase))
            {
                int expectedDim = meta.Dimensions.Length >= 2 && meta.Dimensions[^1] > 0 ? meta.Dimensions[^1] : (anchorEmbedding?.Length ?? 256);
                var emb = new float[expectedDim];
                if (anchorEmbedding is not null)
                    Array.Copy(anchorEmbedding, emb, Math.Min(anchorEmbedding.Length, emb.Length));
                inputs.Add(NamedOnnxValue.CreateFromTensor(name, new DenseTensor<float>(emb, [1, emb.Length])));
            }
            else
            {
                var enroll = anchorAudio.Length > 0 ? anchorAudio : mixture;
                var shape = meta.Dimensions.Length == 3 ? new[] { 1, 1, enroll.Length } : new[] { 1, enroll.Length };
                inputs.Add(NamedOnnxValue.CreateFromTensor(name, new DenseTensor<float>(enroll, shape)));
            }
        }
        return inputs;
    }

    private static float[] Pcm16ToFloat32(ReadOnlySpan<byte> pcm)
    {
        int n = pcm.Length / 2;
        var res = new float[n];
        const float scale = 1.0f / 32768.0f;
        for (int i = 0; i < n; i++)
            res[i] = BinaryPrimitives.ReadInt16LittleEndian(pcm.Slice(i * 2, 2)) * scale;
        return res;
    }

    private static byte[] Float32ToPcm16(ReadOnlySpan<float> samples)
    {
        var res = new byte[samples.Length * 2];
        for (int i = 0; i < samples.Length; i++)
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
