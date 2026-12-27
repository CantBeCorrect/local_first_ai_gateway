namespace LocalFirstAiGateway.Scheduling;

public sealed record VoiceReportOutcome(bool Accepted, bool Deduplicated, bool TriggerPreparation, bool CancelPreparation);
public sealed record ActiveVoiceSession(string Satellite, string Id, string Phase, string? RunId, string? Profile, string? GroupKey);

// Called under the scheduler lock. Session IDs are opaque and issued by a trusted
// management client; a lease cannot renew past its absolute lifetime.
public sealed class VoiceSessions(TimeProvider clock, TimeSpan followUp, int maxSeconds=180)
{
    private sealed record Session(string Id,string Phase,long Started,long Updated,TimeSpan Duration,long? LastSequence=null,string? RunId=null,string? Profile=null,string? GroupKey=null);
    private readonly Dictionary<string,Session> sessions=new(StringComparer.Ordinal);
    public static bool ValidId(string? value)=>value is {Length:>0 and <=128} && value.All(c=>char.IsAsciiLetterOrDigit(c)||c is '-' or '_' or '.');
    private TimeSpan Left(Session s,long now)=>TimeSpan.FromSeconds(Math.Max(0,Math.Min(maxSeconds-clock.GetElapsedTime(s.Started,now).TotalSeconds,s.Duration.TotalSeconds-clock.GetElapsedTime(s.Updated,now).TotalSeconds)));
    // HoldRemaining only applies when playback hold is explicitly enabled (followUp > 0).
    public TimeSpan Remaining(long now)=>followUp<=TimeSpan.Zero?TimeSpan.Zero:sessions.Values.Select(s=>Left(s,now)).DefaultIfEmpty().Max();
    public int ActiveCount(long now)=>sessions.Values.Count(s=>Left(s,now)>TimeSpan.Zero);
    public int ActiveListeningCount(long now)=>sessions.Values.Count(s=>s.Phase is "listening" or "wake_detected" && Left(s,now)>TimeSpan.Zero);
    private bool HasActiveVoiceDemand(long now)=>
        sessions.Values.Any(s=>s.Phase is "wake_detected" or "listening" or "processing" or "responding" && Left(s,now)>TimeSpan.Zero)
        || Remaining(now)>TimeSpan.Zero;
    public bool Report(string satellite,string id,string phase)=>ReportDetailed(satellite,id,phase).Accepted;
    public VoiceReportOutcome ReportDetailed(string satellite,string id,string phase,long? sequence=null,string? runId=null,string? profile=null,string? groupKey=null,string? arbitrationOutcome=null) {
        if(!ValidId(satellite)||!ValidId(id)||phase is not ("wake_detected" or "listening" or "processing" or "responding" or "idle" or "idle_estimated" or "release" or "rejected" or "expired" or "cancelled" or "error"))
            return new(false,false,false,false);
        var now=clock.GetTimestamp();
        sessions.TryGetValue(satellite,out var old);
        if(old?.Id==id && sequence is long seq && old.LastSequence is long prev && seq<=prev)
            return new(true,true,false,false);
        if(phase=="release" || arbitrationOutcome is "rejected" or "expired" || phase is "rejected" or "expired" or "cancelled" or "error") {
            if(old?.Id==id) {
                if(phase=="release") sessions.Remove(satellite);
                else sessions[satellite]=old with {Phase=phase,Updated=now,Duration=TimeSpan.Zero,LastSequence=sequence??old.LastSequence,RunId=runId??old.RunId,Profile=profile??old.Profile,GroupKey=groupKey??old.GroupKey};
            }
            return new(true,false,false,!HasActiveVoiceDemand(now));
        }
        if(phase is "idle" or "idle_estimated") {
            if(old?.Id!=id || old.Phase is "idle" or "idle_estimated") return new(true,false,false,false);
            // Actual playback/listening transition is stronger than an estimate.
            var confirmed=phase=="idle" && old.Phase=="responding";
            var holdDuration=followUp<=TimeSpan.Zero
                ? TimeSpan.Zero
                : (confirmed ? followUp : TimeSpan.FromSeconds(Math.Max(followUp.TotalSeconds,Left(old,now).TotalSeconds)));
            sessions[satellite]=old with {Phase=confirmed?"idle":"idle_estimated",Updated=now,Duration=holdDuration,LastSequence=sequence??old.LastSequence,RunId=runId??old.RunId,Profile=profile??old.Profile,GroupKey=groupKey??old.GroupKey};
            return new(true,false,false,!HasActiveVoiceDemand(now));
        }
        if(old?.Id!=id) {
            if(sessions.Count>=64 && old is null) {
                var expired=sessions.FirstOrDefault(kv=>Left(kv.Value,now)<=TimeSpan.Zero);
                if(expired.Key is null) return new(false,false,false,false);
                sessions.Remove(expired.Key);
            }
            sessions[satellite]=new(id,phase,now,now,TimeSpan.FromSeconds(25),sequence,runId,profile,groupKey);
            return new(true,false,phase is "listening" or "wake_detected",false);
        }
        if(old.Phase is "idle" or "idle_estimated" or "rejected" or "expired" or "cancelled" or "error")
            return new(true,false,false,false); // delayed renewal of a completed/terminal turn
        // Keep a longer speech estimate if a fresh heartbeat arrives; never re-trigger wake on heartbeat.
        bool triggerPrep=old.Phase=="wake_detected" && phase=="listening";
        sessions[satellite]=old with {Phase=phase,Updated=now,Duration=TimeSpan.FromSeconds(Math.Max(25,Left(old,now).TotalSeconds)),LastSequence=sequence??old.LastSequence,RunId=runId??old.RunId,Profile=profile??old.Profile,GroupKey=groupKey??old.GroupKey};
        return new(true,false,triggerPrep,false);
    }
    public (string Satellite,string Id)? UniqueProcessing() {
        var now=clock.GetTimestamp();
        var matching=sessions.Where(kv=>kv.Value.Phase=="processing" && Left(kv.Value,now)>TimeSpan.Zero).Take(2).ToArray();
        return matching.Length==1?(matching[0].Key,matching[0].Value.Id):null;
    }
    public ActiveVoiceSession? ActiveForSatellite(string satellite) {
        if (!sessions.TryGetValue(satellite, out var s) || Left(s, clock.GetTimestamp()) <= TimeSpan.Zero
            || s.Phase is not ("processing" or "listening" or "wake_detected" or "responding")) return null;
        return new(satellite, s.Id, s.Phase, s.RunId, s.Profile, s.GroupKey);
    }
    public ActiveVoiceSession? UniqueActiveForCorrelation() {
        var now=clock.GetTimestamp();
        var processing=sessions.Where(kv=>kv.Value.Phase=="processing" && Left(kv.Value,now)>TimeSpan.Zero).Take(2).ToArray();
        if(processing.Length==1) {
            var s=processing[0].Value;
            return new(processing[0].Key,s.Id,s.Phase,s.RunId,s.Profile,s.GroupKey);
        }
        if(processing.Length>1) return null;
        var listening=sessions.Where(kv=>kv.Value.Phase=="listening" && Left(kv.Value,now)>TimeSpan.Zero).Take(2).ToArray();
        if(listening.Length==1) {
            var s=listening[0].Value;
            return new(listening[0].Key,s.Id,s.Phase,s.RunId,s.Profile,s.GroupKey);
        }
        return null;
    }
    public void Estimate(string satellite,string id,int words) {
        if(!sessions.TryGetValue(satellite,out var old)||old.Id!=id||old.Phase is "idle" or "idle_estimated" or "rejected" or "expired" or "cancelled" or "error"||words<=0) return;
        if(followUp<=TimeSpan.Zero) return;
        var now=clock.GetTimestamp();
        // Conservative 120 wpm plus preparation; no text is retained.
        var seconds=Math.Max(Left(old,now).TotalSeconds,3+Math.Min(120,words*0.5)+followUp.TotalSeconds);
        sessions[satellite]=old with {Updated=now,Duration=TimeSpan.FromSeconds(seconds)};
    }
}
