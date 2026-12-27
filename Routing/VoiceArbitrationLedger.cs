using LocalFirstAiGateway.Scheduling;

namespace LocalFirstAiGateway.Routing;

public sealed record VoiceArbitrationRegistration(
    string Reference,
    string WakeId,
    string Satellite,
    string Session,
    string Decision,
    string? RunId = null,
    string? WinnerSatellite = null,
    string? WinnerRunId = null,
    int? TtlSeconds = null);

public sealed record VoiceArbitrationEvidence(
    string WakeId,
    string Decision,
    string Satellite,
    string Session,
    string? RunId,
    string? WinnerSatellite,
    string? WinnerRunId);

// Authenticated, RAM-only, one-use arbitration reference store.
// Diagnostic [lfag-v1:...] labels never authorize wake ownership; only registered one-use
// references created by an authenticated management client bind a chat turn to an HA decision.
public sealed class VoiceArbitrationLedger : IDisposable
{
    private const int Capacity = 256;
    private const int DefaultTtlSeconds = 15;
    private const int MaxTtlSeconds = 30;

    private readonly TimeProvider clock;
    private readonly object gate = new();
    private readonly Dictionary<string, Entry> entries = new(StringComparer.Ordinal);
    private readonly Timer? cleanup;

    private sealed record Entry(
        string Reference,
        string WakeId,
        string Decision,
        string Satellite,
        string Session,
        string? RunId,
        string? WinnerSatellite,
        string? WinnerRunId,
        long ExpiresAt);

    public VoiceArbitrationLedger(TimeProvider? timeProvider = null)
    {
        clock = timeProvider ?? TimeProvider.System;
        if (timeProvider is null)
        {
            cleanup = new Timer(_ => Prune(), null, 2000, 2000);
        }
    }

    public void Dispose() => cleanup?.Dispose();

    public static bool ValidDecision(string? decision) =>
        decision is "winner" or "loser" or "conflict" or "independent";

    public static bool ValidReference(string? value) =>
        value is { Length: >= 16 and <= 128 } && VoiceSessions.ValidId(value);

    public bool Register(VoiceArbitrationRegistration reg)
    {
        if (!ValidReference(reg.Reference) ||
            !VoiceSessions.ValidId(reg.WakeId) ||
            !VoiceSessions.ValidId(reg.Satellite) ||
            !VoiceSessions.ValidId(reg.Session) ||
            !ValidDecision(reg.Decision) ||
            (reg.RunId is not null && !VoiceSessions.ValidId(reg.RunId)) ||
            (reg.WinnerSatellite is not null && !VoiceSessions.ValidId(reg.WinnerSatellite)) ||
            (reg.WinnerRunId is not null && !VoiceSessions.ValidId(reg.WinnerRunId)))
            return false;

        int ttlSeconds = Math.Clamp(reg.TtlSeconds ?? DefaultTtlSeconds, 1, MaxTtlSeconds);
        long now = clock.GetTimestamp();
        long expiresAt = now + (long)(ttlSeconds * (double)clock.TimestampFrequency);

        lock (gate)
        {
            PruneLocked(now);
            // Replacement expires any prior reference for the same satellite + run or satellite + session.
            var replaced = entries.Values
                .Where(e => e.Satellite == reg.Satellite &&
                    ((reg.RunId is not null && e.RunId == reg.RunId) || e.Session == reg.Session))
                .Select(e => e.Reference)
                .ToArray();
            foreach (var oldRef in replaced)
                entries.Remove(oldRef);

            if (entries.Count >= Capacity && !entries.ContainsKey(reg.Reference))
            {
                var oldest = entries.Values.MinBy(e => e.ExpiresAt);
                if (oldest is not null) entries.Remove(oldest.Reference);
            }

            entries[reg.Reference] = new Entry(
                reg.Reference,
                reg.WakeId,
                reg.Decision,
                reg.Satellite,
                reg.Session,
                reg.RunId,
                reg.WinnerSatellite,
                reg.WinnerRunId,
                expiresAt);
            return true;
        }
    }

    public VoiceArbitrationEvidence? Consume(
        string? reference,
        string? satellite = null,
        string? session = null,
        string? runId = null)
    {
        if (!ValidReference(reference)) return null;
        long now = clock.GetTimestamp();
        lock (gate)
        {
            PruneLocked(now);
            if (!entries.Remove(reference!, out var entry))
                return null;
            if (entry.ExpiresAt <= now)
                return null;
            if (satellite is not null && !string.Equals(entry.Satellite, satellite, StringComparison.Ordinal))
                return null;
            if (session is not null && !string.Equals(entry.Session, session, StringComparison.Ordinal))
                return null;
            if (runId is not null && entry.RunId is not null && !string.Equals(entry.RunId, runId, StringComparison.Ordinal))
                return null;
            return new VoiceArbitrationEvidence(
                entry.WakeId,
                entry.Decision,
                entry.Satellite,
                entry.Session,
                entry.RunId,
                entry.WinnerSatellite,
                entry.WinnerRunId);
        }
    }

    public int Clear(string? satellite = null, string? session = null, string? runId = null)
    {
        lock (gate)
        {
            if (satellite is null && session is null && runId is null)
            {
                int count = entries.Count;
                entries.Clear();
                return count;
            }
            var toRemove = entries.Values
                .Where(e =>
                    (satellite is null || e.Satellite == satellite) &&
                    (session is null || e.Session == session) &&
                    (runId is null || e.RunId == runId))
                .Select(e => e.Reference)
                .ToArray();
            foreach (var key in toRemove)
                entries.Remove(key);
            return toRemove.Length;
        }
    }

    public int ActiveCount
    {
        get
        {
            long now = clock.GetTimestamp();
            lock (gate)
            {
                PruneLocked(now);
                return entries.Count;
            }
        }
    }

    private void Prune()
    {
        long now = clock.GetTimestamp();
        lock (gate) PruneLocked(now);
    }

    private void PruneLocked(long now)
    {
        if (entries.Count == 0) return;
        var expired = entries.Values.Where(e => e.ExpiresAt <= now).Select(e => e.Reference).ToArray();
        foreach (var key in expired)
            entries.Remove(key);
    }
}
