using System.Diagnostics;
using System.Text;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Scheduling;

// All selection, residency changes and inference dispatch take place under the
// existing localGate. The separate ledger protects incremental allocations;
// no reservation is released until the load has completed or been abandoned.
public sealed class ResidentModelManager(ModelLibrary library, DesktopProtection protection)
{
    private static readonly HashSet<string> SamplingOptions=new(StringComparer.Ordinal) {
        "num_ctx","num_predict","seed","temperature","top_k","top_p","min_p","typical_p","repeat_last_n","repeat_penalty","presence_penalty","frequency_penalty","stop","mirostat","mirostat_tau","mirostat_eta"
    };
    private sealed record Ownership(string Digest,long Context,DateTimeOffset LastUsed,DateTimeOffset ProtectedUntil);
    // Accessed only under localGate. Ownership deliberately not persisted.
    private readonly Dictionary<string,Ownership> owned=new(StringComparer.Ordinal);
    private readonly VramReservations reservations=new();
    public bool Owns(ModelLibrary.Model model) => model.Running && !string.IsNullOrEmpty(model.Digest) &&
        model.Digest==model.LoadedDigest && model.LoadedContext is >0 &&
        owned.TryGetValue(ModelLibrary.Canonical(model.Id),out var owner) && owner.Digest==model.Digest && owner.Context==model.LoadedContext;
    public void ForgetOwnership(string model)=>owned.Remove(ModelLibrary.Canonical(model));
    // These two observations surround one gateway-owned operation under localGate.
    // Never adopt a runner already present when the operation begins, and never
    // persist ownership across restart. Exclusive management is an operator assertion.
    public async Task<ModelLibrary.Model?> CaptureColdLoad(string model,RuntimeSettings cfg,CancellationToken ct) {
        if(!(cfg.GamingModelEvictionEnabled || cfg.LocalPoolIdleEvictionEnabled) || !cfg.ExclusiveOllamaModelManagement || !cfg.DesktopProtectionEnabled || !GamingEvictionPolicy.Configured(cfg,model)) return null;
        var key=ModelLibrary.Canonical(model);
        try {
            var current=(await library.Local(ct,true)).FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==key);
            if(current is null || string.IsNullOrEmpty(current.Digest)) return null;
            if(current.Running) { if(!Owns(current)) owned.Remove(key); return null; }
            owned.Remove(key);
            // Reject remote-backed Ollama tags even if they look local in the catalog.
            _=await library.Detail(key,ct);
            return current;
        } catch(Exception e) when(!ct.IsCancellationRequested && (e is SettingsException or HttpRequestException or IOException or OperationCanceledException or System.Text.Json.JsonException or InvalidOperationException)) { return null; }
    }
    public async Task ConfirmColdLoad(ModelLibrary.Model? before,RuntimeSettings cfg,CancellationToken ct) {
        if(before is null || before.Running || !(cfg.GamingModelEvictionEnabled || cfg.LocalPoolIdleEvictionEnabled) || !cfg.ExclusiveOllamaModelManagement || !cfg.DesktopProtectionEnabled) return;
        var key=ModelLibrary.Canonical(before.Id);
        try {
            var after=(await library.Local(ct,true)).FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==key);
            if(after is not null && GamingEvictionPolicy.Candidate(cfg,after,true) && after.Digest==before.Digest)
                owned[key]=new(after.Digest!,after.LoadedContext!.Value,DateTimeOffset.UtcNow,DateTimeOffset.MinValue);
        } catch(Exception e) when(e is SettingsException or HttpRequestException or IOException or OperationCanceledException or System.Text.Json.JsonException or InvalidOperationException) { }
    }
    public sealed record SingleLoadPlan(bool Proceed,string? BlockReason,ModelLibrary.Model? ColdLoadTarget,string[] EvictedModels,IDisposable? Reservation,int? EffectiveContext=null);
    private sealed class ReservationLease(VramReservations reservations,Guid id):IDisposable {
        private int disposed;
        public void Dispose() { if(Interlocked.Exchange(ref disposed,1)==0) reservations.Release(id); }
    }
    // Called only under localGate. Plans single-model warmup/override loads against
    // calibrated VRAM budgets, desktop protection, and verified gateway ownership.
    public async Task<SingleLoadPlan> PrepareSingleModelLoad(string canonicalModel,int? requiredContext,RuntimeSettings cfg,bool instant,bool isProactivePrep,Func<bool> allowed,Func<IDisposable?> enterGpuWork,CancellationToken ct) {
        var key=ModelLibrary.Canonical(canonicalModel);
        if(!(cfg.ExclusiveOllamaModelManagement && cfg.DesktopProtectionEnabled))
            return new(true,null,null,[],null);
        if(!allowed()) return new(false,"desktop_protected_failed",null,[],null);
        ModelLibrary.Model[] inventory;
        try { inventory=await library.Local(ct,strictRunning:true); }
        catch(Exception e) when(!ct.IsCancellationRequested && (e is SettingsException or HttpRequestException or IOException or System.Text.Json.JsonException or InvalidOperationException)) {
            return new(false,"inventory_unavailable",null,[],null);
        }
        Reconcile(inventory);
        var target=inventory.FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==key);
        if(target is null || string.IsNullOrEmpty(target.Digest)) return new(false,"model_not_installed",null,[],null);
        if(Resident(target) && (requiredContext is null || target.LoadedContext==requiredContext))
            return new(true,null,null,[],null);
        var otherResidents=inventory.Where(m=>Resident(m) && ModelLibrary.Canonical(m.Id)!=key).ToArray();
        var plans=ColdLoadPlan.Parse(cfg.LocalPoolColdLoadPlans);
        if(!plans.TryGetValue(key,out var plan)) {
            if(otherResidents.Length>0) return new(false,"uncalibrated_eviction_blocked",null,[],null);
            try { _=await library.Detail(key,ct); }
            catch(Exception e) when(!ct.IsCancellationRequested && (e is SettingsException or HttpRequestException or IOException or System.Text.Json.JsonException or InvalidOperationException)) {
                return new(false,"model_unverified",null,[],null);
            }
            var beforeUncalibrated=await CaptureColdLoad(key,cfg,ct);
            return new(true,null,beforeUncalibrated,[],null);
        }
        if(!plan.Matches(target.Digest)) return new(false,"cold_load_digest_mismatch",null,[],null);
        if(requiredContext is int reqCtx && plan.Context!=reqCtx) {
            if(otherResidents.Length>0) return new(false,"cold_load_context_mismatch",null,[],null);
            try { _=await library.Detail(key,ct); }
            catch(Exception e) when(!ct.IsCancellationRequested && (e is SettingsException or HttpRequestException or IOException or System.Text.Json.JsonException or InvalidOperationException)) {
                return new(false,"model_unverified",null,[],null);
            }
            var beforeCtx=await CaptureColdLoad(key,cfg,ct);
            return new(true,null,beforeCtx,[],null);
        }
        try { _=await library.Detail(key,ct); }
        catch(Exception e) when(!ct.IsCancellationRequested && (e is SettingsException or HttpRequestException or IOException or System.Text.Json.JsonException or InvalidOperationException)) {
            return new(false,"model_unverified",null,[],null);
        }
        var memory=protection.Memory(cfg.GpuAttributionMaxAgeSeconds);
        if(memory is null) return new(false,"gpu_telemetry_unavailable",null,[],null);
        long headroom=(long)cfg.LocalPoolHeadroomMiB*1048576;
        var residents=inventory.Where(Resident).Select(m=> {
            var id=ModelLibrary.Canonical(m.Id); owned.TryGetValue(id,out var owner);
            return new ResidentModel(id,m.VramBytes!.Value,owner is not null && cfg.LocalPoolIdleEvictionEnabled,false,owner?.ProtectedUntil??DateTimeOffset.MaxValue,owner?.LastUsed??DateTimeOffset.MaxValue);
        }).ToArray();
        var now=DateTimeOffset.UtcNow;
        bool preferInstant=instant && !isProactivePrep;
        var allocation=LocalResourcePolicy.Plan(new(now,true,0,false,memory.Value.Total,memory.Value.Used),new(key,plan.PeakBytes,true,false),residents,headroom,reservations.Outstanding,now,preferInstant);
        if(allocation.Decision is not ("fits" or "evict_idle"))
            return new(false,allocation.Decision=="unknown_capacity"?"gpu_telemetry_unavailable":"insufficient_vram_or_unowned_resident",null,[],null);
        var evicted=new List<string>();
        foreach(var evict in allocation.Evict) {
            if(!allowed()) return new(false,"desktop_protected_failed",null,evicted.ToArray(),null);
            inventory=await library.Local(ct,true); Reconcile(inventory);
            if(!owned.TryGetValue(evict,out var owner)) return new(false,"resident_ownership_lost",null,evicted.ToArray(),null);
            if(!preferInstant && owner.ProtectedUntil>DateTimeOffset.UtcNow) return new(false,"resident_protected",null,evicted.ToArray(),null);
            using(var work=enterGpuWork()) { await library.ChangeResidency(evict,checked((int)owner.Context),0,ct); }
            var boundary=Stopwatch.GetTimestamp();
            owned.Remove(evict); evicted.Add(evict);
            inventory=await library.Local(ct,true);
            if(inventory.Any(m=>ModelLibrary.Canonical(m.Id)==evict && m.Running)) return new(false,"eviction_not_confirmed",null,evicted.ToArray(),null);
            memory=await FreshMemory(cfg,boundary,allowed,ct);
            if(memory is null) return new(false,"gpu_telemetry_unavailable",null,evicted.ToArray(),null);
        }
        if(!allowed()) return new(false,"desktop_protected_failed",null,evicted.ToArray(),null);
        memory=protection.Memory(cfg.GpuAttributionMaxAgeSeconds);
        if(memory is null) return new(false,"gpu_telemetry_unavailable",null,evicted.ToArray(),null);
        var reservationId=Guid.NewGuid();
        if(!reservations.TryReserve(reservationId,memory.Value.Total-memory.Value.Used,headroom,plan.PeakBytes))
            return new(false,"insufficient_vram_or_unowned_resident",null,evicted.ToArray(),null);
        var lease=new ReservationLease(reservations,reservationId);
        try {
            var before=await CaptureColdLoad(key,cfg,ct);
            return new(true,null,before,evicted.ToArray(),lease,plan.Context);
        } catch {
            lease.Dispose();
            throw;
        }
    }
    public sealed record Selection(string Model,string Digest,JsonObject Body);
    public static string[] ParsePool(string pool)=>pool.Split(',',StringSplitOptions.RemoveEmptyEntries|StringSplitOptions.TrimEntries).Select(ModelLibrary.Canonical).ToArray();
    private static bool Resident(ModelLibrary.Model m)=>m.LoadedBytes>0 && m.VramBytes>=m.LoadedBytes && m.LoadedContext>0 && !string.IsNullOrEmpty(m.Digest) && m.Digest==m.LoadedDigest;
    private static ModelCapabilities Capabilities(ModelLibrary.Model detail) {
        var caps=detail.Capabilities??[]; ModelCapabilities flags=ModelCapabilities.None;
        if(caps.Contains("completion")) flags|=ModelCapabilities.Text;
        if(caps.Contains("tools")) flags|=ModelCapabilities.Tools;
        if(caps.Contains("structured_outputs")||caps.Contains("json")) flags|=ModelCapabilities.Structured;
        if(caps.Contains("vision")) flags|=ModelCapabilities.Vision;
        if(caps.Contains("thinking")||caps.Contains("reasoning")) flags|=ModelCapabilities.Reasoning;
        return flags;
    }
    public void MarkUse(string model,string digest,bool instant,int residencySeconds) {
        if(!owned.TryGetValue(model,out var owner) || owner.Digest!=digest) return;
        var now=DateTimeOffset.UtcNow;
        owned[model]=owner with {LastUsed=now,ProtectedUntil=instant?now.AddSeconds(residencySeconds):owner.ProtectedUntil};
    }
    private void Reconcile(ModelLibrary.Model[] inventory) {
        foreach(var key in owned.Keys.ToArray()) {
            var m=inventory.FirstOrDefault(x=>ModelLibrary.Canonical(x.Id)==key);
            if(m is null || !Resident(m) || m.Digest!=owned[key].Digest || m.LoadedContext!=owned[key].Context) owned.Remove(key);
        }
    }
    private async Task<(long Total,long Used)?> FreshMemory(RuntimeSettings cfg,long after,Func<bool> allowed,CancellationToken ct) {
        var start=Stopwatch.GetTimestamp();
        while(Stopwatch.GetElapsedTime(start)<TimeSpan.FromSeconds(15)) {
            ct.ThrowIfCancellationRequested();
            if(!allowed()) return null;
            if(protection.Memory(cfg.GpuAttributionMaxAgeSeconds,after) is {} sample) return sample;
            await Task.Delay(150,ct);
        }
        return null;
    }
    public async Task<Selection?> Select(JsonObject input, string pool, RuntimeSettings cfg,CancellationToken ct,
        bool instant=false,Func<bool>? allowed=null,Func<IDisposable>? enterGpuWork=null,bool voiceSessionActive=false) {
        if(input["messages"] is not JsonArray messages || messages.Count==0 || input["options"] is not (null or JsonObject)) return null;
        var options=input["options"] as JsonObject;
        if(options is not null && options.Any(x=>!SamplingOptions.Contains(x.Key))) return null;
        int? context=null; int output=1024;
        if(options?["num_ctx"] is JsonNode ctx) {
            if(ctx is not JsonValue cv || !cv.TryGetValue<int>(out int n) || n<=0) return null;
            context=n;
        }
        if(options?["num_predict"] is JsonNode predict) {
            if(predict is not JsonValue pv || !pv.TryGetValue<int>(out int n) || n<=0) return null;
            output=n;
        }
        // Conservative byte-based prompt estimate, not exact tokenization.
        long needed=(long)Encoding.UTF8.GetByteCount(input.ToJsonString())+64L*messages.Count+output+256;
        var required=ModelCapabilities.Text;
        if(input["tools"] is JsonArray {Count:>0}) required|=ModelCapabilities.Tools;
        if(input["format"] is not null) required|=ModelCapabilities.Structured;
        if(input["think"] is JsonNode think && think.ToString()!="false") required|=ModelCapabilities.Reasoning;
        if(messages.OfType<JsonObject>().Any(m=>m["images"] is JsonArray {Count:>0})) required|=ModelCapabilities.Vision;
        var allow=allowed??(()=>false);
        // Cold loading can implicitly evict runners, so exclusive management and
        // reliable desktop protection are mandatory, not merely an optimization.
        bool canLoad=cfg.ExclusiveOllamaModelManagement && cfg.DesktopProtectionEnabled && enterGpuWork is not null && allow();
        if(!canLoad) owned.Clear();
        var plans=ColdLoadPlan.Parse(cfg.LocalPoolColdLoadPlans);
        var permitted=ParsePool(pool);
        var inventory=await library.Local(ct,strictRunning:true);
        Reconcile(inventory);
        var candidates=new List<LocalModelCandidate>();
        foreach(var m in inventory.Where(m=>permitted.Contains(ModelLibrary.Canonical(m.Id),StringComparer.Ordinal))) {
            ct.ThrowIfCancellationRequested();
            var id=ModelLibrary.Canonical(m.Id);
            bool resident=Resident(m) && m.LoadedContext>=needed && (context is null || m.LoadedContext==context);
            ColdLoadPlan? plan=null;
            if(!resident && (!canLoad || m.Running || !plans.TryGetValue(id,out plan) || !plan.Matches(m.Digest) || plan.Context<needed || (context is not null && plan.Context!=context))) continue;
            ModelLibrary.Model detail;
            try { detail=await library.Detail(m.Id,ct); }
            catch(Exception e) when(e is SettingsException or HttpRequestException or System.Text.Json.JsonException or InvalidOperationException) { continue; }
            long allocated=resident?m.LoadedContext!.Value:plan!.Context;
            candidates.Add(new(id,m.Digest!,Capabilities(detail),Math.Min(allocated,detail.Context??allocated),false,true,resident,resident?0:plan!.PeakBytes,null,null));
        }
        var ranked=LocalModelSelection.Rank(candidates,new(required,needed,permitted),canLoad?"resident_first":"ordered");
        long headroom=(long)cfg.LocalPoolHeadroomMiB*1048576;
        foreach(var picked in ranked) {
            var memory=protection.Memory(cfg.GpuAttributionMaxAgeSeconds);
            if(memory is null) return null;
            if(picked.Resident) {
                if(memory.Value.Total-memory.Value.Used<headroom) continue;
                var resident=inventory.First(m=>ModelLibrary.Canonical(m.Id)==picked.Id);
                return Build(picked.Id,picked.Digest,resident.LoadedContext!.Value);
            }
            if(!canLoad || !allow()) return null;
            var plan=plans[picked.Id];
            var residents=inventory.Where(Resident).Select(m=> {
                var id=ModelLibrary.Canonical(m.Id); owned.TryGetValue(id,out var owner);
                return new ResidentModel(id,m.VramBytes!.Value,owner is not null && cfg.LocalPoolIdleEvictionEnabled,false,owner?.ProtectedUntil??DateTimeOffset.MaxValue,owner?.LastUsed??DateTimeOffset.MaxValue);
            }).ToArray();
            var now=DateTimeOffset.UtcNow;
            var allocation=LocalResourcePolicy.Plan(new(now,true,0,false,memory.Value.Total,memory.Value.Used),new(picked.Id,plan.PeakBytes,true,false),residents,headroom,reservations.Outstanding,now,instant);
            if(allocation.Decision is not ("fits" or "evict_idle")) continue;
            // No mutation until the entire eviction plan is known to fit. Re-read
            // metadata before every unload; never unload an unowned/changed model.
            foreach(var evict in allocation.Evict) {
                if(!allow()) return null;
                inventory=await library.Local(ct,true); Reconcile(inventory);
                if(!owned.TryGetValue(evict,out var owner)) return null;
                if(!instant && owner.ProtectedUntil>DateTimeOffset.UtcNow) return null;
                using(var work=enterGpuWork!()) { await library.ChangeResidency(evict,checked((int)owner.Context),0,ct); }
                var boundary=Stopwatch.GetTimestamp();
                owned.Remove(evict);
                inventory=await library.Local(ct,true);
                if(inventory.Any(m=>ModelLibrary.Canonical(m.Id)==evict && m.Running)) return null;
                memory=await FreshMemory(cfg,boundary,allow,ct); if(memory is null) return null;
            }
            if(!allow()) return null;
            inventory=await library.Local(ct,true); Reconcile(inventory);
            var target=inventory.FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==picked.Id);
            if(target is null || !plan.Matches(target.Digest) || target.Running) return null;
            memory=protection.Memory(cfg.GpuAttributionMaxAgeSeconds);
            if(memory is null) return null;
            var reservation=Guid.NewGuid();
            if(!reservations.TryReserve(reservation,memory.Value.Total-memory.Value.Used,headroom,plan.PeakBytes)) continue;
            try {
                using(var work=enterGpuWork!()) { await library.ChangeResidency(picked.Id,plan.Context,cfg.KeepAliveSeconds,ct); }
                var boundary=Stopwatch.GetTimestamp();
                inventory=await library.Local(ct,true); Reconcile(inventory);
                target=inventory.FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==picked.Id);
                if(target is null || !Resident(target) || !plan.Matches(target.Digest) || target.LoadedContext!=plan.Context || target.VramBytes>plan.PeakBytes) return null;
                // Only explicitly loaded and verified runners are eligible for
                // future eviction. A failed verification is never assumed owned.
                memory=await FreshMemory(cfg,boundary,allow,ct);
                if(memory is null || memory.Value.Total-memory.Value.Used<headroom) return null;
                owned[picked.Id]=new(picked.Digest,plan.Context,DateTimeOffset.UtcNow,DateTimeOffset.MinValue);
                return Build(picked.Id,picked.Digest,plan.Context);
            } finally { reservations.Release(reservation); }
        }
        return null;
        Selection Build(string model,string digest,long allocated) {
            MarkUse(model,digest,instant,Math.Max(cfg.InstantModelResidencySeconds,voiceSessionActive && cfg.VoiceConversationHoldSeconds>0?cfg.VoiceSessionMaxSeconds+cfg.VoiceConversationHoldSeconds:0));
            var body=(JsonObject)input.DeepClone(); body["model"]=model;
            var localOptions=body["options"] as JsonObject??new JsonObject();
            localOptions["num_ctx"]=allocated;
            if(body["options"] is null) body["options"]=localOptions;
            if(canLoad) body["keep_alive"]=$"{Math.Max(cfg.KeepAliveSeconds,instant?Math.Max(cfg.InstantModelResidencySeconds,voiceSessionActive && cfg.VoiceConversationHoldSeconds>0?cfg.VoiceSessionMaxSeconds+cfg.VoiceConversationHoldSeconds:0):0)}s";
            return new(model,digest,body);
        }
    }
}
