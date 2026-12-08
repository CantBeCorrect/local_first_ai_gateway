namespace LocalFirstAiGateway.Scheduling;

// Pure planning rules. Actual model load/unload and telemetry collection belong to
// the eventual coordinator. All sizes are bytes; null is unknown, never zero.
public enum DesktopCapacity { Unknown, Available, GatewayBusy, ExternalBusy }
public sealed record DesktopSample(DateTimeOffset ObservedAt, bool AttributionReliable,
    double? ExternalUtilizationPercent, bool ProtectedApplication, long? TotalVramBytes,
    long? UsedVramBytes);
public sealed record ResidentModel(string Id, long VramBytes, bool OwnedByGateway,
    bool Active, DateTimeOffset ProtectedUntil, DateTimeOffset LastUsed);
public sealed record ModelRequirement(string Id, long? AdditionalVramBytes,
    bool Compatible, bool CloudBacked, double LoadSeconds = 0);
public sealed record AllocationPlan(string Decision, string[] Evict, long AdditionalBytes);

public static class LocalResourcePolicy
{
    public static DesktopCapacity Classify(DesktopSample? sample, DateTimeOffset now,
        TimeSpan maxAge, double externalThreshold, bool ownWorkActive)
    {
        if (sample is null || sample.ObservedAt>now || now-sample.ObservedAt>maxAge ||
            !sample.AttributionReliable || sample.ExternalUtilizationPercent is not double external ||
            !double.IsFinite(external) || external<0 || external>100) return DesktopCapacity.Unknown;
        if (sample.ProtectedApplication || external>=externalThreshold) return DesktopCapacity.ExternalBusy;
        return ownWorkActive?DesktopCapacity.GatewayBusy:DesktopCapacity.Available;
    }

    // UsedVramBytes already includes resident weights and all existing allocations.
    // Incoming requirements describe only the incremental peak (including KV cache).
    // Reservations are outstanding allocations not yet reflected in telemetry.
    public static AllocationPlan Plan(DesktopSample sample, ModelRequirement incoming,
        IReadOnlyList<ResidentModel> residents, long reservedHeadroom, long outstanding,
        DateTimeOffset now, bool instant)
    {
        if (!incoming.Compatible || incoming.CloudBacked) return new("incompatible",[],0);
        if (!sample.AttributionReliable || sample.TotalVramBytes is not long total ||
            sample.UsedVramBytes is not long used || incoming.AdditionalVramBytes is not long needed ||
            total<=0 || used<0 || used>total || needed<0 || reservedHeadroom<0 || outstanding<0 ||
            residents.Any(m=>m.VramBytes<0) || residents.Select(m=>m.Id).Distinct(StringComparer.Ordinal).Count()!=residents.Count)
            return new("unknown_capacity",[],0);
        // Decimal avoids overflowing when adding independently measured sizes.
        decimal available=(decimal)total-used-reservedHeadroom-outstanding;
        if (available>=needed) return new("fits",[],needed);
        var evict=new List<string>(); decimal reclaimed=0;
        foreach(var m in residents.Where(m=>m.OwnedByGateway && !m.Active && m.Id!=incoming.Id &&
                    (instant || m.ProtectedUntil<=now)).OrderBy(m=>m.LastUsed)) {
            // Never promise more reclaimable bytes than are actually allocated.
            reclaimed=Math.Min(used,reclaimed+m.VramBytes); evict.Add(m.Id);
            if(available+reclaimed>=needed) return new("evict_idle",evict.ToArray(),needed);
        }
        return new("wait_or_alternate",[],needed);
    }
}

// Single-lock reservation ledger for incremental allocations. Reservations are held
// until the owner reconciles actual allocation or abandons its load; no early release.
public sealed class VramReservations
{
    private readonly object gate=new();
    private readonly Dictionary<Guid,long> pending=[];
    public long Outstanding { get { lock(gate) return pending.Values.Sum(); } }
    public bool TryReserve(Guid id,long measuredFree,long headroom,long required) {
        if(id==Guid.Empty || measuredFree<0 || headroom<0 || required<0) return false;
        lock(gate) {
            if(pending.ContainsKey(id) || (decimal)measuredFree-headroom-pending.Values.Sum()<required) return false;
            pending.Add(id,required); return true;
        }
    }
    public bool Release(Guid id) { lock(gate) return pending.Remove(id); }
}
