namespace LocalFirstAiGateway.Scheduling;

public sealed class QueueCancelledException : Exception { }

public enum InferencePriority { Background = 0, Normal = 1, Interactive = 2, Instant = 3 }

public sealed record RequestSnapshot(Guid Id, string Endpoint, string Priority,
    string EffectivePriority, string Stage, DateTimeOffset EnqueuedAt,
    DateTimeOffset? StartedAt, double WaitSeconds, string Profile, bool AllowCloud, double? RemainingLocalWaitSeconds);
public sealed record QueueSnapshot(int Queue, bool Active, int QueueLimit,
    RequestSnapshot? ActiveRequest, IReadOnlyList<RequestSnapshot> Waiting,
    int InstantQueueReserve, long InstantDisplacements, long InstantRejections,
    int ReadyQueue, int DisplacedQueue, long InstantRestorations, int DurableQueue = 0, double VoiceHoldRemainingSeconds = 0, int VoiceSessionCount = 0);

/// <summary>Single local execution slot, bounded ready and displaced lists, FIFO ties, monotonic aging.</summary>
public sealed class InferenceScheduler
{
    private readonly object gate = new();
    private readonly List<Entry> waiting = [];
    // Park only already-admitted ordinary entries; fresh requests cannot use this list.
    private readonly List<Entry> displaced = [];
    private readonly int limit;
    private readonly TimeSpan aging;
    private readonly TimeProvider clock;
    private Entry? active;
    private readonly bool preemptDeferredForInstant;
    private readonly bool preemptBufferedForInstant;
    private readonly int instantQueueReserve;
    private readonly TimeSpan voiceHold;
    private readonly VoiceSessions voiceSessions;
    private long? voiceHoldStarted;
    private ITimer? voiceTimer;
    private long instantDisplacements, instantRejections, instantRestorations, nextSequence;

    public InferenceScheduler(int queueLimit, TimeSpan agingInterval, TimeProvider? timeProvider = null, bool preemptDeferredForInstant = false, bool preemptBufferedForInstant=false, int instantQueueReserve=0, int voiceHoldSeconds=0, int voiceSessionMaxSeconds=180)
    {
        if (queueLimit < 0 || queueLimit > 1024) throw new ArgumentOutOfRangeException(nameof(queueLimit));
        if (agingInterval <= TimeSpan.Zero) throw new ArgumentOutOfRangeException(nameof(agingInterval));
        limit = queueLimit;
        aging = agingInterval;
        clock = timeProvider ?? TimeProvider.System;
        this.preemptDeferredForInstant = preemptDeferredForInstant;
        this.preemptBufferedForInstant=preemptBufferedForInstant;
        if(instantQueueReserve is <0 or >32) throw new ArgumentOutOfRangeException(nameof(instantQueueReserve));
        this.instantQueueReserve=instantQueueReserve;
        if(voiceHoldSeconds is <0 or >120) throw new ArgumentOutOfRangeException(nameof(voiceHoldSeconds));
        voiceHold=TimeSpan.FromSeconds(voiceHoldSeconds);
        if(voiceSessionMaxSeconds is <30 or >900) throw new ArgumentOutOfRangeException(nameof(voiceSessionMaxSeconds));
        voiceSessions=new VoiceSessions(clock,voiceHold,voiceSessionMaxSeconds);
    }

    public async Task<Lease?> AcquireAsync(string endpoint, InferencePriority priority, CancellationToken ct,
        string profile = "local", bool allowCloud = false, int? localWaitSeconds = null, Guid? id = null, bool bufferedPreemptible=false, long? originalTimestamp=null, DateTimeOffset? originalEnqueuedAt=null, bool retryPreempted=false, bool durableAdmission=false)
    {
        ct.ThrowIfCancellationRequested();
        if(durableAdmission && (profile!="deferred" || priority!=InferencePriority.Background || retryPreempted)) throw new ArgumentException("Invalid durable admission.");
        var entry = new Entry(endpoint, priority, ct, clock, profile, allowCloud, localWaitSeconds, id,bufferedPreemptible,originalTimestamp,originalEnqueuedAt);
        lock (gate)
        {
            ct.ThrowIfCancellationRequested();
            entry.Sequence = nextSequence++;
            Refill();
            Dispatch();
            if (active is null && (priority==InferencePriority.Instant || HoldRemaining(clock.GetTimestamp())<=TimeSpan.Zero))
            {
                Start(entry);
            }
            else
            {
                // Normal seats are shared; reserved seats are for Instant only.
                // Park the last ordinary entry in effective dispatch order, without
                // completing its task, changing its deadline or consuming a retry.
                if (priority==InferencePriority.Instant) {
                    if (OrdinaryCount()>=limit+instantQueueReserve && !ParkLastOrdinary()) {
                        instantRejections++; return null;
                    }
                } else if(durableAdmission) {
                    if(profile!="deferred" || waiting.Any(e=>e.DurableSeat)) return null;
                    entry.DurableSeat=true;
                } else if (!HasOrdinarySeat()) {
                    if(!retryPreempted || waiting.Any(e=>e.RetryOverflow)) return null;
                    entry.RetryOverflow=true;
                }
                waiting.Add(entry);
                // Only explicitly eligible buffered requests or durable jobs opt in.
                // Do not release the active lease here: cancellation is cooperative.
                RequestPreemptionIfNeeded();
                Dispatch();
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
            return new QueueSnapshot(waiting.Count+displaced.Count, active is not null, limit,
                active is null ? null : Describe(active, now),
                Ordered(waiting,now).Concat(Ordered(displaced,now)).Select(e => Describe(e, now)).ToArray(),
                instantQueueReserve, instantDisplacements, instantRejections, waiting.Count, displaced.Count, instantRestorations, waiting.Count(e=>e.DurableSeat),Math.Max(0,HoldRemaining(now).TotalSeconds),voiceSessions.ActiveCount(now));
        }
    }

    // A management cancellation is distinct from a wait-budget timeout. It must never fall back to cloud.
    public bool Cancel(Guid id) {
        lock(gate) {
            var entry=waiting.Concat(displaced).FirstOrDefault(e=>e.Id==id);
            if(entry is null) return false;
            waiting.Remove(entry); displaced.Remove(entry);
            entry.Completion.TrySetException(new QueueCancelledException());
            Refill(); Dispatch(); return true;
        }
    }
    public int ClearWaiting() {
        lock(gate) {
            var count=waiting.Count+displaced.Count;
            foreach(var entry in waiting.Concat(displaced)) entry.Completion.TrySetException(new QueueCancelledException());
            waiting.Clear(); displaced.Clear(); return count;
        }
    }
    public bool Reprioritize(Guid id,InferencePriority priority) {
        lock(gate) {
            var entry=waiting.Concat(displaced).FirstOrDefault(e=>e.Id==id);
            if(entry is null || entry.Priority==InferencePriority.Instant && priority!=InferencePriority.Instant) return false;
            if((entry.RetryOverflow || entry.DurableSeat) && priority==InferencePriority.Instant) return false;
            // A parked entry may become Instant only if it can obtain a real seat.
            // Replace a lower-priority waiting entry atomically, or reject the change.
            if(priority==InferencePriority.Instant && displaced.Contains(entry)) {
                if(OrdinaryCount()>=limit+instantQueueReserve && !ParkLastOrdinary()) return false;
                Restore(entry);
            }
            entry.Priority=priority; Refill(); RequestPreemptionIfNeeded(); Dispatch(); return true;
        }
    }

    private int OrdinaryCount() => waiting.Count(e=>!e.RetryOverflow && !e.DurableSeat);
    private bool HasOrdinarySeat() => OrdinaryCount()<limit+Math.Min(instantQueueReserve,
        waiting.Count(e=>!e.RetryOverflow && !e.DurableSeat && e.Priority==InferencePriority.Instant));

    private bool ParkLastOrdinary() {
        var victim=Ordered(waiting,clock.GetTimestamp()).LastOrDefault(e=>e.Priority!=InferencePriority.Instant && !e.RetryOverflow && !e.DurableSeat);
        if(victim is null) return false;
        waiting.Remove(victim);
        victim.Stage="displaced_waiting";
        displaced.Add(victim);
        instantDisplacements++;
        return true;
    }

    private void Restore(Entry entry) {
        displaced.Remove(entry);
        entry.Stage="queued";
        waiting.Add(entry);
        instantRestorations++;
    }

    // Called only under gate, before fresh admission and whenever capacity changes.
    // The displaced list can contain at most limit ordinary entries: the combined
    // ordinary (non-Instant, non-retry) population never grows beyond limit.
    // An expired/disconnected request must never be restored or consume a seat.
    private void Refill() {
        foreach(var entry in waiting.Concat(displaced).Where(e=>e.Token.IsCancellationRequested).ToArray()) {
            waiting.Remove(entry); displaced.Remove(entry);
            entry.Completion.TrySetCanceled(entry.Token);
        }
        while(displaced.Count>0 && HasOrdinarySeat())
            Restore(Ordered(displaced,clock.GetTimestamp()).First());
    }

    private void RequestPreemptionIfNeeded() {
        if (active is not {} current || !(preemptDeferredForInstant && current.Profile=="deferred" || preemptBufferedForInstant && current.BufferedPreemptible) ||
            current.Priority == InferencePriority.Instant || current.Preemption.IsCancellationRequested ||
            !waiting.Any(e=>e.Priority==InferencePriority.Instant && !e.Token.IsCancellationRequested)) return;
        // CancelAsync marks the token synchronously, but invokes arbitrary callbacks
        // asynchronously outside our queue lock. The running owner retains its lease.
        _ = ObserveCancellation(current.Preemption.CancelAsync());
    }
    private static async Task ObserveCancellation(Task task) {
        try { await task.ConfigureAwait(false); }
        catch (AggregateException) { /* cancellation requested; lease owner must drain */ }
    }

    private void CancelWaiting(Entry entry)
    {
        lock (gate)
        {
            if (waiting.Remove(entry) || displaced.Remove(entry)) {
                entry.Completion.TrySetCanceled(entry.Token);
                Refill(); Dispatch();
            }
        }
    }

    private IEnumerable<Entry> Ordered(IEnumerable<Entry> entries,long now) => entries
        .OrderByDescending(e => Effective(e, now)).ThenBy(e=>e.Timestamp).ThenBy(e=>e.Sequence);

    private InferencePriority Effective(Entry e, long now)
    {
        if (e.StartedAt is not null) return e.DispatchPriority;
        if (e.Priority == InferencePriority.Instant) return InferencePriority.Instant;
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

    private TimeSpan HoldRemaining(long now) {
        var legacy=voiceHoldStarted is long started ? voiceHold-clock.GetElapsedTime(started,now) : TimeSpan.Zero;
        var sessions=voiceSessions.Remaining(now); return legacy>sessions?legacy:sessions;
    }
    public bool ReportVoiceSession(string satellite,string session,string phase) {
        lock(gate) { if(!voiceSessions.Report(satellite,session,phase)) return false; ArmVoiceTimer(); Dispatch(); return true; }
    }
    public VoiceReportOutcome ReportVoiceSession(string satellite,string session,string phase,long? sequence,string? runId,string? profile,string? groupKey,string? arbitrationOutcome) {
        lock(gate) {
            var outcome=voiceSessions.ReportDetailed(satellite,session,phase,sequence,runId,profile,groupKey,arbitrationOutcome);
            if(!outcome.Accepted) return outcome;
            ArmVoiceTimer(); Dispatch(); return outcome;
        }
    }
    public (string Satellite,string Id)? VoiceProcessingSession() { lock(gate) return voiceSessions.UniqueProcessing(); }
    public ActiveVoiceSession? VoiceSessionFor(string satellite) { lock(gate) return voiceSessions.ActiveForSatellite(satellite); }
    public ActiveVoiceSession? VoiceCorrelationSession() { lock(gate) return voiceSessions.UniqueActiveForCorrelation(); }
    public int ActiveListeningCount() { lock(gate) return voiceSessions.ActiveListeningCount(clock.GetTimestamp()); }
    public void EstimateVoiceSpeech(string satellite,string session,int words) {
        lock(gate) { voiceSessions.Estimate(satellite,session,words); ArmVoiceTimer(); Dispatch(); }
    }
    private void ArmVoiceTimer() {
        var remaining=HoldRemaining(clock.GetTimestamp());
        voiceTimer?.Dispose(); voiceTimer=null;
        if(remaining>TimeSpan.Zero) voiceTimer=clock.CreateTimer(_=>{lock(gate) Dispatch();},null,remaining,Timeout.InfiniteTimeSpan);
    }

    private void Dispatch() {
        if(active is not null) return;
        Refill();
        var remaining=HoldRemaining(clock.GetTimestamp());
        if(remaining<=TimeSpan.Zero) { voiceHoldStarted=null; voiceTimer?.Dispose(); voiceTimer=null; }
        var next=Ordered(waiting,clock.GetTimestamp()).FirstOrDefault(e=>remaining<=TimeSpan.Zero || e.Priority==InferencePriority.Instant);
        if(next is null) { if(remaining>TimeSpan.Zero) voiceTimer?.Change(remaining,Timeout.InfiniteTimeSpan); return; }
        waiting.Remove(next); Start(next); Refill();
    }

    private bool DisarmPreemption(Entry entry) {
        lock(gate) {
            if(!ReferenceEquals(active,entry) || entry.Preemption.IsCancellationRequested) return false;
            entry.BufferedPreemptible=false; return true;
        }
    }
    private void HoldAfterLocalTurn(Entry entry) {
        lock(gate) {
            if(!ReferenceEquals(active,entry) || entry.Priority!=InferencePriority.Instant || voiceHold<=TimeSpan.Zero) return;
            entry.HoldAfterRelease=true;
        }
    }

    private void Release(Entry entry)
    {
        lock (gate)
        {
            if (!ReferenceEquals(active, entry)) return;
            active = null;
            if(entry.HoldAfterRelease) { voiceHoldStarted=clock.GetTimestamp(); ArmVoiceTimer(); }
            Dispatch();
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

    internal sealed class Entry(string endpoint, InferencePriority priority, CancellationToken token, TimeProvider clock, string profile, bool allowCloud, int? localWaitSeconds, Guid? id, bool bufferedPreemptible,long? originalTimestamp,DateTimeOffset? originalEnqueuedAt)
    {
        public Guid Id { get; } = id ?? Guid.NewGuid();
        public string Profile { get; } = profile;
        public bool AllowCloud { get; } = allowCloud;
        public int? LocalWaitSeconds { get; } = localWaitSeconds;
        public string Endpoint { get; } = endpoint;
        public InferencePriority Priority { get; set; } = priority;
        public CancellationToken Token { get; } = token;
        public bool BufferedPreemptible { get; set; } = bufferedPreemptible;
        public bool RetryOverflow { get; set; }
        public bool DurableSeat { get; set; }
        public bool HoldAfterRelease { get; set; }
        public long Sequence { get; set; }
        public long Timestamp { get; } = originalTimestamp??clock.GetTimestamp();
        public DateTimeOffset EnqueuedAt { get; } = originalEnqueuedAt??clock.GetUtcNow();
        public DateTimeOffset? StartedAt { get; set; }
        public long? StartTimestamp { get; set; }
        public InferencePriority DispatchPriority { get; set; }
        public string Stage { get; set; } = "queued";
        public CancellationTokenSource Preemption { get; } = new();
        public TaskCompletionSource<Lease> Completion { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
    }

    public sealed class Lease : IDisposable
    {
        private readonly InferenceScheduler owner;
        private readonly Entry entry;
        private int disposed;
        internal Lease(InferenceScheduler owner, Entry entry) { this.owner = owner; this.entry = entry; }
        public Guid Id => entry.Id;
        public CancellationToken PreemptionToken => entry.Preemption.Token;
        public void SetStage(string stage) => owner.SetStage(entry, stage);
        public bool DisarmPreemption() => owner.DisarmPreemption(entry);
        public void HoldAfterLocalTurn() => owner.HoldAfterLocalTurn(entry);
        public void Dispose() { if (Interlocked.Exchange(ref disposed, 1) == 0) owner.Release(entry); }
    }
}
