using LocalFirstAiGateway.Scheduling;
using LocalFirstAiGateway.Management;
namespace LocalFirstAiGateway.Routing;

// A protocol adapter declares what the shared routing path may do. In particular,
// an embedding model's vector space must never silently change providers.
public sealed record EndpointPolicy(bool CloudAdapter,bool DurableText,bool ChatArbitration,bool BufferedReplay) {
    public static EndpointPolicy For(string path)=>path switch {
        "/api/chat" or "/v1/chat/completions" => new(true,true,true,true),
        "/api/generate" => new(true,true,false,true),
        "/api/embed" or "/api/embeddings" or "/v1/embeddings" => new(false,false,false,false),
        "/v1/completions" => new(false,false,false,false),
        "/v1/responses" => new(false,false,false,false),
        _ => new(false,false,false,false)
    };
    public static readonly string[] InferencePaths = ["/api/chat", "/api/generate", "/api/embed", "/api/embeddings", "/v1/chat/completions", "/v1/completions", "/v1/embeddings", "/v1/responses"];
    public RoutingProfile Restrict(RoutingProfile profile)=>CloudAdapter?profile:profile with {AllowCloud=false};
    // Admission policy is independent of the wire format and never infers consent
    // from a caller-selected priority. Raw models remain local-only.
    public (RoutingProfile? Profile, InferencePriority Priority) ResolveAdmission(RoutingProfile? profile, InferencePriority requested, bool explicitPriority, bool localOnly, int privateFallbackWaitSeconds = 0) {
        if(profile is null) return (null,requested);
        var restricted=Restrict(profile);
        if(localOnly || RuntimeSettings.IsPrivateProfile(restricted.Name)) {
            restricted=restricted with {
                AllowCloud=false,
                LocalWaitSeconds=restricted.LocalWaitSeconds>0?restricted.LocalWaitSeconds:Math.Max(0,privateFallbackWaitSeconds)
            };
        }
        var priority=restricted.Name is "instant" or "voice" or "voice-private" || !explicitPriority?restricted.Priority:requested;
        return (restricted,priority);
    }
    public static bool AllowBoundedQueueWait(RuntimeSettings cfg,RoutingProfile profile,InferencePriority priority,bool queueFirstApplicable) =>
        profile.LocalWaitSeconds>0 || priority==InferencePriority.Instant && (cfg.PreemptDeferredForInstant || cfg.PreemptBufferedForInstant) ||
        queueFirstApplicable && cfg.Profiles[profile.Name].QueueFirst;
    public static int QueueWaitMilliseconds(RuntimeSettings cfg,RoutingProfile profile) =>
        profile.LocalWaitSeconds>0?checked(profile.LocalWaitSeconds*1000):Math.Max(1,cfg.HandoverPolicyFor(profile.Name).LocalQueueWaitMilliseconds);
    public bool UsesNativeLocalDispatch(RoutingProfile? profile)=>profile is null || !CloudAdapter;
}
