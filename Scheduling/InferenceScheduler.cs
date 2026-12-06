namespace LocalFirstAiGateway.Scheduling;

public sealed class QueueCancelledException : Exception { }

public enum InferencePriority { Background = 0, Normal = 1, Interactive = 2 }

public sealed record RequestSnapshot(Guid Id, string Endpoint, string Priority,
    string EffectivePriority, string Stage, DateTimeOffset EnqueuedAt,
    DateTimeOffset? StartedAt, double WaitSeconds, string Profile, bool AllowCloud, double? RemainingLocalWaitSeconds);
public sealed record QueueSnapshot(int Queue, bool Active, int QueueLimit,
    RequestSnapshot? ActiveRequest, IReadOnlyList<RequestSnapshot> Waiting);

/// <summary>Single local execution slot, bounded waiting list, FIFO ties, monotonic aging.</summary>
public sealed class InferenceScheduler
{
    private readonly object gate = new();
    private readonly List<Entry> waiting = [];
    private readonly int limit;
    private readonly TimeSpan aging;
    private readonly TimeProvider clock;
    private Entry? active;

    public InferenceScheduler(int queueLimit, TimeSpan agingInterval, TimeProvider? timeProvider = null)
    {
        if (queueLimit < 0 || queueLimit > 1024) throw new ArgumentOutOfRangeException(nameof(queueLimit));
        if (agingInterval <= TimeSpan.Zero) throw new ArgumentOutOfRangeException(nameof(agingInterval));
        limit = queueLimit;
        aging = agingInterval;
        clock = timeProvider ?? TimeProvider.System;
    }

    public async Task<Lease?> AcquireAsync(string endpoint, InferencePriority priority, CancellationToken ct,
        string profile = "local", bool allowCloud = false, int? localWaitSeconds = null, Guid? id = null)
    {
        ct.ThrowIfCancellationRequested();
        var entry = new Entry(endpoint, priority, ct, clock, profile, allowCloud, localWaitSeconds, id);
        lock (gate)
        {
            ct.ThrowIfCancellationRequested();
            if (active is null)
            {
                Start(entry);
            }
            else
            {
                if (waiting.Count >= limit) return null;
                waiting.Add(entry);
            }
        }
        // Register outside the lock: cancellation may invoke the callback synchronously.
        using var registration = ct.Register(() => CancelWaiting(entry));
        var lease = await entry.Completion.Task.ConfigureAwait(false);
        // A cancellation can race with promotion. Never leak a granted slot.
        if (ct.IsCancellationRequested)
        {
            lease.Dispose();
            ct.ThrowIfCancellationRequested();
        }
        return lease;
    }

    public QueueSnapshot Snapshot()
    {
        lock (gate)
        {
            var now = clock.GetTimestamp();
            return new QueueSnapshot(waiting.Count, active is not null, limit,
                active is null ? null : Describe(active, now),
                Ordered(now).Select(e => Describe(e, now)).ToArray());
        }
    }

    // A management cancellation is distinct from a wait-budget timeout. It must never fall back to cloud.
    public bool Cancel(Guid id) {
        lock(gate) {
            var entry=waiting.FirstOrDefault(e=>e.Id==id);
            if(entry is null) return false;
            waiting.Remove(entry); entry.Completion.TrySetException(new QueueCancelledException()); return true;
        }
    }
    public int ClearWaiting() {
        lock(gate) {
            var count=waiting.Count;
            foreach(var entry in waiting) entry.Completion.TrySetException(new QueueCancelledException());
            waiting.Clear(); return count;
        }
    }
    public bool Reprioritize(Guid id,InferencePriority priority) {
        lock(gate) {
            var entry=waiting.FirstOrDefault(e=>e.Id==id);
            if(entry is null) return false;
            entry.Priority=priority; return true;
        }
    }

    private void CancelWaiting(Entry entry)
    {
        lock (gate)
        {
            if (waiting.Remove(entry)) entry.Completion.TrySetCanceled(entry.Token);
        }
    }

    private IEnumerable<Entry> Ordered(long now) => waiting.OrderByDescending(e => Effective(e, now));

    private InferencePriority Effective(Entry e, long now)
    {
        if (e.StartedAt is not null) return e.DispatchPriority;
        var increments = Math.Floor(clock.GetElapsedTime(e.Timestamp, now).TotalSeconds / aging.TotalSeconds);
        return (InferencePriority)Math.Min((int)InferencePriority.Interactive, (int)e.Priority + increments);
    }

    private void Start(Entry entry)
    {
        entry.StartTimestamp = clock.GetTimestamp();
        entry.DispatchPriority = Effective(entry, entry.StartTimestamp.Value);
        entry.StartedAt = clock.GetUtcNow();
        entry.Stage = "checking_upstream";
        active = entry;
        entry.Completion.SetResult(new Lease(this, entry));
    }

    private void Release(Entry entry)
    {
        lock (gate)
        {
            if (!ReferenceEquals(active, entry)) return;
            active = null;
            while (waiting.Count > 0)
            {
                var next = Ordered(clock.GetTimestamp()).First();
                waiting.Remove(next);
                if (next.Token.IsCancellationRequested)
                {
                    next.Completion.TrySetCanceled(next.Token);
                    continue;
                }
                Start(next);
                break;
            }
        }
    }

    private void SetStage(Entry entry, string stage)
    {
        lock (gate) if (ReferenceEquals(active, entry)) entry.Stage = stage;
    }

    private RequestSnapshot Describe(Entry e, long now) => new(e.Id, e.Endpoint,
        e.Priority.ToString().ToLowerInvariant(), Effective(e, now).ToString().ToLowerInvariant(),
        e.Stage, e.EnqueuedAt, e.StartedAt,
        Math.Round(clock.GetElapsedTime(e.Timestamp, e.StartTimestamp ?? now).TotalSeconds, 3),
        e.Profile, e.AllowCloud, e.LocalWaitSeconds is int budget && e.Stage != "forwarding"
            ? Math.Max(0, Math.Round(budget - clock.GetElapsedTime(e.Timestamp, now).TotalSeconds, 3)) : null);

    internal sealed class Entry(string endpoint, InferencePriority priority, CancellationToken token, TimeProvider clock, string profile, bool allowCloud, int? localWaitSeconds, Guid? id)
    {
        public Guid Id { get; } = id ?? Guid.NewGuid();
        public string Profile { get; } = profile;
        public bool AllowCloud { get; } = allowCloud;
        public int? LocalWaitSeconds { get; } = localWaitSeconds;
        public string Endpoint { get; } = endpoint;
        public InferencePriority Priority { get; set; } = priority;
        public CancellationToken Token { get; } = token;
        public long Timestamp { get; } = clock.GetTimestamp();
        public DateTimeOffset EnqueuedAt { get; } = clock.GetUtcNow();
        public DateTimeOffset? StartedAt { get; set; }
        public long? StartTimestamp { get; set; }
        public InferencePriority DispatchPriority { get; set; }
        public string Stage { get; set; } = "queued";
        public TaskCompletionSource<Lease> Completion { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
    }

    public sealed class Lease : IDisposable
    {
        private readonly InferenceScheduler owner;
        private readonly Entry entry;
        private int disposed;
        internal Lease(InferenceScheduler owner, Entry entry) { this.owner = owner; this.entry = entry; }
        public Guid Id => entry.Id;
        public void SetStage(string stage) => owner.SetStage(entry, stage);
        public void Dispose() { if (Interlocked.Exchange(ref disposed, 1) == 0) owner.Release(entry); }
    }
}
