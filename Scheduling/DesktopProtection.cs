namespace LocalFirstAiGateway.Scheduling;

public sealed record StackMemoryBreakdown(long LlmRamBytes,long LlmVramBytes,long AudioRamBytes,long AudioVramBytes,long AgentRamBytes,long AgentVramBytes);
public sealed record GpuAttribution(bool Reliable,double? ExternalPercent,double? ManagedOllamaPercent,long? VramTotalBytes=null,long? VramUsedBytes=null,int CollectionMilliseconds=0,int ObservationWindowMilliseconds=0,double? UnidentifiedPercent=null,double? ProtectedPercent=null,int AttributionVersion=1,double? ConfirmedExternalPercent=null,int? GpuPowerMilliwatts=null,long? RamTotalBytes=null,long? RamUsedBytes=null,StackMemoryBreakdown? MemoryBreakdown=null) {
    public double? EffectiveExternalPercent => ConfirmedExternalPercent??ExternalPercent;
    public double? EffectiveProtectedPercent => ProtectedPercent??ExternalPercent;
}
public sealed record DesktopProtectionStatus(string State,bool BlockLocal,double? ExternalPercent,double? ManagedOllamaPercent,double? AgeSeconds,string Reason,long? VramTotalBytes=null,long? VramUsedBytes=null,double? UnidentifiedPercent=null,double? ProtectedPercent=null,int? AttributionVersion=null,long? RamTotalBytes=null,long? RamUsedBytes=null,StackMemoryBreakdown? MemoryBreakdown=null);

// Independent of the power heartbeat. Unknown data is explicit and fail-closed
// when protection is enabled; no aggregate utilization heuristic is used.
public sealed class DesktopProtection(TimeProvider? timeProvider=null)
{
    private readonly TimeProvider clock=timeProvider??TimeProvider.System;
    private readonly object gate=new();
    private GpuAttribution? sample;
    private long? received, clearSince;
    private bool wasBusy, managedAtSample;
    public bool Report(GpuAttribution value,bool managedWorkActive=false,int threshold=70,int maxAge=8) {
        static bool Valid(double? n)=>n is null || double.IsFinite(n.Value) && n>=0 && n<=100;
        if(value.ObservationWindowMilliseconds is <0 or >15000 || value.CollectionMilliseconds is <0 or >10000 || !Valid(value.ExternalPercent)||!Valid(value.ManagedOllamaPercent)||!Valid(value.UnidentifiedPercent)||!Valid(value.ProtectedPercent)||!Valid(value.ConfirmedExternalPercent)||value.Reliable && (value.ExternalPercent is null||value.ManagedOllamaPercent is null)) return false;
        if(value.AttributionVersion is not (1 or 2) || value.AttributionVersion==2 && value.Reliable &&
            (value.UnidentifiedPercent is null || value.ProtectedPercent is null || value.ConfirmedExternalPercent is null || value.ProtectedPercent!=value.ExternalPercent || value.ProtectedPercent<value.UnidentifiedPercent || value.ProtectedPercent<value.ConfirmedExternalPercent || value.ProtectedPercent>value.ConfirmedExternalPercent+value.UnidentifiedPercent+0.001)) return false;
        if(value.AttributionVersion==1 && (value.UnidentifiedPercent is not null || value.ProtectedPercent is not null || value.ConfirmedExternalPercent is not null)) return false;
        if((value.VramTotalBytes is null)!=(value.VramUsedBytes is null) || value.VramTotalBytes is <=0 || value.VramUsedBytes is <0 || value.VramUsedBytes>value.VramTotalBytes) return false;
        if((value.RamTotalBytes is null)!=(value.RamUsedBytes is null) || value.RamTotalBytes is <=0 || value.RamUsedBytes is <0 || value.RamUsedBytes>value.RamTotalBytes) return false;
        if(value.MemoryBreakdown is { } mb) {
            static bool ValidBytes(long b)=>b is >=0 and <=2_000_000_000_000_000L;
            if(!ValidBytes(mb.LlmRamBytes)||!ValidBytes(mb.LlmVramBytes)||!ValidBytes(mb.AudioRamBytes)||!ValidBytes(mb.AudioVramBytes)||!ValidBytes(mb.AgentRamBytes)||!ValidBytes(mb.AgentVramBytes)) return false;
        }
        lock(gate) {
            bool interrupted=received is not long previous || clock.GetElapsedTime(previous).TotalSeconds+(sample?.CollectionMilliseconds??0)/1000d>maxAge || sample?.Reliable!=true;
            sample=value; received=clock.GetTimestamp(); managedAtSample=managedWorkActive;
            if(!value.Reliable || value.CollectionMilliseconds/1000d>maxAge) clearSince=null;
            else if(value.EffectiveExternalPercent>=threshold || !managedAtSample && value.ManagedOllamaPercent>=threshold) {wasBusy=true;clearSince=null;}
            // Unidentified work blocks new admissions until attribution clears,
            // but does not itself manufacture a gaming recovery event.
            else if(value.EffectiveProtectedPercent>=threshold) clearSince=null;
            else if(wasBusy && (clearSince is null || interrupted)) clearSince=received;
            return true;
        }
    }
    public (long Total,long Used)? Memory(int maxAge, long? after=null) {
        lock(gate) {
            if(received is not long t || (after is long boundary && (t<=boundary || clock.GetElapsedTime(boundary,t).TotalMilliseconds<=((sample?.CollectionMilliseconds??0)+(sample?.ObservationWindowMilliseconds??0)))) || clock.GetElapsedTime(t).TotalSeconds+(sample?.CollectionMilliseconds??0)/1000d>maxAge || sample?.Reliable!=true || sample.VramTotalBytes is not long total || sample.VramUsedBytes is not long used) return null;
            return (total,used);
        }
    }
    // Timestamp identifies a distinct accepted agent sample; never count repeated reads
    // as independent measurements. This is sampled memory, not a hardware peak counter.
    public (long Stamp,long Total,long Used,double External,double Managed,double ConfirmedExternal,double Unidentified)? CalibrationMemory(int maxAge) {
        lock(gate) {
            if(received is not long t || clock.GetElapsedTime(t).TotalSeconds+(sample?.CollectionMilliseconds??0)/1000d>maxAge ||
                sample?.Reliable!=true || sample.VramTotalBytes is not long total || sample.VramUsedBytes is not long used) return null;
            return (t,total,used,sample.EffectiveProtectedPercent!.Value,sample.ManagedOllamaPercent!.Value,
                sample.EffectiveExternalPercent!.Value,sample.UnidentifiedPercent??0);
        }
    }
    public DesktopProtectionStatus Status(bool enabled,int threshold,int maxAge,int recovery,bool ownExecutionActive) {
        lock(gate) {
            var age=received is long t?clock.GetElapsedTime(t).TotalSeconds+(sample?.CollectionMilliseconds??0)/1000d:(double?)null;
            DesktopProtectionStatus Result(string state,bool block,string reason)=>new(state,block,sample?.EffectiveExternalPercent,sample?.ManagedOllamaPercent,age,reason,age<=maxAge?sample?.VramTotalBytes:null,age<=maxAge?sample?.VramUsedBytes:null,sample?.UnidentifiedPercent,sample?.EffectiveProtectedPercent,sample?.AttributionVersion,age<=maxAge?sample?.RamTotalBytes:null,age<=maxAge?sample?.RamUsedBytes:null,age<=maxAge?sample?.MemoryBreakdown:null);
            if(!enabled) { wasBusy=false;clearSince=null;return Result("disabled",false,"protection_disabled"); }
            if(age is null || age>maxAge || sample?.Reliable!=true) {clearSince=null;return Result("unknown",true,"attribution_missing_or_stale");}
            // Managed Ollama activity can be excluded only while an actual managed
            // local operation is running, not merely while a request is queued.
            // Direct Ollama clients sharing that runner cannot be distinguished.
            bool busy=sample.EffectiveExternalPercent>=threshold || !managedAtSample && sample.ManagedOllamaPercent>=threshold;
            if(busy) { wasBusy=true;clearSince=null;return Result("external_busy",true,"external_gpu_activity"); }
            if(sample.EffectiveProtectedPercent>=threshold) {clearSince=null;return Result("unidentified_busy",true,"unidentified_gpu_activity");}
            if(wasBusy) {
                clearSince??=received;
                if(clearSince is long clear && clock.GetElapsedTime(clear).TotalSeconds<recovery) return Result("recovering",true,"external_recovery_delay");
            }
            wasBusy=false; clearSince=null;
            return Result(ownExecutionActive?"gateway_busy":"available",false,ownExecutionActive?"managed_local_operation":"spare_capacity");
        }
    }
}

// Track actual gateway-owned GPU operations, not admission/queue length.
public sealed class GpuWorkTracker(TimeProvider? timeProvider=null)
{
    private readonly TimeProvider clock=timeProvider??TimeProvider.System;
    private readonly object gate=new();
    private int count;
    private long? lastCompletion, lastCancelled;
    // Bounded residual-work attribution is permitted only with explicitly exclusive
    // management. External process utilization is never excluded by this hint.
    public void MarkCancelled() { lock(gate) if(count>0) lastCancelled=clock.GetTimestamp(); }
    public bool Active { get { lock(gate) return count>0; } }
    public bool OverlappedRecentWork(TimeSpan sampleWindow,bool exclusiveManagement=false) {
        lock(gate) return count>0 || lastCompletion is long t && clock.GetElapsedTime(t)<=sampleWindow ||
            exclusiveManagement && lastCancelled is long c && clock.GetElapsedTime(c)<=TimeSpan.FromSeconds(8);
    }
    public IDisposable Enter() { lock(gate) count++; return new Lease(this); }
    private void Leave() { lock(gate) { count--; lastCompletion=clock.GetTimestamp(); } }
    private sealed class Lease(GpuWorkTracker owner):IDisposable {
        private int disposed;
        public void Dispose() { if(Interlocked.Exchange(ref disposed,1)==0) owner.Leave(); }
    }
}
