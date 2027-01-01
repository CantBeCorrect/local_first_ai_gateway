using System.Diagnostics;
using System.Text;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.Audio;

public sealed record CanaryTranscribeResult(
    string Text,
    double ElapsedMs);

/// <summary>
/// Pure C# ONNX Runtime inference engine for NVIDIA Canary-1B-v2 (INT8 CPU, explicit language support).
/// Shared between Linux Gateway (N100 CPU) and Windows AudioTse (Desktop CPU, 0 MiB VRAM).
/// Reuses nemo128.onnx preprocessor -> encoder-model.int8.onnx -> KV-cached decoder-model.int8.onnx.
/// </summary>
public sealed class CanaryOnnxEngine : IDisposable
{
    public const string ModelKey = "canary-1b-v2";
    public const string HuggingFaceRevision = "0398abf37d0cdcd77e9cefcbfe5f5f5e946bf68c";
    public const string HuggingFaceBaseUrl = "https://huggingface.co/istupakov/canary-1b-v2-onnx/resolve/" + HuggingFaceRevision + "/";

    public const string EncoderFileName = "canary_encoder_int8.onnx";
    public const string EncoderRemoteFile = "encoder-model.int8.onnx";
    public const string EncoderSha256 = "8817ff81aaeda5d1062c20b04a269a0beae25f9ee28c205a9369d5ff732621b2";

    public const string DecoderFileName = "canary_decoder_int8.onnx";
    public const string DecoderRemoteFile = "decoder-model.int8.onnx";
    public const string DecoderSha256 = "f4cec97997d86581d3756986538864ee49b27bb3f03bea25569d5eb836bb955c";

    public const string VocabFileName = "canary_vocab.txt";
    public const string VocabRemoteFile = "vocab.txt";
    public const string VocabSha256 = "2c9efe6104fd29522ea27ce0e3aef5d37c690af4e5a4232e643e23ca403ffea3";

    private const int CacheSlots = 16;
    private const int KvHiddenSize = 1024;
    private const int MaxSequenceLength = 512;

    private readonly SemaphoreSlim runLock = new(1, 1);
    private readonly int intraOpThreads;

    private InferenceSession? preprocessorSession;
    private InferenceSession? encoderSession;
    private InferenceSession? decoderSession;
    private string[]? vocab;
    private Dictionary<string, int>? tokenToId;
    private int[] prefixTokens = [];
    private int eosTokenId = 3;
    private string? loadedKey;
    private bool disposed;

    public bool IsLoaded => Volatile.Read(ref encoderSession) is not null;

    public CanaryOnnxEngine(int? threads = null)
    {
        intraOpThreads = threads ?? Math.Clamp(Environment.ProcessorCount / 2, 2, 8);
    }

    public async Task<bool> PreloadAsync(
        string preprocessorPath,
        string encoderPath,
        string decoderPath,
        string vocabPath,
        CancellationToken ct = default)
    {
        if (disposed) return false;
        if (!File.Exists(preprocessorPath) || !File.Exists(encoderPath) ||
            !File.Exists(decoderPath) || !File.Exists(vocabPath))
            return false;

        string key = $"{preprocessorPath}|{encoderPath}|{decoderPath}|{vocabPath}";
        if (IsLoaded && string.Equals(loadedKey, key, StringComparison.OrdinalIgnoreCase))
            return true;

        await runLock.WaitAsync(ct);
        try
        {
            if (disposed) return false;
            if (encoderSession is not null && string.Equals(loadedKey, key, StringComparison.OrdinalIgnoreCase))
                return true;

            await Task.Run(() => EnsureLoadedLocked(preprocessorPath, encoderPath, decoderPath, vocabPath, key), ct);
            return encoderSession is not null;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            return false;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"CanaryOnnxEngine preload failed ({ex.GetType().Name}): {ex.Message}");
            UnloadLocked();
            return false;
        }
        finally
        {
            runLock.Release();
        }
    }

    public async Task<CanaryTranscribeResult?> TranscribeAsync(
        float[] pcm16k,
        string? language,
        string preprocessorPath,
        string encoderPath,
        string decoderPath,
        string vocabPath,
        CancellationToken ct = default)
    {
        if (disposed || pcm16k.Length == 0) return null;
        if (!File.Exists(preprocessorPath) || !File.Exists(encoderPath) ||
            !File.Exists(decoderPath) || !File.Exists(vocabPath))
            return null;

        string key = $"{preprocessorPath}|{encoderPath}|{decoderPath}|{vocabPath}";
        await runLock.WaitAsync(ct);
        try
        {
            if (disposed) return null;
            EnsureLoadedLocked(preprocessorPath, encoderPath, decoderPath, vocabPath, key);
            var sw = Stopwatch.StartNew();
            string text = await Task.Run(() => RunInferenceLocked(pcm16k, language, ct), ct);
            sw.Stop();
            return new CanaryTranscribeResult(text, Math.Round(sw.Elapsed.TotalMilliseconds, 2));
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"CanaryOnnxEngine inference failed ({ex.GetType().Name}): {ex.Message}");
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
        string decoderPath,
        string vocabPath,
        string key)
    {
        if (encoderSession is not null && string.Equals(loadedKey, key, StringComparison.OrdinalIgnoreCase))
            return;

        UnloadLocked();
        var sw = Stopwatch.StartNew();
        var loadedVocab = LoadVocab(vocabPath, out var map, out var prefix, out var eos);

        using var prepOpts = CreateSessionOptions(Math.Min(2, intraOpThreads));
        using var encOpts = CreateSessionOptions(intraOpThreads);
        using var decOpts = CreateSessionOptions(Math.Min(4, intraOpThreads));

        InferenceSession? prep = null, enc = null, dec = null;
        try
        {
            prep = new InferenceSession(preprocessorPath, prepOpts);
            enc = new InferenceSession(encoderPath, encOpts);
            dec = new InferenceSession(decoderPath, decOpts);
            preprocessorSession = prep;
            encoderSession = enc;
            decoderSession = dec;
            vocab = loadedVocab;
            tokenToId = map;
            prefixTokens = prefix;
            eosTokenId = eos;
            loadedKey = key;
            sw.Stop();
            Console.WriteLine($"CanaryOnnxEngine loaded (int8 CPU, threads={intraOpThreads}, vocab={loadedVocab.Length}, eos={eos}) in {sw.ElapsedMilliseconds}ms.");
        }
        catch
        {
            prep?.Dispose();
            enc?.Dispose();
            dec?.Dispose();
            throw;
        }
    }

    private static Microsoft.ML.OnnxRuntime.SessionOptions CreateSessionOptions(int threads) =>
        new()
        {
            IntraOpNumThreads = threads,
            InterOpNumThreads = 1,
            GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL,
            LogSeverityLevel = OrtLoggingLevel.ORT_LOGGING_LEVEL_ERROR
        };

    private string RunInferenceLocked(float[] pcm16k, string? language, CancellationToken ct)
    {
        ct.ThrowIfCancellationRequested();
        var prep = preprocessorSession!;
        var enc = encoderSession!;
        var dec = decoderSession!;
        var tokensVocab = vocab!;
        var map = tokenToId!;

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

        // 2. Encoder: audio_signal [1, 128, T], length [1] -> encoder_embeddings [1, T_enc, 16384], encoder_mask [1, T_enc]
        using var encResults = enc.Run([
            NamedOnnxValue.CreateFromTensor("audio_signal", encInputTensor),
            NamedOnnxValue.CreateFromTensor("length", encLenTensor)
        ]);

        var encEmbRaw = encResults.First(v => v.Name == "encoder_embeddings").AsTensor<float>();
        var encMaskRaw = encResults.First(v => v.Name == "encoder_mask").AsTensor<long>();
        var encEmbDims = encEmbRaw.Dimensions.ToArray();
        var encMaskDims = encMaskRaw.Dimensions.ToArray();
        var encEmbTensor = new DenseTensor<float>(
            encEmbRaw is DenseTensor<float> ed ? ed.Buffer.ToArray() : encEmbRaw.ToArray(), encEmbDims);
        var encMaskTensor = new DenseTensor<long>(
            encMaskRaw is DenseTensor<long> md ? md.Buffer.ToArray() : encMaskRaw.ToArray(), encMaskDims);

        // 3. Build Canary v2 prompt: [prefix?, <|startofcontext|>, <|startoftranscript|>, <|emo:undefined|>, <|lang|>, <|lang|>, <|pnc|>, <|noitn|>, <|notimestamp|>, <|nodiarize|>]
        string langCode = NormalizeLanguage(language, map);
        var promptList = new List<long>(12);
        foreach (int p in prefixTokens) promptList.Add(p);
        promptList.Add(map["<|startofcontext|>"]);
        promptList.Add(map["<|startoftranscript|>"]);
        promptList.Add(map["<|emo:undefined|>"]);
        promptList.Add(map[$"<|{langCode}|>"]);
        promptList.Add(map[$"<|{langCode}|>"]);
        promptList.Add(map["<|pnc|>"]);
        promptList.Add(map["<|noitn|>"]);
        promptList.Add(map["<|notimestamp|>"]);
        promptList.Add(map["<|nodiarize|>"]);

        // 4. Autoregressive greedy decoding with KV-cache (decoder_mems [16, 1, mems_len, 1024])
        var emitted = new List<int>(64);
        long[] currentIds = promptList.ToArray();
        var memsTensor = new DenseTensor<float>(Array.Empty<float>(), [CacheSlots, 1, 0, KvHiddenSize]);
        int maxSteps = Math.Max(1, MaxSequenceLength - promptList.Count);

        for (int step = 0; step < maxSteps; step++)
        {
            ct.ThrowIfCancellationRequested();
            var idsTensor = new DenseTensor<long>(currentIds, [1, currentIds.Length]);
            using var decResults = dec.Run([
                NamedOnnxValue.CreateFromTensor("input_ids", idsTensor),
                NamedOnnxValue.CreateFromTensor("encoder_embeddings", encEmbTensor),
                NamedOnnxValue.CreateFromTensor("encoder_mask", encMaskTensor),
                NamedOnnxValue.CreateFromTensor("decoder_mems", memsTensor)
            ]);

            var logitsTensor = decResults.First(v => v.Name == "logits").AsTensor<float>();
            var logitsDims = logitsTensor.Dimensions;
            int vocabLen = logitsDims[^1];
            int lastPosOffset = (logitsDims.Length >= 2 ? (logitsDims[1] - 1) : 0) * vocabLen;
            var logitsFlat = logitsTensor is DenseTensor<float> ld ? ld.Buffer.Span : logitsTensor.ToArray().AsSpan();
            var lastSlice = logitsFlat.Slice(lastPosOffset, vocabLen);

            int bestToken = 0;
            float bestVal = float.NegativeInfinity;
            for (int i = 0; i < vocabLen; i++)
            {
                float v = lastSlice[i];
                if (v > bestVal)
                {
                    bestVal = v;
                    bestToken = i;
                }
            }

            if (bestToken == eosTokenId)
                break;

            emitted.Add(bestToken);
            currentIds = [bestToken];

            var nextMems = decResults.First(v => v.Name == "decoder_hidden_states").AsTensor<float>();
            var nextDims = nextMems.Dimensions.ToArray();
            memsTensor = new DenseTensor<float>(
                nextMems is DenseTensor<float> nd ? nd.Buffer.ToArray() : nextMems.ToArray(), nextDims);
        }

        return DecodeTokens(emitted, tokensVocab);
    }

    private static string NormalizeLanguage(string? language, Dictionary<string, int> map)
    {
        if (!string.IsNullOrWhiteSpace(language))
        {
            var code = language.Trim().ToLowerInvariant();
            int dash = code.IndexOfAny(['-', '_']);
            if (dash > 0) code = code[..dash];
            if (code.Length == 2 && map.ContainsKey($"<|{code}|>"))
                return code;
        }
        return map.ContainsKey("<|en|>") ? "en" : "de";
    }

    private static string[] LoadVocab(
        string vocabPath,
        out Dictionary<string, int> map,
        out int[] prefix,
        out int eos)
    {
        var entries = new Dictionary<int, string>();
        map = new Dictionary<string, int>(StringComparer.Ordinal);
        int maxId = -1;
        int spaceCount = 0;
        int spaceId = -1;
        eos = 3;

        foreach (var rawLine in File.ReadLines(vocabPath, Encoding.UTF8))
        {
            if (string.IsNullOrEmpty(rawLine)) continue;
            int lastSpace = rawLine.LastIndexOf(' ');
            if (lastSpace <= 0) continue;
            if (!int.TryParse(rawLine.AsSpan(lastSpace + 1), out int id) || id < 0) continue;
            string token = rawLine[..lastSpace];
            entries[id] = token;
            map[token] = id;
            if (id > maxId) maxId = id;
            if (token == "<|endoftext|>") eos = id;
            if (token == " ") { spaceCount++; spaceId = id; }
        }

        prefix = spaceCount == 1 && spaceId >= 0 ? [spaceId] : [];
        var result = new string[maxId + 1];
        for (int i = 0; i < result.Length; i++)
            result[i] = entries.TryGetValue(i, out var tok) ? tok : "";
        return result;
    }

    private static string DecodeTokens(List<int> tokenIds, string[] tokensVocab)
    {
        if (tokenIds.Count == 0) return "";
        var sb = new StringBuilder(tokenIds.Count * 4);
        foreach (int id in tokenIds)
        {
            if (id < 0 || id >= tokensVocab.Length) continue;
            string tok = tokensVocab[id];
            if (string.IsNullOrEmpty(tok) || (tok.StartsWith("<|", StringComparison.Ordinal) && tok.EndsWith("|>", StringComparison.Ordinal)) || tok is "<unk>" or "<pad>")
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
        tokenToId = null;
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
