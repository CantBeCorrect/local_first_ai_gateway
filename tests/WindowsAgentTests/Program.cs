using System.Net;
using System.Net.Http.Headers;
using System.Runtime.InteropServices;
using System.Text;

static void Check(bool condition, string message)
{
    if (!condition) throw new Exception("WindowsAgentTests failed: " + message);
}

var probe = new BackendProbe("127.0.0.1", "test-token", false);
foreach (bool native in new[] {false,true,false}) {
    probe.Select(native);
    using var request = probe.Request();
    Check(request.RequestUri!.Port == (native ? 11437 : 11434), "Incorrect health endpoint");
    Check((request.Headers.Authorization?.Scheme == "Bearer") == native, "Probe credential isolation");
}
var standaloneProbe = new BackendProbe("127.0.0.1", "test-token", true);
standaloneProbe.Select(false);
Check(standaloneProbe.Native, "Standalone agent should never probe Ollama");

// 1. RateLimitedErrorLogger: first error logs, duplicates suppress, different key logs, repeat interval logs, recovery logs once.
var clock = new FakeClock();
var messages = new List<string>();
var logger = new RateLimitedErrorLogger(m => messages.Add(m), TimeSpan.FromMinutes(5), clock);

logger.RecordError("heartbeat", "http_401", "Agent heartbeat error: HTTP 401");
logger.RecordError("heartbeat", "http_401", "Agent heartbeat error: HTTP 401");
logger.RecordError("heartbeat", "http_401", "Agent heartbeat error: HTTP 401");
Check(messages.Count == 1 && messages[0] == "Agent heartbeat error: HTTP 401", "Duplicate error should be suppressed");

clock.Advance(TimeSpan.FromMinutes(6));
logger.RecordError("heartbeat", "http_401", "Agent heartbeat error: HTTP 401");
Check(messages.Count == 2 && messages[1].Contains("repeated 3x"), "Reminder should log after repeat interval");

logger.RecordError("heartbeat", "timeout", "Agent heartbeat error: TaskCanceledException");
Check(messages.Count == 3 && messages[2].Contains("TaskCanceledException"), "Changed error key should log immediately");

logger.RecordSuccess("heartbeat", "Gateway heartbeat restored.");
Check(messages.Count == 4 && messages[3] == "Gateway heartbeat restored.", "Recovery should log once");
logger.RecordSuccess("heartbeat", "Gateway heartbeat restored.");
Check(messages.Count == 4, "Repeated success should not log");

// 2. BufferedRotatingLog: writes buffered lines, truncates oversized lines, rotates cleanly on maxBytes.
var tempDir = Path.Combine(Path.GetTempPath(), "lfag-agent-tests-" + Guid.NewGuid().ToString("N"));
Directory.CreateDirectory(tempDir);
try
{
    var logPath = Path.Combine(tempDir, "ollama.stdout.log");
    using (var rotating = new BufferedRotatingLog(logPath, ".previous", maxBytes: 200, maxLineChars: 20))
    {
        rotating.WriteLine("hello world");
        rotating.WriteLine(new string('A', 50));
        rotating.Flush();
        string content;
        using (var fs = new FileStream(logPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
        using (var sr = new StreamReader(fs))
            content = sr.ReadToEnd();
        Check(content.Contains("hello world"), "Buffered log should flush written line");
        Check(content.Contains(new string('A', 20) + " [truncated]"), "Oversized line should truncate");
        for (int i = 0; i < 10; i++) rotating.WriteLine("line-" + i);
        rotating.Flush();
    }
    Check(File.Exists(logPath) && File.Exists(logPath + ".previous"), "Buffered log should rotate when exceeding maxBytes");
}
finally
{
    Directory.Delete(tempDir, true);
}

// 3. GpuEngineSampler.TryParseCounterItem: valid instances succeed, transient process exit codes skip, malformed fail closed.
Check(
    GpuEngineSampler.TryParseCounterItem(0, 42.5, "pid_1234_luid_0x00000000_0x00010000_phys_0_eng_0_engtype_3D", out var pid, out var engine)
    == GpuEngineSampler.CounterParseOutcome.Valid && pid == 1234 && engine.Contains("engtype_3D"),
    "Valid PDH instance should parse");
Check(
    GpuEngineSampler.TryParseCounterItem(1, 0.0, "pid_99_luid_0x0_engtype_Compute", out var pid2, out _)
    == GpuEngineSampler.CounterParseOutcome.Valid && pid2 == 99,
    "PDH_CSTATUS_NEW_DATA should parse");
foreach (uint transient in new uint[] { 0x800007D0, 0x800007D1, 0x800007D3, 0x800007D6, 0x800007D8, 0xC0000BC6 })
{
    Check(
        GpuEngineSampler.TryParseCounterItem(transient, double.NaN, "pid_1234_luid_0x0_engtype_3D", out _, out _)
        == GpuEngineSampler.CounterParseOutcome.SkipTransient,
        $"Transient PDH status 0x{transient:X8} should skip without failing entire sample");
}
Check(
    GpuEngineSampler.TryParseCounterItem(0, double.NaN, "pid_1234_luid_0x0_engtype_3D", out _, out _)
    == GpuEngineSampler.CounterParseOutcome.FatalInvalid,
    "NaN value on valid status must fail closed");
Check(
    GpuEngineSampler.TryParseCounterItem(0, -1.0, "pid_1234_luid_0x0_engtype_3D", out _, out _)
    == GpuEngineSampler.CounterParseOutcome.FatalInvalid,
    "Negative value on valid status must fail closed");
Check(
    GpuEngineSampler.TryParseCounterItem(0, 10.0, "unexpected_instance_name", out _, out _)
    == GpuEngineSampler.CounterParseOutcome.FatalInvalid,
    "Malformed instance name must fail closed");

// 4. HardwareReporter CSV parsing & single-GPU VRAM selection.
var parsedGpus = HardwareReporter.ParseNvidiaSmiCsv("NVIDIA GeForce RTX 4090, 24564, 8192, 48, 12\n");
Check(parsedGpus.Length == 1 && parsedGpus[0].Name == "NVIDIA GeForce RTX 4090" && parsedGpus[0].VramTotalBytes == 24564L * 1048576L && parsedGpus[0].VramUsedBytes == 8192L * 1048576L && parsedGpus[0].TemperatureC == 48 && parsedGpus[0].UtilizationPercent == 12, "Single GPU CSV parsing failed");
Check(HardwareReporter.SelectSingleGpuVram(parsedGpus) == (24564L * 1048576L, 8192L * 1048576L), "Single GPU VRAM selection failed");
var multiGpus = HardwareReporter.ParseNvidiaSmiCsv("GPU A, 8192, 1024, 40, 5\nGPU B, 24564, 2048, 45, 10\n");
Check(multiGpus.Length == 2 && HardwareReporter.SelectSingleGpuVram(multiGpus) is null, "Multi-GPU must preserve hardware list while returning null single-GPU VRAM");
Check(HardwareReporter.ParseNvidiaSmiCsv("Bad\u0007Name, 8192, 1024, 40, 5").Length == 0, "Control characters in GPU name must be rejected");

// 5. NvmlGpuReader native struct sizes & null-terminated string decoding.
Check(Marshal.SizeOf<NvmlGpuReader.NvmlMemory>() == 24, "NvmlMemory ABI size mismatch");
Check(Marshal.SizeOf<NvmlGpuReader.NvmlUtilization>() == 8, "NvmlUtilization ABI size mismatch");
unsafe
{
    var bytes = Encoding.UTF8.GetBytes("NVIDIA RTX 4090\0garbage");
    fixed (byte* ptr = bytes)
    {
        Check(NvmlGpuReader.DecodeNullTerminatedAsciiOrUtf8(ptr, bytes.Length) == "NVIDIA RTX 4090", "NVML string decoding failed");
    }
}
using (var nvml = new NvmlGpuReader())
{
    // Smoke-test TryQuery safely on any host (returns true on NVIDIA hosts, false otherwise, never throws).
    _ = nvml.TryQuery(out _);
}

// 6. LogFileTailer: initial tail read, incremental append, rotation handling, and timestamp/level parsing.
var tailDir = Path.Combine(Path.GetTempPath(), "lfag-tail-tests-" + Guid.NewGuid().ToString("N"));
Directory.CreateDirectory(tailDir);
try
{
    var sampleLog = Path.Combine(tailDir, "ollama.stderr.log");
    File.WriteAllText(sampleLog,
        "2026-12-22T10:00:00.0000000+00:00 level=INFO msg=\"loaded model\"\n" +
        "2026-12-22T10:00:05.0000000+00:00 level=WARN msg=\"kv cache pressure\"\n");
    var tailer = new LogFileTailer("ollama_stderr", sampleLog, initialTailBytes: 4096);
    var firstBatch = tailer.ReadNewEntries(50);
    Check(firstBatch.Count == 2 && firstBatch[0].Level == "info" && firstBatch[1].Level == "warning", "Initial tail read and level parsing failed");
    Check(tailer.ReadNewEntries(50).Count == 0, "Second read with no new lines should return empty");

    File.AppendAllText(sampleLog, "2026-12-22T10:00:10.0000000+00:00 level=ERROR msg=\"runner failed\"\n");
    var secondBatch = tailer.ReadNewEntries(50);
    Check(secondBatch.Count == 1 && secondBatch[0].Level == "error" && secondBatch[0].Message.Contains("runner failed"), "Incremental append read failed");

    // Simulate rotation (smaller replacement file).
    File.WriteAllText(sampleLog, "2026-12-22T10:01:00.0000000+00:00 rotated start\n");
    var rotatedBatch = tailer.ReadNewEntries(50);
    Check(rotatedBatch.Count == 1 && rotatedBatch[0].Message == "rotated start", "Rotated file read failed");
}
finally
{
    Directory.Delete(tailDir, true);
}

Console.WriteLine("Windows agent diagnostics, buffered log, log tailer, PDH parser, NVML ABI, and GPU CSV tests passed.");

// 7. AudioTseManager: Bearer auth, NVML VRAM gating, Desktop Protection gating, /tse/unload cleanup, and sidecar timeout.
{
    const string testToken = "agent-test-token-123456789012345678901234567890";
    var fakeVram = new FakeVramProvider { FreeVramMiB = 512 };
    var fakeSidecar = new FakeSidecarRuntime();
    bool desktopProtected = false;
    var sidecarHandler = new FakeSidecarHttpHandler();
    using var sidecarHttp = new HttpClient(sidecarHandler);

    var tseLogs = new List<string>();
    using var mgr = new AudioTseManager(
        IPAddress.Loopback,
        0,
        testToken,
        fakeVram,
        fakeSidecar,
        isDesktopProtected: () => desktopProtected,
        sidecarHttp: sidecarHttp,
        sidecarProxyTimeout: TimeSpan.FromMilliseconds(80),
        log: msg => { lock (tseLogs) tseLogs.Add(msg); });
    mgr.Start();

    using var client = new HttpClient { BaseAddress = new Uri($"http://127.0.0.1:{mgr.BoundPort}") };

    // 7a. Unauthenticated request must return 401.
    var unauthResp = await client.GetAsync("/health");
    Check(unauthResp.StatusCode == HttpStatusCode.Unauthorized, "Unauthenticated AudioTse request must return 401");

    client.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", testToken);

    // 7b. Low VRAM (< 1536 MiB) must return 503 vram_insufficient without spawning sidecar.
    var lowVramReq = new HttpRequestMessage(HttpMethod.Post, "/tse/session")
    {
        Content = new StringContent("{\"sampleRate\":16000,\"anchorPcmBase64\":\"AAAA\"}", Encoding.UTF8, "application/json")
    };
    lowVramReq.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", "1536");
    var lowVramResp = await client.SendAsync(lowVramReq);
    var lowVramBody = await lowVramResp.Content.ReadAsStringAsync();
    Check(lowVramResp.StatusCode == HttpStatusCode.ServiceUnavailable && lowVramBody.Contains("vram_insufficient"),
        $"Low VRAM must return 503 vram_insufficient, got {(int)lowVramResp.StatusCode}: {lowVramBody}");
    Check(!fakeSidecar.IsRunning && fakeSidecar.StartCalls == 0, "Sidecar must NOT spawn when VRAM is insufficient");

    // 7c. Sufficient VRAM -> /tse/session and /tse/chunk succeed.
    fakeVram.FreeVramMiB = 4096;
    var okSessResp = await client.PostAsync("/tse/session",
        new StringContent("{\"sampleRate\":16000,\"anchorPcmBase64\":\"AAAA\"}", Encoding.UTF8, "application/json"));
    Check(okSessResp.StatusCode == HttpStatusCode.OK && fakeSidecar.IsRunning, "Sufficient VRAM should start sidecar and proxy /tse/session");

    var chunkReq = new HttpRequestMessage(HttpMethod.Post, "/tse/chunk") { Content = new ByteArrayContent([1, 2, 3, 4]) };
    chunkReq.Headers.TryAddWithoutValidation("X-Tse-Session-Id", "sess-1");
    var chunkResp = await client.SendAsync(chunkReq);
    var cleaned = await chunkResp.Content.ReadAsByteArrayAsync();
    Check(chunkResp.StatusCode == HttpStatusCode.OK && cleaned.SequenceEqual(new byte[] { 9, 8, 7, 6 }), "Chunk proxy should return cleaned PCM bytes");

    // 7d. Sidecar timeout -> 504 tse_timeout within proxy timeout.
    sidecarHandler.DelayMs = 300;
    var slowChunkReq = new HttpRequestMessage(HttpMethod.Post, "/tse/chunk") { Content = new ByteArrayContent([1, 2, 3, 4]) };
    slowChunkReq.Headers.TryAddWithoutValidation("X-Tse-Session-Id", "sess-1");
    var slowResp = await client.SendAsync(slowChunkReq);
    Check(slowResp.StatusCode == HttpStatusCode.GatewayTimeout, $"Slow sidecar must return 504, got {(int)slowResp.StatusCode}");
    sidecarHandler.DelayMs = 0;

    // 7e. /tse/unload terminates sidecar immediately to release 100% of VRAM.
    var unloadResp = await client.PostAsync("/tse/unload", new StringContent(""));
    Check(unloadResp.StatusCode == HttpStatusCode.OK && !fakeSidecar.IsRunning && fakeSidecar.StopCalls >= 1,
        "/tse/unload must immediately terminate sidecar");

    // 7f. Desktop protection blocks TSE with 503 desktop_protected.
    desktopProtected = true;
    var protResp = await client.PostAsync("/tse/session",
        new StringContent("{\"sampleRate\":16000,\"anchorPcmBase64\":\"AAAA\"}", Encoding.UTF8, "application/json"));
    Check(protResp.StatusCode == HttpStatusCode.ServiceUnavailable && (await protResp.Content.ReadAsStringAsync()).Contains("desktop_protected"),
        "Desktop protection must reject TSE with 503 desktop_protected");

    // 7g. Verify Stage 4 rejection/timeout logs were emitted for shipping.
    lock (tseLogs)
    {
        Check(tseLogs.Any(l => l.Contains("vram_insufficient")), "AudioTseManager must log vram_insufficient rejections");
        Check(tseLogs.Any(l => l.Contains("proxy timeout")), "AudioTseManager must log proxy timeouts");
        Check(tseLogs.Any(l => l.Contains("desktop_protected")), "AudioTseManager must log desktop_protected rejections");
    }

    // 7h. /models/download starts sidecar, forwards with extended timeout, and returns model status;
    //     X-Tse-Timeout-Ms overrides default 80ms proxy timeout.
    desktopProtected = false;
    var dlResp = await client.PostAsync("/models/download", new StringContent("{}", Encoding.UTF8, "application/json"));
    var dlBody = await dlResp.Content.ReadAsStringAsync();
    Check(dlResp.StatusCode == HttpStatusCode.OK && dlBody.Contains("\"verified\":true"),
        $"POST /models/download should succeed, got {(int)dlResp.StatusCode}: {dlBody}");

    sidecarHandler.DelayMs = 130;
    var customTimeoutReq = new HttpRequestMessage(HttpMethod.Post, "/tse/chunk") { Content = new ByteArrayContent([1, 2, 3, 4]) };
    customTimeoutReq.Headers.TryAddWithoutValidation("X-Tse-Session-Id", "sess-1");
    customTimeoutReq.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", "300");
    var customTimeoutResp = await client.SendAsync(customTimeoutReq);
    Check(customTimeoutResp.StatusCode == HttpStatusCode.OK,
        $"X-Tse-Timeout-Ms=300 must override 80ms default timeout, got {(int)customTimeoutResp.StatusCode}");
    sidecarHandler.DelayMs = 0;

    // 7i. LogFileTailer parses audio_tse sidecar logs.
    var parsedTse = LogFileTailer.ParseLine("audio_tse", "2026-12-22T12:00:00.0000000+00:00 [stderr] AudioTse DirectML load failed");
    Check(parsedTse.Source == "audio_tse" && parsedTse.Level == "error", "audio_tse error lines must be parsed with level=error");

    // 7j. Resident VRAM hysteresis: already-running sidecar does not lock itself out when its own ~386 MiB
    //     allocation pushes free VRAM from >1536 MiB down to 1391 MiB, but unloads if free VRAM drops < 1024 MiB.
    fakeVram.FreeVramMiB = 1391;
    var residentReq = new HttpRequestMessage(HttpMethod.Post, "/tse/chunk") { Content = new ByteArrayContent([1, 2, 3, 4]) };
    residentReq.Headers.TryAddWithoutValidation("X-Tse-Session-Id", "sess-1");
    residentReq.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", "1536");
    var residentResp = await client.SendAsync(residentReq);
    Check(residentResp.StatusCode == HttpStatusCode.OK && fakeSidecar.IsRunning,
        $"Resident sidecar must tolerate free=1391MiB against configured 1536MiB floor, got {(int)residentResp.StatusCode}");

    fakeVram.FreeVramMiB = 900;
    var squeezedReq = new HttpRequestMessage(HttpMethod.Post, "/tse/chunk") { Content = new ByteArrayContent([1, 2, 3, 4]) };
    squeezedReq.Headers.TryAddWithoutValidation("X-Tse-Session-Id", "sess-1");
    squeezedReq.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", "1536");
    var squeezedResp = await client.SendAsync(squeezedReq);
    Check(squeezedResp.StatusCode == HttpStatusCode.ServiceUnavailable && !fakeSidecar.IsRunning,
        $"Resident sidecar must reject and unload when free VRAM drops to 900MiB (<1024MiB running floor), got {(int)squeezedResp.StatusCode}, running={fakeSidecar.IsRunning}");

    // 7k. CPU-based VoxLock sidecar (requireGpuVram: false) must succeed even when FreeVramMiB is 0.
    fakeVram.FreeVramMiB = 0;
    using var cpuMgr = new AudioTseManager(
        IPAddress.Loopback,
        0,
        testToken,
        fakeVram,
        new FakeSidecarRuntime(),
        isDesktopProtected: () => false,
        sidecarHttp: sidecarHttp,
        sidecarProxyTimeout: TimeSpan.FromMilliseconds(80),
        requireGpuVram: false);
    cpuMgr.Start();
    using var cpuClient = new HttpClient { BaseAddress = new Uri($"http://127.0.0.1:{cpuMgr.BoundPort}") };
    cpuClient.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", testToken);
    var cpuSessResp = await cpuClient.PostAsync("/tse/session",
        new StringContent("{\"sampleRate\":16000,\"anchorPcmBase64\":\"AAAA\"}", Encoding.UTF8, "application/json"));
    Check(cpuSessResp.StatusCode == HttpStatusCode.OK,
        $"CPU VoxLock manager (requireGpuVram: false) must succeed even with 0 MiB free VRAM, got {(int)cpuSessResp.StatusCode}");

    // 7l. /audio/smart-turn proxies cleanly to sidecar and respects desktop protection.
    var stReq = new HttpRequestMessage(HttpMethod.Post, "/audio/smart-turn") { Content = new ByteArrayContent([1, 2, 3, 4]) };
    stReq.Headers.TryAddWithoutValidation("X-Tse-Session-Id", "sess-1");
    stReq.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", "200");
    var stResp = await cpuClient.SendAsync(stReq);
    var stBody = await stResp.Content.ReadAsStringAsync();
    Check(stResp.StatusCode == HttpStatusCode.OK && stBody.Contains("\"backend\":\"desktop_cpu\""),
        $"POST /audio/smart-turn must proxy cleanly, got {(int)stResp.StatusCode}: {stBody}");

    // 7m. /stt/finish: sufficient VRAM forwards gpu_then_cpu (sets WhisperGpuLoaded=true);
    //     insufficient VRAM automatically downgrades forwarded X-Stt-Mode to cpu_only AND calls /stt/unload-gpu
    //     so the request STILL succeeds on Desktop CPU instead of returning 503!
    fakeVram.FreeVramMiB = 6144;
    var cpuSidecar = new FakeSidecarRuntime();
    using var sttMgr = new AudioTseManager(
        IPAddress.Loopback,
        0,
        testToken,
        fakeVram,
        cpuSidecar,
        isDesktopProtected: () => desktopProtected,
        sidecarHttp: sidecarHttp,
        sidecarProxyTimeout: TimeSpan.FromMilliseconds(80),
        requireGpuVram: false);
    sttMgr.Start();
    using var sttClient = new HttpClient { BaseAddress = new Uri($"http://127.0.0.1:{sttMgr.BoundPort}") };
    sttClient.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", testToken);

    var gpuSttReq = new HttpRequestMessage(HttpMethod.Post, "/stt/finish") { Content = new ByteArrayContent([1, 2, 3, 4]) };
    gpuSttReq.Headers.TryAddWithoutValidation("X-Stt-Mode", "gpu_then_cpu");
    gpuSttReq.Headers.TryAddWithoutValidation("X-Stt-Model", "large-v3-turbo-q5_0");
    gpuSttReq.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", "1536");
    gpuSttReq.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", "3000");
    var gpuSttResp = await sttClient.SendAsync(gpuSttReq);
    var gpuSttBody = await gpuSttResp.Content.ReadAsStringAsync();
    Check(gpuSttResp.StatusCode == HttpStatusCode.OK && gpuSttBody.Contains("\"backend\":\"desktop_gpu\"") && sttMgr.WhisperGpuLoaded,
        $"Sufficient VRAM /stt/finish must run GPU and mark WhisperGpuLoaded=true, got {(int)gpuSttResp.StatusCode}: {gpuSttBody}");
    Check(sidecarHandler.LastSttMode == "gpu_then_cpu", $"Expected forwarded X-Stt-Mode=gpu_then_cpu, got {sidecarHandler.LastSttMode}");

    var leaseId=Guid.NewGuid();
    async Task<HttpStatusCode> Claim(Guid id,bool release,int peak=2048) {
        var json=System.Text.Json.JsonSerializer.Serialize(new {id,release,peakMiB=peak,headroomMiB=512,leaseSeconds=60});
        using var resp=await sttClient.PostAsync("/gpu/llm",new StringContent(json));
        return resp.StatusCode;
    }
    Check(await Claim(leaseId,false)==HttpStatusCode.OK && sttMgr.WhisperGpuLoaded,"Keep Whisper when both fit");
    Check(await Claim(Guid.NewGuid(),true)==HttpStatusCode.OK && await Claim(Guid.NewGuid(),false)==HttpStatusCode.Conflict,"Stale release displaced active load");
    using (var preview = await sttClient.PostAsync("/stt/preview", new ByteArrayContent([1, 2])))
        Check(preview.StatusCode == HttpStatusCode.ServiceUnavailable && sttMgr.WhisperGpuLoaded,
            "Skip Whisper preview during model load and preserve the resident context");
    using(var claimed=await sttClient.PostAsync("/stt/finish",new ByteArrayContent([1,2])))
        Check(claimed.IsSuccessStatusCode && sidecarHandler.LastSttMode=="cpu_only" && sttMgr.WhisperGpuLoaded,"Serve STT on CPU during load without discarding resident state");
    Check(await Claim(leaseId,true)==HttpStatusCode.OK,"Release GPU");
    using (var preview = await sttClient.PostAsync("/stt/preview", new ByteArrayContent([1, 2])))
        Check(preview.IsSuccessStatusCode, "Preview resumes once the model load releases the GPU");
    using(var resumed=await sttClient.PostAsync("/stt/finish",new ByteArrayContent([1,2])))
        Check(resumed.IsSuccessStatusCode && sidecarHandler.LastSttMode=="gpu_then_cpu","Resume GPU after model load");

    // Drop free VRAM below running floor (1536 - 896 = 640 MiB -> set 400 MiB): must unload GPU + downgrade to cpu_only and return 200!
    int unloadsBefore = sidecarHandler.UnloadGpuCalls;
    fakeVram.FreeVramMiB = 400;
    var lowVramSttReq = new HttpRequestMessage(HttpMethod.Post, "/stt/finish") { Content = new ByteArrayContent([1, 2, 3, 4]) };
    lowVramSttReq.Headers.TryAddWithoutValidation("X-Stt-Mode", "gpu_then_cpu");
    lowVramSttReq.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", "1536");
    var lowVramSttResp = await sttClient.SendAsync(lowVramSttReq);
    var lowVramSttBody = await lowVramSttResp.Content.ReadAsStringAsync();
    Check(lowVramSttResp.StatusCode == HttpStatusCode.OK && lowVramSttBody.Contains("\"backend\":\"desktop_cpu\""),
        $"Low VRAM /stt/finish must automatically downgrade to Desktop CPU (200), got {(int)lowVramSttResp.StatusCode}: {lowVramSttBody}");
    Check(sidecarHandler.LastSttMode == "cpu_only", $"Expected downgraded X-Stt-Mode=cpu_only, got {sidecarHandler.LastSttMode}");
    Check(sidecarHandler.UnloadGpuCalls == unloadsBefore + 1 && cpuSidecar.IsRunning && cpuSidecar.StopCalls == 0,
        "VRAM downgrade must call /stt/unload-gpu without killing sidecar");

    sidecarHandler.RejectRelease=true;
    Check(await Claim(leaseId,false,9999)==HttpStatusCode.ServiceUnavailable,"Unverified GPU release granted a lease");
    sidecarHandler.RejectRelease=false;
    Check(await Claim(leaseId,false,9999)==HttpStatusCode.OK && await Claim(leaseId,true)==HttpStatusCode.OK,"Recover after verified unload");
    // 7n. /stt/unload-gpu releases GPU context while preserving sidecar liveness.
    int gpuUnloads2 = sidecarHandler.UnloadGpuCalls;
    var unloadGpuResp = await sttClient.PostAsync("/stt/unload-gpu", new StringContent(""));
    Check(unloadGpuResp.StatusCode == HttpStatusCode.OK && sidecarHandler.UnloadGpuCalls == gpuUnloads2 + 1 && cpuSidecar.IsRunning && cpuSidecar.StopCalls == 0,
        "POST /stt/unload-gpu must forward to sidecar and keep sidecar alive");
}

Console.WriteLine("Windows AudioTseManager VRAM gating, unload cleanup, desktop protection, and timeout tests passed.");

sealed record AgentConfig(string GatewayUrl, string Token, string ListenAddress);

sealed class FakeClock : TimeProvider
{
    private long ticks = 1_000_000;
    public override long TimestampFrequency => TimeSpan.TicksPerSecond;
    public override long GetTimestamp() => ticks;
    public void Advance(TimeSpan delta) => ticks += delta.Ticks;
}

sealed class FakeVramProvider : IVramHeadroomProvider
{
    public long? FreeVramMiB { get; set; }
    public long? GetFreeVramMiB() => FreeVramMiB;
    public void Dispose() { }
}

sealed class FakeSidecarRuntime : ITseSidecarRuntime
{
    public bool IsRunning { get; private set; }
    public int StartCalls { get; private set; }
    public int StopCalls { get; private set; }
    public string EndpointUrl => "http://127.0.0.1:19999";

    public bool TryEnsureStarted(string bearerToken, out string? error)
    {
        StartCalls++;
        IsRunning = true;
        error = null;
        return true;
    }

    public void StopImmediate()
    {
        StopCalls++;
        IsRunning = false;
    }

    public void Dispose() => StopImmediate();
}

sealed class FakeSidecarHttpHandler : HttpMessageHandler
{
    public int DelayMs { get; set; }
    public string? LastSttMode { get; private set; }
    public bool RejectRelease;
    public int UnloadGpuCalls { get; private set; }

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        if (DelayMs > 0)
            await Task.Delay(DelayMs, cancellationToken);
        var path = request.RequestUri?.AbsolutePath ?? "";
        if (path == "/health")
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent("{\"status\":\"ok\",\"modelLoaded\":true,\"modelReady\":true,\"smartTurnReady\":true,\"whisperReady\":true,\"whisperModel\":\"large-v3-turbo-q5_0\",\"whisperGpuLoaded\":false}", Encoding.UTF8, "application/json")
            };
        if (path == "/models/download")
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent("{\"ready\":true,\"verified\":true,\"sizeBytes\":63113499,\"sha256\":\"abc\",\"modelLoaded\":true,\"provider\":\"VoxLock-CPU\",\"smartTurnReady\":true,\"whisperReady\":true,\"whisperModel\":\"large-v3-turbo-q5_0\"}", Encoding.UTF8, "application/json")
            };
        if (path == "/tse/session")
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent("{\"sessionId\":\"sess-1\",\"ready\":true}", Encoding.UTF8, "application/json")
            };
        if (path == "/tse/chunk")
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new ByteArrayContent([9, 8, 7, 6])
            };
        if (path == "/audio/smart-turn")
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent("{\"probability\":0.91,\"elapsedMs\":24.5,\"backend\":\"desktop_cpu\"}", Encoding.UTF8, "application/json")
            };
        if (path is "/stt/finish" or "/stt/preview")
        {
            LastSttMode = request.Headers.TryGetValues("X-Stt-Mode", out var vals) ? vals.FirstOrDefault() : "gpu_then_cpu";
            var backend = LastSttMode == "cpu_only" ? "desktop_cpu" : "desktop_gpu";
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent($"{{\"text\":\"licht an\",\"backend\":\"{backend}\",\"elapsedMs\":120.5}}", Encoding.UTF8, "application/json")
            };
        }
        if (path == "/stt/unload-gpu")
        {
            UnloadGpuCalls++;
            if(RejectRelease) return new HttpResponseMessage(HttpStatusCode.ServiceUnavailable);
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent("{\"unloaded\":true,\"whisperGpuLoaded\":false}", Encoding.UTF8, "application/json")
            };
        }
        if (path == "/tse/unload")
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent("{\"unloaded\":true}", Encoding.UTF8, "application/json")
            };
        return new HttpResponseMessage(HttpStatusCode.NotFound);
    }
}
