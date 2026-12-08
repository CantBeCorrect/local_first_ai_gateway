using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Scheduling;

// Explicit calibration, not an estimate inferred from downloaded file size.
// tag@context@peakMiB@digest, comma separated. Digest changes invalidate it.
public sealed record ColdLoadPlan(string Model,int Context,long PeakBytes,string Digest)
{
    public static IReadOnlyDictionary<string,ColdLoadPlan> Parse(string? value) {
        if(value is null || value.Length>255) throw new SettingsException("Invalid cold-load plans (maximum 255 characters).");
        var result=new Dictionary<string,ColdLoadPlan>(StringComparer.Ordinal);
        foreach(var part in value.Split(',',StringSplitOptions.RemoveEmptyEntries|StringSplitOptions.TrimEntries)) {
            var fields=part.Split('@');
            if(fields.Length!=4 || !ModelLibrary.ValidModel(fields[0]) || !int.TryParse(fields[1],out var ctx) || ctx<128 || ctx>1048576 ||
                !long.TryParse(fields[2],out var mib) || mib<1 || mib>131072) throw new SettingsException("Use tag@context@peakMiB@digest for each cold-load plan.");
            var digest=fields[3]; if(digest.StartsWith("sha256:",StringComparison.Ordinal)) digest=digest[7..];
            if(digest.Length!=64 || !digest.All(Uri.IsHexDigit)) throw new SettingsException("A full SHA-256 model digest is required.");
            var model=ModelLibrary.Canonical(fields[0]);
            if(!result.TryAdd(model,new(model,ctx,mib*1048576,digest.ToLowerInvariant()))) throw new SettingsException("Duplicate cold-load plan.");
        }
        return result;
    }
    // A sampled high-water mark cannot establish an upper bound on unobserved
    // transient allocations. Keep the administrator's conservative budget as
    // the reservation; require the measured footprint plus margin to fit it.
    public static int RecommendedMiB(long sampledPeak,long residentBytes) {
        const long MiB=1048576;
        if(sampledPeak<=0 || residentBytes<=0) throw new SettingsException("Missing calibration measurements.");
        decimal measured=Math.Max(sampledPeak,residentBytes);
        return checked((int)Math.Ceiling((measured+Math.Max(256m*MiB,Math.Ceiling(measured*0.15m)))/MiB));
    }
    public static string Calibrated(string model,int context,string digest,long sampledPeak,long residentBytes,int budgetMiB) {
        if(sampledPeak<=0 || residentBytes<=0 || budgetMiB is <1 or >131072) throw new SettingsException("Missing calibration measurements or invalid budget.");
        if(RecommendedMiB(sampledPeak,residentBytes)>budgetMiB) throw new SettingsException("Observed VRAM plus safety margin exceeds calibration budget.");
        var normalized=digest.StartsWith("sha256:",StringComparison.Ordinal)?digest[7..]:digest;
        var result=$"{ModelLibrary.Canonical(model)}@{context}@{budgetMiB}@{normalized.ToLowerInvariant()}";
        _=Parse(result); return result;
    }
    public static string ReplaceCalibration(string current,string candidate) {
        var plan=Parse(candidate).Values.Single();
        var remaining=current.Split(',',StringSplitOptions.RemoveEmptyEntries|StringSplitOptions.TrimEntries)
            .Where(x=>!string.Equals(ModelLibrary.Canonical(x.Split('@')[0]),plan.Model,StringComparison.Ordinal));
        var combined=string.Join(",",remaining.Append(candidate));
        _=Parse(combined); return combined;
    }
    public bool Matches(string? digest) => digest is not null && string.Equals(Digest,digest.StartsWith("sha256:",StringComparison.Ordinal)?digest[7..]:digest,StringComparison.OrdinalIgnoreCase);
}
