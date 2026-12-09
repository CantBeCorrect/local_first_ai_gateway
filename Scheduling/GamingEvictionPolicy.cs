using LocalFirstAiGateway.Management;
namespace LocalFirstAiGateway.Scheduling;

public sealed record GamingEvictionStatus(string State,int EvictedCount,string? Model,string? Reason);

public static class GamingEvictionPolicy {
    // GPU load is a proxy for gaming/external workload, not game identification.
    // No action on unknown/stale data, recovery, managed activity or a fenced runner.
    public static bool Eligible(RuntimeSettings cfg,DesktopProtectionStatus status,bool gpuWorkActive,bool fenced) =>
        cfg.GamingModelEvictionEnabled && cfg.DesktopProtectionEnabled && cfg.ExclusiveOllamaModelManagement &&
        !gpuWorkActive && !fenced && status.State=="external_busy" && status.AgeSeconds is double age && age<=cfg.GpuAttributionMaxAgeSeconds &&
        status.ExternalPercent is double external && external>=cfg.ExternalGpuThresholdPercent && status.ManagedOllamaPercent is >=0 and <=1 && (status.UnidentifiedPercent is null or <=1);

    public static bool Configured(RuntimeSettings cfg,string model) {
        if(!ModelLibrary.ValidModel(model)) return false;
        var id=ModelLibrary.Canonical(model);
        return (!string.IsNullOrEmpty(cfg.LocalModel) && ModelLibrary.Canonical(cfg.LocalModel)==id) ||
            cfg.Profiles.Values.Any(p=>
                (!string.IsNullOrEmpty(p.LocalModelOverride) && ModelLibrary.Canonical(p.LocalModelOverride)==id) ||
                ResidentModelManager.ParsePool(p.LocalPool).Contains(id,StringComparer.Ordinal));
    }
    public static bool Candidate(RuntimeSettings cfg,ModelLibrary.Model model,bool gatewayOwned) {
        if(!gatewayOwned || !model.Running || model.LoadedBytes is not >0 || model.VramBytes is not >0 || model.LoadedContext is not (>=1 and <=int.MaxValue) ||
            string.IsNullOrEmpty(model.Digest) || model.Digest!=model.LoadedDigest || !ModelLibrary.ValidModel(model.Id)) return false;
        return Configured(cfg,model.Id);
    }
}
