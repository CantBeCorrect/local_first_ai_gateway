namespace LocalFirstAiGateway.Scheduling;

// Inventory absence and post-cancellation GPU samples are evidence, not a
// backend-native per-request acknowledgement. Keep the distinction observable.
public sealed record CancellationEvidence(string State,double? ElapsedSeconds,int IdleSamples);
public sealed class RunnerCancellation(TimeProvider? timeProvider=null) {
    private readonly TimeProvider clock=timeProvider??TimeProvider.System;
    private readonly object gate=new();
    private long? boundary,lastSample;
    private int idleSamples;
    private string state="none";
    private double? elapsed;
    public bool Pending { get { lock(gate) return boundary is not null; } }
    public void Begin() { lock(gate) { boundary=clock.GetTimestamp();lastSample=null;idleSamples=0;state="verifying";elapsed=null; } }
    public void ObserveInventory(bool empty) { lock(gate) { if(boundary is not null && empty) Complete("inventory_empty"); } }
    public void ObserveSample(long stamp,double managed,int observationMs,int collectionMs) {
        lock(gate) {
            if(boundary is not long start || observationMs<200 || stamp<=start || lastSample is long previous && (stamp<=previous || clock.GetElapsedTime(previous,stamp).TotalMilliseconds<observationMs) || clock.GetElapsedTime(start,stamp).TotalMilliseconds<=observationMs+collectionMs) return;
            lastSample=stamp;
            if(managed<=1) { if(++idleSamples>=2) Complete("gpu_idle_observed"); } else idleSamples=0;
        }
    }
    public void InvalidateSamples() { lock(gate) if(boundary is not null) { idleSamples=0;lastSample=null; } }
    public void Timeout() { lock(gate) if(boundary is not null) { state="unverified";elapsed=clock.GetElapsedTime(boundary.Value).TotalSeconds; } }
    private void Complete(string evidence) { elapsed=clock.GetElapsedTime(boundary!.Value).TotalSeconds;boundary=null;state=evidence; }
    public CancellationEvidence Snapshot() { lock(gate) return new(state,elapsed,idleSamples); }
}
