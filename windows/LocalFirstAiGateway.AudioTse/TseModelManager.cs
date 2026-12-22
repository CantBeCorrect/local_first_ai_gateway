using System.Security.Cryptography;

namespace LocalFirstAiGateway.AudioTse;

public sealed record TseModelStatus(
    bool Ready,
    bool Verified,
    string FilePath,
    long SizeBytes,
    string? Sha256,
    string? Error);

/// <summary>
/// Manages the pinned USEF-TFGridNet (WHAMR! noisy+reverberant) Target Speaker Extraction ONNX model in
/// C:\ProgramData\LocalFirstAiGateway\audio-models\ with SHA-256 verification.
/// </summary>
public sealed class TseModelManager
{
    public const string DefaultFileName = "usef_tse_tfgridnet_whamr.onnx";
    public const string DefaultDownloadUrl = "https://huggingface.co/bitsydarel/usef-tse-onnx/resolve/main/usef_tse_tfgridnet_whamr.onnx";
    public const string DefaultExpectedSha256 = "caf517c3db772bf91003f290fdfbb32a90f52b88c567dcb6d41c420f0fd949cc";
    private const long MaxModelBytes = 256L * 1024 * 1024;

    private readonly string modelsDir;
    private readonly string downloadUrl;
    private readonly string? expectedSha256;
    private readonly HttpClient http;
    private readonly SemaphoreSlim downloadLock = new(1, 1);

    public string ModelPath => Path.Combine(modelsDir, DefaultFileName);

    public TseModelManager(string? modelsDirectory = null, string? downloadUrl = null, string? expectedSha256 = null, HttpClient? httpClient = null)
    {
        modelsDir = string.IsNullOrWhiteSpace(modelsDirectory)
            ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "LocalFirstAiGateway", "audio-models")
            : modelsDirectory;
        bool useDefaultUrl = string.IsNullOrWhiteSpace(downloadUrl);
        this.downloadUrl = useDefaultUrl ? DefaultDownloadUrl : downloadUrl!;
        this.expectedSha256 = !string.IsNullOrWhiteSpace(expectedSha256)
            ? expectedSha256.Trim().ToLowerInvariant()
            : (useDefaultUrl ? DefaultExpectedSha256 : null);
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
        var path = ModelPath;
        if (!File.Exists(path))
            return new(false, false, path, 0, null, "missing");

        try
        {
            var info = new FileInfo(path);
            if (info.Length <= 0 || info.Length > MaxModelBytes)
                return new(false, false, path, info.Length, null, "invalid_file_size");

            string? expected = expectedSha256;
            var sidecar = path + ".sha256";
            if (expected is null && File.Exists(sidecar))
            {
                var token = File.ReadAllText(sidecar).Trim().Split(' ', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault();
                if (token is { Length: 64 } && token.All(Uri.IsHexDigit))
                    expected = token.ToLowerInvariant();
            }

            string actual = ComputeSha256(path);
            if (expected is not null && !string.Equals(actual, expected, StringComparison.OrdinalIgnoreCase))
                return new(false, false, path, info.Length, actual, "sha256_mismatch");

            return new(true, true, path, info.Length, actual, null);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return new(false, false, path, 0, null, ex.GetType().Name);
        }
    }

    public async Task<TseModelStatus> EnsureDownloadedAsync(CancellationToken ct)
    {
        await downloadLock.WaitAsync(ct);
        try
        {
            var current = Inspect();
            if (current.Ready && current.Verified) return current;

            Directory.CreateDirectory(modelsDir);
            var dest = ModelPath;
            var temp = Path.Combine(modelsDir, $".{DefaultFileName}.{Guid.NewGuid():N}.tmp");
            try
            {
                using var req = new HttpRequestMessage(HttpMethod.Get, downloadUrl);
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
                if (expectedSha256 is not null && !string.Equals(actual, expectedSha256, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("TSE model SHA-256 mismatch.");

                File.Move(temp, dest, overwrite: true);
                await File.WriteAllTextAsync(dest + ".sha256", $"{actual}  {DefaultFileName}\n", ct);
                return new(true, true, dest, written, actual, null);
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                return new(false, false, dest, 0, null, ex.GetType().Name);
            }
            finally
            {
                try { if (File.Exists(temp)) File.Delete(temp); } catch { }
            }
        }
        finally
        {
            downloadLock.Release();
        }
    }

    public static string ComputeSha256(string path)
    {
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        return Convert.ToHexString(SHA256.HashData(fs)).ToLowerInvariant();
    }
}
