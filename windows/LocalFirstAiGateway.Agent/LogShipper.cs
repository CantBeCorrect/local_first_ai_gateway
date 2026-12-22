using System.Globalization;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text;

// Best-effort log shipper: tails agent and Ollama service logs and pushes bounded batches
// to the Linux gateway's in-memory ring buffer. Never participates in power leases or delays heartbeats.
internal sealed record ShippedLogEntry(
    string Source,
    DateTimeOffset? TimestampUtc,
    string Level,
    string? Category,
    string Message);

internal sealed record ShippedLogBatch(ShippedLogEntry[] Entries);

internal sealed class LogFileTailer
{
    public const int DefaultInitialTailBytes = 65_536;
    public const int MaxLineChars = 2048;

    private readonly string source;
    private readonly string filePath;
    private readonly int initialTailBytes;
    private long offset = -1;
    private DateTime lastCreationUtc;
    private string carry = "";

    public LogFileTailer(string source, string filePath, int initialTailBytes = DefaultInitialTailBytes)
    {
        this.source = source;
        this.filePath = filePath;
        this.initialTailBytes = Math.Clamp(initialTailBytes, 1024, 512 * 1024);
    }

    public string Source => source;

    public List<ShippedLogEntry> ReadNewEntries(int maxEntries = 100)
    {
        var entries = new List<ShippedLogEntry>();
        if (!File.Exists(filePath)) return entries;

        try
        {
            var info = new FileInfo(filePath);
            var length = info.Length;
            var createdUtc = info.CreationTimeUtc;

            if (offset < 0)
            {
                // On first poll, seek to at most initialTailBytes before EOF so startup does not flood the gateway.
                offset = length > initialTailBytes ? length - initialTailBytes : 0;
                lastCreationUtc = createdUtc;
                if (offset > 0)
                {
                    // Skip partial first line when seeking into the middle of an existing file.
                    using var skipStream = OpenShared(filePath);
                    skipStream.Seek(offset, SeekOrigin.Begin);
                    int b;
                    while ((b = skipStream.ReadByte()) != -1)
                    {
                        offset++;
                        if (b == '\n') break;
                    }
                }
            }
            else if (length < offset || (createdUtc != lastCreationUtc && length <= offset))
            {
                // File was rotated or truncated.
                offset = 0;
                carry = "";
                lastCreationUtc = createdUtc;
            }

            if (length <= offset) return entries;

            using var stream = OpenShared(filePath);
            stream.Seek(offset, SeekOrigin.Begin);

            // Read bounded chunk per poll to keep memory and HTTP payload sizes predictable.
            int toRead = (int)Math.Min(length - offset, 128 * 1024);
            var buffer = new byte[toRead];
            int read = stream.Read(buffer, 0, toRead);
            if (read <= 0) return entries;

            var chunk = carry + Encoding.UTF8.GetString(buffer, 0, read);
            var lines = chunk.Split('\n');
            bool endsWithNewline = chunk.EndsWith('\n');
            int completeCount = endsWithNewline ? lines.Length - 1 : lines.Length - 1;
            carry = endsWithNewline ? "" : lines[^1];
            if (carry.Length > MaxLineChars * 2) carry = carry[^MaxLineChars..];

            long consumedBytes = read;
            if (!endsWithNewline)
            {
                // Leave incomplete trailing line in carry; advance offset past read bytes since carry holds it.
            }
            offset += consumedBytes;

            for (int i = 0; i < completeCount && entries.Count < maxEntries; i++)
            {
                var raw = lines[i].TrimEnd('\r');
                if (string.IsNullOrWhiteSpace(raw)) continue;
                entries.Add(ParseLine(source, raw));
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            // Transient lock or missing permissions; retry on next poll.
        }

        return entries;
    }

    private static FileStream OpenShared(string path) =>
        new(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete, 4096);

    internal static ShippedLogEntry ParseLine(string source, string rawLine)
    {
        DateTimeOffset? ts = null;
        string msg = rawLine.Trim();

        // BufferedRotatingLog and Agent.Log write: "2026-12-22T10:15:30.1234567+00:00 message..."
        int space = msg.IndexOf(' ');
        if (space is >= 19 and <= 40)
        {
            var candidate = msg[..space];
            if (DateTimeOffset.TryParse(candidate, CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal, out var parsed))
            {
                ts = parsed;
                msg = msg[(space + 1)..].Trim();
            }
        }

        string level = InferLevel(source, msg);
        if (msg.Length > MaxLineChars) msg = msg[..MaxLineChars] + " [truncated]";
        return new ShippedLogEntry(source, ts ?? DateTimeOffset.UtcNow, level, null, msg);
    }

    internal static string InferLevel(string source, string msg)
    {
        if (msg.Contains("level=ERROR", StringComparison.OrdinalIgnoreCase) ||
            msg.Contains("level=FATAL", StringComparison.OrdinalIgnoreCase) ||
            msg.Contains(" panic:", StringComparison.OrdinalIgnoreCase) ||
            msg.Contains("failed", StringComparison.OrdinalIgnoreCase) ||
            msg.Contains("error", StringComparison.OrdinalIgnoreCase) ||
            msg.Contains("refused", StringComparison.OrdinalIgnoreCase))
            return "error";

        if (msg.Contains("level=WARN", StringComparison.OrdinalIgnoreCase) ||
            msg.Contains("warning", StringComparison.OrdinalIgnoreCase) ||
            msg.Contains("disarmed", StringComparison.OrdinalIgnoreCase) ||
            msg.Contains("rejected", StringComparison.OrdinalIgnoreCase))
            return "warning";

        if (msg.Contains("level=DEBUG", StringComparison.OrdinalIgnoreCase))
            return "debug";

        if (source == "ollama_stderr" && msg.Contains("msg=", StringComparison.Ordinal) &&
            msg.Contains("level=INFO", StringComparison.OrdinalIgnoreCase))
            return "info";

        return "info";
    }
}

static class LogShipper
{
    public static async Task Run(AgentConfig cfg, CancellationToken stopping, Action<string>? log = null)
    {
        var commonAppData = Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData);
        var agentDir = Path.Combine(commonAppData, "LocalFirstAiGatewayAgent");
        var agentLog = Path.Combine(agentDir, "agent.log");
        var audioTseLog = Path.Combine(agentDir, "audio-tse.log");
        var ollamaLogsDir = Path.Combine(commonAppData, "LocalFirstAiGatewayOllama", "logs");

        var tailers = new[]
        {
            new LogFileTailer("agent", agentLog),
            new LogFileTailer("audio_tse", audioTseLog),
            new LogFileTailer("ollama_service", Path.Combine(ollamaLogsDir, "service.log")),
            new LogFileTailer("ollama_stdout", Path.Combine(ollamaLogsDir, "ollama.stdout.log")),
            new LogFileTailer("ollama_stderr", Path.Combine(ollamaLogsDir, "ollama.stderr.log")),
        };

        using var http = new HttpClient(new SocketsHttpHandler
        {
            AllowAutoRedirect = false,
            UseProxy = false,
            UseCookies = false
        }) { Timeout = TimeSpan.FromSeconds(4) };

        var errors = new RateLimitedErrorLogger(log ?? (_ => { }));
        var endpoint = cfg.GatewayUrl.TrimEnd('/') + "/gateway/agent/logs";
        var pollInterval = TimeSpan.FromSeconds(5);

        try
        {
            while (!stopping.IsCancellationRequested)
            {
                var batch = new List<ShippedLogEntry>();
                foreach (var tailer in tailers)
                {
                    if (batch.Count >= 100) break;
                    var items = tailer.ReadNewEntries(100 - batch.Count);
                    if (items.Count > 0) batch.AddRange(items);
                }

                if (batch.Count > 0)
                {
                    try
                    {
                        using var request = new HttpRequestMessage(HttpMethod.Post, endpoint)
                        {
                            Content = JsonContent.Create(new ShippedLogBatch(batch.ToArray()))
                        };
                        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", cfg.Token);
                        using var response = await http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, stopping);
                        if (response.IsSuccessStatusCode)
                        {
                            errors.RecordSuccess("log_shipper", "Log shipping restored.");
                            pollInterval = TimeSpan.FromSeconds(5);
                        }
                        else if (response.StatusCode == HttpStatusCode.NotFound)
                        {
                            // Older gateway without /gateway/agent/logs; back off quietly.
                            pollInterval = TimeSpan.FromSeconds(60);
                        }
                        else
                        {
                            errors.RecordError("log_shipper", $"http_{(int)response.StatusCode}", $"Log shipping rejected: HTTP {(int)response.StatusCode}.");
                        }
                    }
                    catch (Exception e) when (e is not OperationCanceledException || !stopping.IsCancellationRequested)
                    {
                        errors.RecordError("log_shipper", e.GetType().Name, $"Log shipping error: {e.GetType().Name}.");
                    }
                }

                await Task.Delay(pollInterval, stopping);
            }
        }
        catch (OperationCanceledException) when (stopping.IsCancellationRequested) { }
    }
}
