using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Security.Cryptography;

// Downloads and verifies the pinned official ggml-org/llama.cpp b13731 CUDA plugin
// + CUDA runtime DLLs once on NVIDIA desktops, keeping the signed release zip small
// and leaving non-NVIDIA desktops on the bundled Vulkan plugin.
internal sealed class NativeCudaProvisioner
{
    internal const string LlamaTag = "b13731";

    internal sealed record CudaPack(
        string Id,
        int MinDriverVersion,
        string LlamaZipUrl,
        string LlamaZipSha256,
        string CudartZipUrl,
        string CudartZipSha256);

    internal static readonly CudaPack PackCuda135 = new(
        "cu135",
        13000,
        $"https://github.com/ggml-org/llama.cpp/releases/download/{LlamaTag}/llama-{LlamaTag}-bin-win-cuda-13.5-x64.zip",
        "9076385622126be5a4873b7b21a8c64fa8c083122e18fa7d08bfb452d78ff98d",
        $"https://github.com/ggml-org/llama.cpp/releases/download/{LlamaTag}/cudart-llama-bin-win-cuda-13.5-x64.zip",
        "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba");

    internal static readonly CudaPack PackCuda124 = new(
        "cu124",
        12040,
        $"https://github.com/ggml-org/llama.cpp/releases/download/{LlamaTag}/llama-{LlamaTag}-bin-win-cuda-12.4-x64.zip",
        "fc090533096551e597aec8947f83932a5a1ffe227f75972a5061d6e8798f442c",
        $"https://github.com/ggml-org/llama.cpp/releases/download/{LlamaTag}/cudart-llama-bin-win-cuda-12.4-x64.zip",
        "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6");

    private const long MaxZipBytes = 600L * 1024 * 1024;
    private const long MaxExtractedBytes = 1800L * 1024 * 1024;

    private readonly string modelsRoot;
    private readonly Action<string> log;
    private volatile string? readyDirectory;

    [DllImport("nvcuda.dll", CallingConvention = CallingConvention.StdCall)]
    private static extern int cuDriverGetVersion(out int driverVersion);

    public string? ReadyDirectory => readyDirectory;

    public NativeCudaProvisioner(string modelsRoot, Action<string>? log = null)
    {
        this.modelsRoot = modelsRoot;
        this.log = log ?? (_ => { });
        // Immediately pick up an already-verified CUDA directory if present on disk.
        var pack = SelectPack(DetectDriverCudaVersion());
        if (pack is not null)
        {
            var dir = TargetDirectory(pack);
            if (IsReadyDirectory(dir, pack))
                readyDirectory = dir;
        }
    }

    internal static int DetectDriverCudaVersion()
    {
        if (!OperatingSystem.IsWindows()) return 0;
        try
        {
            return cuDriverGetVersion(out int version) == 0 && version > 0 ? version : 0;
        }
        catch (Exception ex) when (ex is DllNotFoundException or EntryPointNotFoundException or BadImageFormatException)
        {
            return 0;
        }
    }

    internal static CudaPack? SelectPack(int driverCudaVersion)
    {
        if (driverCudaVersion >= PackCuda135.MinDriverVersion) return PackCuda135;
        if (driverCudaVersion >= PackCuda124.MinDriverVersion) return PackCuda124;
        return null;
    }

    internal string TargetDirectory(CudaPack pack) =>
        Path.Combine(modelsRoot, $"native-cuda-{LlamaTag}-{pack.Id}");

    private static string MarkerContent(CudaPack pack) =>
        $"{LlamaTag}|{pack.Id}|{pack.LlamaZipSha256}|{pack.CudartZipSha256}";

    internal static bool IsReadyDirectory(string dir, CudaPack pack)
    {
        try
        {
            if (!Directory.Exists(dir) || File.GetAttributes(dir).HasFlag(FileAttributes.ReparsePoint))
                return false;
            var marker = Path.Combine(dir, ".ready");
            var plugin = Path.Combine(dir, "ggml-cuda.dll");
            if (!File.Exists(marker) || !File.Exists(plugin)) return false;
            if (!string.Equals(File.ReadAllText(marker).Trim(), MarkerContent(pack), StringComparison.Ordinal))
                return false;
            return Directory.EnumerateFiles(dir, "cudart64_*.dll").Any();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    public Task EnsureInBackgroundAsync(CancellationToken ct) =>
        Task.Run(() => EnsureAsync(ct), ct);

    public async Task<bool> EnsureAsync(CancellationToken ct)
    {
        int driverVersion = DetectDriverCudaVersion();
        var pack = SelectPack(driverVersion);
        if (pack is null)
            return false;

        var targetDir = TargetDirectory(pack);
        if (IsReadyDirectory(targetDir, pack))
        {
            readyDirectory = targetDir;
            log($"Native llama.cpp CUDA backend ready ({pack.Id}, driver CUDA {driverVersion / 1000}.{(driverVersion % 1000) / 10}).");
            return true;
        }

        string stageDir = Path.Combine(modelsRoot, $".native-cuda-stage-{Guid.NewGuid():N}");
        string llamaZip = Path.Combine(stageDir, "llama-cuda.zip");
        string cudartZip = Path.Combine(stageDir, "cudart.zip");
        string extractDir = Path.Combine(stageDir, "bin");
        try
        {
            Directory.CreateDirectory(extractDir);
            using var http = new HttpClient(new SocketsHttpHandler
            {
                AllowAutoRedirect = true,
                UseProxy = false,
                UseCookies = false,
                ConnectTimeout = TimeSpan.FromSeconds(15)
            })
            { Timeout = TimeSpan.FromMinutes(15) };

            log($"Provisioning pinned native llama.cpp CUDA backend ({LlamaTag}/{pack.Id}, driver CUDA {driverVersion / 1000}.{(driverVersion % 1000) / 10})...");
            await DownloadVerifiedAsync(http, pack.LlamaZipUrl, llamaZip, pack.LlamaZipSha256, ct);
            await DownloadVerifiedAsync(http, pack.CudartZipUrl, cudartZip, pack.CudartZipSha256, ct);

            ExtractSelected(llamaZip, extractDir, name =>
                string.Equals(name, "ggml-cuda.dll", StringComparison.OrdinalIgnoreCase) ||
                name.StartsWith("LICENSE", StringComparison.OrdinalIgnoreCase));

            ExtractSelected(cudartZip, extractDir, name =>
                name.EndsWith(".dll", StringComparison.OrdinalIgnoreCase) ||
                name.StartsWith("LICENSE", StringComparison.OrdinalIgnoreCase));

            if (!File.Exists(Path.Combine(extractDir, "ggml-cuda.dll")) ||
                !Directory.EnumerateFiles(extractDir, "cudart64_*.dll").Any())
                throw new InvalidDataException("Verified CUDA archives missing required DLLs.");

            await File.WriteAllTextAsync(Path.Combine(extractDir, ".ready"), MarkerContent(pack) + "\n", ct);

            if (Directory.Exists(targetDir))
                Directory.Delete(targetDir, recursive: true);
            Directory.Move(extractDir, targetDir);

            readyDirectory = targetDir;
            log($"Native llama.cpp CUDA backend installed and verified ({LlamaTag}/{pack.Id}).");
            return true;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            return false;
        }
        catch (Exception ex)
        {
            log($"Native llama.cpp CUDA backend provisioning skipped ({ex.GetType().Name}: {ex.Message}); continuing on Vulkan.");
            return false;
        }
        finally
        {
            try { if (Directory.Exists(stageDir)) Directory.Delete(stageDir, recursive: true); } catch { }
        }
    }

    private static async Task DownloadVerifiedAsync(HttpClient http, string url, string destPath, string expectedSha256, CancellationToken ct)
    {
        using var req = new HttpRequestMessage(HttpMethod.Get, url);
        req.Headers.UserAgent.ParseAdd("LocalFirstAiGateway-NativeCuda/1.0");
        using var resp = await http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct);
        resp.EnsureSuccessStatusCode();
        if (resp.Content.Headers.ContentLength is long cl && cl > MaxZipBytes)
            throw new InvalidDataException("CUDA archive exceeds maximum allowed size.");

        long written = 0;
        using var sha = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        await using (var src = await resp.Content.ReadAsStreamAsync(ct))
        await using (var dst = new FileStream(destPath, FileMode.CreateNew, FileAccess.Write, FileShare.None, 131072, useAsync: true))
        {
            var buf = new byte[131072];
            int read;
            while ((read = await src.ReadAsync(buf, ct)) > 0)
            {
                written += read;
                if (written > MaxZipBytes)
                    throw new InvalidDataException("CUDA archive exceeded maximum allowed size during download.");
                sha.AppendData(buf, 0, read);
                await dst.WriteAsync(buf.AsMemory(0, read), ct);
            }
            await dst.FlushAsync(ct);
        }

        var actual = Convert.ToHexStringLower(sha.GetHashAndReset());
        if (!string.Equals(actual, expectedSha256, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("CUDA archive SHA-256 verification failed.");
    }

    private static void ExtractSelected(string zipPath, string destDir, Func<string, bool> includeFileName)
    {
        long extracted = 0;
        using var zip = ZipFile.OpenRead(zipPath);
        foreach (var entry in zip.Entries)
        {
            if (string.IsNullOrEmpty(entry.Name)) continue; // directory entry
            var normalized = entry.FullName.Replace('\\', '/');
            if (normalized.StartsWith('/') || normalized.Contains("..", StringComparison.Ordinal) || normalized.Contains(':'))
                throw new InvalidDataException("Unsafe ZIP entry path.");
            if (!includeFileName(entry.Name)) continue;

            extracted += entry.Length;
            if (extracted > MaxExtractedBytes)
                throw new InvalidDataException("Extracted CUDA files exceed size limit.");

            var outPath = Path.Combine(destDir, entry.Name);
            entry.ExtractToFile(outPath, overwrite: true);
        }
    }
}
