using System.Diagnostics;
using System.Text;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.Audio;

public sealed record ParakeetTranscribeResult(
    string Text,
    double ElapsedMs);

/// <summary>
/// Pure C# ONNX Runtime inference engine for NVIDIA Parakeet-TDT-0.6B-v3 (INT8 CPU).
/// Shared between Linux Gateway (N100 CPU) and Windows AudioTse (Desktop CPU, 0 MiB VRAM).
/// Runs nemo128.onnx preprocessor -> encoder-model.int8.onnx -> TDT greedy decoder_joint-model.int8.onnx.
/// </summary>
public sealed class ParakeetTdtOnnxEngine : IDisposable
{
    public const string ModelKey = "parakeet-tdt-0.6b-v3";
    public const string HuggingFaceRevision = "14bad591109f9512ad41f964d38c55b3c5d4a67e";
    public const string HuggingFaceBaseUrl = "https://huggingface.co/istupakov/parakeet-tdt-0.6b-v3-onnx/resolve/" + HuggingFaceRevision + "/";

    public const string PreprocessorFileName = "parakeet_nemo128.onnx";
    public const string PreprocessorRemoteFile = "nemo128.onnx";
    public const string PreprocessorSha256 = "52a876971ab68a567d3654ae5790234601146ca2808381204e00fdc5b99a3c07";

    public const string EncoderFileName = "parakeet_encoder_int8.onnx";
    public const string EncoderRemoteFile = "encoder-model.int8.onnx";
    public const string EncoderSha256 = "9aae7296cc0207f48dab8f983a8a359ec21cf7bdc224d0e70af1a817681cc441";

    public const string DecoderJointFileName = "parakeet_decoder_joint_int8.onnx";
    public const string DecoderJointRemoteFile = "decoder_joint-model.int8.onnx";
    public const string DecoderJointSha256 = "4a4a463225c6fb65618ce2d26b4a38e825a372a170b7dcbc1cd23a3e6d6dc5b0";

    public const string VocabFileName = "parakeet_vocab.txt";
    public const string VocabRemoteFile = "vocab.txt";
    public const string VocabSha256 = "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d";

    private const int DecoderLayers = 2;
    private const int DecoderHiddenSize = 640;
    private const int MaxTokensPerStep = 10;

    private readonly SemaphoreSlim runLock = new(1, 1);
    private readonly int intraOpThreads;

    private InferenceSession? preprocessorSession;
    private InferenceSession? encoderSession;
    private InferenceSession? decoderSession;
    private string[]? vocab;
    private int blankIdx = 8192;
    private string? loadedKey;
    private bool disposed;

    public bool IsLoaded => Volatile.Read(ref encoderSession) is not null;
    public int IntraOpThreads => intraOpThreads;

    public static int ResolveThreadCount(int? requestedThreads)
    {
        int requested = requestedThreads ?? 0;
        return requested > 0
            ? Math.Clamp(requested, 1, 64)
            : Math.Clamp(Environment.ProcessorCount, 1, 64);
    }

    public ParakeetTdtOnnxEngine(int? threads = null)
    {
        intraOpThreads = ResolveThreadCount(threads);
    }

    public async Task<bool> PreloadAsync(
        string preprocessorPath,
        string encoderPath,
        string decoderJointPath,
        string vocabPath,
        CancellationToken ct = default)
    {
        if (disposed) return false;
        if (!File.Exists(preprocessorPath) || !File.Exists(encoderPath) ||
            !File.Exists(decoderJointPath) || !File.Exists(vocabPath))
            return false;

        string key = $"{preprocessorPath}|{encoderPath}|{decoderJointPath}|{vocabPath}";
        if (IsLoaded && string.Equals(loadedKey, key, StringComparison.OrdinalIgnoreCase))
            return true;

        await runLock.WaitAsync(ct);
        try
        {
            if (disposed) return false;
            if (encoderSession is not null && string.Equals(loadedKey, key, StringComparison.OrdinalIgnoreCase))
                return true;

            await Task.Run(() => EnsureLoadedLocked(preprocessorPath, encoderPath, decoderJointPath, vocabPath, key), ct);
            return encoderSession is not null;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            return false;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"ParakeetTdtOnnxEngine preload failed ({ex.GetType().Name}): {ex.Message}");
            UnloadLocked();
            return false;
        }
        finally
        {
            runLock.Release();
        }
    }

    public async Task<ParakeetTranscribeResult?> TranscribeAsync(
        float[] pcm16k,
        string preprocessorPath,
        string encoderPath,
        string decoderJointPath,
        string vocabPath,
        CancellationToken ct = default)
    {
        if (disposed || pcm16k.Length == 0) return null;
        if (!File.Exists(preprocessorPath) || !File.Exists(encoderPath) ||
            !File.Exists(decoderJointPath) || !File.Exists(vocabPath))
            return null;

        string key = $"{preprocessorPath}|{encoderPath}|{decoderJointPath}|{vocabPath}";
        await runLock.WaitAsync(ct);
        try
        {
            if (disposed) return null;
            EnsureLoadedLocked(preprocessorPath, encoderPath, decoderJointPath, vocabPath, key);
            var sw = Stopwatch.StartNew();
            string text = await Task.Run(() => RunInferenceLocked(pcm16k, ct), ct);
            sw.Stop();
            return new ParakeetTranscribeResult(text, Math.Round(sw.Elapsed.TotalMilliseconds, 2));
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"ParakeetTdtOnnxEngine inference failed ({ex.GetType().Name}): {ex.Message}");
            return null;
        }
        finally
        {
            runLock.Release();
        }
    }

    public void Unload()
    {
        runLock.Wait();
        try { UnloadLocked(); }
        finally { runLock.Release(); }
    }

    private void EnsureLoadedLocked(
        string preprocessorPath,
        string encoderPath,
        string decoderJointPath,
        string vocabPath,
        string key)
    {
        if (encoderSession is not null && string.Equals(loadedKey, key, StringComparison.OrdinalIgnoreCase))
            return;

        UnloadLocked();
        var sw = Stopwatch.StartNew();
        var loadedVocab = LoadVocab(vocabPath, out int loadedBlankIdx);

        using var prepOpts = CreateSessionOptions(Math.Min(2, intraOpThreads));
        using var encOpts = CreateSessionOptions(intraOpThreads);
        using var decOpts = CreateSessionOptions(Math.Min(4, intraOpThreads));

        InferenceSession? prep = null, enc = null, dec = null;
        try
        {
            prep = new InferenceSession(preprocessorPath, prepOpts);
            enc = new InferenceSession(encoderPath, encOpts);
            dec = new InferenceSession(decoderJointPath, decOpts);
            preprocessorSession = prep;
            encoderSession = enc;
            decoderSession = dec;
            vocab = loadedVocab;
            blankIdx = loadedBlankIdx;
            loadedKey = key;
            sw.Stop();
            Console.WriteLine($"ParakeetTdtOnnxEngine loaded (int8 CPU, threads={intraOpThreads}, vocab={loadedVocab.Length}, blank={loadedBlankIdx}) in {sw.ElapsedMilliseconds}ms.");
        }
        catch
        {
            prep?.Dispose();
            enc?.Dispose();
            dec?.Dispose();
            throw;
        }
    }

    private static Microsoft.ML.OnnxRuntime.SessionOptions CreateSessionOptions(int threads)
    {
        var opts = new Microsoft.ML.OnnxRuntime.SessionOptions
        {
            IntraOpNumThreads = threads,
            InterOpNumThreads = 1,
            GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL,
            LogSeverityLevel = OrtLoggingLevel.ORT_LOGGING_LEVEL_ERROR
        };
        return opts;
    }

    private string RunInferenceLocked(float[] pcm16k, CancellationToken ct)
    {
        ct.ThrowIfCancellationRequested();
        var prep = preprocessorSession!;
        var enc = encoderSession!;
        var dec = decoderSession!;
        var tokensVocab = vocab!;
        int vocabSize = tokensVocab.Length;

        // 1. Preprocessor: waveforms [1, N], waveforms_lens [1] -> features [1, 128, T], features_lens [1]
        var waveTensor = new DenseTensor<float>(pcm16k, [1, pcm16k.Length]);
        var waveLenTensor = new DenseTensor<long>(new long[] { pcm16k.Length }, [1]);
        using var prepResults = prep.Run([
            NamedOnnxValue.CreateFromTensor("waveforms", waveTensor),
            NamedOnnxValue.CreateFromTensor("waveforms_lens", waveLenTensor)
        ]);

        var featuresVal = prepResults.First(v => v.Name == "features").AsTensor<float>();
        var featuresLensVal = prepResults.First(v => v.Name == "features_lens").AsTensor<long>();
        int featBins = featuresVal.Dimensions[1];
        int featFrames = featuresVal.Dimensions[2];
        long featLen = featuresLensVal[0];

        var featData = featuresVal is DenseTensor<float> fd ? fd.Buffer.ToArray() : featuresVal.ToArray();
        var encInputTensor = new DenseTensor<float>(featData, [1, featBins, featFrames]);
        var encLenTensor = new DenseTensor<long>(new long[] { featLen }, [1]);

        ct.ThrowIfCancellationRequested();

        // 2. Encoder: audio_signal [1, 128, T], length [1] -> outputs [1, 1024, T_enc], encoded_lengths [1]
        using var encResults = enc.Run([
            NamedOnnxValue.CreateFromTensor("audio_signal", encInputTensor),
            NamedOnnxValue.CreateFromTensor("length", encLenTensor)
        ]);

        var encOutTensor = encResults.First(v => v.Name == "outputs").AsTensor<float>();
        var encOutLens = encResults.First(v => v.Name == "encoded_lengths").AsTensor<long>();
        int hiddenDim = encOutTensor.Dimensions[1];
        int maxFrames = encOutTensor.Dimensions[2];
        int totalFrames = (int)Math.Min(encOutLens[0], maxFrames);
        if (totalFrames <= 0) return "";

        var encOutFlat = encOutTensor is DenseTensor<float> ed ? ed.Buffer.ToArray() : encOutTensor.ToArray();

        // 3. TDT Greedy Decoding loop
        int stateLen = DecoderLayers * DecoderHiddenSize;
        var state1 = new float[stateLen];
        var state2 = new float[stateLen];
        var frameBuf = new float[hiddenDim];
        var targetArr = new int[1];
        var targetLenArr = new int[] { 1 };
        var emittedTokens = new List<int>(64);

        int t = 0;
        int emittedAtStep = 0;
        int lastToken = blankIdx;

        while (t < totalFrames)
        {
            ct.ThrowIfCancellationRequested();

            // Extract frame t from [1, hiddenDim, maxFrames] into [1, hiddenDim, 1]
            for (int d = 0; d < hiddenDim; d++)
                frameBuf[d] = encOutFlat[d * maxFrames + t];

            targetArr[0] = lastToken;

            var encFrameTensor = new DenseTensor<float>(frameBuf, [1, hiddenDim, 1]);
            var targetsTensor = new DenseTensor<int>(targetArr, [1, 1]);
            var targetLenTensor = new DenseTensor<int>(targetLenArr, [1]);
            var s1Tensor = new DenseTensor<float>(state1, [DecoderLayers, 1, DecoderHiddenSize]);
            var s2Tensor = new DenseTensor<float>(state2, [DecoderLayers, 1, DecoderHiddenSize]);

            using var decResults = dec.Run([
                NamedOnnxValue.CreateFromTensor("encoder_outputs", encFrameTensor),
                NamedOnnxValue.CreateFromTensor("targets", targetsTensor),
                NamedOnnxValue.CreateFromTensor("target_length", targetLenTensor),
                NamedOnnxValue.CreateFromTensor("input_states_1", s1Tensor),
                NamedOnnxValue.CreateFromTensor("input_states_2", s2Tensor)
            ]);

            var outTensor = decResults.First(v => v.Name == "outputs").AsTensor<float>();
            var outFlat = outTensor is DenseTensor<float> od ? od.Buffer.Span : outTensor.ToArray().AsSpan();

            // Argmax over vocab logits [0 .. vocabSize - 1]
            int bestToken = 0;
            float bestTokenVal = float.NegativeInfinity;
            int vocabLimit = Math.Min(vocabSize, outFlat.Length);
            for (int i = 0; i < vocabLimit; i++)
            {
                float v = outFlat[i];
                if (v > bestTokenVal)
                {
                    bestTokenVal = v;
                    bestToken = i;
                }
            }

            // Argmax over TDT duration logits [vocabSize .. end]
            int durationStep = 0;
            if (outFlat.Length > vocabSize)
            {
                float bestDurVal = float.NegativeInfinity;
                int durCount = outFlat.Length - vocabSize;
                for (int d = 0; d < durCount; d++)
                {
                    float v = outFlat[vocabSize + d];
                    if (v > bestDurVal)
                    {
                        bestDurVal = v;
                        durationStep = d;
                    }
                }
            }

            if (bestToken != blankIdx)
            {
                emittedTokens.Add(bestToken);
                lastToken = bestToken;
                emittedAtStep++;

                var ns1 = decResults.First(v => v.Name == "output_states_1").AsTensor<float>();
                var ns2 = decResults.First(v => v.Name == "output_states_2").AsTensor<float>();
                if (ns1 is DenseTensor<float> d1) d1.Buffer.Span.CopyTo(state1);
                else Array.Copy(ns1.ToArray(), state1, stateLen);
                if (ns2 is DenseTensor<float> d2) d2.Buffer.Span.CopyTo(state2);
                else Array.Copy(ns2.ToArray(), state2, stateLen);
            }

            if (durationStep > 0 || bestToken == blankIdx || emittedAtStep >= MaxTokensPerStep)
            {
                t += durationStep > 0 ? durationStep : 1;
                emittedAtStep = 0;
            }
        }

        return DecodeTokens(emittedTokens, tokensVocab, blankIdx);
    }

    private static string[] LoadVocab(string vocabPath, out int blankIndex)
    {
        var entries = new Dictionary<int, string>();
        int maxId = -1;
        blankIndex = 8192;

        foreach (var rawLine in File.ReadLines(vocabPath, Encoding.UTF8))
        {
            if (string.IsNullOrEmpty(rawLine)) continue;
            int lastSpace = rawLine.LastIndexOf(' ');
            if (lastSpace <= 0) continue;
            if (!int.TryParse(rawLine.AsSpan(lastSpace + 1), out int id) || id < 0) continue;
            string token = rawLine[..lastSpace];
            entries[id] = token;
            if (id > maxId) maxId = id;
            if (token == "<blk>") blankIndex = id;
        }

        var result = new string[maxId + 1];
        for (int i = 0; i < result.Length; i++)
            result[i] = entries.TryGetValue(i, out var tok) ? tok : "";
        return result;
    }

    private static string DecodeTokens(List<int> tokenIds, string[] tokensVocab, int blankId)
    {
        if (tokenIds.Count == 0) return "";
        var sb = new StringBuilder(tokenIds.Count * 4);
        foreach (int id in tokenIds)
        {
            if (id == blankId || id < 0 || id >= tokensVocab.Length) continue;
            string tok = tokensVocab[id];
            if (string.IsNullOrEmpty(tok) || (tok.StartsWith("<|", StringComparison.Ordinal) && tok.EndsWith("|>", StringComparison.Ordinal)) || tok is "<unk>" or "<pad>" or "<blk>")
                continue;
            sb.Append(tok);
        }
        return sb.ToString().Replace('\u2581', ' ').Trim();
    }

    private void UnloadLocked()
    {
        preprocessorSession?.Dispose();
        preprocessorSession = null;
        encoderSession?.Dispose();
        encoderSession = null;
        decoderSession?.Dispose();
        decoderSession = null;
        vocab = null;
        loadedKey = null;
    }

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        Unload();
        runLock.Dispose();
    }
}
