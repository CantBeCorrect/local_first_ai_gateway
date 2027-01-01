using System.Diagnostics;
using System.Globalization;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

internal interface IVramHeadroomProvider : IDisposable
{
    long? GetFreeVramMiB();
}

internal sealed class NvmlVramHeadroomProvider : IVramHeadroomProvider
{
    private readonly NvmlGpuReader nvml = new();

    public long? GetFreeVramMiB()
    {
        if (!nvml.TryQuery(out var gpus)) return null;
        if (HardwareReporter.SelectSingleGpuVram(gpus) is not { } vram) return null;
        return Math.Max(0L, (vram.Total - vram.Used) / 1_048_576L);
    }

    public void Dispose() => nvml.Dispose();
}

internal interface ITseSidecarRuntime : IDisposable
{
    bool IsRunning { get; }
    string EndpointUrl { get; }
    bool TryEnsureStarted(string bearerToken, out string? error);
    void StopImmediate();
}

internal sealed class ProcessTseSidecarRuntime : ITseSidecarRuntime
{
    private const long MaxSidecarLogBytes = 262_144;
    private readonly string exePath;
    private readonly int localPort;
    private readonly Action<string> log;
    private readonly string sidecarLogPath;
    private readonly object gate = new();
    private readonly object sidecarLogGate = new();
    private Process? process;

    public string EndpointUrl => $"http://127.0.0.1:{localPort}";

    public bool IsRunning
    {
        get
        {
            lock (gate) return process is not null && !process.HasExited;
        }
    }

    public static string ResolveExecutablePath()
    {
        var nested = Path.Combine(AppContext.BaseDirectory, "audio-tse", "LocalFirstAiGateway.AudioTse.exe");
        return File.Exists(nested)
            ? Path.GetFullPath(nested)
            : Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "LocalFirstAiGateway.AudioTse.exe"));
    }

    public ProcessTseSidecarRuntime(string? executablePath = null, int localPort = 11436, Action<string>? log = null, string? sidecarLogPath = null)
    {
        this.localPort = localPort;
        this.log = log ?? (_ => { });
        this.sidecarLogPath = !string.IsNullOrWhiteSpace(sidecarLogPath)
            ? sidecarLogPath
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "LocalFirstAiGatewayAgent", "audio-tse.log");
        exePath = !string.IsNullOrWhiteSpace(executablePath)
            ? executablePath
            : ResolveExecutablePath();
    }

    private void AppendSidecarLog(string streamTag, string? line)
    {
        if (string.IsNullOrWhiteSpace(line)) return;
        try
        {
            lock (sidecarLogGate)
            {
                var dir = Path.GetDirectoryName(sidecarLogPath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                if (File.Exists(sidecarLogPath) && new FileInfo(sidecarLogPath).Length > MaxSidecarLogBytes)
                    File.Move(sidecarLogPath, sidecarLogPath + ".1", overwrite: true);
                File.AppendAllText(sidecarLogPath, $"{DateTimeOffset.UtcNow:O} [{streamTag}] {line}\n");
            }
        }
        catch { }
    }

    public bool TryEnsureStarted(string bearerToken, out string? error)
    {
        error = null;
        lock (gate)
        {
            if (process is not null && !process.HasExited) return true;
            if (!File.Exists(exePath))
            {
                error = "sidecar_binary_missing";
                return false;
            }

            try
            {
                var psi = new ProcessStartInfo(exePath)
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8,
                    WorkingDirectory = Path.GetDirectoryName(exePath) ?? AppContext.BaseDirectory
                };
                psi.ArgumentList.Add("--port");
                psi.ArgumentList.Add(localPort.ToString(CultureInfo.InvariantCulture));
                // Pass shared secret via environment only, never command line arguments.
                psi.Environment["LFAG_TSE_TOKEN"] = bearerToken;

                var started = new Process { StartInfo = psi, EnableRaisingEvents = true };
                started.OutputDataReceived += (_, e) => AppendSidecarLog("stdout", e.Data);
                started.ErrorDataReceived += (_, e) => AppendSidecarLog("stderr", e.Data);
                started.Exited += (_, _) =>
                {
                    int? code = null;
                    try { code = started.ExitCode; } catch { }
                    AppendSidecarLog("lifecycle", $"AudioTse sidecar exited (code={code?.ToString(CultureInfo.InvariantCulture) ?? "unknown"}).");
                };
                if (!started.Start())
                {
                    started.Dispose();
                    error = "sidecar_start_failed";
                    return false;
                }
                started.BeginOutputReadLine();
                started.BeginErrorReadLine();
                process = started;
                AppendSidecarLog("lifecycle", $"Started AudioTse sidecar (pid={started.Id}, port={localPort}).");
                log($"Started AudioTse sidecar (pid={started.Id}, port={localPort}).");
                return true;
            }
            catch (Exception ex)
            {
                error = ex.GetType().Name;
                AppendSidecarLog("stderr", $"AudioTse sidecar launch failed: {ex.GetType().Name}");
                log($"AudioTse sidecar launch failed: {ex.GetType().Name}");
                return false;
            }
        }
    }

    public void StopImmediate()
    {
        Process? toStop;
        lock (gate)
        {
            toStop = process;
            process = null;
        }
        if (toStop is null) return;
        try
        {
            if (!toStop.HasExited)
            {
                if (!toStop.WaitForExit(150))
                    toStop.Kill(entireProcessTree: true);
            }
            log("Stopped AudioTse sidecar (VRAM released).");
        }
        catch { }
        finally
        {
            toStop.Dispose();
        }
    }

    public void Dispose() => StopImmediate();
}

/// <summary>
/// Manages the Windows audio sidecar (Stage 4 VoxLock-CPU TSE, Stage 2 Smart Turn-CPU,
/// and Desktop Whisper Vulkan GPU / CPU STT).
/// Enforces strict non-interference guarantees:
///  - Never runs GPU Whisper while Ollama is warming/loading or when Desktop Protection is active.
///  - Checks live NVML free VRAM before allowing GPU Whisper; automatically downgrades to Desktop CPU
///    (and unloads GPU Whisper) if VRAM is below floor instead of returning 503.
///  - Supports /stt/unload-gpu to release 100% of Whisper VRAM while leaving VoxLock-CPU & SmartTurn-CPU warm.
///  - Terminates the sidecar immediately on /tse/unload or sleep/shutdown.
/// </summary>
internal sealed class AudioTseManager : IDisposable
{
    public const int DefaultProxyPort = 11435;
    private const int DefaultMinFreeVramMiB = 1536;
    private const int DefaultSttTimeoutMs = 2000;
    private const int WhisperGpuResidentCreditMiB = 896;
    private const int MaxBodyBytes = 4 * 1024 * 1024;

    private readonly IPAddress listenIp;
    private readonly int requestedPort;
    private readonly string bearerToken;
    private readonly byte[] tokenHash;
    private readonly IVramHeadroomProvider vramProvider;
    private readonly ITseSidecarRuntime sidecar;
    private readonly Func<bool> isDesktopProtected;
    // A cold load and a GPU transcription cannot both pass admission. Only
    // hold this lock for a real transcription or while changing the lease.
    private readonly SemaphoreSlim gpuGate = new(1,1);
    private readonly object previewGate = new();
    private CancellationTokenSource? activePreview;
    private int waitingFinals;
    private Guid owner;
    private long expires;
    private volatile bool allowConcurrentWhisperDuringLoad;
    private bool Loading => Environment.TickCount64 < Interlocked.Read(ref expires);
    private long whisperMiB;
    private readonly Func<bool> isModelReady;
    private readonly bool requireGpuVram;
    private readonly HttpClient sidecarHttp;
    private readonly Action<string> log;
    private readonly RateLimitedErrorLogger proxyErrors;
    private readonly TimeSpan sidecarProxyTimeout;
    private readonly TimeSpan modelDownloadTimeout;

    private TcpListener? listener;
    private CancellationTokenSource? serverCts;
    private Task? acceptLoop;
    private int boundPort;
    private volatile bool whisperGpuLoaded;
    private volatile bool lastSmartTurnReady;
    private volatile bool lastWhisperReady;
    private volatile string? lastWhisperModel;
    private readonly SemaphoreSlim reportWake = new(0, 1);
    private long resumeBurstUntil;

    public int BoundPort => boundPort;
    public bool SidecarRunning => sidecar.IsRunning;
    public bool WhisperGpuLoaded => whisperGpuLoaded;

    public void NotifyResume()
    {
        Interlocked.Exchange(ref resumeBurstUntil, Stopwatch.GetTimestamp() + Stopwatch.Frequency * 8L);
        try { if (reportWake.CurrentCount == 0) reportWake.Release(); }
        catch (ObjectDisposedException) { }
        catch (SemaphoreFullException) { }
    }

    private static string DefaultAudioModelsDir => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
        "LocalFirstAiGateway",
        "audio-models");

    public static bool HasVerifiedDefaultTseModelOnDisk()
    {
        try
        {
            var dir = DefaultAudioModelsDir;
            var enrollPath = Path.Combine(dir, "voxlock_enroll.onnx");
            var chunkPath = Path.Combine(dir, "voxlock_chunk_int8.onnx");
            if (!File.Exists(enrollPath) || !File.Exists(chunkPath)) return false;
            var enrollInfo = new FileInfo(enrollPath);
            var chunkInfo = new FileInfo(chunkPath);
            return enrollInfo.Length > 0 && enrollInfo.Length <= 256L * 1024 * 1024
                && chunkInfo.Length > 0 && chunkInfo.Length <= 256L * 1024 * 1024;
        }
        catch
        {
            return false;
        }
    }

    public static bool HasVerifiedDefaultSmartTurnModelOnDisk()
    {
        try
        {
            var path = Path.Combine(DefaultAudioModelsDir, "smart_turn.onnx");
            if (!File.Exists(path)) return false;
            var info = new FileInfo(path);
            return info.Length > 0 && info.Length <= 64L * 1024 * 1024;
        }
        catch
        {
            return false;
        }
    }

    public static (bool Ready, string? ModelKey) FindVerifiedDefaultWhisperModelOnDisk()
    {
        try
        {
            var dir = DefaultAudioModelsDir;
            var candidates = new (string Key, string FileName)[]
            {
                ("large-v3-turbo-q5_0", "ggml-large-v3-turbo-q5_0.bin"),
                ("medium-q5_0", "ggml-medium-q5_0.bin"),
                ("small-q5_1", "ggml-small-q5_1.bin")
            };
            foreach (var (key, fileName) in candidates)
            {
                var path = Path.Combine(dir, fileName);
                if (!File.Exists(path)) continue;
                var info = new FileInfo(path);
                if (info.Length > 0 && info.Length <= 1024L * 1024 * 1024)
                    return (true, key);
            }
        }
        catch { }
        return (false, null);
    }

    public AudioTseManager(
        IPAddress listenIp,
        int port,
        string bearerToken,
        IVramHeadroomProvider vramProvider,
        ITseSidecarRuntime sidecar,
        Func<bool>? isDesktopProtected = null,
        HttpClient? sidecarHttp = null,
        TimeSpan? sidecarProxyTimeout = null,
        Action<string>? log = null,
        Func<bool>? isModelReady = null,
        TimeSpan? modelDownloadTimeout = null,
        bool requireGpuVram = true)
    {
        this.listenIp = listenIp;
        requestedPort = port;
        this.bearerToken = bearerToken;
        tokenHash = SHA256.HashData(Encoding.UTF8.GetBytes(bearerToken));
        this.vramProvider = vramProvider;
        this.sidecar = sidecar;
        this.isDesktopProtected = isDesktopProtected ?? (() => false);
        this.isModelReady = isModelReady ?? HasVerifiedDefaultTseModelOnDisk;
        this.requireGpuVram = requireGpuVram;
        this.sidecarHttp = sidecarHttp ?? new HttpClient(new SocketsHttpHandler
        {
            AllowAutoRedirect = false,
            UseProxy = false,
            UseCookies = false
        })
        { Timeout = Timeout.InfiniteTimeSpan };
        this.sidecarProxyTimeout = sidecarProxyTimeout ?? TimeSpan.FromMilliseconds(150);
        this.modelDownloadTimeout = modelDownloadTimeout ?? TimeSpan.FromMinutes(10);
        this.log = log ?? (_ => { });
        proxyErrors = new RateLimitedErrorLogger(this.log);
    }

    public void Start()
    {
        if (listener is not null) return;
        serverCts = new CancellationTokenSource();
        listener = new TcpListener(listenIp, requestedPort);
        listener.Start();
        boundPort = ((IPEndPoint)listener.LocalEndpoint).Port;
        acceptLoop = Task.Run(() => AcceptLoopAsync(serverCts.Token));
        log($"AudioTse proxy listening on {listenIp}:{boundPort}.");
    }

    public async Task<bool> UnloadWhisperGpuNowAsync(string reason, CancellationToken ct = default)
    {
        if (!sidecar.IsRunning) { whisperGpuLoaded = false; return true; }
        log($"Requesting Whisper GPU release ({reason}).");
        try {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
            timeout.CancelAfter(TimeSpan.FromMilliseconds(500));
            using var req = new HttpRequestMessage(HttpMethod.Post, sidecar.EndpointUrl.TrimEnd('/') + "/stt/unload-gpu");
            req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            using var resp = await sidecarHttp.SendAsync(req, timeout.Token);
            if (!resp.IsSuccessStatusCode) return false;
            using var result=JsonDocument.Parse(await resp.Content.ReadAsByteArrayAsync(timeout.Token));
            if(result.RootElement.GetProperty("unloaded").ValueKind!=JsonValueKind.True ||
               result.RootElement.GetProperty("whisperGpuLoaded").ValueKind!=JsonValueKind.False) return false;
            whisperGpuLoaded=false;
            return true;
        } catch { return false; }
    }

    private sealed record Claim(Guid Id, bool Release, int PeakMiB, int HeadroomMiB, int LeaseSeconds, bool AllowConcurrentWhisper = false);

    private async Task HandleClaim(Stream stream,byte[] body,CancellationToken ct) {
        Claim? claim=null;
        try { claim=JsonSerializer.Deserialize<Claim>(body,JsonSerializerOptions.Web); } catch(JsonException) {}
        if(claim==null || claim.Id==Guid.Empty || claim.PeakMiB is <0 or >131072 ||
           claim.HeadroomMiB is <0 or >131072 || claim.LeaseSeconds is <1 or >3600) {
            await WriteJsonResponseAsync(stream,400,"Bad Request",new {error="invalid_claim"},ct);
            return;
        }
        await gpuGate.WaitAsync(ct);
        try {
            if(claim.Release) {
                if(owner==claim.Id) { owner=Guid.Empty; Interlocked.Exchange(ref expires,0); allowConcurrentWhisperDuringLoad=false; }
                await WriteJsonResponseAsync(stream,200,"OK",new {released=true},ct);
                return;
            }
            if(isDesktopProtected() || (Loading && owner!=claim.Id)) {
                await WriteJsonResponseAsync(stream,409,"Conflict",new {error="gpu_busy"},ct);
                return;
            }
            // Free VRAM already excludes a loaded Whisper. Keep it resident
            // only when the calibrated peak plus desktop margin fits.
            long? free=vramProvider.GetFreeVramMiB();
            bool fits=claim.PeakMiB>0 && free>=claim.PeakMiB+claim.HeadroomMiB;
            if(!fits && !await UnloadWhisperGpuNowAsync("llm_reservation",ct)) {
                await WriteJsonResponseAsync(stream,503,"Service Unavailable",new {error="whisper_release_unverified"},ct);
                return;
            }
            owner=claim.Id;
            allowConcurrentWhisperDuringLoad=claim.AllowConcurrentWhisper && fits && whisperGpuLoaded;
            Interlocked.Exchange(ref expires,Environment.TickCount64+claim.LeaseSeconds*1000L);
            await WriteJsonResponseAsync(stream,200,"OK",new {reserved=true,whisperGpuLoaded,whisperMiB,concurrentWhisper=allowConcurrentWhisperDuringLoad},ct);
        } finally { gpuGate.Release(); }
    }

    public async Task UnloadNowAsync(string reason, CancellationToken ct = default)
    {
        whisperGpuLoaded = false;
        if (!sidecar.IsRunning) return;
        log($"Unloading AudioTse sidecar ({reason}).");
        try
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(TimeSpan.FromMilliseconds(120));
            using var req = new HttpRequestMessage(HttpMethod.Post, sidecar.EndpointUrl.TrimEnd('/') + "/tse/unload");
            req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            using var _ = await sidecarHttp.SendAsync(req, cts.Token);
        }
        catch { }
        sidecar.StopImmediate();
    }

    public async Task ReportLoopAsync(AgentConfig cfg, CancellationToken stopping)
    {
        using var http = new HttpClient(new SocketsHttpHandler { AllowAutoRedirect = false, UseProxy = false, UseCookies = false })
        { Timeout = TimeSpan.FromSeconds(3) };
        var errors = new RateLimitedErrorLogger(log);

        try
        {
            while (!stopping.IsCancellationRequested)
            {
                bool quickRetry = false;
                bool reportOk = false;
                try
                {
                    var diskWhisper = FindVerifiedDefaultWhisperModelOnDisk();
                    bool diskSmartTurn = HasVerifiedDefaultSmartTurnModelOnDisk();
                    bool anyAudioModelReady = isModelReady() || diskSmartTurn || diskWhisper.Ready;

                    if (isDesktopProtected() && sidecar.IsRunning)
                    {
                        if (requireGpuVram)
                            await UnloadNowAsync("desktop_protection_active", stopping);
                        else if (whisperGpuLoaded)
                            await UnloadWhisperGpuNowAsync("desktop_protection_active", stopping);
                    }
                    else if (!requireGpuVram && !isDesktopProtected() && anyAudioModelReady && !sidecar.IsRunning)
                    {
                        // Pre-start the CPU-based sidecar once verified models are on disk so the
                        // very first voice turn after boot/update never hits a cold-start failure.
                        if (sidecar.TryEnsureStarted(bearerToken, out _))
                            await WaitForSidecarReadyAsync(TimeSpan.FromSeconds(10), stopping);
                        else
                            quickRetry = true;
                    }

                    bool smartTurnReady = diskSmartTurn;
                    bool whisperReady = diskWhisper.Ready;
                    string? whisperModel = diskWhisper.ModelKey;
                    bool gpuLoaded = whisperGpuLoaded;
                    bool whisperPreview = false;

                    if (sidecar.IsRunning)
                    {
                        var health = await ProbeSidecarHealthAsync(stopping);
                        if (health is not null)
                        {
                            smartTurnReady = health.SmartTurnReady;
                            whisperReady = health.WhisperReady;
                            whisperModel = health.WhisperModel ?? whisperModel;
                            gpuLoaded = health.WhisperGpuLoaded;
                            whisperPreview = health.WhisperPreview;
                            whisperGpuLoaded = gpuLoaded;
                        }
                    }
                    else
                    {
                        gpuLoaded = false;
                        whisperGpuLoaded = false;
                    }

                    lastSmartTurnReady = smartTurnReady;
                    lastWhisperReady = whisperReady;
                    lastWhisperModel = whisperModel;

                    var freeVram = vramProvider.GetFreeVramMiB();
                    var report = new
                    {
                        available = boundPort > 0 && !isDesktopProtected(),
                        port = boundPort,
                        modelReady = isModelReady(),
                        sidecarRunning = sidecar.IsRunning,
                        freeVramMiB = freeVram,
                        provider = "VoxLock-CPU",
                        listenAddress = listenIp.ToString(),
                        smartTurnReady,
                        whisperReady,
                        whisperModel,
                        whisperGpuLoaded = gpuLoaded,
                        whisperPreview,
                        gpuArbitration = true
                    };
                    using var req = new HttpRequestMessage(HttpMethod.Post, cfg.GatewayUrl.TrimEnd('/') + "/gateway/agent/audio-tse")
                    {
                        Content = JsonContent.Create(report)
                    };
                    req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", cfg.Token);
                    using var resp = await http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, stopping);
                    if (resp.IsSuccessStatusCode) { reportOk = true; errors.RecordSuccess("audio_tse", "Audio TSE status reporting restored."); }
                    else if (resp.StatusCode != HttpStatusCode.NotFound)
                    {
                        quickRetry = true;
                        errors.RecordError("audio_tse", $"http_{(int)resp.StatusCode}", $"Audio TSE status rejected: HTTP {(int)resp.StatusCode}.");
                    }
                }
                catch (Exception ex) when (ex is not OperationCanceledException || !stopping.IsCancellationRequested)
                {
                    quickRetry = true;
                    errors.RecordError("audio_tse", ex.GetType().Name, $"Audio TSE status error: {ex.GetType().Name}.");
                }
                bool inResumeBurst = Stopwatch.GetTimestamp() < Interlocked.Read(ref resumeBurstUntil);
                var delay = !reportOk && inResumeBurst
                    ? TimeSpan.FromMilliseconds(250)
                    : TimeSpan.FromSeconds(quickRetry ? 2 : 10);
                await reportWake.WaitAsync(delay, stopping);
            }
        }
        catch (OperationCanceledException) when (stopping.IsCancellationRequested) { }
    }

    private sealed record SidecarHealthSnapshot(bool SmartTurnReady, bool WhisperReady, string? WhisperModel, bool WhisperGpuLoaded, bool WhisperPreview);

    private async Task<SidecarHealthSnapshot?> ProbeSidecarHealthAsync(CancellationToken ct)
    {
        try
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(TimeSpan.FromMilliseconds(500));
            using var req = new HttpRequestMessage(HttpMethod.Get, sidecar.EndpointUrl.TrimEnd('/') + "/health");
            req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            using var resp = await sidecarHttp.SendAsync(req, cts.Token);
            if (!resp.IsSuccessStatusCode) return null;
            using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync(cts.Token));
            var root = doc.RootElement;
            bool stReady = root.TryGetProperty("smartTurnReady", out var st) && st.ValueKind == JsonValueKind.True;
            bool wReady = root.TryGetProperty("whisperReady", out var wr) && wr.ValueKind == JsonValueKind.True;
            string? wModel = root.TryGetProperty("whisperModel", out var wm) && wm.ValueKind == JsonValueKind.String ? wm.GetString() : null;
            bool wGpu = root.TryGetProperty("whisperGpuLoaded", out var wg) && wg.ValueKind == JsonValueKind.True;
            bool preview = root.TryGetProperty("whisperPreview", out var wp) && wp.ValueKind == JsonValueKind.True;
            return new SidecarHealthSnapshot(stReady, wReady, wModel, wGpu, preview);
        }
        catch
        {
            return null;
        }
    }

    private async Task AcceptLoopAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested && listener is not null)
        {
            TcpClient? client = null;
            try
            {
                client = await listener.AcceptTcpClientAsync(ct);
                _ = Task.Run(() => HandleClientAsync(client, ct), ct);
            }
            catch (OperationCanceledException) { break; }
            catch (ObjectDisposedException) { break; }
            catch (SocketException) { if (ct.IsCancellationRequested) break; }
        }
    }

    private async Task HandleClientAsync(TcpClient client, CancellationToken ct)
    {
        using (client)
        {
            try
            {
                client.NoDelay = true;
                await using var stream = client.GetStream();
                using var reqCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
                reqCts.CancelAfter(TimeSpan.FromSeconds(5));

                var req = await ReadHttpRequestAsync(stream, reqCts.Token);
                if (req is null) return;

                if (!ValidateBearer(req.Headers))
                {
                    await WriteJsonResponseAsync(stream, 401, "Unauthorized", new { error = "authentication_required" }, ct);
                    return;
                }

                if (req.Method=="POST" && req.Path=="/gpu/llm") {
                    await HandleClaim(stream,req.Body,reqCts.Token);
                    return;
                }
                if (req.Method == "GET" && req.Path == "/health")
                {
                    await WriteJsonResponseAsync(stream, 200, "OK", new
                    {
                        status = "ok",
                        sidecarRunning = sidecar.IsRunning,
                        modelReady = isModelReady(),
                        smartTurnReady = lastSmartTurnReady || HasVerifiedDefaultSmartTurnModelOnDisk(),
                        whisperReady = lastWhisperReady || FindVerifiedDefaultWhisperModelOnDisk().Ready,
                        whisperModel = lastWhisperModel ?? FindVerifiedDefaultWhisperModelOnDisk().ModelKey,
                        whisperGpuLoaded,
                        freeVramMiB = vramProvider.GetFreeVramMiB(),
                        desktopProtected = isDesktopProtected(),
                        ollamaWarming = Loading
                    }, ct);
                    return;
                }

                if (req.Method == "POST" && req.Path == "/models/download")
                {
                    bool wasRunning = sidecar.IsRunning;
                    if (!sidecar.TryEnsureStarted(bearerToken, out var startErr))
                    {
                        proxyErrors.RecordError("tse_guard", startErr ?? "sidecar_unavailable",
                            $"AudioTse rejected {req.Path}: {startErr ?? "sidecar_unavailable"}.");
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable",
                            new { error = startErr ?? "sidecar_unavailable" }, ct);
                        return;
                    }
                    if (!wasRunning)
                        await WaitForSidecarReadyAsync(TimeSpan.FromSeconds(10), ct);
                    await ProxyToSidecarAsync(stream, req, modelDownloadTimeout, freshlyStarted: false, headerOverrides: null, ct);
                    return;
                }

                if (req.Method == "POST" && req.Path == "/stt/preload-gpu")
                {
                    if (isDesktopProtected())
                    {
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { preloaded = false, whisperGpuLoaded, error = "desktop_protected" }, ct);
                        return;
                    }
                    int minVram = 1536;
                    if (req.Headers.TryGetValue("x-tse-min-free-vram-mib", out var vramHdr) &&
                        int.TryParse(vramHdr, NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsedVram) &&
                        parsedVram is >= 256 and <= 16384)
                        minVram = parsedVram;

                    await gpuGate.WaitAsync(ct);
                    try
                    {
                        if (isDesktopProtected())
                        {
                            await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { preloaded = false, whisperGpuLoaded, error = "desktop_protected" }, ct);
                            return;
                        }
                        if (Loading && !allowConcurrentWhisperDuringLoad)
                        {
                            await WriteJsonResponseAsync(stream, 409, "Conflict", new { preloaded = false, whisperGpuLoaded, error = "gpu_busy" }, ct);
                            return;
                        }
                        long? beforeVram = vramProvider.GetFreeVramMiB();
                        if (!whisperGpuLoaded && beforeVram is long avail && avail < minVram)
                        {
                            await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { preloaded = false, whisperGpuLoaded, error = "vram_insufficient" }, ct);
                            return;
                        }
                        bool wasRunning = sidecar.IsRunning;
                        if (!sidecar.TryEnsureStarted(bearerToken, out var startErr))
                        {
                            await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { preloaded = false, whisperGpuLoaded, error = startErr ?? "sidecar_unavailable" }, ct);
                            return;
                        }
                        if (!wasRunning)
                            await WaitForSidecarReadyAsync(TimeSpan.FromSeconds(5), ct);
                        using var preloadTimeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
                        preloadTimeout.CancelAfter(TimeSpan.FromSeconds(5));
                        using var sidecarReq = new HttpRequestMessage(HttpMethod.Post, sidecar.EndpointUrl.TrimEnd('/') + "/stt/preload-gpu");
                        sidecarReq.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
                        if (req.Headers.TryGetValue("x-whisper-model", out var wm) && !string.IsNullOrWhiteSpace(wm))
                            sidecarReq.Headers.TryAddWithoutValidation("X-Whisper-Model", wm);
                        using var sidecarResp = await sidecarHttp.SendAsync(sidecarReq, preloadTimeout.Token);
                        var respBytes = await sidecarResp.Content.ReadAsByteArrayAsync(preloadTimeout.Token);
                        if (sidecarResp.IsSuccessStatusCode)
                        {
                            using var doc = JsonDocument.Parse(respBytes);
                            if (doc.RootElement.TryGetProperty("whisperGpuLoaded", out var wg) && wg.ValueKind == JsonValueKind.True)
                            {
                                whisperGpuLoaded = true;
                                if (beforeVram is long b && vramProvider.GetFreeVramMiB() is long after && b > after)
                                    whisperMiB = (int)Math.Clamp(b - after, 256, 8192);
                            }
                        }
                        await WriteJsonResponseAsync(stream, (int)sidecarResp.StatusCode, sidecarResp.ReasonPhrase ?? "OK",
                            new { preloaded = whisperGpuLoaded, whisperGpuLoaded, sidecarRunning = sidecar.IsRunning }, ct);
                    }
                    catch (Exception ex) when (ex is OperationCanceledException or HttpRequestException or IOException or JsonException)
                    {
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { preloaded = false, whisperGpuLoaded, error = ex.GetType().Name }, ct);
                    }
                    finally { gpuGate.Release(); }
                    return;
                }

                if (req.Method == "POST" && req.Path == "/stt/unload-gpu")
                {
                    bool released=await UnloadWhisperGpuNowAsync("gateway_requested_gpu_unload", ct);
                    await WriteJsonResponseAsync(stream, released?200:503, released?"OK":"Service Unavailable", new
                    {
                        unloaded = released,
                        whisperGpuLoaded,
                        sidecarRunning = sidecar.IsRunning
                    }, ct);
                    return;
                }

                if (req.Method == "POST" && req.Path == "/tse/unload")
                {
                    await UnloadNowAsync("gateway_requested_unload", ct);
                    await WriteJsonResponseAsync(stream, 200, "OK", new { unloaded = true }, ct);
                    return;
                }

                if (req.Method == "POST" && req.Path == "/audio/smart-turn")
                {
                    if (isDesktopProtected())
                    {
                        proxyErrors.RecordError("tse_guard", "desktop_protected", $"AudioTse rejected {req.Path}: desktop_protected.");
                        await UnloadWhisperGpuNowAsync("desktop_protected", ct);
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { error = "desktop_protected" }, ct);
                        return;
                    }

                    var effectiveTimeout = sidecarProxyTimeout;
                    if (req.Headers.TryGetValue("x-tse-timeout-ms", out var timeoutHdr) &&
                        int.TryParse(timeoutHdr, NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsedTimeout) &&
                        parsedTimeout is >= 30 and <= 2000)
                    {
                        effectiveTimeout = TimeSpan.FromMilliseconds(parsedTimeout);
                    }

                    bool wasRunning = sidecar.IsRunning;
                    if (!sidecar.TryEnsureStarted(bearerToken, out var startErr))
                    {
                        proxyErrors.RecordError("tse_guard", startErr ?? "sidecar_unavailable",
                            $"AudioTse rejected {req.Path}: {startErr ?? "sidecar_unavailable"}.");
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable",
                            new { error = startErr ?? "sidecar_unavailable" }, ct);
                        return;
                    }

                    await ProxyToSidecarAsync(stream, req, effectiveTimeout, freshlyStarted: !wasRunning, headerOverrides: null, ct);
                    return;
                }

                if (req.Method == "POST" && req.Path is ("/stt/finish" or "/stt/preview"))
                {
                    bool preview = req.Path == "/stt/preview";
                    if (preview && (!sidecar.IsRunning || !whisperGpuLoaded || isDesktopProtected()))
                    {
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { error = "preview_unavailable" }, ct);
                        return;
                    }
                    if (isDesktopProtected())
                    {
                        proxyErrors.RecordError("tse_guard", "desktop_protected", $"AudioTse rejected {req.Path}: desktop_protected.");
                        await UnloadWhisperGpuNowAsync("desktop_protected", ct);
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { error = "desktop_protected" }, ct);
                        return;
                    }

                    var effectiveTimeout = TimeSpan.FromMilliseconds(DefaultSttTimeoutMs);
                    if (req.Headers.TryGetValue("x-tse-timeout-ms", out var timeoutHdr) &&
                        int.TryParse(timeoutHdr, NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsedTimeout) &&
                        parsedTimeout is >= 30 and <= 10000)
                    {
                        effectiveTimeout = TimeSpan.FromMilliseconds(parsedTimeout);
                    }

                    string requestedMode = req.Headers.TryGetValue("x-stt-mode", out var modeHdr) && !string.IsNullOrWhiteSpace(modeHdr)
                        ? modeHdr.Trim().ToLowerInvariant()
                        : "gpu_then_cpu";
                    bool isOnnxCpuModel = req.Headers.TryGetValue("x-stt-model", out var sttModelHdr) &&
                        (string.Equals(sttModelHdr.Trim(), "parakeet-tdt-0.6b-v3", StringComparison.OrdinalIgnoreCase) ||
                         string.Equals(sttModelHdr.Trim(), "canary-1b-v2", StringComparison.OrdinalIgnoreCase));

                    bool gpu = !isOnnxCpuModel && (preview || requestedMode is "gpu_then_cpu" or "gpu");
                    using var previewStop = preview ? CancellationTokenSource.CreateLinkedTokenSource(ct) : null;
                    if (preview)
                    {
                        bool admitted;
                        lock (previewGate)
                        {
                            admitted = waitingFinals == 0 && gpuGate.Wait(0, ct);
                            if (admitted) activePreview = previewStop;
                        }
                        if (!admitted)
                        {
                            await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { error = "preview_busy" }, ct);
                            return;
                        }
                    }
                    else if (gpu)
                    {
                        // Cancel the in-flight HTTP operation before queuing. Waiting
                        // for the sidecar decoder to do this would leave the final waiting behind the preview.
                        lock (previewGate)
                        {
                            waitingFinals++;
                            activePreview?.Cancel();
                        }
                        try { await gpuGate.WaitAsync(ct); }
                        finally { lock (previewGate) waitingFinals--; }
                    }
                    try
                    {
                        Dictionary<string, string>? overrides = null;
                        long? before = null;
                        if (gpu)
                        {
                            int minVram = DefaultMinFreeVramMiB;
                            if (req.Headers.TryGetValue("x-tse-min-free-vram-mib", out var raw) &&
                                int.TryParse(raw, NumberStyles.Integer, CultureInfo.InvariantCulture, out int min) &&
                                min is >= 512 and <= 16384)
                                minVram = min;
                            var free = vramProvider.GetFreeVramMiB();
                            long required = whisperGpuLoaded ? Math.Max(512, minVram - WhisperGpuResidentCreditMiB)
                                : Math.Max(minVram, whisperMiB);
                            bool loading = Loading;
                            bool concurrentAllowed = loading && allowConcurrentWhisperDuringLoad && whisperGpuLoaded && sidecar.IsRunning;
                            bool blockedByLoad = loading && !concurrentAllowed;
                            bool insufficient = free is null || free < required;
                            if (preview && (blockedByLoad || insufficient || !whisperGpuLoaded || !sidecar.IsRunning))
                            {
                                await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { error = "preview_busy" }, ct);
                                return;
                            }
                            if (blockedByLoad || insufficient)
                            {
                                string reason = blockedByLoad ? "llm_reservation"
                                    : $"vram_insufficient(free={free?.ToString(CultureInfo.InvariantCulture) ?? "unknown"}MiB,min={required}MiB)";
                                proxyErrors.RecordError("stt_gpu_guard", reason,
                                    $"Desktop Whisper /stt/finish downgraded GPU -> CPU ({reason}).");
                                if (!loading && whisperGpuLoaded) await UnloadWhisperGpuNowAsync(reason, ct);
                                overrides = new(StringComparer.OrdinalIgnoreCase) { ["X-Stt-Mode"] = "cpu_only" };
                            }
                            else if (!whisperGpuLoaded)
                            {
                                before = free;
                            }
                        }
                        bool wasRunning = sidecar.IsRunning;
                        if (!sidecar.TryEnsureStarted(bearerToken, out var startErr))
                        {
                            proxyErrors.RecordError("tse_guard", startErr ?? "sidecar_unavailable",
                                $"AudioTse rejected {req.Path}: {startErr ?? "sidecar_unavailable"}.");
                            await WriteJsonResponseAsync(stream, 503, "Service Unavailable",
                                new { error = startErr ?? "sidecar_unavailable" }, ct);
                            return;
                        }
                        await ProxyToSidecarAsync(stream, req, effectiveTimeout, freshlyStarted: !wasRunning,
                            headerOverrides: overrides, previewStop?.Token ?? ct, onSuccessBody: UpdateWhisperGpuStateFromResponse);
                        if (before is long available && whisperGpuLoaded && vramProvider.GetFreeVramMiB() is long remaining && available > remaining)
                            whisperMiB = available - remaining;
                    }
                    finally
                    {
                        if (preview) lock (previewGate) activePreview = null;
                        if (gpu) gpuGate.Release();
                    }
                    return;
                }

                if (req.Method == "POST" && (req.Path == "/tse/session" || req.Path == "/tse/chunk"))
                {
                    // Strict non-interference checks before touching GPU or sidecar.
                    if (isDesktopProtected())
                    {
                        proxyErrors.RecordError("tse_guard", "desktop_protected", $"AudioTse rejected {req.Path}: desktop_protected.");
                        await UnloadNowAsync("desktop_protected", ct);
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { error = "desktop_protected" }, ct);
                        return;
                    }
                    if (requireGpuVram && Loading)
                    {
                        proxyErrors.RecordError("tse_guard", "ollama_warming", $"AudioTse rejected {req.Path}: ollama_warming.");
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable", new { error = "ollama_warming" }, ct);
                        return;
                    }

                    int minVram = DefaultMinFreeVramMiB;
                    if (req.Headers.TryGetValue("x-tse-min-free-vram-mib", out var vramHdr) &&
                        int.TryParse(vramHdr, NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsedMin) &&
                        parsedMin is >= 512 and <= 16384)
                    {
                        minVram = parsedMin;
                    }

                    var effectiveTimeout = sidecarProxyTimeout;
                    if (req.Headers.TryGetValue("x-tse-timeout-ms", out var timeoutHdr) &&
                        int.TryParse(timeoutHdr, NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsedTimeout) &&
                        parsedTimeout is >= 30 and <= 2000)
                    {
                        effectiveTimeout = TimeSpan.FromMilliseconds(parsedTimeout);
                    }

                    bool wasRunning = sidecar.IsRunning;
                    if (requireGpuVram)
                    {
                        // Credit the sidecar's own already-allocated VRAM (~386 MiB) when resident so it
                        // does not lock itself out right after cold-starting, while still unloading cleanly
                        // if an external app squeezes free VRAM below the lower running floor.
                        int effectiveMinVram = wasRunning
                            ? Math.Max(512, minVram - 512)
                            : minVram;

                        var freeVram = vramProvider.GetFreeVramMiB();
                        if (freeVram is not long free || free < effectiveMinVram)
                        {
                            proxyErrors.RecordError("tse_guard", "vram_insufficient",
                                $"AudioTse rejected {req.Path}: vram_insufficient (free={freeVram?.ToString(CultureInfo.InvariantCulture) ?? "unknown"}MiB, min={effectiveMinVram}MiB, configured={minVram}MiB, resident={wasRunning}).");
                            if (wasRunning)
                                await UnloadNowAsync("vram_insufficient", ct);
                            await WriteJsonResponseAsync(stream, 503, "Service Unavailable",
                                new { error = "vram_insufficient", freeVramMiB = freeVram, minFreeVramMiB = effectiveMinVram }, ct);
                            return;
                        }
                    }

                    if (!sidecar.TryEnsureStarted(bearerToken, out var startErr))
                    {
                        proxyErrors.RecordError("tse_guard", startErr ?? "sidecar_unavailable",
                            $"AudioTse rejected {req.Path}: {startErr ?? "sidecar_unavailable"}.");
                        await WriteJsonResponseAsync(stream, 503, "Service Unavailable",
                            new { error = startErr ?? "sidecar_unavailable" }, ct);
                        return;
                    }

                    await ProxyToSidecarAsync(stream, req, effectiveTimeout, freshlyStarted: !wasRunning, headerOverrides: null, ct);
                    return;
                }

                await WriteJsonResponseAsync(stream, 404, "Not Found", new { error = "not_found" }, ct);
            }
            catch
            {
                // Best-effort client disconnect handling.
            }
        }
    }

    private void UpdateWhisperGpuStateFromResponse(byte[] bodyBytes)
    {
        try
        {
            using var doc = JsonDocument.Parse(bodyBytes);
            if (doc.RootElement.TryGetProperty("backend", out var b) && b.ValueKind == JsonValueKind.String)
            {
                var backend = b.GetString();
                if (string.Equals(backend, "desktop_gpu", StringComparison.OrdinalIgnoreCase))
                    whisperGpuLoaded = true;
            }
        }
        catch { }
    }

    private async Task WaitForSidecarReadyAsync(TimeSpan maxWait, CancellationToken ct)
    {
        var deadline = DateTimeOffset.UtcNow + maxWait;
        while (DateTimeOffset.UtcNow < deadline && !ct.IsCancellationRequested && sidecar.IsRunning)
        {
            try
            {
                using var probeCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
                probeCts.CancelAfter(TimeSpan.FromMilliseconds(250));
                using var msg = new HttpRequestMessage(HttpMethod.Get, sidecar.EndpointUrl.TrimEnd('/') + "/health");
                msg.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
                using var resp = await sidecarHttp.SendAsync(msg, probeCts.Token);
                if (resp.IsSuccessStatusCode) return;
            }
            catch { }
            try { await Task.Delay(100, ct); } catch { break; }
        }
    }

    private async Task<byte[]?> ProxyToSidecarAsync(
        Stream clientStream,
        RawHttpRequest incoming,
        TimeSpan timeout,
        bool freshlyStarted,
        Dictionary<string, string>? headerOverrides,
        CancellationToken ct,
        Action<byte[]>? onSuccessBody = null)
    {
        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeoutCts.CancelAfter(timeout);

        try
        {
            using var msg = new HttpRequestMessage(HttpMethod.Post, sidecar.EndpointUrl.TrimEnd('/') + incoming.Path)
            {
                Content = new ByteArrayContent(incoming.Body)
            };
            if (incoming.Headers.TryGetValue("content-type", out var ctHeader))
                msg.Content.Headers.TryAddWithoutValidation("Content-Type", ctHeader);

            void ForwardHeader(string lowerKey, string canonicalName)
            {
                if (headerOverrides is not null && headerOverrides.TryGetValue(canonicalName, out var ov))
                {
                    msg.Headers.TryAddWithoutValidation(canonicalName, ov);
                    return;
                }
                if (incoming.Headers.TryGetValue(lowerKey, out var val))
                    msg.Headers.TryAddWithoutValidation(canonicalName, val);
            }

            ForwardHeader("x-tse-session-id", "X-Tse-Session-Id");
            ForwardHeader("x-tse-flush", "X-Tse-Flush");
            if (incoming.Path == "/audio/smart-turn" &&
                incoming.Headers.TryGetValue("x-smart-turn-trim-samples", out var trim) &&
                int.TryParse(trim, NumberStyles.None, CultureInfo.InvariantCulture, out var samples) &&
                samples is > 0 and <= 128000)
                ForwardHeader("x-smart-turn-trim-samples", "X-Smart-Turn-Trim-Samples");
            ForwardHeader("x-stt-language", "X-Stt-Language");
            ForwardHeader("x-stt-mode", "X-Stt-Mode");
            ForwardHeader("x-stt-preview-id", "X-Stt-Preview-Id");
            ForwardHeader("x-stt-reuse", "X-Stt-Reuse");
            ForwardHeader("x-stt-model", "X-Stt-Model");

            msg.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);

            using var resp = await sidecarHttp.SendAsync(msg, timeoutCts.Token);
            var bodyBytes = await resp.Content.ReadAsByteArrayAsync(timeoutCts.Token);
            if (!resp.IsSuccessStatusCode)
            {
                proxyErrors.RecordError("tse_proxy", $"http_{(int)resp.StatusCode}",
                    $"AudioTse sidecar returned HTTP {(int)resp.StatusCode} on {incoming.Path}.");
            }
            else
            {
                proxyErrors.RecordSuccess("tse_guard", "AudioTse proxy healthy.");
                proxyErrors.RecordSuccess("tse_proxy", "AudioTse sidecar requests succeeded.");
                onSuccessBody?.Invoke(bodyBytes);
            }
            var respContentType = resp.Content.Headers.ContentType?.ToString() ?? "application/octet-stream";
            await WriteRawResponseAsync(clientStream, (int)resp.StatusCode, resp.ReasonPhrase ?? "OK", respContentType, bodyBytes, ct);
            return resp.IsSuccessStatusCode ? bodyBytes : null;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested && incoming.Path == "/stt/preview")
        {
            // A superseded preview is normal, not a sidecar failure.
            await WriteJsonResponseAsync(clientStream, 409, "Conflict", new { error = "preview_superseded" }, CancellationToken.None);
            return null;
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            proxyErrors.RecordError("tse_proxy", "tse_timeout",
                $"AudioTse proxy timeout on {incoming.Path} (>{timeout.TotalMilliseconds:F0}ms).");
            await WriteJsonResponseAsync(clientStream, 504, "Gateway Timeout", new { error = "tse_timeout" }, ct);
            return null;
        }
        catch (HttpRequestException) when (freshlyStarted && !ct.IsCancellationRequested)
        {
            await WriteJsonResponseAsync(clientStream, 503, "Service Unavailable", new { error = "tse_warming" }, ct);
            return null;
        }
        catch (Exception ex)
        {
            proxyErrors.RecordError("tse_proxy", ex.GetType().Name,
                $"AudioTse proxy error on {incoming.Path}: {ex.GetType().Name}.");
            await WriteJsonResponseAsync(clientStream, 503, "Service Unavailable", new { error = "tse_sidecar_error" }, ct);
            return null;
        }
    }

    private bool ValidateBearer(Dictionary<string, string> headers)
    {
        if (!headers.TryGetValue("authorization", out var value)) return false;
        if (!value.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase)) return false;
        var candidate = SHA256.HashData(Encoding.UTF8.GetBytes(value[7..]));
        return CryptographicOperations.FixedTimeEquals(tokenHash, candidate);
    }

    private sealed record RawHttpRequest(string Method, string Path, Dictionary<string, string> Headers, byte[] Body);

    private static async Task<RawHttpRequest?> ReadHttpRequestAsync(Stream stream, CancellationToken ct)
    {
        var headerBuf = new List<byte>(1024);
        var single = new byte[1];
        while (headerBuf.Count < 16384)
        {
            int n = await stream.ReadAsync(single, ct);
            if (n == 0) return null;
            headerBuf.Add(single[0]);
            int c = headerBuf.Count;
            if (c >= 4 && headerBuf[c - 4] == '\r' && headerBuf[c - 3] == '\n' && headerBuf[c - 2] == '\r' && headerBuf[c - 1] == '\n')
                break;
        }

        var headerText = Encoding.ASCII.GetString(headerBuf.ToArray());
        var lines = headerText.Split("\r\n", StringSplitOptions.RemoveEmptyEntries);
        if (lines.Length == 0) return null;
        var reqLine = lines[0].Split(' ');
        if (reqLine.Length < 2) return null;

        var method = reqLine[0].ToUpperInvariant();
        var path = reqLine[1].Split('?', 2)[0];
        var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 1; i < lines.Length; i++)
        {
            int colon = lines[i].IndexOf(':');
            if (colon > 0)
                headers[lines[i][..colon].Trim().ToLowerInvariant()] = lines[i][(colon + 1)..].Trim();
        }

        int contentLength = 0;
        if (headers.TryGetValue("content-length", out var lenStr) &&
            int.TryParse(lenStr, NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsedLen))
        {
            if (parsedLen < 0 || parsedLen > MaxBodyBytes) return null;
            contentLength = parsedLen;
        }

        var body = new byte[contentLength];
        int offset = 0;
        while (offset < contentLength)
        {
            int n = await stream.ReadAsync(body.AsMemory(offset, contentLength - offset), ct);
            if (n == 0) return null;
            offset += n;
        }
        return new RawHttpRequest(method, path, headers, body);
    }

    private static Task WriteJsonResponseAsync(Stream stream, int code, string reason, object payload, CancellationToken ct) =>
        WriteRawResponseAsync(stream, code, reason, "application/json", JsonSerializer.SerializeToUtf8Bytes(payload), ct);

    private static async Task WriteRawResponseAsync(Stream stream, int code, string reason, string contentType, byte[] body, CancellationToken ct)
    {
        var head = Encoding.ASCII.GetBytes(
            $"HTTP/1.1 {code} {reason}\r\n" +
            $"Content-Type: {contentType}\r\n" +
            $"Content-Length: {body.Length}\r\n" +
            "Cache-Control: no-store\r\n" +
            "Connection: close\r\n\r\n");
        await stream.WriteAsync(head, ct);
        if (body.Length > 0)
            await stream.WriteAsync(body, ct);
        await stream.FlushAsync(ct);
    }

    public void Dispose()
    {
        try { serverCts?.Cancel(); } catch { }
        try { listener?.Stop(); } catch { }
        try { acceptLoop?.Wait(TimeSpan.FromSeconds(2)); } catch { }
        sidecar.Dispose();
        vramProvider.Dispose();
        reportWake.Dispose();
        serverCts?.Dispose();
    }
}
