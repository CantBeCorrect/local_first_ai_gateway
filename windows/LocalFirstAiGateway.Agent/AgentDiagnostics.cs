using System.Text;

// Cross-platform testable helpers for rate-limited error diagnostics and buffered log rotation.
internal sealed class RateLimitedErrorLogger
{
    private readonly Action<string> write;
    private readonly TimeSpan repeatInterval;
    private readonly TimeProvider clock;
    private readonly object sync = new();
    private readonly Dictionary<string, (string LastKey, long LastLoggedAt, long Suppressed)> states = new(StringComparer.Ordinal);

    public RateLimitedErrorLogger(Action<string> write, TimeSpan? repeatInterval = null, TimeProvider? clock = null)
    {
        this.write = write;
        this.repeatInterval = repeatInterval ?? TimeSpan.FromMinutes(5);
        this.clock = clock ?? TimeProvider.System;
    }

    public void RecordError(string category, string errorKey, string message)
    {
        string? toLog = null;
        lock (sync)
        {
            var now = clock.GetTimestamp();
            if (!states.TryGetValue(category, out var state))
            {
                states[category] = (errorKey, now, 0);
                toLog = message;
            }
            else if (!string.Equals(state.LastKey, errorKey, StringComparison.Ordinal))
            {
                var suffix = state.Suppressed > 0 ? $" (suppressed {state.Suppressed} prior errors)" : "";
                states[category] = (errorKey, now, 0);
                toLog = message + suffix;
            }
            else if (clock.GetElapsedTime(state.LastLoggedAt, now) >= repeatInterval)
            {
                var suffix = state.Suppressed > 0 ? $" (repeated {state.Suppressed + 1}x)" : "";
                states[category] = (errorKey, now, 0);
                toLog = message + suffix;
            }
            else
            {
                states[category] = (state.LastKey, state.LastLoggedAt, state.Suppressed + 1);
            }
        }
        if (toLog is not null) write(toLog);
    }

    public void RecordSuccess(string category, string recoveryMessage)
    {
        string? toLog = null;
        lock (sync)
        {
            if (states.Remove(category, out var state))
            {
                var suffix = state.Suppressed > 0 ? $" (after {state.Suppressed + 1} errors)" : "";
                toLog = recoveryMessage + suffix;
            }
        }
        if (toLog is not null) write(toLog);
    }
}

internal sealed class BufferedRotatingLog : IDisposable
{
    private readonly string filePath;
    private readonly string rotatedPath;
    private readonly long maxBytes;
    private readonly int maxLineChars;
    private readonly object gate = new();
    private StreamWriter? writer;
    private long currentBytes;
    private bool disposed;

    public BufferedRotatingLog(string filePath, string rotatedSuffix = ".previous", long maxBytes = 1024 * 1024, int maxLineChars = 16384)
    {
        this.filePath = filePath;
        rotatedPath = filePath + rotatedSuffix;
        this.maxBytes = maxBytes;
        this.maxLineChars = maxLineChars;
    }

    public void WriteLine(string text)
    {
        lock (gate)
        {
            if (disposed) return;
            try
            {
                if (text.Length > maxLineChars) text = text[..maxLineChars] + " [truncated]";
                var line = $"{DateTimeOffset.UtcNow:O} {text}\n";
                var lineBytes = Encoding.UTF8.GetByteCount(line);
                if (writer is not null && currentBytes + lineBytes >= maxBytes)
                {
                    CloseWriterLocked();
                    if (File.Exists(filePath)) File.Move(filePath, rotatedPath, true);
                    currentBytes = 0;
                }
                EnsureWriterLocked();
                writer!.Write(line);
                currentBytes += lineBytes;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                CloseWriterLocked();
            }
        }
    }

    public void Flush()
    {
        lock (gate)
        {
            if (disposed || writer is null) return;
            try { writer.Flush(); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { CloseWriterLocked(); }
        }
    }

    private void EnsureWriterLocked()
    {
        if (writer is not null) return;
        if (File.Exists(filePath))
        {
            var len = new FileInfo(filePath).Length;
            if (len >= maxBytes)
            {
                File.Move(filePath, rotatedPath, true);
                currentBytes = 0;
            }
            else
            {
                currentBytes = len;
            }
        }
        else
        {
            currentBytes = 0;
        }
        var stream = new FileStream(filePath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite | FileShare.Delete, 4096);
        writer = new StreamWriter(stream, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false), 4096) { AutoFlush = false };
    }

    private void CloseWriterLocked()
    {
        if (writer is null) return;
        try { writer.Flush(); } catch { }
        try { writer.Dispose(); } catch { }
        writer = null;
    }

    public void Dispose()
    {
        lock (gate)
        {
            if (disposed) return;
            disposed = true;
            CloseWriterLocked();
        }
    }
}
