using System.Diagnostics;

namespace LocalFirstAiGateway.Statistics;

public sealed record WarmupMetrics(Guid Id, string Stage, double? GateWaitSeconds, double? UpstreamWaitSeconds, double? LoadSeconds, double ElapsedSeconds, bool Finished);

// A warm-up belongs to the router, not to an individual request. Multiple requests may
// observe the same trace; durations must not be added together as per-request work.
public sealed class WarmupTrace
{
    private readonly object gate=new();
    private readonly long started=Stopwatch.GetTimestamp();
    private long phase=Stopwatch.GetTimestamp();
    private long? ended;
    private string stage="waiting_for_local_slot";
    private double? gateWait, upstreamWait, load;
    public Guid Id { get; }=Guid.NewGuid();
    public void Stage(string next) {
        lock(gate) {
            var now=Stopwatch.GetTimestamp();
            if(stage=="waiting_for_local_slot") gateWait=Stopwatch.GetElapsedTime(phase,now).TotalSeconds;
            if(stage=="waking_desktop") upstreamWait=Stopwatch.GetElapsedTime(phase,now).TotalSeconds;
            if(stage=="loading_model") load=Stopwatch.GetElapsedTime(phase,now).TotalSeconds;
            stage=next; phase=now;
            if(next=="ready" || next.EndsWith("failed",StringComparison.Ordinal)) ended=now;
        }
    }
    public WarmupMetrics Snapshot() { lock(gate) return new(Id,stage,gateWait,upstreamWait,load,Stopwatch.GetElapsedTime(started,ended??Stopwatch.GetTimestamp()).TotalSeconds,ended is not null); }
}
