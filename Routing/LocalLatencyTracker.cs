using System.Text.Json.Nodes;
namespace LocalFirstAiGateway.Routing;

// Volatile, bounded learning: never store prompt text, client identifiers or raw
// options. Separate model/context/workload/size buckets and invalidate changed models.
public sealed class LocalLatencyTracker(TimeProvider? timeProvider=null) {
    private readonly TimeProvider clock=timeProvider??TimeProvider.System;
    private readonly object gate=new();
    public sealed record Key(string Model,int Context,int SizeBucket,bool Tools,bool Structured,bool Thinking,bool Continuation,string Digest="",bool ToolResult=false);
    private sealed record Sample(DateTimeOffset At,double Milliseconds);
    private readonly Dictionary<Key,Queue<Sample>> buckets=new();
    public static Key? For(string model,int? context,int bytes,JsonObject input,bool continuation,string? digest=null) {
        if(string.IsNullOrWhiteSpace(model) || context is not int n || n<=0 || bytes<=0) return null;
        int bucket=1; while(bucket<bytes && bucket<1<<29) bucket*=2;
        return new(model,n,bucket,input["tools"] is JsonArray {Count:>0},input["format"] is not null,
            input["think"]?.ToString()!="false",continuation,digest??"",VoiceOfferLatencyTracker.IsToolFollowup(input));
    }
    public void Clear() {lock(gate) buckets.Clear();}
    public void InvalidateModel(string model) {
        if(string.IsNullOrWhiteSpace(model)) return;
        lock(gate) foreach(var k in buckets.Keys.Where(k=>string.Equals(k.Model,model,StringComparison.OrdinalIgnoreCase)).ToArray()) buckets.Remove(k);
    }
    public void Observe(Key? key,double? seconds,double? loadSeconds) {
        if(key is null || seconds is not double s || !double.IsFinite(s) || s<=0 || s>60 || loadSeconds is not double load || load<0 || load>0.5 || !double.IsFinite(load)) return;
        lock(gate) {
            if(!buckets.TryGetValue(key,out var samples)) {
                if(buckets.Count>=128) buckets.Remove(buckets.MinBy(p=>p.Value.Last().At).Key);
                buckets[key]=samples=new();
            }
            samples.Enqueue(new(clock.GetUtcNow(),s*1000)); while(samples.Count>24) samples.Dequeue();
        }
    }
    public (int Milliseconds,int Samples) Budget(Key? key,int baseline,int maximum) {
        if(key is null || baseline==0) return (baseline,0);
        lock(gate) {
            if(!buckets.TryGetValue(key,out var samples)) return (baseline,0);
            var cutoff=clock.GetUtcNow().AddMinutes(-30);
            var data=samples.Where(s=>s.At>=cutoff).Select(s=>s.Milliseconds).Order().ToArray();
            if(data.Length<3) return (baseline,data.Length);
            var p90=data[(int)Math.Ceiling(data.Length*.9)-1];
            return (Math.Clamp((int)Math.Ceiling(p90*1.3+250),baseline,Math.Max(baseline,maximum)),data.Length);
        }
    }
}
