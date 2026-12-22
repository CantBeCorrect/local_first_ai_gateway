using System.Runtime.InteropServices;
using System.Text;

static void Check(bool condition, string message)
{
    if (!condition) throw new Exception("WindowsAgentTests failed: " + message);
}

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

sealed record AgentConfig(string GatewayUrl, string Token, string ListenAddress);

sealed class FakeClock : TimeProvider
{
    private long ticks = 1_000_000;
    public override long TimestampFrequency => TimeSpan.TicksPerSecond;
    public override long GetTimestamp() => ticks;
    public void Advance(TimeSpan delta) => ticks += delta.Ticks;
}
