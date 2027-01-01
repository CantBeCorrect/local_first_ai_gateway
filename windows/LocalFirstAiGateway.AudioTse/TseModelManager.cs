using System.Security.Cryptography;
using LocalFirstAiGateway.Audio;

namespace LocalFirstAiGateway.AudioTse;

public sealed record TseModelStatus(
    bool Ready,
    bool Verified,
    string EnrollPath,
    string ChunkPath,
    long SizeBytes,
    string? Sha256,
    string? Error);

public sealed record SingleAudioModelStatus(
    string Key,
    string FileName,
    string Path,
    bool Ready,
    bool Verified,
    long SizeBytes,
    string? Sha256,
    string? Error);

public sealed record WhisperModelSpec(
    string Key,
    string FileName,
    string DownloadUrl,
    string ExpectedSha256);

public sealed record AllModelsDownloadResult(
    TseModelStatus VoxLock,
    SingleAudioModelStatus SmartTurn,
    SingleAudioModelStatus Whisper);

/// <summary>
/// Manages pinned Windows audio models under C:\ProgramData\LocalFirstAiGateway\audio-models\
/// with SHA-256 verification:
///   - Stage 4 VoxLock 16 kHz TSE (voxlock_enroll.onnx + voxlock_chunk_int8.onnx)
///   - Stage 2 Smart Turn v3.2 (smart_turn.onnx)
///   - Desktop Whisper GGML (ggml-large-v3-turbo-q5_0.bin / medium-q5_0 / small-q5_1)
/// </summary>
public sealed class TseModelManager
{
    public const string EnrollFileName = "voxlock_enroll.onnx";
    public const string EnrollDownloadUrl = "https://github.com/arbazsiddiqui/voxlock/releases/download/sherpa-onnx-models/voxlock_enroll.onnx";
    public const string EnrollExpectedSha256 = "5d06048c156bb8cd422d29848e6d38fb26a7b39f6f7fd92eccf2a6ed1ce003c6";

    public const string ChunkFileName = "voxlock_chunk_int8.onnx";
    public const string ChunkDownloadUrl = "https://github.com/arbazsiddiqui/voxlock/releases/download/sherpa-onnx-models/voxlock_chunk_int8.onnx";
    public const string ChunkExpectedSha256 = "df61a9d0062b0adbcf1182302b1eb8b815f15ac47ea4923e8e164c1aff64121d";

    public const string SmartTurnFileName = "smart_turn.onnx";
    public const string SmartTurnDownloadUrl = "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/main/smart-turn-v3.2-cpu.onnx";
    public const string SmartTurnExpectedSha256 = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f";

    public const string DefaultWhisperModelKey = "large-v3-turbo-q5_0";
    public const string CpuFallbackWhisperModelKey = "small-q5_1";
    public const string ParakeetModelKey = ParakeetTdtOnnxEngine.ModelKey;
    public const string CanaryModelKey = CanaryOnnxEngine.ModelKey;
    private const string WhisperBaseUrl = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/";

    public string ParakeetPreprocessorPath => Path.Combine(modelsDir, ParakeetTdtOnnxEngine.PreprocessorFileName);
    public string ParakeetEncoderPath => Path.Combine(modelsDir, ParakeetTdtOnnxEngine.EncoderFileName);
    public string ParakeetDecoderJointPath => Path.Combine(modelsDir, ParakeetTdtOnnxEngine.DecoderJointFileName);
    public string ParakeetVocabPath => Path.Combine(modelsDir, ParakeetTdtOnnxEngine.VocabFileName);
    public string CanaryEncoderPath => Path.Combine(modelsDir, CanaryOnnxEngine.EncoderFileName);
    public string CanaryDecoderPath => Path.Combine(modelsDir, CanaryOnnxEngine.DecoderFileName);
    public string CanaryVocabPath => Path.Combine(modelsDir, CanaryOnnxEngine.VocabFileName);

    public static readonly IReadOnlyDictionary<string, WhisperModelSpec> WhisperModels =
        new Dictionary<string, WhisperModelSpec>(StringComparer.OrdinalIgnoreCase)
        {
            ["large-v3-turbo-q5_0"] = new(
                "large-v3-turbo-q5_0",
                "ggml-large-v3-turbo-q5_0.bin",
                WhisperBaseUrl + "ggml-large-v3-turbo-q5_0.bin",
                "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2"),
            ["medium-q5_0"] = new(
                "medium-q5_0",
                "ggml-medium-q5_0.bin",
                WhisperBaseUrl + "ggml-medium-q5_0.bin",
                "19fea4b380c3a618ec4723c3eef2eb785ffba0d7358cf43f8f235e7b3b34220f"),
            ["small-q5_1"] = new(
                "small-q5_1",
                "ggml-small-q5_1.bin",
                WhisperBaseUrl + "ggml-small-q5_1.bin",
                "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb")
        };

    private const long MaxModelBytes = 1024L * 1024 * 1024;

    private readonly string modelsDir;
    private readonly HttpClient http;
    private readonly SemaphoreSlim downloadLock = new(1, 1);
    private readonly object verifyCacheGate = new();
    private readonly Dictionary<string, (long Length, long LastWriteTicksUtc, string Sha256)> verifiedCache = new(StringComparer.OrdinalIgnoreCase);

    public string ModelsDirectory => modelsDir;
    public string EnrollPath => Path.Combine(modelsDir, EnrollFileName);
    public string ChunkPath => Path.Combine(modelsDir, ChunkFileName);
    public string SmartTurnPath => Path.Combine(modelsDir, SmartTurnFileName);

    public TseModelManager(string? modelsDirectory = null, HttpClient? httpClient = null)
    {
        modelsDir = string.IsNullOrWhiteSpace(modelsDirectory)
            ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "LocalFirstAiGateway", "audio-models")
            : modelsDirectory;
        http = httpClient ?? new HttpClient(new SocketsHttpHandler
        {
            AllowAutoRedirect = true,
            UseProxy = false,
            UseCookies = false
        })
        { Timeout = TimeSpan.FromMinutes(10) };
    }

    public static bool IsParakeetModelKey(string? modelKey) =>
        string.Equals(modelKey?.Trim(), ParakeetModelKey, StringComparison.OrdinalIgnoreCase);

    public static bool IsCanaryModelKey(string? modelKey) =>
        string.Equals(modelKey?.Trim(), CanaryModelKey, StringComparison.OrdinalIgnoreCase);

    public static bool IsOnnxCpuSttModelKey(string? modelKey) =>
        IsParakeetModelKey(modelKey) || IsCanaryModelKey(modelKey);

    public static string NormalizeWhisperModelKey(string? modelKey)
    {
        if (string.IsNullOrWhiteSpace(modelKey)) return DefaultWhisperModelKey;
        var trimmed = modelKey.Trim();
        if (IsParakeetModelKey(trimmed)) return ParakeetModelKey;
        if (IsCanaryModelKey(trimmed)) return CanaryModelKey;
        return WhisperModels.TryGetValue(trimmed, out var spec) ? spec.Key : DefaultWhisperModelKey;
    }

    public static bool TryGetWhisperSpec(string? modelKey, out WhisperModelSpec spec)
    {
        var key = string.IsNullOrWhiteSpace(modelKey) ? DefaultWhisperModelKey : modelKey.Trim();
        return WhisperModels.TryGetValue(key, out spec!);
    }

    public TseModelStatus Inspect()
    {
        var (enrollOk, enrollSize, _, enrollErr) = InspectFile(EnrollPath, EnrollExpectedSha256);
        if (!enrollOk)
            return new(false, false, EnrollPath, ChunkPath, enrollSize, null, $"enroll_{enrollErr}");

        var (chunkOk, chunkSize, chunkSha, chunkErr) = InspectFile(ChunkPath, ChunkExpectedSha256);
        if (!chunkOk)
            return new(false, false, EnrollPath, ChunkPath, enrollSize + chunkSize, chunkSha, $"chunk_{chunkErr}");

        return new(true, true, EnrollPath, ChunkPath, enrollSize + chunkSize, chunkSha, null);
    }

    public SingleAudioModelStatus InspectSmartTurn()
    {
        var (ok, size, sha, err) = InspectFile(SmartTurnPath, SmartTurnExpectedSha256);
        return new("smart_turn", SmartTurnFileName, SmartTurnPath, ok, ok, size, sha, err);
    }

    public SingleAudioModelStatus InspectParakeet()
    {
        var files = new (string Label, string Path, string Sha)[]
        {
            ("prep", ParakeetPreprocessorPath, ParakeetTdtOnnxEngine.PreprocessorSha256),
            ("encoder", ParakeetEncoderPath, ParakeetTdtOnnxEngine.EncoderSha256),
            ("decoder", ParakeetDecoderJointPath, ParakeetTdtOnnxEngine.DecoderJointSha256),
            ("vocab", ParakeetVocabPath, ParakeetTdtOnnxEngine.VocabSha256),
        };
        long totalSize = 0;
        string? lastSha = null;
        foreach (var (label, path, expectedSha) in files)
        {
            var (ok, size, sha, err) = InspectFile(path, expectedSha);
            totalSize += size;
            if (!ok)
                return new(ParakeetModelKey, ParakeetTdtOnnxEngine.EncoderFileName, ParakeetEncoderPath, false, false, totalSize, sha, $"{label}_{err}");
            if (label == "encoder") lastSha = sha;
        }
        return new(ParakeetModelKey, ParakeetTdtOnnxEngine.EncoderFileName, ParakeetEncoderPath, true, true, totalSize, lastSha, null);
    }

    public SingleAudioModelStatus InspectCanary()
    {
        var files = new (string Label, string Path, string Sha)[]
        {
            ("prep", ParakeetPreprocessorPath, ParakeetTdtOnnxEngine.PreprocessorSha256),
            ("encoder", CanaryEncoderPath, CanaryOnnxEngine.EncoderSha256),
            ("decoder", CanaryDecoderPath, CanaryOnnxEngine.DecoderSha256),
            ("vocab", CanaryVocabPath, CanaryOnnxEngine.VocabSha256),
        };
        long totalSize = 0;
        string? lastSha = null;
        foreach (var (label, path, expectedSha) in files)
        {
            var (ok, size, sha, err) = InspectFile(path, expectedSha);
            totalSize += size;
            if (!ok)
                return new(CanaryModelKey, CanaryOnnxEngine.EncoderFileName, CanaryEncoderPath, false, false, totalSize, sha, $"{label}_{err}");
            if (label == "encoder") lastSha = sha;
        }
        return new(CanaryModelKey, CanaryOnnxEngine.EncoderFileName, CanaryEncoderPath, true, true, totalSize, lastSha, null);
    }

    public SingleAudioModelStatus InspectWhisper(string? modelKey = null)
    {
        if (IsParakeetModelKey(modelKey))
            return InspectParakeet();
        if (IsCanaryModelKey(modelKey))
            return InspectCanary();
        if (!TryGetWhisperSpec(modelKey, out var spec))
            return new(modelKey ?? "", "", "", false, false, 0, null, "unknown_whisper_model");

        var path = Path.Combine(modelsDir, spec.FileName);
        var (ok, size, sha, err) = InspectFile(path, spec.ExpectedSha256);
        return new(spec.Key, spec.FileName, path, ok, ok, size, sha, err);
    }

    public string? FindFirstReadyWhisperModelKey()
    {
        foreach (var key in new[] { ParakeetModelKey, CanaryModelKey, "large-v3-turbo-q5_0", "medium-q5_0", "small-q5_1" })
        {
            if (InspectWhisper(key).Ready)
                return key;
        }
        return null;
    }

    public async Task<TseModelStatus> EnsureDownloadedAsync(CancellationToken ct)
    {
        await downloadLock.WaitAsync(ct);
        try
        {
            return await EnsureVoxLockLockedAsync(ct);
        }
        finally
        {
            downloadLock.Release();
        }
    }

    public SingleAudioModelStatus ResolveCpuFallbackWhisper(string? primaryModelKey)
    {
        var fast = InspectWhisper(CpuFallbackWhisperModelKey);
        if (fast.Ready && fast.Verified)
            return fast;
        return InspectWhisper(primaryModelKey);
    }

    public async Task<AllModelsDownloadResult> EnsureAllDownloadedAsync(string? whisperModelKey, CancellationToken ct)
    {
        await downloadLock.WaitAsync(ct);
        try
        {
            Directory.CreateDirectory(modelsDir);

            var voxLock = await EnsureVoxLockLockedAsync(ct);

            var stRes = await EnsureSingleFileAsync(SmartTurnPath, SmartTurnFileName, SmartTurnDownloadUrl, SmartTurnExpectedSha256, ct);
            var smartTurn = new SingleAudioModelStatus(
                "smart_turn", SmartTurnFileName, SmartTurnPath, stRes.Ok, stRes.Ok, stRes.Size, stRes.Sha256, stRes.Error);

            SingleAudioModelStatus whisper;
            if (IsParakeetModelKey(whisperModelKey))
            {
                whisper = await EnsureParakeetLockedAsync(ct);
            }
            else if (IsCanaryModelKey(whisperModelKey))
            {
                whisper = await EnsureCanaryLockedAsync(ct);
            }
            else if (!TryGetWhisperSpec(whisperModelKey, out var wSpec))
            {
                whisper = new(whisperModelKey ?? "", "", "", false, false, 0, null, "unknown_whisper_model");
            }
            else
            {
                var wPath = Path.Combine(modelsDir, wSpec.FileName);
                var wRes = await EnsureSingleFileAsync(wPath, wSpec.FileName, wSpec.DownloadUrl, wSpec.ExpectedSha256, ct);
                whisper = new(wSpec.Key, wSpec.FileName, wPath, wRes.Ok, wRes.Ok, wRes.Size, wRes.Sha256, wRes.Error);

                // Also ensure the fast CPU fallback model (small-q5_1, ~190 MB) is downloaded and verified
                // so llm_reservation GPU->CPU downgrades stay fast (~300-500 ms) on Desktop CPU.
                if (!string.Equals(wSpec.Key, CpuFallbackWhisperModelKey, StringComparison.OrdinalIgnoreCase) &&
                    TryGetWhisperSpec(CpuFallbackWhisperModelKey, out var cpuSpec))
                {
                    var cpuPath = Path.Combine(modelsDir, cpuSpec.FileName);
                    _ = await EnsureSingleFileAsync(cpuPath, cpuSpec.FileName, cpuSpec.DownloadUrl, cpuSpec.ExpectedSha256, ct);
                }
            }

            return new AllModelsDownloadResult(voxLock, smartTurn, whisper);
        }
        finally
        {
            downloadLock.Release();
        }
    }

    private async Task<SingleAudioModelStatus> EnsureParakeetLockedAsync(CancellationToken ct)
    {
        var current = InspectParakeet();
        if (current.Ready && current.Verified) return current;

        Directory.CreateDirectory(modelsDir);
        var files = new (string Label, string Path, string FileName, string Remote, string Sha)[]
        {
            ("prep", ParakeetPreprocessorPath, ParakeetTdtOnnxEngine.PreprocessorFileName, ParakeetTdtOnnxEngine.PreprocessorRemoteFile, ParakeetTdtOnnxEngine.PreprocessorSha256),
            ("vocab", ParakeetVocabPath, ParakeetTdtOnnxEngine.VocabFileName, ParakeetTdtOnnxEngine.VocabRemoteFile, ParakeetTdtOnnxEngine.VocabSha256),
            ("decoder", ParakeetDecoderJointPath, ParakeetTdtOnnxEngine.DecoderJointFileName, ParakeetTdtOnnxEngine.DecoderJointRemoteFile, ParakeetTdtOnnxEngine.DecoderJointSha256),
            ("encoder", ParakeetEncoderPath, ParakeetTdtOnnxEngine.EncoderFileName, ParakeetTdtOnnxEngine.EncoderRemoteFile, ParakeetTdtOnnxEngine.EncoderSha256),
        };
        long totalSize = 0;
        string? encSha = null;
        foreach (var (label, path, fileName, remote, expectedSha) in files)
        {
            var res = await EnsureSingleFileAsync(path, fileName, ParakeetTdtOnnxEngine.HuggingFaceBaseUrl + remote, expectedSha, ct);
            totalSize += res.Size;
            if (!res.Ok)
                return new(ParakeetModelKey, ParakeetTdtOnnxEngine.EncoderFileName, ParakeetEncoderPath, false, false, totalSize, res.Sha256, $"{label}_{res.Error}");
            if (label == "encoder") encSha = res.Sha256;
        }
        return new(ParakeetModelKey, ParakeetTdtOnnxEngine.EncoderFileName, ParakeetEncoderPath, true, true, totalSize, encSha, null);
    }

    private async Task<SingleAudioModelStatus> EnsureCanaryLockedAsync(CancellationToken ct)
    {
        var current = InspectCanary();
        if (current.Ready && current.Verified) return current;

        Directory.CreateDirectory(modelsDir);
        var files = new (string Label, string Path, string FileName, string Url, string Sha)[]
        {
            ("prep", ParakeetPreprocessorPath, ParakeetTdtOnnxEngine.PreprocessorFileName, ParakeetTdtOnnxEngine.HuggingFaceBaseUrl + ParakeetTdtOnnxEngine.PreprocessorRemoteFile, ParakeetTdtOnnxEngine.PreprocessorSha256),
            ("vocab", CanaryVocabPath, CanaryOnnxEngine.VocabFileName, CanaryOnnxEngine.HuggingFaceBaseUrl + CanaryOnnxEngine.VocabRemoteFile, CanaryOnnxEngine.VocabSha256),
            ("decoder", CanaryDecoderPath, CanaryOnnxEngine.DecoderFileName, CanaryOnnxEngine.HuggingFaceBaseUrl + CanaryOnnxEngine.DecoderRemoteFile, CanaryOnnxEngine.DecoderSha256),
            ("encoder", CanaryEncoderPath, CanaryOnnxEngine.EncoderFileName, CanaryOnnxEngine.HuggingFaceBaseUrl + CanaryOnnxEngine.EncoderRemoteFile, CanaryOnnxEngine.EncoderSha256),
        };
        long totalSize = 0;
        string? encSha = null;
        foreach (var (label, path, fileName, url, expectedSha) in files)
        {
            var res = await EnsureSingleFileAsync(path, fileName, url, expectedSha, ct);
            totalSize += res.Size;
            if (!res.Ok)
                return new(CanaryModelKey, CanaryOnnxEngine.EncoderFileName, CanaryEncoderPath, false, false, totalSize, res.Sha256, $"{label}_{res.Error}");
            if (label == "encoder") encSha = res.Sha256;
        }
        return new(CanaryModelKey, CanaryOnnxEngine.EncoderFileName, CanaryEncoderPath, true, true, totalSize, encSha, null);
    }

    private async Task<TseModelStatus> EnsureVoxLockLockedAsync(CancellationToken ct)
    {
        var current = Inspect();
        if (current.Ready && current.Verified) return current;

        Directory.CreateDirectory(modelsDir);

        var enrollRes = await EnsureSingleFileAsync(EnrollPath, EnrollFileName, EnrollDownloadUrl, EnrollExpectedSha256, ct);
        if (!enrollRes.Ok)
            return new(false, false, EnrollPath, ChunkPath, 0, null, $"enroll_{enrollRes.Error}");

        var chunkRes = await EnsureSingleFileAsync(ChunkPath, ChunkFileName, ChunkDownloadUrl, ChunkExpectedSha256, ct);
        if (!chunkRes.Ok)
            return new(false, false, EnrollPath, ChunkPath, enrollRes.Size, null, $"chunk_{chunkRes.Error}");

        return new(true, true, EnrollPath, ChunkPath, enrollRes.Size + chunkRes.Size, chunkRes.Sha256, null);
    }

    private (bool Ok, long Size, string? Sha256, string? Error) InspectFile(string path, string expectedSha256)
    {
        if (!File.Exists(path))
            return (false, 0, null, "missing");

        try
        {
            var info = new FileInfo(path);
            if (info.Length <= 0 || info.Length > MaxModelBytes)
                return (false, info.Length, null, "invalid_file_size");

            long ticks = info.LastWriteTimeUtc.Ticks;
            lock (verifyCacheGate)
            {
                if (verifiedCache.TryGetValue(path, out var cached) &&
                    cached.Length == info.Length &&
                    cached.LastWriteTicksUtc == ticks &&
                    string.Equals(cached.Sha256, expectedSha256, StringComparison.OrdinalIgnoreCase))
                {
                    return (true, info.Length, cached.Sha256, null);
                }
            }

            if (TryReadVerifiedSidecar(path, info.Length, ticks, expectedSha256))
            {
                lock (verifyCacheGate)
                    verifiedCache[path] = (info.Length, ticks, expectedSha256);
                return (true, info.Length, expectedSha256, null);
            }

            string actual = ComputeSha256(path);
            if (!string.Equals(actual, expectedSha256, StringComparison.OrdinalIgnoreCase))
                return (false, info.Length, actual, "sha256_mismatch");

            TryWriteVerifiedSidecar(path, info.Length, ticks, actual);
            lock (verifyCacheGate)
                verifiedCache[path] = (info.Length, ticks, actual);

            return (true, info.Length, actual, null);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return (false, 0, null, ex.GetType().Name);
        }
    }

    private async Task<(bool Ok, long Size, string? Sha256, string? Error)> EnsureSingleFileAsync(
        string dest,
        string fileName,
        string url,
        string expectedSha256,
        CancellationToken ct)
    {
        var existing = InspectFile(dest, expectedSha256);
        if (existing.Ok) return existing;

        var temp = Path.Combine(modelsDir, $".{fileName}.{Guid.NewGuid():N}.tmp");
        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Get, url);
            using var resp = await http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct);
            resp.EnsureSuccessStatusCode();
            if (resp.Content.Headers.ContentLength is long cl && cl > MaxModelBytes)
                throw new InvalidDataException("Model exceeds max allowed size.");

            long written = 0;
            using var sha = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            await using (var src = await resp.Content.ReadAsStreamAsync(ct))
            await using (var dst = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None, 65536, useAsync: true))
            {
                var buf = new byte[65536];
                int read;
                while ((read = await src.ReadAsync(buf, ct)) > 0)
                {
                    written += read;
                    if (written > MaxModelBytes) throw new InvalidDataException("Model exceeded max size during download.");
                    sha.AppendData(buf, 0, read);
                    await dst.WriteAsync(buf.AsMemory(0, read), ct);
                }
                await dst.FlushAsync(ct);
            }

            if (written <= 0) throw new InvalidDataException("Downloaded model is empty.");
            var actual = Convert.ToHexString(sha.GetHashAndReset()).ToLowerInvariant();
            if (!string.Equals(actual, expectedSha256, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("Model SHA-256 mismatch.");

            File.Move(temp, dest, overwrite: true);
            await File.WriteAllTextAsync(dest + ".sha256", $"{actual}  {fileName}\n", ct);
            var info = new FileInfo(dest);
            TryWriteVerifiedSidecar(dest, info.Length, info.LastWriteTimeUtc.Ticks, actual);
            lock (verifyCacheGate)
                verifiedCache[dest] = (info.Length, info.LastWriteTimeUtc.Ticks, actual);

            return (true, written, actual, null);
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            return (false, 0, null, ex.GetType().Name);
        }
        finally
        {
            try { if (File.Exists(temp)) File.Delete(temp); } catch { }
        }
    }

    private static bool TryReadVerifiedSidecar(string path, long expectedLength, long expectedTicks, string expectedSha256)
    {
        try
        {
            var sidecar = path + ".verified";
            if (!File.Exists(sidecar)) return false;
            var parts = File.ReadAllText(sidecar).Trim().Split('|');
            return parts.Length == 3 &&
                   long.TryParse(parts[0], System.Globalization.NumberStyles.Integer, System.Globalization.CultureInfo.InvariantCulture, out var len) &&
                   long.TryParse(parts[1], System.Globalization.NumberStyles.Integer, System.Globalization.CultureInfo.InvariantCulture, out var ticks) &&
                   len == expectedLength &&
                   ticks == expectedTicks &&
                   string.Equals(parts[2], expectedSha256, StringComparison.OrdinalIgnoreCase);
        }
        catch
        {
            return false;
        }
    }

    private static void TryWriteVerifiedSidecar(string path, long length, long ticks, string sha256)
    {
        try
        {
            var content = string.Create(System.Globalization.CultureInfo.InvariantCulture, $"{length}|{ticks}|{sha256.ToLowerInvariant()}\n");
            File.WriteAllText(path + ".verified", content);
        }
        catch { }
    }

    public static string ComputeSha256(string path)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        return Convert.ToHexString(SHA256.HashData(fs)).ToLowerInvariant();
    }
}
