using System.Text;
using System.Text.Json;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Deferred;

public sealed record DeferredSubmission(string? Prompt, string? System = null, int? WaitSeconds = null, int DelaySeconds = 0, Guid? Id = null, string? Policy = null, bool AllowCloud = false, bool? WakeAtDeadline = null, int? LocalGraceSeconds = null, int? HardWaitSeconds = null, DeferredMessage[]? Messages = null);
public sealed record DeferredMessage(string Role,string Content);
public sealed record DeferredJob(Guid Id, string Model, string? Prompt, string? System, string State,
    DateTimeOffset CreatedAt, DateTimeOffset NotBefore, DateTimeOffset Deadline, DateTimeOffset ExpiresAt,
    DateTimeOffset? StartedAt = null, DateTimeOffset? FinishedAt = null, string? Result = null, string? Error = null, int Preemptions = 0,
    string? Policy = null, bool AllowCloud = false, bool? WakeAtDeadline = null, DateTimeOffset? CloudEligibleAt = null,
    bool LocalActive = false, bool CloudActive = false, bool LocalDone = false, bool CloudDone = false,
    DateTimeOffset? CloudRetryAt = null, string? Winner = null, string? CloudProfile = null, DeferredMessage[]? Messages = null, string? FinishReason = null) {
    [System.Text.Json.Serialization.JsonIgnore] public string EffectiveCloudProfile => CloudProfile??"background";
}

// All methods are called under the gateway admission lock. Save before dispatch; never replay interrupted work.
public sealed class DeferredStore
{
    private const int MaxFileBytes = 64 * 1024 * 1024;
    public const int MaxResultBytes = 256 * 1024;
    private readonly string path;
    private readonly ILogger log;
    private readonly TimeProvider clock;
    private List<DeferredJob> jobs = [];
    public bool Healthy { get; private set; } = true;
    public DeferredStore(string path, ILogger log, TimeProvider? clock = null)
    {
        this.path = path; this.log = log; this.clock = clock??TimeProvider.System;
        try {
            if (!File.Exists(path)) return;
            if (new FileInfo(path).Length > MaxFileBytes) throw new IOException("Deferred file too large.");
            jobs = JsonSerializer.Deserialize<List<DeferredJob>>(File.ReadAllBytes(path), SettingsStore.Json) ?? throw new JsonException();
            if (jobs.Count > 128 || jobs.Any(j => j is null || j.Id == Guid.Empty || string.IsNullOrWhiteSpace(j.Model) || j.Model.Length>256 ||
                j.State is not ("waiting" or "running" or "completed" or "failed" or "cancelled" or "expired" or "interrupted") ||
                (j.CloudProfile is not (null or "eventually")) || (j.Policy is null && (j.CloudProfile is not null || j.Messages is not null)) || (j.Messages is not null && !ValidMessages(j.Messages)) ||
                (j.Policy is not (null or "eventually")) || (j.Policy is null && (j.AllowCloud || j.CloudEligibleAt is not null || j.CloudActive || j.CloudDone || j.CloudRetryAt is not null || j.Winner=="cloud")) ||
                (j.Policy=="eventually" && (j.CloudEligibleAt is not DateTimeOffset eligible || eligible<=j.Deadline || eligible>=j.ExpiresAt || j.WakeAtDeadline is null)) ||
                (!j.AllowCloud && (j.CloudActive || j.CloudDone || j.CloudRetryAt is not null || j.Winner=="cloud")) ||
                (j.Policy=="eventually" && j.State=="running" && !j.LocalActive && !j.CloudActive) ||
                (j.State!="running" && (j.LocalActive || j.CloudActive)) || (j.CloudActive && (!j.AllowCloud || j.CloudDone)) || (j.LocalActive && j.LocalDone) ||
                (j.FinishReason is not (null or "stop" or "length" or "content_filter")) || (j.FinishReason is not null && j.State!="completed") ||
                (j.Winner is not (null or "local" or "cloud")) || (j.Winner is not null && j.State!="completed") ||
                j.Preemptions<0 || j.Preemptions>10000 || j.NotBefore<j.CreatedAt || j.Deadline<=j.NotBefore || j.ExpiresAt<j.Deadline ||
                (j.State is "waiting" or "running" ? (j.Messages is null ? string.IsNullOrWhiteSpace(j.Prompt) : j.Prompt is not null || j.System is not null) || j.FinishedAt is not null : j.FinishedAt is null || j.Prompt is not null || j.System is not null || j.Messages is not null) ||
                (j.Prompt is not null && Encoding.UTF8.GetByteCount(j.Prompt)>32768) ||
                (j.System is not null && Encoding.UTF8.GetByteCount(j.System)>8192) ||
                (j.Result is not null && (j.State!="completed" || Encoding.UTF8.GetByteCount(j.Result)>65536))) || jobs.Select(j=>j.Id).Distinct().Count()!=jobs.Count)
                throw new JsonException();
            if (jobs.Any(j=>j.State=="running")) Save(jobs.Select(j=>j.State=="running" ? Terminal(j,"interrupted",null,"restart") : j).ToList());
        } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException or SettingsException) { Healthy=false; jobs=[]; log.LogWarning("Deferred store unavailable ({Type}); no jobs will execute",ex.GetType().Name); }
    }
    private void Save(List<DeferredJob> next)
    {
        if (!Healthy) throw new SettingsException("Deferred job storage unavailable.");
        string? temp=null;
        try {
            var bytes=JsonSerializer.SerializeToUtf8Bytes(next,SettingsStore.Json);
            if(bytes.Length>MaxFileBytes) throw new IOException("Deferred file too large.");
            var dir=Path.GetDirectoryName(Path.GetFullPath(path))!; Directory.CreateDirectory(dir);
            temp=Path.Combine(dir,".deferred-"+Guid.NewGuid().ToString("N"));
            var options=new FileStreamOptions { Mode=FileMode.CreateNew, Access=FileAccess.Write, Share=FileShare.None };
            if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead | UnixFileMode.UserWrite;
            using(var file=new FileStream(temp,options)) { file.Write(bytes); file.Flush(true); }
            File.Move(temp,path,true); jobs=next;
        } catch(Exception ex) when(ex is IOException or UnauthorizedAccessException) { Healthy=false; log.LogWarning("Deferred store write failed ({Type}); execution disabled",ex.GetType().Name); throw new SettingsException("Deferred job storage unavailable."); }
        finally { if(temp is not null) try { File.Delete(temp); } catch(IOException) {} catch(UnauthorizedAccessException) {} }
    }
    private DeferredJob Terminal(DeferredJob j,string state,string? result,string? error) => j with { State=state, Prompt=null, System=null, Messages=null, Result=result, Error=error, FinishedAt=clock.GetUtcNow(), LocalActive=false, CloudActive=false };
    private void Replace(DeferredJob j) => Save(jobs.Select(x=>x.Id==j.Id ? j : x).ToList());
    public bool HasPending => jobs.Any(Pending);
    public bool HasPendingModel(string model) => !Healthy || jobs.Any(j=>(j.State is "waiting" or "running") && ModelLibrary.Canonical(j.Model).Equals(ModelLibrary.Canonical(model),StringComparison.OrdinalIgnoreCase));
    public DeferredJob? Find(Guid id) => jobs.FirstOrDefault(j=>j.Id==id);
    public static bool ValidMessages(DeferredMessage[] messages) => messages.Length is >0 and <=128 && messages.All(m=>m is not null && m.Role is ("system" or "user" or "assistant") && m.Content is not null) && messages.Last().Role=="user" && messages.Sum(m=>(long)Encoding.UTF8.GetByteCount(m.Content))<=32768;
    public DeferredJob Submit(RuntimeSettings s, DeferredSubmission request)
    {
        if (!Healthy || !s.DeferredEnabled || !s.InferenceEnabled || string.IsNullOrWhiteSpace(s.LocalModel)) throw new SettingsException("Deferred jobs are disabled or unavailable.");
        var policy=request.Policy??"eventually";
        var profile=s.Profiles["eventually"];
        var wait=request.WaitSeconds ?? (policy=="eventually" && profile.EventuallyPassiveSeconds>0?profile.EventuallyPassiveSeconds:s.DeferredDefaultWaitSeconds);
        if((request.Messages is null ? string.IsNullOrWhiteSpace(request.Prompt) || Encoding.UTF8.GetByteCount(request.Prompt)>32768 : policy!="eventually" || request.Prompt is not null || request.System is not null || !ValidMessages(request.Messages)) || (request.System is not null && Encoding.UTF8.GetByteCount(request.System)>8192) || wait<1 || wait>604800 || request.DelaySeconds<0 || request.DelaySeconds>=wait || request.Id==Guid.Empty) throw new SettingsException("Invalid deferred submission.");
        if(request.Id is Guid id && Find(id) is not null) throw new SettingsException("Job ID already exists; query its status instead.");
        Sweep(s);
        if(jobs.Count>=s.DeferredCapacity) throw new SettingsException("Deferred storage full; delete completed jobs or wait for retention.");
        var now=clock.GetUtcNow(); var deadline=now.AddSeconds(wait);
        if(policy is not ("legacy" or "eventually") || policy=="legacy" && (request.AllowCloud || request.WakeAtDeadline is not null || request.LocalGraceSeconds is not null || request.HardWaitSeconds is not null))
            throw new SettingsException("Explicit eventually policy required for deadline overrides or cloud consent.");
        var job=new DeferredJob(request.Id ?? Guid.NewGuid(),s.LocalModel,request.Prompt,request.System,"waiting",now,now.AddSeconds(request.DelaySeconds),deadline,deadline.AddSeconds(s.DeferredWakeAtDeadline ? s.DeferredDeadlineGraceSeconds : 0));
        if(policy=="eventually") {
            var grace=request.LocalGraceSeconds??(profile.EventuallyGraceSeconds>0?profile.EventuallyGraceSeconds:s.DeferredDeadlineGraceSeconds);
            if(grace<1 || grace>3600) throw new SettingsException("Invalid local grace period.");
            var hard=request.HardWaitSeconds??(wait+grace+(profile.EventuallyCompletionSeconds>0?profile.EventuallyCompletionSeconds:s.DeferredExecutionTimeoutSeconds));
            if(hard<=wait+grace || hard>612000) throw new SettingsException("Hard deadline must follow local grace.");
            if(request.AllowCloud && (request.Policy!="eventually" || !profile.AllowCloud)) throw new SettingsException("Cloud execution requires explicit Eventually consent and profile permission.");
            job=job with {Policy="eventually",CloudProfile="eventually",Messages=request.Messages?.ToArray(),AllowCloud=request.AllowCloud,WakeAtDeadline=request.WakeAtDeadline??(profile.EventuallyWake=="inherit"?s.DeferredWakeAtDeadline:profile.EventuallyWake=="enabled"),
                CloudEligibleAt=deadline.AddSeconds(grace),ExpiresAt=now.AddSeconds(hard)};
        }
        Save([..jobs,job]); return job;
    }
    public void Sweep(RuntimeSettings s)
    {
        if(!Healthy) return;
        var now=clock.GetUtcNow();
        var next=jobs.Where(j=>j.FinishedAt is not DateTimeOffset t || now-t<TimeSpan.FromHours(s.DeferredRetentionHours)).Select(j=>(j.State is "waiting" or "running") && now>=j.ExpiresAt ? Terminal(j,"expired",null,"deadline_expired") : j).ToList();
        if(!jobs.SequenceEqual(next)) Save(next);
    }
    public TimeSpan NextCheckDelay(RuntimeSettings s) {
        var now=clock.GetUtcNow(); var next=now.AddSeconds(s.DeferredPollSeconds);
        if(Healthy) foreach(var j in jobs.Where(Pending)) {
            foreach(var due in new DateTimeOffset?[]{j.NotBefore,j.Deadline,j.CloudEligibleAt,j.ExpiresAt,j.CloudRetryAt})
                if(due is DateTimeOffset t && t>now && t<next) next=t;
        }
        return next-now;
    }
    private static bool Pending(DeferredJob j) => j.State is "waiting" or "running";
    private static bool Due(DeferredJob j,DateTimeOffset now) => Pending(j) && j.NotBefore<=now && now<j.ExpiresAt;
    public DeferredJob? Candidate() => LocalCandidate(clock.GetUtcNow(),true);
    public DeferredJob? LocalCandidate(DateTimeOffset now,bool ready) => Healthy ? jobs.Where(j=>Due(j,now) && !j.LocalActive && !j.LocalDone && (ready || j.Policy=="eventually"))
        .OrderBy(j=>j.NotBefore).ThenBy(j=>j.CreatedAt).FirstOrDefault() : null;
    public DeferredJob? WakeCandidate(DateTimeOffset now,bool enabled,bool legacyWakeEnabled) => Healthy && enabled ? jobs.Where(j=>Due(j,now) && !j.LocalActive && !j.LocalDone && now>=j.Deadline &&
        (j.Policy=="eventually" ? j.WakeAtDeadline==true && (!j.AllowCloud || now<j.CloudEligibleAt!.Value) : legacyWakeEnabled && j.ExpiresAt>j.Deadline))
        .OrderBy(j=>j.Deadline).ThenBy(j=>j.CreatedAt).FirstOrDefault() : null;
    public DeferredJob? CloudCandidate(DateTimeOffset now,Func<DeferredJob,bool>? allowed=null) => Healthy ? jobs.Where(j=>Due(j,now) && j.Policy=="eventually" && j.AllowCloud && !j.CloudActive && !j.CloudDone &&
        j.CloudEligibleAt is DateTimeOffset eligible && now>=eligible && (j.CloudRetryAt is null || now>=j.CloudRetryAt.Value) && (allowed is null || allowed(j)))
        .OrderBy(j=>j.CloudEligibleAt).ThenBy(j=>j.CreatedAt).FirstOrDefault() : null;
    public DeferredJob Start(DeferredJob j) => StartAttempt(j.Id,"local");
    public DeferredJob StartAttempt(Guid id,string route) {
        var j=Find(id)??throw new SettingsException("Job missing."); var now=clock.GetUtcNow();
        if(!Due(j,now) || (route=="local" ? j.LocalActive || j.LocalDone : route!="cloud" || j.Policy!="eventually" || !j.AllowCloud || j.CloudActive || j.CloudDone || now<j.CloudEligibleAt!.Value || j.CloudRetryAt is DateTimeOffset retry && now<retry)) throw new SettingsException("Job not eligible.");
        var started=j with {State="running",StartedAt=j.StartedAt??now,LocalActive=route=="local"||j.LocalActive,CloudActive=route=="cloud"||j.CloudActive}; Replace(started); return started;
    }
    public void RequeuePreempted(DeferredJob j,bool countPreemption=true) => CompleteAttempt(j.Id,"local","preempted",null,"instant_preemption",countPreemption);
    // Compare current durable state before committing: a late or cancelled loser cannot overwrite a winner.
    public DeferredJob? CompleteAttempt(Guid id,string route,string state,string? result,string? error,bool countPreemption=true,string? finishReason=null) {
        if(route is not ("local" or "cloud") || state is not ("completed" or "failed" or "preempted" or "busy" or "expired" or "cancelled" or "interrupted")) throw new SettingsException("Invalid attempt outcome.");
        var j=Find(id); if(j is null || !Pending(j) || !(route=="local"?j.LocalActive:j.CloudActive)) return j;
        var now=clock.GetUtcNow();
        if(now>=j.ExpiresAt) { var expired=Terminal(j,"expired",null,"deadline_expired"); Replace(expired); return expired; }
        if(state=="completed") {
            if(result is null || Encoding.UTF8.GetByteCount(result)>65536) throw new SettingsException("Invalid deferred result.");
            var winner=Terminal(j,"completed",result,null) with {Winner=route,FinishReason=finishReason is "stop" or "length" or "content_filter"?finishReason:null}; Replace(winner); return winner;
        }
        if(state=="interrupted") { var interrupted=Terminal(j,"interrupted",null,"restart"); Replace(interrupted); return interrupted; }
        if(j.Policy is null && state=="preempted" && j.Preemptions>=10000) { var expired=Terminal(j,"expired",null,"deadline_expired_or_preemption_limit"); Replace(expired); return expired; }
        if(j.Policy is null && state!="preempted") { var terminal=Terminal(j,state,null,error); Replace(terminal); return terminal; }
        var retryLocal=route=="local" && state=="preempted" && j.Preemptions<10000;
        var retryCloud=route=="cloud" && state=="busy"; // adapter 429 only: no ambiguous paid replay
        var next=j with {LocalActive=route!="local"&&j.LocalActive,CloudActive=route!="cloud"&&j.CloudActive,
            LocalDone=j.LocalDone || route=="local"&&!retryLocal,CloudDone=j.CloudDone || route=="cloud"&&!retryCloud,
            CloudRetryAt=retryCloud?now.AddSeconds(5):j.CloudRetryAt,Preemptions=j.Preemptions+(retryLocal&&countPreemption?1:0),Error=error};
        if(next.LocalDone && (!next.AllowCloud || next.CloudDone)) next=Terminal(next,"failed",null,error??"attempts_exhausted");
        else next=next with {State=next.LocalActive||next.CloudActive?"running":"waiting",StartedAt=next.LocalActive||next.CloudActive?next.StartedAt:null};
        Replace(next); return next;
    }
    public void Finish(DeferredJob j,string state,string? result,string? error) { if(Find(j.Id) is {} current && Pending(current)) Replace(Terminal(current,state,result,error)); }
    public bool Cancel(Guid id) { var j=Find(id); if(j?.State!="waiting") return false; Finish(j,"cancelled",null,"cancelled"); return true; }
    public void CancelLocalQueue(Guid id) {
        var j=Find(id);
        if(j is null || !Pending(j) || j.LocalActive) return;
        if(j.CloudActive) Replace(j with {LocalDone=true});
        else Cancel(id);
    }
    public bool Delete(Guid id) { var j=Find(id); if(j is null || j.State is "waiting" or "running") return false; Save(jobs.Where(x=>x.Id!=id).ToList()); return true; }
    public static object Public(DeferredJob j) => new { j.Id,j.Model,j.State,j.CreatedAt,j.NotBefore,j.Deadline,j.ExpiresAt,j.StartedAt,j.FinishedAt,j.Error,j.Preemptions,policy=j.Policy??"legacy",cloudProfile=j.AllowCloud?j.EffectiveCloudProfile:null,j.CloudEligibleAt,j.WakeAtDeadline,j.LocalActive,j.CloudActive,j.LocalDone,j.CloudDone,j.CloudRetryAt,j.Winner,j.FinishReason,privacy=j.AllowCloud?"cloud-allowed":"local-only" };
    public object Status(RuntimeSettings s) => new { healthy=Healthy, enabled=s.DeferredEnabled, capacity=s.DeferredCapacity, waiting=jobs.Count(j=>j.State=="waiting"), running=jobs.Count(j=>j.State=="running"), completed=jobs.Count(j=>j.State=="completed"), terminal=jobs.Count(j=>j.State is not ("waiting" or "running")), jobs=jobs.Select(Public).ToArray() };
}
