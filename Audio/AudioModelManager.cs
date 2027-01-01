using System.Security.Cryptography;
using System.Text.Json;

namespace LocalFirstAiGateway.Audio;

public sealed record AudioModelSpec(
    string Key,
    string FileName,
    string DownloadUrl,
    string? ExpectedSha256,
    long MaxSizeBytes);

public sealed record EnrolledVoiceprint(string SpeakerId, float[] Embedding);

/// <summary>
/// Manages on-disk ONNX models for Proxmox CPU audio stages (Silero VAD, Smart Turn, WeSpeaker)
/// and optional enrolled household voiceprints. Never blocks gateway startup.
/// </summary>
public sealed class AudioModelManager
{
    public const string SileroVadKey = "silero_vad";
    public const string SmartTurnKey = "smart_turn";
    public const string WeSpeakerKey = "wespeaker_ecapa";
    public const string ParakeetPreprocessorKey = "parakeet_nemo128";
    public const string ParakeetEncoderKey = "parakeet_encoder_int8";
    public const string ParakeetDecoderJointKey = "parakeet_decoder_joint_int8";
    public const string ParakeetVocabKey = "parakeet_vocab";
    public const string CanaryEncoderKey = "canary_encoder_int8";
    public const string CanaryDecoderKey = "canary_decoder_int8";
    public const string CanaryVocabKey = "canary_vocab";

    public static readonly AudioModelSpec[] CanarySpecs =
    [
        new(
            ParakeetPreprocessorKey,
            ParakeetTdtOnnxEngine.PreprocessorFileName,
            ParakeetTdtOnnxEngine.HuggingFaceBaseUrl + ParakeetTdtOnnxEngine.PreprocessorRemoteFile,
            ExpectedSha256: ParakeetTdtOnnxEngine.PreprocessorSha256,
            MaxSizeBytes: 8 * 1024 * 1024),
        new(
            CanaryEncoderKey,
            CanaryOnnxEngine.EncoderFileName,
            CanaryOnnxEngine.HuggingFaceBaseUrl + CanaryOnnxEngine.EncoderRemoteFile,
            ExpectedSha256: CanaryOnnxEngine.EncoderSha256,
            MaxSizeBytes: 1200L * 1024 * 1024),
        new(
            CanaryDecoderKey,
            CanaryOnnxEngine.DecoderFileName,
            CanaryOnnxEngine.HuggingFaceBaseUrl + CanaryOnnxEngine.DecoderRemoteFile,
            ExpectedSha256: CanaryOnnxEngine.DecoderSha256,
            MaxSizeBytes: 384L * 1024 * 1024),
        new(
            CanaryVocabKey,
            CanaryOnnxEngine.VocabFileName,
            CanaryOnnxEngine.HuggingFaceBaseUrl + CanaryOnnxEngine.VocabRemoteFile,
            ExpectedSha256: CanaryOnnxEngine.VocabSha256,
            MaxSizeBytes: 4 * 1024 * 1024),
    ];

    public static readonly AudioModelSpec[] ParakeetSpecs =
    [
        new(
            ParakeetPreprocessorKey,
            ParakeetTdtOnnxEngine.PreprocessorFileName,
            ParakeetTdtOnnxEngine.HuggingFaceBaseUrl + ParakeetTdtOnnxEngine.PreprocessorRemoteFile,
            ExpectedSha256: ParakeetTdtOnnxEngine.PreprocessorSha256,
            MaxSizeBytes: 8 * 1024 * 1024),
        new(
            ParakeetEncoderKey,
            ParakeetTdtOnnxEngine.EncoderFileName,
            ParakeetTdtOnnxEngine.HuggingFaceBaseUrl + ParakeetTdtOnnxEngine.EncoderRemoteFile,
            ExpectedSha256: ParakeetTdtOnnxEngine.EncoderSha256,
            MaxSizeBytes: 1024L * 1024 * 1024),
        new(
            ParakeetDecoderJointKey,
            ParakeetTdtOnnxEngine.DecoderJointFileName,
            ParakeetTdtOnnxEngine.HuggingFaceBaseUrl + ParakeetTdtOnnxEngine.DecoderJointRemoteFile,
            ExpectedSha256: ParakeetTdtOnnxEngine.DecoderJointSha256,
            MaxSizeBytes: 128 * 1024 * 1024),
        new(
            ParakeetVocabKey,
            ParakeetTdtOnnxEngine.VocabFileName,
            ParakeetTdtOnnxEngine.HuggingFaceBaseUrl + ParakeetTdtOnnxEngine.VocabRemoteFile,
            ExpectedSha256: ParakeetTdtOnnxEngine.VocabSha256,
            MaxSizeBytes: 4 * 1024 * 1024),
    ];

    public static readonly AudioModelSpec[] DefaultSpecs =
    [
        new(
            SileroVadKey,
            "silero_vad.onnx",
            "https://raw.githubusercontent.com/snakers4/silero-vad/v5.1.2/src/silero_vad/data/silero_vad.onnx",
            ExpectedSha256: null,
            MaxSizeBytes: 16 * 1024 * 1024),
        new(
            SmartTurnKey,
            "smart_turn.onnx",
            "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/main/smart-turn-v3.2-cpu.onnx",
            ExpectedSha256: null,
            MaxSizeBytes: 64 * 1024 * 1024),
        new(
            WeSpeakerKey,
            "wespeaker_ecapa.onnx",
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
            ExpectedSha256: null,
            MaxSizeBytes: 64 * 1024 * 1024),
    ];

    private readonly string modelsDir;
    private readonly string voiceprintsDir;
    private readonly HttpClient http;
    private readonly ILogger log;
    private readonly Dictionary<string, AudioModelSpec> specs;
    private readonly Dictionary<string, AudioModelSpec> optionalSpecs;
    private readonly Dictionary<string, AudioModelFileStatus> statuses = new(StringComparer.Ordinal);
    private readonly SemaphoreSlim downloadLock = new(1, 1);
    private readonly object statusGate = new();

    public string ModelsDirectory => modelsDir;
    public string VoiceprintsDirectory => voiceprintsDir;

    public AudioModelManager(
        string modelsDirectory,
        HttpClient httpClient,
        ILogger log,
        string? voiceprintsDirectory = null,
        IEnumerable<AudioModelSpec>? customSpecs = null)
    {
        modelsDir = modelsDirectory;
        voiceprintsDir = voiceprintsDirectory ?? Path.Combine(
            Path.GetDirectoryName(Path.TrimEndingDirectorySeparator(modelsDirectory)) ?? modelsDirectory,
            "voiceprints");
        http = httpClient;
        this.log = log;
        specs = (customSpecs ?? DefaultSpecs).ToDictionary(s => s.Key, StringComparer.Ordinal);
        optionalSpecs = ParakeetSpecs.Concat(CanarySpecs)
            .GroupBy(s => s.Key, StringComparer.Ordinal)
            .ToDictionary(g => g.Key, g => g.First(), StringComparer.Ordinal);
        RefreshStatusFromDisk();
    }

    public void RefreshStatusFromDisk()
    {
        lock (statusGate)
        {
            foreach (var spec in specs.Values)
            {
                var path = Path.Combine(modelsDir, spec.FileName);
                statuses[spec.Key] = InspectFileLocked(spec, path);
            }
        }
    }

    private static AudioModelFileStatus InspectFileLocked(AudioModelSpec spec, string path)
    {
        if (!File.Exists(path))
            return new(spec.Key, spec.FileName, "missing", false, 0, null, null);
        try
        {
            var info = new FileInfo(path);
            if (info.Length <= 0 || info.Length > spec.MaxSizeBytes)
                return new(spec.Key, spec.FileName, "error", false, info.Length, null, "invalid_file_size");

            string? expected = spec.ExpectedSha256;
            var sidecarPath = path + ".sha256";
            if (string.IsNullOrWhiteSpace(expected) && File.Exists(sidecarPath))
            {
                var raw = File.ReadAllText(sidecarPath).Trim().Split(' ', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault();
                if (raw is { Length: 64 } && raw.All(Uri.IsHexDigit))
                    expected = raw.ToLowerInvariant();
            }

            string actual = ComputeSha256(path);
            if (!string.IsNullOrWhiteSpace(expected) && !string.Equals(actual, expected, StringComparison.OrdinalIgnoreCase))
                return new(spec.Key, spec.FileName, "error", false, info.Length, actual, "sha256_mismatch");

            return new(spec.Key, spec.FileName, "ready", true, info.Length, actual, null);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return new(spec.Key, spec.FileName, "error", false, 0, null, ex.GetType().Name);
        }
    }

    public bool TryGetVerifiedModelPath(string key, out string path)
    {
        path = "";
        if (!specs.TryGetValue(key, out var spec)) return false;
        var candidate = Path.Combine(modelsDir, spec.FileName);
        lock (statusGate)
        {
            if (statuses.TryGetValue(key, out var st) && st.State == "ready" && st.Verified && File.Exists(candidate))
            {
                path = candidate;
                return true;
            }
            var refreshed = InspectFileLocked(spec, candidate);
            statuses[key] = refreshed;
            if (refreshed.State == "ready" && refreshed.Verified)
            {
                path = candidate;
                return true;
            }
            return false;
        }
    }

    public bool TryGetVerifiedParakeetPaths(
        out string preprocessorPath,
        out string encoderPath,
        out string decoderJointPath,
        out string vocabPath)
    {
        preprocessorPath = "";
        encoderPath = "";
        decoderJointPath = "";
        vocabPath = "";
        if (!TryGetVerifiedOptionalPath(ParakeetPreprocessorKey, out preprocessorPath)) return false;
        if (!TryGetVerifiedOptionalPath(ParakeetEncoderKey, out encoderPath)) return false;
        if (!TryGetVerifiedOptionalPath(ParakeetDecoderJointKey, out decoderJointPath)) return false;
        if (!TryGetVerifiedOptionalPath(ParakeetVocabKey, out vocabPath)) return false;
        return true;
    }

    public bool TryGetVerifiedCanaryPaths(
        out string preprocessorPath,
        out string encoderPath,
        out string decoderPath,
        out string vocabPath)
    {
        preprocessorPath = "";
        encoderPath = "";
        decoderPath = "";
        vocabPath = "";
        if (!TryGetVerifiedOptionalPath(ParakeetPreprocessorKey, out preprocessorPath)) return false;
        if (!TryGetVerifiedOptionalPath(CanaryEncoderKey, out encoderPath)) return false;
        if (!TryGetVerifiedOptionalPath(CanaryDecoderKey, out decoderPath)) return false;
        if (!TryGetVerifiedOptionalPath(CanaryVocabKey, out vocabPath)) return false;
        return true;
    }

    private bool TryGetVerifiedOptionalPath(string key, out string path)
    {
        path = "";
        if (!optionalSpecs.TryGetValue(key, out var spec)) return false;
        var candidate = Path.Combine(modelsDir, spec.FileName);
        lock (statusGate)
        {
            if (statuses.TryGetValue(key, out var st) && st.State == "ready" && st.Verified && File.Exists(candidate))
            {
                path = candidate;
                return true;
            }
            var refreshed = InspectFileLocked(spec, candidate);
            statuses[key] = refreshed;
            if (refreshed.State == "ready" && refreshed.Verified)
            {
                path = candidate;
                return true;
            }
            return false;
        }
    }

    public AudioModelFileStatus[] GetStatuses()
    {
        lock (statusGate)
            return specs.Keys.Select(k => statuses.TryGetValue(k, out var s) ? s : new AudioModelFileStatus(k, specs[k].FileName, "missing", false, 0, null, null)).ToArray();
    }

    public async Task<AudioModelFileStatus[]> EnsureModelsDownloadedAsync(CancellationToken ct, string? onlyModelKey = null, bool includeParakeet = false, bool includeCanary = false)
    {
        await downloadLock.WaitAsync(ct);
        try
        {
            Directory.CreateDirectory(modelsDir);
            AudioModelSpec[] targets;
            if (string.Equals(onlyModelKey, "parakeet_tdt_v3", StringComparison.OrdinalIgnoreCase))
                targets = ParakeetSpecs;
            else if (string.Equals(onlyModelKey, "canary_1b_v2", StringComparison.OrdinalIgnoreCase))
                targets = CanarySpecs;
            else if (onlyModelKey is not null && specs.TryGetValue(onlyModelKey, out var single))
                targets = [single];
            else if (onlyModelKey is not null && optionalSpecs.TryGetValue(onlyModelKey, out var optSingle))
                targets = [optSingle];
            else
            {
                var list = new List<AudioModelSpec>(specs.Values);
                if (includeParakeet) list.AddRange(ParakeetSpecs);
                if (includeCanary) list.AddRange(CanarySpecs);
                targets = list.GroupBy(s => s.Key, StringComparer.Ordinal).Select(g => g.First()).ToArray();
            }

            foreach (var spec in targets)
            {
                ct.ThrowIfCancellationRequested();
                var destPath = Path.Combine(modelsDir, spec.FileName);
                var existing = InspectFileLocked(spec, destPath);
                if (existing.State == "ready" && existing.Verified)
                {
                    lock (statusGate) statuses[spec.Key] = existing;
                    continue;
                }

                lock (statusGate)
                    statuses[spec.Key] = new(spec.Key, spec.FileName, "downloading", false, 0, null, null);

                var tempPath = Path.Combine(modelsDir, $".{spec.FileName}.{Guid.NewGuid():N}.tmp");
                try
                {
                    using var req = new HttpRequestMessage(HttpMethod.Get, spec.DownloadUrl);
                    using var resp = await http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct);
                    resp.EnsureSuccessStatusCode();
                    if (resp.Content.Headers.ContentLength is long contentLen && contentLen > spec.MaxSizeBytes)
                        throw new InvalidDataException($"Model {spec.Key} exceeds max allowed size.");

                    long written = 0;
                    using var sha = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
                    await using (var src = await resp.Content.ReadAsStreamAsync(ct))
                    await using (var dst = new FileStream(tempPath, FileMode.CreateNew, FileAccess.Write, FileShare.None, 65536, useAsync: true))
                    {
                        var buffer = new byte[65536];
                        int read;
                        while ((read = await src.ReadAsync(buffer, ct)) > 0)
                        {
                            written += read;
                            if (written > spec.MaxSizeBytes)
                                throw new InvalidDataException($"Model {spec.Key} exceeded max allowed size during download.");
                            sha.AppendData(buffer, 0, read);
                            await dst.WriteAsync(buffer.AsMemory(0, read), ct);
                        }
                        await dst.FlushAsync(ct);
                    }

                    if (written <= 0)
                        throw new InvalidDataException($"Model {spec.Key} downloaded empty.");

                    var actualHash = Convert.ToHexString(sha.GetHashAndReset()).ToLowerInvariant();
                    if (!string.IsNullOrWhiteSpace(spec.ExpectedSha256) &&
                        !string.Equals(actualHash, spec.ExpectedSha256, StringComparison.OrdinalIgnoreCase))
                    {
                        throw new InvalidDataException($"SHA-256 verification failed for {spec.Key}.");
                    }

                    if (!OperatingSystem.IsWindows())
                        File.SetUnixFileMode(tempPath, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.GroupRead | UnixFileMode.OtherRead);

                    File.Move(tempPath, destPath, overwrite: true);
                    await File.WriteAllTextAsync(destPath + ".sha256", $"{actualHash}  {spec.FileName}\n", ct);

                    var verified = new AudioModelFileStatus(spec.Key, spec.FileName, "ready", true, written, actualHash, null);
                    lock (statusGate) statuses[spec.Key] = verified;
                    log.LogInformation("Audio model ready: {ModelKey} ({Bytes} bytes, sha256={Sha})", spec.Key, written, actualHash[..12]);
                }
                catch (Exception ex) when (ex is not OperationCanceledException)
                {
                    var detail = ex is HttpRequestException hre && hre.StatusCode is { } sc
                        ? $"HTTP {(int)sc}"
                        : ex.Message;
                    log.LogWarning("Audio model download failed for {ModelKey} ({Type}): {Detail}", spec.Key, ex.GetType().Name, detail);
                    lock (statusGate)
                        statuses[spec.Key] = new(spec.Key, spec.FileName, "error", false, 0, null, $"{ex.GetType().Name}: {detail}");
                }
                finally
                {
                    try { if (File.Exists(tempPath)) File.Delete(tempPath); } catch { }
                }
            }
            return GetStatuses();
        }
        finally
        {
            downloadLock.Release();
        }
    }

    public EnrolledVoiceprint[] LoadEnrolledVoiceprints()
    {
        if (!Directory.Exists(voiceprintsDir)) return [];
        var list = new List<EnrolledVoiceprint>();
        try
        {
            foreach (var file in Directory.EnumerateFiles(voiceprintsDir, "*.json").Take(32))
            {
                try
                {
                    var raw = File.ReadAllText(file);
                    using var doc = JsonDocument.Parse(raw);
                    if (doc.RootElement.TryGetProperty("embedding", out var embElem) && embElem.ValueKind == JsonValueKind.Array)
                    {
                        var values = new float[embElem.GetArrayLength()];
                        int idx = 0;
                        bool valid = values.Length is >= 16 and <= 4096;
                        if (valid)
                        {
                            foreach (var el in embElem.EnumerateArray())
                            {
                                if (!el.TryGetSingle(out var f) || !float.IsFinite(f)) { valid = false; break; }
                                values[idx++] = f;
                            }
                        }
                        if (valid)
                        {
                            var speaker = doc.RootElement.TryGetProperty("speakerId", out var sp) && sp.ValueKind == JsonValueKind.String
                                ? sp.GetString() ?? Path.GetFileNameWithoutExtension(file)
                                : Path.GetFileNameWithoutExtension(file);
                            list.Add(new(speaker, AudioDsp.L2Normalize(values)));
                        }
                    }
                }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
                {
                    log.LogWarning("Skipping invalid enrolled voiceprint {File} ({Type})", Path.GetFileName(file), ex.GetType().Name);
                }
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
        return list.ToArray();
    }

    public static string ComputeSha256(string filePath)
    {
        using var fs = new FileStream(filePath, FileMode.Open, FileAccess.Read, FileShare.Read);
        return Convert.ToHexString(SHA256.HashData(fs)).ToLowerInvariant();
    }
}
