using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Power;

// Optional fields preserve compatibility with agents that predate protocol 2.
public sealed record AgentReport(Guid TransitionId, string PreviousState, double TransitionAgeSeconds,
    bool SafeToRestore, bool InhibitionActive, bool OllamaReachable,
    string SafetyState = "legacy", string SafetyReason = "legacy_agent", int ProtocolVersion = 1,
    long ActivityRevision = 0, string? AgentVersion = null, bool ProbedNative = false);
public sealed record AgentDirective(bool KeepAwake, int PollSeconds, int LeaseSeconds, string RestoreAction, bool CheckForUpdate = false, int MinimumProtocol = 1, int MaximumProtocol = 2, bool NativeLlamaEnabled = false);

/// <summary>All operations serialized by the gateway admission lock. WOL is correlation, not proof of cause.</summary>
public sealed class PowerCoordinator(bool configured, TimeProvider? clock = null, Action<string>? log = null)
{
    private readonly TimeProvider time = clock ?? TimeProvider.System;
    private long? lastHeartbeat, wakeAt, ownerAt, idleAt, pendingAt, manualWakeAt, requestedAt;
    private Guid? wakeId, baseline, owner, manualTransition;
    private long manualRevision;
    private int pendingSeconds;
    private AgentReport? report;
    private int? incompatibleProtocol;
    private Guid? incompatibleTransition;
    private long? incompatibleAt;
    public static bool SupportsProtocol(int version) => version is >=1 and <=2;
    public void ObserveIncompatibleProtocol(int version,Guid transition) {
        incompatibleTransition=transition==Guid.Empty?null:transition; incompatibleProtocol=version; incompatibleAt=time.GetTimestamp(); lastHeartbeat=null; Revoke("agent_upgrade_required");
    }
    private bool Incompatible(RuntimeSettings s) => incompatibleAt is long t && Age(t)<=Math.Max(10,s.PowerAgentPollSeconds*3+2);
    private bool disarmed;
    private string? requestedRestore;
    private string lastAction = "none", ownershipReason = "no_wake_intent";
    private string ownershipState = "unclaimed";
    public bool Configured => configured;
    public string OwnershipState => ownershipState;
    public Guid? CurrentWakeId => wakeId;
    public bool AgentOnline(RuntimeSettings s) => configured && Fresh(s);
    private double Age(long timestamp) => time.GetElapsedTime(timestamp).TotalSeconds;
    private bool Fresh(RuntimeSettings s) => lastHeartbeat is long t && Age(t) <= Math.Max(10, s.PowerAgentPollSeconds * 3 + 2);
    public bool Pending => pendingAt is long t && Age(t) < pendingSeconds;
    public double PendingSeconds => Pending ? Math.Max(0, pendingSeconds - Age(pendingAt!.Value)) : 0;
    private void Decision(string state,string reason) {
        if(ownershipState==state && ownershipReason==reason) return;
        ownershipState=state; ownershipReason=reason;
        log?.Invoke($"Wake ownership {state}: {reason}; wake={wakeId}; transition={report?.TransitionId}");
    }
    private void Revoke(string reason) { owner=null; ownerAt=null; wakeAt=null; disarmed=true; CancelManualRestore(); Decision("revoked",reason); }
    // Caller has observed an unavailable upstream and is about to send WOL. A fresh heartbeat
    // is not proof the PC is still awake. Require a *new* transition, not just a fresh report.
    public void NoteWake(RuntimeSettings s) {
        if(!configured || !s.PowerManagementEnabled || Pending || (manualWakeAt is long t && Age(t)<=s.PowerWakeClaimSeconds)) return;
        if(wakeAt is long w && Age(w)<=s.PowerWakeClaimSeconds) return;
        wakeId=Guid.NewGuid(); baseline=report?.TransitionId; wakeAt=time.GetTimestamp(); owner=null; ownerAt=null;
        disarmed=false; idleAt=null; lastAction="none"; CancelManualRestore();
        log?.Invoke($"New automatic wake intent {wakeId}; baseline transition={baseline}");
        Decision("pending","wake_packet_intent");
    }
    public void Disable() => Revoke("power_management_disabled");
    public void WakeSendFailed() { if(wakeAt is not null || owner is not null) Revoke("wake_send_failed"); }
    private bool RequestPending => requestedAt is long requested && Age(requested)<=15;
    public void CancelManualRestore() { requestedRestore=null; requestedAt=null; manualTransition=null; }
    public void NoteManualWake() { Revoke("manual_wake"); manualWakeAt=time.GetTimestamp(); }
    public void ObserveWork(bool busy) { if(busy) { idleAt=null; CancelManualRestore(); } else idleAt ??=time.GetTimestamp(); }
    private static bool Temporary(AgentReport r) => r.ProtocolVersion>=2 && r.SafetyState=="settling" && !r.SafeToRestore;
    private static bool Safe(AgentReport r) => r.SafeToRestore && (r.ProtocolVersion<2 || r.SafetyState=="safe");
    public AgentDirective Heartbeat(RuntimeSettings s, AgentReport r, bool busy, bool delayAutomatic=false) {
        if(r.TransitionId==Guid.Empty || r.PreviousState is not ("unknown" or "sleep" or "shutdown") ||
            !double.IsFinite(r.TransitionAgeSeconds) || r.TransitionAgeSeconds<0 || r.TransitionAgeSeconds>604800 ||
            !SupportsProtocol(r.ProtocolVersion) || (r.AgentVersion is not null && !Operations.ValidRelease(r.AgentVersion)) || r.ActivityRevision<0 || r.SafetyState is not ("legacy" or "safe" or "settling" or "unsafe") ||
            (r.ProtocolVersion==2 && (r.SafetyState=="legacy" || r.SafeToRestore!=(r.SafetyState=="safe"))) ||
            r.SafetyReason is null || r.SafetyReason.Length>80 || r.SafetyReason.Any(c=>!char.IsAsciiLetterOrDigit(c)&&c!='_'))
            throw new SettingsException("Invalid agent report.");
        incompatibleProtocol=null; incompatibleAt=null; lastHeartbeat=time.GetTimestamp(); report=r; ObserveWork(busy);
        if(!s.PowerManagementEnabled) { if(owner is not null || wakeAt is not null || !disarmed) Disable(); }
        if(owner is Guid existing && existing!=r.TransitionId) Revoke("transition_changed");
        if(wakeAt is long w && !disarmed && owner is null) {
            if(Age(w)>s.PowerWakeClaimSeconds) Revoke("wake_claim_expired");
            else if(r.TransitionId==baseline) Decision("pending","waiting_for_new_transition");
            else if(r.PreviousState=="unknown") Revoke("unknown_transition");
            else if(r.TransitionAgeSeconds>Age(w)+2) Revoke("transition_predates_wake");
            else {
                owner=r.TransitionId; ownerAt=time.GetTimestamp(); wakeAt=null;
                Decision("claimed",Temporary(r)?"resume_settling":"matched_new_transition");
            }
        }
        if(owner==r.TransitionId) {
            if(Safe(r)) Decision("claimed","agent_safe");
            else if(Temporary(r) && ownerAt is long acquired && Age(acquired)<=30) Decision("claimed","resume_settling");
            else Revoke(Temporary(r)?"resume_grace_expired":"agent_"+r.SafetyReason);
        }
        if(requestedRestore?.StartsWith("manual_",StringComparison.Ordinal)==true &&
            (manualTransition!=r.TransitionId || manualRevision!=r.ActivityRevision)) CancelManualRestore();
        return new(configured && (s.PowerManagementEnabled || requestedRestore is not null) && busy && !Pending,
            s.PowerAgentPollSeconds,s.PowerLeaseSeconds,Candidate(s,busy,delayAutomatic), NativeLlamaEnabled:s.NativeLlamaEnabled);
    }
    private string Candidate(RuntimeSettings s,bool busy,bool delayAutomatic=false) {
        if(requestedRestore is string manual && manual.StartsWith("manual_",StringComparison.Ordinal) &&
            RequestPending && ManualSafetyReason(s,busy)=="eligible" &&
            report is not null && report.TransitionId==manualTransition && report.ActivityRevision==manualRevision) return manual;
        var eligible=EligibleAction(s,busy);
        if(eligible=="none") return "none";
        if(requestedRestore==eligible && RequestPending) return eligible;
        if(delayAutomatic) return "none";
        if(idleAt is not long idle || ownerAt is not long acquired || Age(idle)<s.PowerIdleSeconds || Age(acquired)<s.PowerMinimumAwakeSeconds) return "none";
        return eligible;
    }
    public bool RequestRestore(RuntimeSettings s,string action,bool busy) {
        if(RequestPending || EligibleAction(s,busy)!=action || action=="none") return false;
        requestedRestore=action; requestedAt=time.GetTimestamp(); return true;
    }
    // Reject overlapping commands without blocking the agent from completing the first.
    public string ManualBlockReason(RuntimeSettings s,bool busy) =>
        RequestPending ? "transition_pending" : ManualSafetyReason(s,busy);
    private string ManualSafetyReason(RuntimeSettings s,bool busy) {
        if(!configured) return "agent_not_configured";
        if(Pending) return "transition_pending";
        if(busy) return "gateway_busy_or_maintenance";
        if(Incompatible(s)) return "agent_upgrade_required";
        if(!Fresh(s)) return "agent_offline";
        if(report is null || report.ProtocolVersion<2) return "agent_upgrade_required";
        if(report.SafetyState=="settling" || report.SafetyReason=="suspended") return "resume_settling";
        if(report.SafetyReason=="session_query_failed") return "session_state_unknown";
        return "eligible";
    }
    public bool RequestManual(RuntimeSettings s,string action,bool busy) {
        if(action is not ("sleep" or "shutdown") || ManualBlockReason(s,busy)!="eligible" || report is null) return false;
        requestedRestore="manual_"+action; requestedAt=time.GetTimestamp(); manualTransition=report.TransitionId; manualRevision=report.ActivityRevision; return true;
    }
    private string EligibleAction(RuntimeSettings s,bool busy) {
        if(!configured || !s.PowerManagementEnabled || busy || Pending || !Fresh(s) || disarmed || owner is null || report is null || report.TransitionId!=owner || !Safe(report)) return "none";
        return (s.PowerRestorePolicy,report.PreviousState) switch {
            ("restore_sleep_only" or "restore_previous","sleep")=>"sleep", ("restore_previous","shutdown")=>"shutdown", _=>"none"};
    }
    public string Authorize(RuntimeSettings s,AgentReport r,bool busy,bool delayAutomatic=false) {
        var action=Heartbeat(s,r,busy,delayAutomatic).RestoreAction;
        if(action=="none") return action;
        pendingAt=time.GetTimestamp(); pendingSeconds=s.PowerTransitionSeconds;
        Revoke("action_authorized"); manualWakeAt=null; lastAction=action; log?.Invoke($"Power action authorized: {action}"); return action;
    }
    public string RestoreBlockReason(RuntimeSettings s,bool busy,bool delayAutomatic=false) {
        if(!configured) return "agent_not_configured";
        if(RequestPending) return "transition_pending";
        if(!s.PowerManagementEnabled) return "power_management_disabled";
        if(Pending) return "transition_pending";
        if(Incompatible(s)) return "agent_upgrade_required";
        if(!Fresh(s)) return "agent_offline";
        if(busy) return "gateway_busy_or_maintenance";
        if(disarmed) return ownershipReason;
        if(owner is null) return wakeAt is not null ? ownershipReason : "no_claimed_wake";
        if(report is null || !Safe(report) || report.TransitionId!=owner) return ownershipReason;
        if(EligibleAction(s,busy)=="none") return "policy_disallows_restore";
        return delayAutomatic && Candidate(s,busy)!="none" && Candidate(s,busy,true)=="none" ? "waiting_for_windows_update" : Candidate(s,busy,delayAutomatic)=="none" ? "waiting_for_idle_or_minimum_awake" : "eligible";
    }
    public object Status(RuntimeSettings s,bool busy=false,bool delayAutomatic=false)=>new {
        restoreBlockReason=RestoreBlockReason(s,busy,delayAutomatic), restoreEligibleAction=RequestPending ? "none" : EligibleAction(s,busy),
        restoreCountdownSeconds=!delayAutomatic && !RequestPending && EligibleAction(s,busy)!="none" && idleAt is long idle && ownerAt is long acquired ? (double?)Math.Round(Math.Max(0,Math.Max(s.PowerIdleSeconds-Age(idle),s.PowerMinimumAwakeSeconds-Age(acquired))),1):null,
        manualRestoreRequested=RequestPending,
        manualPowerBlockReason=ManualBlockReason(s,busy), ownershipState, ownershipReason, wakeId, transitionId=Fresh(s)?report?.TransitionId:null,
        agentSafetyState=Fresh(s)?report?.SafetyState:null, agentSafetyReason=Fresh(s)?report?.SafetyReason:null,
        agentRawSafeToRestore=Fresh(s)?report?.SafeToRestore:null, agentProtocolVersion=Incompatible(s)?incompatibleProtocol:Fresh(s)?report?.ProtocolVersion:null,
        agentVersion=Fresh(s)?report?.AgentVersion:null, agentIncompatibleTransitionId=Incompatible(s)?incompatibleTransition:null, agentProtocolCompatibility=Incompatible(s)?"incompatible":Fresh(s)?"compatible":"unknown",
        agentConfigured=configured, agentOnline=configured&&Fresh(s), agentLastSeenSeconds=lastHeartbeat is long t?(double?)Math.Round(Age(t),1):null,
        previousState=Fresh(s)?report?.PreviousState??"unknown":"unknown", wakeClaimed=owner is not null&&!disarmed&&Fresh(s),
        safeToRestore=Fresh(s)&&owner is not null&&report is not null&&report.TransitionId==owner&&Safe(report)&&!disarmed,
        inhibitionActive=Fresh(s)&&report?.InhibitionActive==true, agentOllamaReachable=Fresh(s)&&report?.ProbedNative==s.NativeLlamaEnabled&&report.OllamaReachable,
        transitionPending=Pending,lastAction,idleSeconds=idleAt is long i?(double?)Math.Round(Age(i),1):null
    };
}
