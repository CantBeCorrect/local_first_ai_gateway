namespace LocalFirstAiGateway.Scheduling;

// Called under the scheduler lock. Session IDs are opaque and issued by a trusted
// management client; a lease cannot renew past its absolute lifetime.
public sealed class VoiceSessions(TimeProvider clock, TimeSpan followUp, int maxSeconds=180)
{
    private sealed record Session(string Id,string Phase,long Started,long Updated,TimeSpan Duration);
    private readonly Dictionary<string,Session> sessions=new(StringComparer.Ordinal);
    public static bool ValidId(string? value)=>value is {Length:>0 and <=128} && value.All(c=>char.IsAsciiLetterOrDigit(c)||c is '-' or '_' or '.');
    private TimeSpan Left(Session s,long now)=>TimeSpan.FromSeconds(Math.Max(0,Math.Min(maxSeconds-clock.GetElapsedTime(s.Started,now).TotalSeconds,s.Duration.TotalSeconds-clock.GetElapsedTime(s.Updated,now).TotalSeconds)));
    public TimeSpan Remaining(long now)=>sessions.Values.Select(s=>Left(s,now)).DefaultIfEmpty().Max();
    public int ActiveCount(long now)=>sessions.Values.Count(s=>Left(s,now)>TimeSpan.Zero);
    public bool Report(string satellite,string id,string phase) {
        if(!ValidId(satellite)||!ValidId(id)||phase is not ("listening" or "processing" or "responding" or "idle" or "idle_estimated" or "release")) return false;
        if(followUp<=TimeSpan.Zero) return true;
        var now=clock.GetTimestamp();
        sessions.TryGetValue(satellite,out var old);
        if(phase=="release") { if(old?.Id==id) sessions.Remove(satellite); return true; }
        if(phase is "idle" or "idle_estimated") {
            if(old?.Id!=id || old.Phase is "idle" or "idle_estimated") return true;
            // Actual playback/listening transition is stronger than an estimate.
            var confirmed=phase=="idle" && old.Phase=="responding";
            sessions[satellite]=old with {Phase=confirmed?"idle":"idle_estimated",Updated=now,Duration=confirmed?followUp:TimeSpan.FromSeconds(Math.Max(followUp.TotalSeconds,Left(old,now).TotalSeconds))}; return true;
        }
        if(old?.Id!=id) {
            if(sessions.Count>=64 && old is null) {
                var expired=sessions.FirstOrDefault(kv=>Left(kv.Value,now)<=TimeSpan.Zero);
                if(expired.Key is null) return false;
                sessions.Remove(expired.Key);
            }
            sessions[satellite]=new(id,phase,now,now,TimeSpan.FromSeconds(25)); return true;
        }
        if(old.Phase is "idle" or "idle_estimated") return true; // delayed renewal of a completed turn
        // Keep a longer speech estimate if a fresh heartbeat arrives.
        sessions[satellite]=old with {Phase=phase,Updated=now,Duration=TimeSpan.FromSeconds(Math.Max(25,Left(old,now).TotalSeconds))};
        return true;
    }
    public (string Satellite,string Id)? UniqueProcessing() {
        var now=clock.GetTimestamp();
        var matching=sessions.Where(kv=>kv.Value.Phase=="processing" && Left(kv.Value,now)>TimeSpan.Zero).Take(2).ToArray();
        return matching.Length==1?(matching[0].Key,matching[0].Value.Id):null;
    }
    public void Estimate(string satellite,string id,int words) {
        if(!sessions.TryGetValue(satellite,out var old)||old.Id!=id||old.Phase=="idle"||words<=0) return;
        var now=clock.GetTimestamp();
        // Conservative 120 wpm plus preparation; no text is retained.
        var seconds=Math.Max(Left(old,now).TotalSeconds,3+Math.Min(120,words*0.5)+followUp.TotalSeconds);
        sessions[satellite]=old with {Updated=now,Duration=TimeSpan.FromSeconds(seconds)};
    }
}
