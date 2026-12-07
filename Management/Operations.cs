using System.Text.Json;

namespace LocalFirstAiGateway.Management;

/// <summary>All operations are protected by the same admission lock as request acceptance.</summary>
public sealed class Operations(TimeProvider? clock=null, string? windowsUpdatePath=null)
{
    private readonly TimeProvider time=clock??TimeProvider.System;
    private long? manualAt, deploymentAt, lastCheck;
    private int manualDuration, deploymentDuration;
    private Guid? deploymentId;
    private bool requested;
    // Unlike the short Linux deployment lease, a Windows service swap may be interrupted
    // by sleep, a crash or a gateway restart. Do not silently resume inference in that case.
    private Guid? windowsLease=LoadWindowsLease(windowsUpdatePath);
    private string? windowsInstalledVersion, windowsUpdateState, windowsTargetVersion;
    private DateTimeOffset? windowsLastCheck;
    public bool WindowsUpdateActive=>windowsLease.HasValue;
    public Guid? WindowsLease=>windowsLease;
    public static bool ValidRelease(string? value)=>value is not null && System.Text.RegularExpressions.Regex.IsMatch(value,@"\Av(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\z");
    private static Guid? LoadWindowsLease(string? path) {
        if(path is null || !File.Exists(path)) return null;
        if(!Guid.TryParseExact(File.ReadAllText(path).Trim(),"D",out var id) || id==Guid.Empty)
            throw new InvalidDataException("Invalid persisted Windows update reservation; inspect before restarting.");
        return id;
    }
    public bool BeginWindowsUpdate(Guid id,bool busy) {
        if(id==Guid.Empty || windowsUpdatePath is null) return false;
        if(windowsLease==id) return true; // idempotent retry after a lost response
        if(busy || Blocked) return false;
        var temp=windowsUpdatePath+"."+Guid.NewGuid().ToString("N")+".tmp";
        try {
            var options=new FileStreamOptions { Mode=FileMode.CreateNew,Access=FileAccess.Write,Share=FileShare.None };
            if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead | UnixFileMode.UserWrite;
            using(var f=new FileStream(temp,options)) {
                f.Write(System.Text.Encoding.ASCII.GetBytes(id.ToString("D"))); f.Flush(true);
            }
            File.Move(temp,windowsUpdatePath,true);
            windowsLease=id; return true;
        } finally { if(File.Exists(temp)) File.Delete(temp); }
    }
    public bool EndWindowsUpdate(Guid id) {
        if(windowsLease!=id || windowsUpdatePath is null) return false;
        File.Delete(windowsUpdatePath); windowsLease=null; return true;
    }
    public void ReportWindowsUpdate(string? installed,string? target,string state) {
        windowsInstalledVersion=installed; windowsTargetVersion=target; windowsUpdateState=state;
        windowsLastCheck=time.GetUtcNow();
    }
    private double Remaining(long? at,int duration)=>at is long t?Math.Max(0,duration-time.GetElapsedTime(t).TotalSeconds):0;
    public bool ManualActive=>Remaining(manualAt,manualDuration)>0;
    public bool DeploymentActive=>Remaining(deploymentAt,deploymentDuration)>0;
    public bool Blocked=>ManualActive||DeploymentActive||WindowsUpdateActive;
    public void StartMaintenance(int seconds) { manualAt=time.GetTimestamp(); manualDuration=seconds; }
    public void StopMaintenance()=>manualAt=null;
    public Guid? BeginDeployment(int seconds,bool busy) {
        if(busy||DeploymentActive||WindowsUpdateActive) return null;
        deploymentId=Guid.NewGuid(); deploymentAt=time.GetTimestamp(); deploymentDuration=seconds; return deploymentId;
    }
    public bool EndDeployment(Guid id) {
        if(deploymentId!=id) return false;
        deploymentId=null; deploymentAt=null; return true;
    }
    public void RequestCheck()=>requested=true;
    public bool ClaimCheck(RuntimeSettings cfg) {
        if(!requested && (!cfg.AutomaticUpdatesEnabled || (lastCheck is long t && time.GetElapsedTime(t).TotalSeconds<cfg.UpdateCheckIntervalSeconds))) return false;
        requested=false; lastCheck=time.GetTimestamp(); return true;
    }
    public object Status(string? installed,string publicStatusPath) {
        string? available=null, state=null, checkedAt=null, failed=null;
        try {
            if(File.Exists(publicStatusPath) && new FileInfo(publicStatusPath).Length<=4096) {
                using var doc=JsonDocument.Parse(File.ReadAllText(publicStatusPath)); var root=doc.RootElement;
                string? Get(string key)=>root.TryGetProperty(key,out var v)&&v.ValueKind==JsonValueKind.String?v.GetString():null;
                static string? Version(string? value)=>value is not null && System.Text.RegularExpressions.Regex.IsMatch(value,@"\Av[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}\z")?value:null;
                available=Version(Get("availableVersion")); failed=Version(Get("failedVersion"));
                var s=Get("state"); state=s is "checking" or "up_to_date" or "deferred" or "installing" or "installed" or "failed" or "skipped"?s:null;
                if(DateTimeOffset.TryParse(Get("lastCheckUtc"),out var dt)) checkedAt=dt.ToUniversalTime().ToString("O");
            }
        } catch(Exception ex) when(ex is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException) { }
        return new {maintenanceActive=ManualActive, maintenanceRemainingSeconds=Math.Ceiling(Remaining(manualAt,manualDuration)), deploymentActive=DeploymentActive,
            deploymentRemainingSeconds=Math.Ceiling(Remaining(deploymentAt,deploymentDuration)), installedVersion=installed, availableVersion=available, failedVersion=failed, updateState=state, lastCheckUtc=checkedAt, checkRequested=requested, windowsUpdateActive=WindowsUpdateActive, windowsInstalledVersion, windowsTargetVersion, windowsUpdateState, windowsLastCheckUtc=windowsLastCheck?.ToString("O")};
    }
}
