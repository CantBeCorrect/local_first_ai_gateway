namespace LocalFirstAiGateway.Routing;

// A candidate is already validated by its transport adapter. No transport may write to
// the real client or update conversation state before the coordinator selects it.
public enum HandoverRoute { Local, Cloud }
public sealed record HandoverCandidate<T>(HandoverRoute Route, T Value, long Started, long Completed) where T : class;
public sealed record HandoverPolicy(int CloudPenaltyPercent = 10, int MaxCloudGraceMilliseconds = 500,
    int LocalFallbackMilliseconds = 3000, int LocalGenerationStallSeconds = 10, int LocalQueueWaitMilliseconds = 2000,
    bool HardFirstOfferDeadline = false, int ActiveProgressMaxMilliseconds = 0)
{
    public void Validate() {
        if (CloudPenaltyPercent is < 0 or > 100 || MaxCloudGraceMilliseconds is < 0 or > 10000 ||
            LocalFallbackMilliseconds is < 0 or > 60000 || LocalGenerationStallSeconds is < 1 or > 120 ||
            LocalQueueWaitMilliseconds is < 0 or > 60000 || ActiveProgressMaxMilliseconds is < 0 or > 60000) throw new ArgumentOutOfRangeException(nameof(HandoverPolicy));
    }
    public TimeSpan CloudGrace(TimeSpan elapsed) {
        Validate();
        if (elapsed < TimeSpan.Zero) throw new ArgumentOutOfRangeException(nameof(elapsed));
        return TimeSpan.FromTicks((long)Math.Min(TimeSpan.FromMilliseconds(MaxCloudGraceMilliseconds).Ticks,
            elapsed.Ticks * (CloudPenaltyPercent / 100.0)));
    }
}

/// <summary>One race per logical request. Null from an attempt means no usable answer.
/// This type neither dispatches tool calls nor commits conversation state. The caller owns
/// transport cancellation, privacy/admission, billing, and draining all started attempts.
/// </summary>
public sealed class SpeculativeHandover(TimeProvider? timeProvider = null)
{
    private readonly TimeProvider clock = timeProvider ?? TimeProvider.System;

    public async Task<HandoverCandidate<T>?> SelectAsync<T>(
        Task<HandoverCandidate<T>?> local,
        Func<Task<HandoverCandidate<T>?>> startCloud,
        bool localAffinity, HandoverPolicy policy, CancellationToken ct,
        Func<long?>? lastProgress = null, Action<string>? fallback = null, Func<long?>? dispatchStarted = null) where T : class
    {
        policy.Validate(); ct.ThrowIfCancellationRequested();
        Task<HandoverCandidate<T>?>? cloud = null;
        var start=clock.GetTimestamp();
        if (localAffinity) {
            (TimeSpan Remaining,string Reason) Deadline() {
                if(policy.HardFirstOfferDeadline && policy.LocalFallbackMilliseconds==0)
                    return (TimeSpan.Zero,"first_content_timeout");
                var rawProgress=lastProgress?.Invoke();
                var dispatch=dispatchStarted?.Invoke();
                if(policy.HardFirstOfferDeadline) {
                    if(rawProgress.HasValue && policy.ActiveProgressMaxMilliseconds>policy.LocalFallbackMilliseconds) {
                        var ceiling=TimeSpan.FromMilliseconds(policy.ActiveProgressMaxMilliseconds)-clock.GetElapsedTime(dispatch??start);
                        var stall=TimeSpan.FromSeconds(policy.LocalGenerationStallSeconds)-clock.GetElapsedTime(rawProgress.Value);
                        return ceiling<=stall ? (ceiling,"active_progress_ceiling") : (stall,"generation_stalled");
                    }
                    bool awaitingHard=dispatchStarted is not null && dispatch is null;
                    var hardDuration=TimeSpan.FromMilliseconds(awaitingHard?policy.LocalQueueWaitMilliseconds:policy.LocalFallbackMilliseconds);
                    return (hardDuration-clock.GetElapsedTime(dispatch??start),
                        awaitingHard?"local_queue_timeout":"first_content_timeout");
                }
                bool awaitingAdmission=dispatchStarted is not null && dispatch is null && rawProgress is null;
                var duration=rawProgress.HasValue?TimeSpan.FromSeconds(policy.LocalGenerationStallSeconds):
                    TimeSpan.FromMilliseconds(awaitingAdmission?policy.LocalQueueWaitMilliseconds:policy.LocalFallbackMilliseconds);
                return (duration-clock.GetElapsedTime(rawProgress??dispatch??start),
                    rawProgress.HasValue?"generation_stalled":awaitingAdmission?"local_queue_timeout":"first_content_timeout");
            }
            while (!local.IsCompleted) {
                ct.ThrowIfCancellationRequested();
                var (remaining,reason)=Deadline();
                if(remaining<=TimeSpan.Zero) {
                    // A concurrent dispatch or progress update may extend the deadline.
                    // Recalculate the deadline, rather than retrying on timestamp inequality:
                    // a different but still expired timestamp cannot justify waiting longer.
                    (remaining,reason)=Deadline();
                    if(remaining<=TimeSpan.Zero) {
                        if(!local.IsCompleted) fallback?.Invoke(reason);
                        break;
                    }
                }
                // Bounded polling keeps a short stall timeout effective even when
                // the configured first-content timeout is longer. No work occurs
                // after the selected response has begun delivery.
                if((lastProgress is not null || dispatchStarted is not null) && remaining>TimeSpan.FromMilliseconds(100)) remaining=TimeSpan.FromMilliseconds(100);
                using var wait = CancellationTokenSource.CreateLinkedTokenSource(ct);
                var delay=Task.Delay(remaining,clock,wait.Token);
                try { await Task.WhenAny(local,delay).WaitAsync(ct); } finally { wait.Cancel(); }
            }
        }
        // A pinned local response before fallback requires no cloud dispatch at all.
        if (localAffinity && local.IsCompleted) {
            var result = await local;
            if (result is not null) { ct.ThrowIfCancellationRequested(); return result; }
        }
        ct.ThrowIfCancellationRequested();
        if(local.IsFaulted || local.IsCanceled) await local; // administrative cancellation never initiates fallback
        if(localAffinity && local.IsCompletedSuccessfully && local.Result is null) fallback?.Invoke("local_candidate_unavailable");
        cloud = startCloud(); // caller must capture the task for cleanup, even if selection throws
        while (true) {
            ct.ThrowIfCancellationRequested();
            if (local.IsCompleted) {
                var l = await local; // unexpected faults, including admin cancellation, propagate
                if (l is not null) {
                    if (!cloud.IsCompleted) return l;
                    var c = await cloud;
                    if (c is null || LocalWithinGrace(l, c, policy)) return l;
                    return c;
                }
                return await cloud.WaitAsync(ct);
            }
            if (cloud.IsCompleted) {
                var c = await cloud;
                if (c is null) return await local.WaitAsync(ct);
                // Grace is measured from the actual cloud attempt start, not the user's
                // request start or the duration of a preceding local-only wait.
                var grace = policy.CloudGrace(clock.GetElapsedTime(c.Started, c.Completed));
                var remaining = grace - clock.GetElapsedTime(c.Completed);
                if (remaining > TimeSpan.Zero) {
                    using var wait = CancellationTokenSource.CreateLinkedTokenSource(ct);
                    try { await Task.WhenAny(local, Task.Delay(remaining, clock, wait.Token)).WaitAsync(ct); } finally { wait.Cancel(); }
                }
                ct.ThrowIfCancellationRequested();
                if (local.IsCompleted) {
                    var l = await local;
                    if (l is not null && LocalWithinGrace(l, c, policy)) return l;
                }
                return c;
            }
            await Task.WhenAny(local, cloud).WaitAsync(ct);
        }
    }

    /// <summary>Owns both attempts through cleanup. Only the selected candidate is delivered.
    /// A failed delivery is never retried with another candidate. Attempt factories must honor
    /// cancellation and have bounded transport deadlines. Delivery can flush/complete the real
    /// response before loser cleanup; admission remains held until this method returns.</summary>
    public async Task<HandoverCandidate<T>?> ExecuteAsync<T>(
        Func<CancellationToken,Task<T?>> localAttempt,
        Func<CancellationToken,Task<T?>> cloudAttempt,
        bool localAffinity, HandoverPolicy policy,
        Func<HandoverCandidate<T>,CancellationToken,Task> deliver,
        CancellationToken ct, Action<Exception>? cleanupFault = null) where T : class
    {
        policy.Validate(); ct.ThrowIfCancellationRequested();
        using var localCancellation=CancellationTokenSource.CreateLinkedTokenSource(ct);
        using var cloudCancellation=CancellationTokenSource.CreateLinkedTokenSource(ct);
        var local=AttemptAsync(HandoverRoute.Local,localAttempt,localCancellation.Token);
        Task<HandoverCandidate<T>?>? cloud=null;
        async Task Drain(Task? attempt) {
            if(attempt is null) return;
            try { await attempt; }
            catch(OperationCanceledException) { }
            catch(Exception e) { cleanupFault?.Invoke(e); }
        }
        try {
            var winner=await SelectAsync(local,()=>cloud=AttemptAsync(HandoverRoute.Cloud,cloudAttempt,cloudCancellation.Token),localAffinity,policy,ct);
            ct.ThrowIfCancellationRequested();
            if(winner is null) return null;
            // Cancel before delivery, so losing work cannot retain the local execution slot
            // unnecessarily. An adapter may not write any response outside this callback.
            if(winner.Route==HandoverRoute.Local) cloudCancellation.Cancel(); else localCancellation.Cancel();
            await deliver(winner,ct);
            return winner;
        } finally {
            localCancellation.Cancel(); cloudCancellation.Cancel();
            await Drain(local); await Drain(cloud);
        }
    }

    public bool LocalWithinGrace<T>(HandoverCandidate<T> local, HandoverCandidate<T> cloud,
        HandoverPolicy policy) where T : class {
        if (local.Completed <= cloud.Completed) return true;
        return clock.GetElapsedTime(cloud.Completed, local.Completed) <=
            policy.CloudGrace(clock.GetElapsedTime(cloud.Started, cloud.Completed));
    }

    // Stamp the validated response at completion, not when the race loop happens to observe it.
    public async Task<HandoverCandidate<T>?> AttemptAsync<T>(HandoverRoute route,
        Func<CancellationToken, Task<T?>> attempt, CancellationToken ct, Func<T,long?>? readyTimestamp=null) where T : class {
        ct.ThrowIfCancellationRequested();
        var started = clock.GetTimestamp();
        var value = await attempt(ct);
        ct.ThrowIfCancellationRequested();
        // For streaming adapters, timestamp first validated content at the source,
        // not when an asynchronously scheduled continuation happens to resume.
        return value is null ? null : new(route, value, started, Math.Max(started,readyTimestamp?.Invoke(value)??clock.GetTimestamp()));
    }
}
