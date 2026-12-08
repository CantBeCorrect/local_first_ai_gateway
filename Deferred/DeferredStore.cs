using System.Text;
using System.Text.Json;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Deferred;

public sealed record DeferredSubmission(string Prompt, string? System = null, int? WaitSeconds = null, int DelaySeconds = 0, Guid? Id = null);
public sealed record DeferredJob(Guid Id, string Model, string? Prompt, string? System, string State,
    DateTimeOffset CreatedAt, DateTimeOffset NotBefore, DateTimeOffset Deadline, DateTimeOffset ExpiresAt,
    DateTimeOffset? StartedAt = null, DateTimeOffset? FinishedAt = null, string? Result = null, string? Error = null);

// All methods are called under the gateway admission lock. Save before dispatch; never replay interrupted work.
public sealed class DeferredStore
{
    private const int MaxFileBytes = 64 * 1024 * 1024;
    public const int MaxResultBytes = 256 * 1024;
    private readonly string path;
    private readonly ILogger log;
    private List<DeferredJob> jobs = [];
    public bool Healthy { get; private set; } = true;
    public DeferredStore(string path, ILogger log)
    {
        this.path = path; this.log = log;
        try {
            if (!File.Exists(path)) return;
            if (new FileInfo(path).Length > MaxFileBytes) throw new IOException("Deferred file too large.");
            jobs = JsonSerializer.Deserialize<List<DeferredJob>>(File.ReadAllBytes(path), SettingsStore.Json) ?? throw new JsonException();
            if (jobs.Count > 128 || jobs.Any(j => j is null || j.Id == Guid.Empty || string.IsNullOrWhiteSpace(j.Model) || j.Model.Length>256 ||
                j.State is not ("waiting" or "running" or "completed" or "failed" or "cancelled" or "expired" or "interrupted") ||
                j.NotBefore<j.CreatedAt || j.Deadline<=j.NotBefore || j.ExpiresAt<j.Deadline ||
                (j.State is "waiting" or "running" ? string.IsNullOrWhiteSpace(j.Prompt) || j.FinishedAt is not null : j.FinishedAt is null || j.Prompt is not null || j.System is not null) ||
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
    private static DeferredJob Terminal(DeferredJob j,string state,string? result,string? error) => j with { State=state, Prompt=null, System=null, Result=result, Error=error, FinishedAt=DateTimeOffset.UtcNow };
    private void Replace(DeferredJob j) => Save(jobs.Select(x=>x.Id==j.Id ? j : x).ToList());
    public bool HasPendingModel(string model) => !Healthy || jobs.Any(j=>(j.State is "waiting" or "running") && ModelLibrary.Canonical(j.Model).Equals(ModelLibrary.Canonical(model),StringComparison.OrdinalIgnoreCase));
    public DeferredJob? Find(Guid id) => jobs.FirstOrDefault(j=>j.Id==id);
    public DeferredJob Submit(RuntimeSettings s, DeferredSubmission request)
    {
        if (!Healthy || !s.DeferredEnabled || !s.InferenceEnabled || string.IsNullOrWhiteSpace(s.LocalModel)) throw new SettingsException("Deferred jobs are disabled or unavailable.");
        var wait=request.WaitSeconds ?? s.DeferredDefaultWaitSeconds;
        if(string.IsNullOrWhiteSpace(request.Prompt) || Encoding.UTF8.GetByteCount(request.Prompt)>32768 || (request.System is not null && Encoding.UTF8.GetByteCount(request.System)>8192) || wait<1 || wait>604800 || request.DelaySeconds<0 || request.DelaySeconds>=wait || request.Id==Guid.Empty) throw new SettingsException("Invalid deferred submission.");
        if(request.Id is Guid id && Find(id) is not null) throw new SettingsException("Job ID already exists; query its status instead.");
        Sweep(s);
        if(jobs.Count>=s.DeferredCapacity) throw new SettingsException("Deferred storage full; delete completed jobs or wait for retention.");
        var now=DateTimeOffset.UtcNow; var deadline=now.AddSeconds(wait);
        var job=new DeferredJob(request.Id ?? Guid.NewGuid(),s.LocalModel,request.Prompt,request.System,"waiting",now,now.AddSeconds(request.DelaySeconds),deadline,deadline.AddSeconds(s.DeferredWakeAtDeadline ? s.DeferredDeadlineGraceSeconds : 0));
        Save([..jobs,job]); return job;
    }
    public void Sweep(RuntimeSettings s)
    {
        if(!Healthy) return;
        var now=DateTimeOffset.UtcNow;
        var next=jobs.Where(j=>j.FinishedAt is not DateTimeOffset t || now-t<TimeSpan.FromHours(s.DeferredRetentionHours)).Select(j=>j.State=="waiting" && now>=j.ExpiresAt ? Terminal(j,"expired",null,"deadline_expired") : j).ToList();
        if(!jobs.SequenceEqual(next)) Save(next);
    }
    public DeferredJob? Candidate() => Healthy ? jobs.Where(j=>j.State=="waiting" && j.NotBefore<=DateTimeOffset.UtcNow).OrderBy(j=>j.Deadline).ThenBy(j=>j.CreatedAt).FirstOrDefault() : null;
    public DeferredJob Start(DeferredJob j) { var started=j with { State="running",StartedAt=DateTimeOffset.UtcNow }; Replace(started); return started; }
    public void Finish(DeferredJob j,string state,string? result,string? error) => Replace(Terminal(j,state,result,error));
    public bool Cancel(Guid id) { var j=Find(id); if(j?.State!="waiting") return false; Finish(j,"cancelled",null,"cancelled"); return true; }
    public bool Delete(Guid id) { var j=Find(id); if(j is null || j.State is "waiting" or "running") return false; Save(jobs.Where(x=>x.Id!=id).ToList()); return true; }
    public static object Public(DeferredJob j) => new { j.Id,j.Model,j.State,j.CreatedAt,j.NotBefore,j.Deadline,j.ExpiresAt,j.StartedAt,j.FinishedAt,j.Error,privacy="local-only" };
    public object Status(RuntimeSettings s) => new { healthy=Healthy, enabled=s.DeferredEnabled, capacity=s.DeferredCapacity, waiting=jobs.Count(j=>j.State=="waiting"), running=jobs.Count(j=>j.State=="running"), completed=jobs.Count(j=>j.State=="completed"), terminal=jobs.Count(j=>j.State is not ("waiting" or "running")), jobs=jobs.Select(Public).ToArray() };
}
