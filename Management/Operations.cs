using System.Text.Json;

namespace LocalFirstAiGateway.Management;

/// <summary>All operations are protected by the same admission lock as request acceptance.</summary>
public sealed class Operations(TimeProvider? clock=null)
{
    private readonly TimeProvider time=clock??TimeProvider.System;
    private long? manualAt, deploymentAt, lastCheck;
    private int manualDuration, deploymentDuration;
    private Guid? deploymentId;
    private bool requested;
    private double Remaining(long? at,int duration)=>at is long t?Math.Max(0,duration-time.GetElapsedTime(t).TotalSeconds):0;
    public bool ManualActive=>Remaining(manualAt,manualDuration)>0;
    public bool DeploymentActive=>Remaining(deploymentAt,deploymentDuration)>0;
    public bool Blocked=>ManualActive||DeploymentActive;
    public void StartMaintenance(int seconds) { manualAt=time.GetTimestamp(); manualDuration=seconds; }
    public void StopMaintenance()=>manualAt=null;
    public Guid? BeginDeployment(int seconds,bool busy) {
        if(busy||DeploymentActive) return null;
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
            deploymentRemainingSeconds=Math.Ceiling(Remaining(deploymentAt,deploymentDuration)), installedVersion=installed, availableVersion=available, failedVersion=failed, updateState=state, lastCheckUtc=checkedAt, checkRequested=requested};
    }
}
