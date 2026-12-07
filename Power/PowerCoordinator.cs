using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Power;

public sealed record AgentReport(Guid TransitionId, string PreviousState, double TransitionAgeSeconds,
    bool SafeToRestore, bool InhibitionActive, bool OllamaReachable);
public sealed record AgentDirective(bool KeepAwake, int PollSeconds, int LeaseSeconds, string RestoreAction);

/// <summary>One desktop; all callers serialize access using the gateway admission lock.
/// A wake packet is not proof of cause. Only a recent observed transition can claim a wake intent.</summary>
public sealed class PowerCoordinator(bool configured, TimeProvider? clock = null)
{
    private readonly TimeProvider time = clock ?? TimeProvider.System;
    private long? lastHeartbeat, wakeAt, ownerAt, idleAt, pendingAt;
    private int pendingSeconds;
    private AgentReport? report;
    private Guid? owner;
    private bool disarmed;
    private long? manualWakeAt;
    private string? requestedRestore;
    private long? requestedAt;
    private string lastAction = "none";
    public bool Configured => configured;
    private double Age(long timestamp) => time.GetElapsedTime(timestamp).TotalSeconds;
    private bool Fresh(RuntimeSettings s) => lastHeartbeat is long t && Age(t) <= Math.Max(10, s.PowerAgentPollSeconds * 3 + 2);
    public bool Pending => pendingAt is long t && Age(t) < pendingSeconds;
    public double PendingSeconds => Pending ? Math.Max(0, pendingSeconds - Age(pendingAt!.Value)) : 0;

    public void NoteWake(RuntimeSettings s)
    {
        if (!configured || !s.PowerManagementEnabled || Fresh(s) || Pending || (manualWakeAt is long t && Age(t)<=s.PowerWakeClaimSeconds)) return;
        if (wakeAt is null || Age(wakeAt.Value) > s.PowerWakeClaimSeconds) {
            wakeAt = time.GetTimestamp(); owner = null; ownerAt = null; disarmed = false;
            idleAt = null; lastAction = "none";
        }
    }

    public void Disable() { owner = null; ownerAt = null; wakeAt = null; disarmed = true; requestedRestore=null; requestedAt=null; }

    public void CancelManualRestore() { requestedRestore=null; requestedAt=null; }

    public void NoteManualWake() { Disable(); manualWakeAt=time.GetTimestamp(); }

    public void ObserveWork(bool busy)
    {
        if (busy) { idleAt = null; requestedRestore=null; requestedAt=null; }
        else idleAt ??= time.GetTimestamp();
    }

    public AgentDirective Heartbeat(RuntimeSettings s, AgentReport r, bool busy)
    {
        if (r.TransitionId == Guid.Empty || r.PreviousState is not ("unknown" or "sleep" or "shutdown") ||
            !double.IsFinite(r.TransitionAgeSeconds) || r.TransitionAgeSeconds < 0 || r.TransitionAgeSeconds > 604800)
            throw new SettingsException("Invalid agent report.");
        lastHeartbeat = time.GetTimestamp(); report = r;
        ObserveWork(busy);
        if (!s.PowerManagementEnabled) { owner = null; wakeAt = null; disarmed = true; }
        if (owner is Guid existing && existing != r.TransitionId) { owner = null; ownerAt = null; disarmed = true; }
        if (owner is null && !disarmed && wakeAt is long w) {
            // The first heartbeat consumes the intent even if the transition is unknown/too old.
            // A later unrelated reboot must never inherit an old wake request.
            if (Age(w) <= s.PowerWakeClaimSeconds && r.PreviousState != "unknown" && r.TransitionAgeSeconds <= Age(w) + 2) {
                owner = r.TransitionId; ownerAt = time.GetTimestamp();
            } else disarmed = true;
            wakeAt = null;
        }
        if (owner == r.TransitionId && !r.SafeToRestore) disarmed = true;
        return new(configured && s.PowerManagementEnabled && busy && !Pending, s.PowerAgentPollSeconds,
            s.PowerLeaseSeconds, Candidate(s, busy));
    }

    private string Candidate(RuntimeSettings s, bool busy)
    {
        var eligible=EligibleAction(s,busy);
        if(eligible=="none") return "none";
        if(requestedRestore==eligible && requestedAt is long requested && Age(requested)<=15) return eligible;
        if(idleAt is not long idle || ownerAt is not long acquired || Age(idle)<s.PowerIdleSeconds || Age(acquired)<s.PowerMinimumAwakeSeconds) return "none";
        return eligible;
    }
    // Manual restore only expedites a currently owned, locally safe, policy-permitted transition.
    public bool RequestRestore(RuntimeSettings s,string action,bool busy) {
        if(EligibleAction(s,busy)!=action || action=="none") return false;
        requestedRestore=action; requestedAt=time.GetTimestamp(); return true;
    }
    private string EligibleAction(RuntimeSettings s,bool busy) {
        if (!configured || !s.PowerManagementEnabled || busy || Pending || !Fresh(s) || disarmed ||
            owner is null || report is null || report.TransitionId != owner || !report.SafeToRestore) return "none";
        return (s.PowerRestorePolicy, report.PreviousState) switch {
            ("restore_sleep_only" or "restore_previous", "sleep") => "sleep",
            ("restore_previous", "shutdown") => "shutdown",
            _ => "none"
        };
    }

    public string Authorize(RuntimeSettings s, AgentReport r, bool busy)
    {
        var action = Heartbeat(s, r, busy).RestoreAction;
        if (action == "none") return action;
        // Caller holds the same admission lock used by new inference requests.
        pendingAt = time.GetTimestamp(); pendingSeconds = s.PowerTransitionSeconds;
        owner = null; ownerAt = null; wakeAt = null; disarmed = true; requestedRestore=null; requestedAt=null; lastAction = action;
        return action;
    }

    private string RestoreBlockReason(RuntimeSettings s,bool busy) {
        if(!configured) return "agent_not_configured";
        if(!s.PowerManagementEnabled) return "power_management_disabled";
        if(Pending) return "transition_pending";
        if(!Fresh(s)) return "agent_offline";
        if(busy) return "gateway_busy_or_maintenance";
        if(disarmed) return "ownership_revoked_or_unclaimed";
        if(owner is null) return "no_claimed_wake";
        if(report?.SafeToRestore!=true || report.TransitionId!=owner) return "agent_reports_unsafe";
        if(EligibleAction(s,busy)=="none") return "policy_disallows_restore";
        return Candidate(s,busy)=="none" ? "waiting_for_idle_or_minimum_awake" : "eligible";
    }
    public object Status(RuntimeSettings s,bool busy=false) => new {
        restoreBlockReason=RestoreBlockReason(s,busy),
        restoreEligibleAction=EligibleAction(s,busy),
        restoreCountdownSeconds=Candidate(s,busy)!="none" ? (double?)0 : EligibleAction(s,busy)!="none" && idleAt is long idle && ownerAt is long acquired ? (double?)Math.Round(Math.Max(0,Math.Max(s.PowerIdleSeconds-Age(idle),s.PowerMinimumAwakeSeconds-Age(acquired))),1) : null,
        manualRestoreRequested=requestedAt is long requested && Age(requested)<=15,
        agentConfigured = configured, agentOnline = configured && Fresh(s),
        agentLastSeenSeconds = lastHeartbeat is long t ? (double?)Math.Round(Age(t), 1) : null,
        previousState = Fresh(s) ? report?.PreviousState ?? "unknown" : "unknown",
        wakeClaimed = owner is not null && !disarmed && Fresh(s),
        safeToRestore = Fresh(s) && owner is not null && report?.TransitionId == owner && report.SafeToRestore && !disarmed,
        inhibitionActive = Fresh(s) && report?.InhibitionActive == true,
        agentOllamaReachable = Fresh(s) && report?.OllamaReachable == true,
        transitionPending = Pending, lastAction, idleSeconds = idleAt is long i ? (double?)Math.Round(Age(i), 1) : null
    };
}
