using System.Security.Cryptography;

namespace LocalFirstAiGateway.AudioTse;

public sealed record TseModelStatus(
    bool Ready,
    bool Verified,
    string EnrollPath,
    string ChunkPath,
    long SizeBytes,
    string? Sha256,
    string? Error);

/// <summary>
/// Manages the pinned 16 kHz causal streaming VoxLock Target Speaker Extraction ONNX models
/// (voxlock_enroll.onnx + voxlock_chunk_int8.onnx from sherpa-onnx / arbazsiddiqui/voxlock)
/// in C:\ProgramData\LocalFirstAiGateway\audio-models\ with SHA-256 verification.
/// </summary>
public sealed class TseModelManager
{
    public const string EnrollFileName = "voxlock_enroll.onnx";
    public const string EnrollDownloadUrl = "https://github.com/arbazsiddiqui/voxlock/releases/download/sherpa-onnx-models/voxlock_enroll.onnx";
    public const string EnrollExpectedSha256 = "5d06048c156bb8cd422d29848e6d38fb26a7b39f6f7fd92eccf2a6ed1ce003c6";

    public const string ChunkFileName = "voxlock_chunk_int8.onnx";
    public const string ChunkDownloadUrl = "https://github.com/arbazsiddiqui/voxlock/releases/download/sherpa-onnx-models/voxlock_chunk_int8.onnx";
    public const string ChunkExpectedSha256 = "df61a9d0062b0adbcf1182302b1eb8b815f15ac47ea4923e8e164c1aff64121d";

    private const long MaxModelBytes = 256L * 1024 * 1024;

    private readonly string modelsDir;
    private readonly HttpClient http;
    private readonly SemaphoreSlim downloadLock = new(1, 1);

    public string EnrollPath => Path.Combine(modelsDir, EnrollFileName);
    public string ChunkPath => Path.Combine(modelsDir, ChunkFileName);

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
        { Timeout = TimeSpan.FromMinutes(3) };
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

    public async Task<TseModelStatus> EnsureDownloadedAsync(CancellationToken ct)
    {
        await downloadLock.WaitAsync(ct);
        try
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
        finally
        {
            downloadLock.Release();
        }
    }

    private static (bool Ok, long Size, string? Sha256, string? Error) InspectFile(string path, string expectedSha256)
    {
        if (!File.Exists(path))
            return (false, 0, null, "missing");

        try
        {
            var info = new FileInfo(path);
            if (info.Length <= 0 || info.Length > MaxModelBytes)
                return (false, info.Length, null, "invalid_file_size");

            string actual = ComputeSha256(path);
            if (!string.Equals(actual, expectedSha256, StringComparison.OrdinalIgnoreCase))
                return (false, info.Length, actual, "sha256_mismatch");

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
                throw new InvalidDataException("TSE model exceeds max allowed size.");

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
                    if (written > MaxModelBytes) throw new InvalidDataException("TSE model exceeded max size during download.");
                    sha.AppendData(buf, 0, read);
                    await dst.WriteAsync(buf.AsMemory(0, read), ct);
                }
                await dst.FlushAsync(ct);
            }

            if (written <= 0) throw new InvalidDataException("Downloaded TSE model is empty.");
            var actual = Convert.ToHexString(sha.GetHashAndReset()).ToLowerInvariant();
            if (!string.Equals(actual, expectedSha256, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("TSE model SHA-256 mismatch.");

            File.Move(temp, dest, overwrite: true);
            await File.WriteAllTextAsync(dest + ".sha256", $"{actual}  {fileName}\n", ct);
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

    public static string ComputeSha256(string path)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        return Convert.ToHexString(SHA256.HashData(fs)).ToLowerInvariant();
    }
}
