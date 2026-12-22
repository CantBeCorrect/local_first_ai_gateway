using System.Text.RegularExpressions;
using Microsoft.Extensions.Logging;

namespace LocalFirstAiGateway.Statistics;

public sealed record LogEntry(
    long Sequence,
    DateTimeOffset TimestampUtc,
    string Source,
    string Level,
    string? Category,
    string Message);

public sealed record AgentLogEntryInput(
    string? Source,
    DateTimeOffset? TimestampUtc,
    string? Level,
    string? Category,
    string? Message);

public sealed record AgentLogBatchRequest(AgentLogEntryInput[]? Entries);

public sealed record LogSourceSummary(int Count, DateTimeOffset? OldestUtc, DateTimeOffset? NewestUtc);

public sealed record LogQueryResult(
    LogEntry[] Entries,
    int Returned,
    bool Truncated,
    IReadOnlyDictionary<string, LogSourceSummary> Sources);

// Bounded in-memory log ring buffer for gateway, Windows agent, and Ollama logs.
// Never persisted to disk; scrubs bearer tokens and common secret assignments.
public sealed class LogRingBuffer
{
    public const int DefaultMaxPerSource = 1000;
    public const int MaxMessageChars = 2048;
    public const int MaxBatchEntries = 200;

    private static readonly HashSet<string> AllSources = new(StringComparer.Ordinal)
    {
        "gateway", "agent", "ollama_service", "ollama_stdout", "ollama_stderr", "audio_tse"
    };

    private static readonly HashSet<string> AgentAllowedSources = new(StringComparer.Ordinal)
    {
        "agent", "ollama_service", "ollama_stdout", "ollama_stderr", "audio_tse"
    };

    private static readonly Regex BearerRegex = new(
        @"(?i)\bBearer\s+[A-Za-z0-9._\-~+/=]{8,}",
        RegexOptions.Compiled);

    private static readonly Regex SecretAssignRegex = new(
        @"(?i)\b(api[_-]?key|token|authorization|password|secret)\s*([:=])\s*""?[^\s""',;}\]]+""?",
        RegexOptions.Compiled);

    private readonly object sync = new();
    private readonly int maxPerSource;
    private readonly Dictionary<string, Queue<LogEntry>> buckets = new(StringComparer.Ordinal);
    private long sequence;

    public LogRingBuffer(int maxPerSource = DefaultMaxPerSource)
    {
        this.maxPerSource = Math.Clamp(maxPerSource, 10, 10_000);
        foreach (var src in AllSources)
            buckets[src] = new Queue<LogEntry>();
    }

    public static bool IsValidSource(string? source) =>
        source is not null && AllSources.Contains(source);

    public static bool IsAgentSource(string? source) =>
        source is not null && AgentAllowedSources.Contains(source);

    public static string NormalizeLevel(string? level) => (level?.Trim().ToLowerInvariant()) switch
    {
        "trace" or "debug" or "dbg" => "debug",
        "warn" or "warning" or "wrn" => "warning",
        "err" or "error" or "crit" or "critical" or "fatal" or "ftl" => "error",
        _ => "info"
    };

    public static int LevelRank(string level) => NormalizeLevel(level) switch
    {
        "debug" => 0,
        "info" => 1,
        "warning" => 2,
        "error" => 3,
        _ => 1
    };

    public static string Scrub(string text)
    {
        if (string.IsNullOrEmpty(text)) return "";
        var cleaned = text.Replace("\r", "").Replace("\n", " ").Trim();
        cleaned = BearerRegex.Replace(cleaned, "Bearer [redacted]");
        cleaned = SecretAssignRegex.Replace(cleaned, "$1$2[redacted]");
        if (cleaned.Length > MaxMessageChars)
            cleaned = cleaned[..MaxMessageChars] + " [truncated]";
        return cleaned;
    }

    public bool Add(string source, string? level, string? category, string? message, DateTimeOffset? timestampUtc = null)
    {
        if (!AllSources.Contains(source) || string.IsNullOrWhiteSpace(message)) return false;
        var scrubbed = Scrub(message);
        if (scrubbed.Length == 0) return false;
        var normCategory = string.IsNullOrWhiteSpace(category) ? null : category.Trim();
        if (normCategory is { Length: > 128 }) normCategory = normCategory[..128];
        var ts = (timestampUtc ?? DateTimeOffset.UtcNow).ToUniversalTime();
        var normLevel = NormalizeLevel(level);

        lock (sync)
        {
            var queue = buckets[source];
            var entry = new LogEntry(++sequence, ts, source, normLevel, normCategory, scrubbed);
            queue.Enqueue(entry);
            while (queue.Count > maxPerSource)
                queue.Dequeue();
        }
        return true;
    }

    public int IngestAgentBatch(AgentLogBatchRequest? batch, out string? error)
    {
        if (batch?.Entries is null)
        {
            error = "Missing entries array.";
            return -1;
        }
        if (batch.Entries.Length > MaxBatchEntries)
        {
            error = $"Batch exceeds maximum of {MaxBatchEntries} entries.";
            return -1;
        }
        int accepted = 0;
        foreach (var item in batch.Entries)
        {
            if (item is null) continue;
            var src = item.Source?.Trim().ToLowerInvariant();
            if (!IsAgentSource(src))
            {
                error = $"Invalid agent log source '{item.Source ?? ""}'.";
                return -1;
            }
            if (Add(src!, item.Level, item.Category, item.Message, item.TimestampUtc))
                accepted++;
        }
        error = null;
        return accepted;
    }

    public static bool TryParseSince(string? raw, DateTimeOffset nowUtc, out DateTimeOffset? parsed)
    {
        parsed = null;
        if (string.IsNullOrWhiteSpace(raw)) return true;
        var s = raw.Trim();
        if (s.Length >= 2 && char.IsLetter(s[^1]) && double.TryParse(s[..^1], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var amount) && amount > 0)
        {
            var unit = char.ToLowerInvariant(s[^1]);
            TimeSpan? span = unit switch
            {
                's' => TimeSpan.FromSeconds(amount),
                'm' => TimeSpan.FromMinutes(amount),
                'h' => TimeSpan.FromHours(amount),
                'd' => TimeSpan.FromDays(amount),
                _ => null
            };
            if (span is { } valid && valid <= TimeSpan.FromDays(365))
            {
                parsed = nowUtc - valid;
                return true;
            }
        }
        if (DateTimeOffset.TryParse(s, System.Globalization.CultureInfo.InvariantCulture, System.Globalization.DateTimeStyles.AssumeUniversal | System.Globalization.DateTimeStyles.AdjustToUniversal, out var dto))
        {
            parsed = dto;
            return true;
        }
        return false;
    }

    public LogQueryResult Query(
        string? sourcesCsv = null,
        string? minLevel = null,
        DateTimeOffset? sinceUtc = null,
        DateTimeOffset? untilUtc = null,
        string? contains = null,
        string? category = null,
        int limit = 200)
    {
        var clampedLimit = Math.Clamp(limit, 1, 1000);
        HashSet<string> selectedSources;
        if (string.IsNullOrWhiteSpace(sourcesCsv) || string.Equals(sourcesCsv.Trim(), "all", StringComparison.OrdinalIgnoreCase))
        {
            selectedSources = AllSources;
        }
        else
        {
            selectedSources = new HashSet<string>(StringComparer.Ordinal);
            foreach (var part in sourcesCsv.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries))
            {
                var lower = part.ToLowerInvariant();
                if (lower == "ollama")
                {
                    selectedSources.Add("ollama_service");
                    selectedSources.Add("ollama_stdout");
                    selectedSources.Add("ollama_stderr");
                }
                else if (AllSources.Contains(lower))
                {
                    selectedSources.Add(lower);
                }
            }
        }

        int minRank = string.IsNullOrWhiteSpace(minLevel) ? 0 : LevelRank(minLevel);
        var needle = string.IsNullOrWhiteSpace(contains) ? null : contains.Trim();
        var catNeedle = string.IsNullOrWhiteSpace(category) ? null : category.Trim();

        var matches = new List<LogEntry>();
        var summaries = new Dictionary<string, LogSourceSummary>(StringComparer.Ordinal);

        lock (sync)
        {
            foreach (var (src, queue) in buckets)
            {
                DateTimeOffset? oldest = null, newest = null;
                foreach (var e in queue)
                {
                    oldest ??= e.TimestampUtc;
                    newest = e.TimestampUtc;
                }
                summaries[src] = new LogSourceSummary(queue.Count, oldest, newest);

                if (!selectedSources.Contains(src)) continue;
                foreach (var e in queue)
                {
                    if (LevelRank(e.Level) < minRank) continue;
                    if (sinceUtc is { } s && e.TimestampUtc < s) continue;
                    if (untilUtc is { } u && e.TimestampUtc > u) continue;
                    if (catNeedle is not null && (e.Category is null || !e.Category.Contains(catNeedle, StringComparison.OrdinalIgnoreCase))) continue;
                    if (needle is not null && !e.Message.Contains(needle, StringComparison.OrdinalIgnoreCase) &&
                        (e.Category is null || !e.Category.Contains(needle, StringComparison.OrdinalIgnoreCase))) continue;
                    matches.Add(e);
                }
            }
        }

        matches.Sort((a, b) =>
        {
            var cmp = a.TimestampUtc.CompareTo(b.TimestampUtc);
            return cmp != 0 ? cmp : a.Sequence.CompareTo(b.Sequence);
        });

        bool truncated = matches.Count > clampedLimit;
        var slice = truncated ? matches.GetRange(matches.Count - clampedLimit, clampedLimit).ToArray() : matches.ToArray();
        return new LogQueryResult(slice, slice.Length, truncated, summaries);
    }
}

public sealed class RingBufferLoggerProvider(LogRingBuffer buffer) : ILoggerProvider
{
    public ILogger CreateLogger(string categoryName) => new RingBufferLogger(buffer, categoryName);
    public void Dispose() { }

    private sealed class RingBufferLogger(LogRingBuffer buffer, string categoryName) : ILogger
    {
        public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;

        public bool IsEnabled(LogLevel logLevel)
        {
            if (logLevel == LogLevel.None) return false;
            if (categoryName.StartsWith("Microsoft.AspNetCore.", StringComparison.Ordinal) && logLevel < LogLevel.Warning)
                return false;
            return true;
        }

        public void Log<TState>(LogLevel logLevel, EventId eventId, TState state, Exception? exception, Func<TState, Exception?, string> formatter)
        {
            if (!IsEnabled(logLevel)) return;
            var msg = formatter(state, exception);
            if (exception is not null)
                msg = string.IsNullOrEmpty(msg) ? $"{exception.GetType().Name}: {exception.Message}" : $"{msg} ({exception.GetType().Name}: {exception.Message})";
            if (string.IsNullOrWhiteSpace(msg)) return;
            var level = logLevel switch
            {
                LogLevel.Trace or LogLevel.Debug => "debug",
                LogLevel.Information => "info",
                LogLevel.Warning => "warning",
                _ => "error"
            };
            buffer.Add("gateway", level, categoryName, msg);
        }
    }
}
