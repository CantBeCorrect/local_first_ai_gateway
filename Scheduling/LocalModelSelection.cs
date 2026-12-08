namespace LocalFirstAiGateway.Scheduling;

// Model names are not capability evidence. A candidate is admitted only if its
// declared/measured capabilities cover the caller's full requirement set.
[Flags]
public enum ModelCapabilities { None=0, Text=1, Tools=2, Structured=4, Vision=8, Reasoning=16 }
public sealed record LocalModelCandidate(string Id,string Digest,ModelCapabilities Capabilities,
    long ContextTokens,bool CloudBacked,bool Installed,bool Resident,long? IncrementalVramBytes,
    double? MeasuredLoadSeconds,double? MeasuredLatencySeconds);
public sealed record ModelDemand(ModelCapabilities Required,long ContextTokens,string[] AllowedIds,
    string? AffinityDigest=null);
public static class LocalModelSelection
{
    // Ordered allowlist is a constraint, never a suggestion. Unknown context or
    // memory must not masquerade as zero. Ranking does not reserve resources.
    public static LocalModelCandidate[] Rank(IEnumerable<LocalModelCandidate> candidates,ModelDemand demand,
        string strategy="resident_first") {
        if(demand.ContextTokens<=0 || demand.AllowedIds is null || demand.AllowedIds.Length==0) return [];
        var eligible=candidates.Where(m=>m.Installed && !m.CloudBacked && m.ContextTokens>=demand.ContextTokens &&
            (m.Capabilities & demand.Required)==demand.Required && demand.AllowedIds.Contains(m.Id,StringComparer.Ordinal) &&
            m.IncrementalVramBytes is >=0);
        var ranked=eligible.OrderByDescending(m=>demand.AffinityDigest is {Length:>0} && m.Digest==demand.AffinityDigest);
        return (strategy switch {
            "ordered"=>ranked.ThenBy(m=>Array.IndexOf(demand.AllowedIds,m.Id)),
            "fastest"=>ranked.ThenBy(m=>Cost(m)).ThenBy(m=>Array.IndexOf(demand.AllowedIds,m.Id)),
            "resident_first"=>ranked.ThenByDescending(m=>m.Resident).ThenBy(m=>Array.IndexOf(demand.AllowedIds,m.Id)),
            _=>throw new ArgumentException("Unknown local selection strategy.")
        }).ToArray();
    }
    private static double Cost(LocalModelCandidate m) {
        if(m.MeasuredLatencySeconds is not double latency || !double.IsFinite(latency) || latency<0) return double.PositiveInfinity;
        if(m.Resident) return latency;
        if(m.MeasuredLoadSeconds is not double load || !double.IsFinite(load) || load<0) return double.PositiveInfinity;
        return latency+load;
    }
}
