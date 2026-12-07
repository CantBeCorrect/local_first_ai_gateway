using System.Text.Json;
namespace LocalFirstAiGateway.Management;
public sealed record UpdateEvent(DateTimeOffset Timestamp,string Component,string State,string? Version);
/// <summary>Bounded persistent audit of significant update outcomes. No secrets or free-form remote text.</summary>
public sealed class UpdateJournal {
    private readonly string? path;
    private readonly TimeProvider time;
    private List<UpdateEvent> events=[];
    private static bool Valid(string component,string? state) =>
        component=="protocol" ? state is "compatible" or "incompatible" :
        (component is "windows" or "linux") && (state is "installed" or "up_to_date" or "failed" or "signature_failed" or "recovery_required" or "updater_refresh_failed");
    public UpdateJournal(string? path,TimeProvider? clock=null) {
        this.path=path; time=clock??TimeProvider.System;
        try {
            if(path is not null && File.Exists(path) && new FileInfo(path).Length<=262144) {
                var saved=JsonSerializer.Deserialize<List<UpdateEvent>>(File.ReadAllText(path),SettingsStore.Json);
                if(saved is not null) events=saved.Where(e=>e is not null && Valid(e.Component,e.State) && (e.Version is null || Operations.ValidRelease(e.Version))).TakeLast(512).ToList();
            }
        } catch(Exception ex) when(ex is IOException or UnauthorizedAccessException or JsonException) { }
    }
    public void Observe(string component,string? state,string? version) {
        if(!Valid(component,state)) return;
        if(!Operations.ValidRelease(version)) version=null;
        var last=events.LastOrDefault(e=>e.Component==component);
        if(last?.State==state && last?.Version==version) return;
        // Normal polling should not produce events unless a prior fault was cleared or a version changed.
        if(last is null && (state is "up_to_date" or "compatible")) return;
        events.Add(new(time.GetUtcNow(),component,state!,version));
        if(events.Count>512) events.RemoveRange(0,events.Count-512);
        if(path is null) return;
        var temp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try {
            var options=new FileStreamOptions{Mode=FileMode.CreateNew,Access=FileAccess.Write,Share=FileShare.None};
            if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead|UnixFileMode.UserWrite;
            using(var f=new FileStream(temp,options)) {JsonSerializer.Serialize(f,events,SettingsStore.Json); f.Flush(true);}
            File.Move(temp,path,true);
        } catch(Exception ex) when(ex is IOException or UnauthorizedAccessException) { }
        finally {try {File.Delete(temp);} catch(IOException) {} catch(UnauthorizedAccessException) {}}
    }
    public UpdateEvent[] Snapshot()=>events.TakeLast(100).Reverse().ToArray();
}
