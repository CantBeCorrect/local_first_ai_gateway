using LocalFirstAiGateway.Scheduling;
using System.Text;
using System.Net.Http.Json;
using System.Net.Http.Headers;
using System.Text.Json.Nodes;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Diagnostics;

namespace LocalFirstAiGateway.Management;

// Only the configured desktop, Hugging Face Hub and fixed provider endpoints
// are accessed here. No user-supplied catalog URL or upstream response is proxied.
public sealed partial class ModelLibrary(HttpClient client, Uri upstream, string statePath, Func<bool>? nativeEnabled=null)
{
    public sealed record Provider(string Id, string Name, string Endpoint);
    public static readonly Provider[] Providers = [
        new("openai", "OpenAI", "https://api.openai.com/v1/chat/completions"),
        new("openrouter", "OpenRouter", "https://openrouter.ai/api/v1/chat/completions"),
        new("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"),
        new("mistral", "Mistral", "https://api.mistral.ai/v1/chat/completions"),
        new("groq", "Groq", "https://api.groq.com/openai/v1/chat/completions"),
        new("deepseek", "DeepSeek", "https://api.deepseek.com/v1/chat/completions")];
    public sealed record Model(string Id, long? Bytes = null, long? VramBytes = null, string? Parameters = null, string? Quantization = null,
        long? Context = null, decimal? InputPrice = null, decimal? OutputPrice = null, string[]? Capabilities = null, string Source = "unknown", string? Digest = null, long? LoadedBytes = null, string? PriceSource = null, long? LoadedContext=null,string? LoadedDigest=null,bool Running=false,string? OllamaShare=null,long? ExpertCount=null,long? ExpertUsedCount=null,long? MoeCacheMiB=null);
    public sealed record Job(Guid Id, string Model, string Kind, string State, long? Completed = null, long? Total = null, string? Error = null,
        double? Seconds = null, double? TokensPerSecond = null, double? LoadSeconds = null, double? PromptSeconds = null, string Scenario = "simple", bool? CheckPassed = null, int? CalibrationContext = null, int? CalibrationBudgetMiB = null, long? CalibrationSampledPeakBytes = null, long? CalibrationResidentBytes = null, int? CalibrationSamples = null, string? CalibrationPlan = null, bool? CalibrationApplied = null, int? CalibrationRecommendedMiB = null, BackendComparison? Comparison = null);
    private readonly object sync = new();
    private Job[] jobs = Load(statePath);
    private Model[] inventory=[];
    private DateTimeOffset? inventoryAt;
    private bool inventoryOnline;
    private readonly SemaphoreSlim inventoryGate=new(1);
    private long inventoryChecked;
    private AgentHardware? hardware;
    private DateTimeOffset? hardwareAt;
    private readonly Dictionary<string,(DateTimeOffset At,Model[] Models)> remoteCache=new(StringComparer.Ordinal);
    private CancellationTokenSource? active;
    private static Job[] Load(string path) {
        try {
            if(!File.Exists(path)) return [];
            if(new FileInfo(path).Length>1024*1024) throw new IOException();
            return (JsonSerializer.Deserialize<Job[]>(File.ReadAllText(path)) ?? []).Where(j=>j is not null).Take(100).Select(j => j.State is "running" or "waiting_for_desktop" ? j with { State="interrupted", Error="gateway_restarted" } : j).ToArray();
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException or JsonException) { return [new Job(Guid.Empty,"unknown","storage","failed",Error:"job_journal_unreadable")]; }
    }
    public Job[] Jobs { get { lock(sync) return jobs.ToArray(); } }
    private void Save(Job job) {
        lock(sync) {
            var next=jobs.Where(j=>j.Id!=job.Id).Prepend(job).Take(100).ToArray();
            var tmp=statePath+"."+Guid.NewGuid().ToString("N");
            try {
                Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(statePath))!);
                var options=new FileStreamOptions { Mode=FileMode.CreateNew, Access=FileAccess.Write, Share=FileShare.None };
                if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead|UnixFileMode.UserWrite;
                using(var f=new FileStream(tmp,options)) { JsonSerializer.Serialize(f,next); f.Flush(true); }
                File.Move(tmp,statePath,true); jobs=next;
            } finally { File.Delete(tmp); }
        }
    }
    public static bool ValidModel(string? name) => name is {Length:>0 and <=200} && Regex.IsMatch(name, @"\A[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?(?::[A-Za-z0-9][A-Za-z0-9_.-]*)?\z") && !name.StartsWith("gateway-",StringComparison.OrdinalIgnoreCase) && !name.Contains("..") && !name.EndsWith("-cloud",StringComparison.OrdinalIgnoreCase) && !name.EndsWith(":cloud",StringComparison.OrdinalIgnoreCase) && !name.EndsWith("-remote",StringComparison.OrdinalIgnoreCase);
    public static string Canonical(string name) => name.Contains(':') ? name : name+":latest";
    public static bool ValidKey(string? key) => key is {Length:>0 and <=8192} && !key.Any(c=>char.IsWhiteSpace(c)||char.IsControl(c));
    private static long? Long(JsonNode? n) => n is JsonValue v && v.TryGetValue<long>(out var x) && x>=0 ? x:null;
    private static string? Str(JsonNode? n) => n is JsonValue v && v.TryGetValue<string>(out var s) && s is {Length:<=256} && !s.Any(char.IsControl) ? s:null;
    private static string[] Strings(JsonNode? n) => n is JsonArray a ? a.Select(Str).OfType<string>().Take(40).ToArray() : [];
    private static decimal? Price(JsonNode? n) => decimal.TryParse(n?.ToString(), System.Globalization.NumberStyles.Float,System.Globalization.CultureInfo.InvariantCulture,out var p) && p>=0 && p<=1 ? p*1_000_000m:null;
    private async Task<JsonNode> Read(HttpRequestMessage req, CancellationToken ct) {
        using(req) using(var response=await client.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct)) {
            if(!response.IsSuccessStatusCode) throw new SettingsException("Model endpoint returned HTTP "+(int)response.StatusCode);
            await using var source=await response.Content.ReadAsStreamAsync(ct);
            using var buffer=new MemoryStream(); var bytes=new byte[16384]; int n;
            while((n=await source.ReadAsync(bytes,ct))>0) { if(buffer.Length+n>8*1024*1024) throw new SettingsException("Catalog too large."); buffer.Write(bytes,0,n); }
            return JsonNode.Parse(buffer.ToArray()) ?? throw new SettingsException("Invalid catalog.");
        }
    }
    public async Task<Model[]> Discover(Provider provider,string key,CancellationToken ct) {
        if(!ValidKey(key)) throw new SettingsException("Provider key required.");
        using var limit=CancellationTokenSource.CreateLinkedTokenSource(ct); limit.CancelAfter(TimeSpan.FromSeconds(20));
        if(provider.Id=="openrouter") {
            var auth=new HttpRequestMessage(HttpMethod.Get,"https://openrouter.ai/api/v1/key"); auth.Headers.Authorization=new AuthenticationHeaderValue("Bearer",key);
            var verified=await Read(auth,limit.Token); if(verified["data"] is not JsonObject) throw new SettingsException("Unable to verify provider key.");
        }
        var req=new HttpRequestMessage(HttpMethod.Get,provider.Endpoint[..(provider.Endpoint.Length-"chat/completions".Length)]+"models");
        req.Headers.Authorization=new AuthenticationHeaderValue("Bearer",key);
        var doc=await Read(req,limit.Token);
        if(doc["data"] is not JsonArray list) throw new SettingsException("Invalid provider catalog.");
        return list.OfType<JsonObject>().Select(m=> {
            var id=Str(m["id"]); if(string.IsNullOrEmpty(id)) return null;
            if(m["architecture"] is JsonObject architecture && architecture["output_modalities"] is JsonArray outputs && !Strings(outputs).Contains("text")) return null;
            var p=m["pricing"] as JsonObject; var parameters=Strings(m["supported_parameters"]);
            var caps=new List<string>(); if(parameters.Contains("tools")) caps.Add("tools"); if(parameters.Contains("response_format")||parameters.Contains("structured_outputs")) caps.Add("json");
            if(parameters.Contains("reasoning")) caps.Add("reasoning");
            if(m["architecture"] is JsonObject a && Strings(a["input_modalities"]).Contains("image")) caps.Add("vision");
            return new Model(id,Context:Long(m["context_length"]),InputPrice:Price(p?["prompt"]),OutputPrice:Price(p?["completion"]),Capabilities:caps.ToArray(),Source:"provider_reported",PriceSource:p is not null?"provider_reported":null);
        }).OfType<Model>().DistinctBy(m=>m.Id).Take(2000).ToArray();
    }
    public static readonly HttpRequestOptionsKey<bool> InventoryBackend = new("Gateway.InventoryBackend");
    private long inventoryGeneration;
    public void InvalidateInventory() {
        lock(sync) {
            inventoryGeneration++;
            inventory=[]; inventoryOnline=false; inventoryAt=null; inventoryChecked=0;
        }
    }

    private async Task<JsonObject[]> Tags(bool? native,CancellationToken ct) {
        var request=new HttpRequestMessage(HttpMethod.Get,new Uri(upstream,"api/tags"));
        if(native is bool target) request.Options.Set(InventoryBackend,target);
        var tags=await Read(request,ct);
        if(tags["models"] is not JsonArray list) throw new SettingsException("Invalid local catalog.");
        return list.OfType<JsonObject>().Where(m=>ValidModel(Str(m["name"]??m["model"])) && Long(m["size"])>0 &&
            string.IsNullOrWhiteSpace(Str(m["remote_model"])) && string.IsNullOrWhiteSpace(Str(m["remote_host"]))).Take(1000).ToArray();
    }
    public async Task<(HashSet<string> Installed,HashSet<string> Unshared)> HandoffInventory(bool native,CancellationToken ct) {
        static string Tag(JsonObject m)=>Canonical(Str(m["name"]??m["model"])!);
        var downloads=await Tags(true,ct);
        var destination=native ? downloads : await Tags(false,ct);
        // Same name is not proof of identical weights. A destination's saved
        // choices remain valid, but never carry an ambiguous tag across engines.
        var unshared=downloads.Where(m=>Str(m["source"])=="huggingface" && Str(m["ollamaShare"])!="shared");
        return (destination.Select(Tag).ToHashSet(StringComparer.OrdinalIgnoreCase),
                unshared.Select(Tag).ToHashSet(StringComparer.OrdinalIgnoreCase));
    }

    // Caller holds the local execution gate. Check the full runner list rather
    // than joining it with /api/tags, which can hide deleted or unknown runners.
    public async Task ReleaseOllama(RuntimeSettings current,CancellationToken ct) {
        async Task<string[]> Running() {
            var ps=await Read(new(HttpMethod.Get,new Uri(upstream,"api/ps")),ct);
            if(ps["models"] is not JsonArray list) throw new SettingsException("Invalid Ollama runner inventory.");
            return list.Select(item=>{
                var name=Str(item?["name"]??item?["model"]);
                if(!ValidModel(name)) throw new SettingsException("Unrecognized Ollama runner. Stop it before switching.");
                return Canonical(name!);
            }).Distinct(StringComparer.Ordinal).ToArray();
        }
        var running=await Running();
        if(running.Length==0) return;
        if(!current.ExclusiveOllamaModelManagement && running.Any(tag=>!GamingEvictionPolicy.Configured(current,tag)))
            throw new SettingsException("Other Ollama models are loaded. Unload them before switching or enable exclusive management.");
        foreach(var tag in running) await ChangeResidency(tag,null,0,ct);
        // Ollama acknowledges scheduling an unload before its runner has exited.
        while((await Running()).Length!=0) await Task.Delay(100,ct);
    }

    public async Task<bool> RunningWithContext(string model,int? context,bool native,CancellationToken ct) {
        using var request=new HttpRequestMessage(HttpMethod.Get,new Uri(upstream,"api/ps"));
        request.Options.Set(BenchmarkBackend,native);
        var ps=await Read(request,ct);
        return ps["models"] is JsonArray runners && runners.OfType<JsonObject>().Any(m=>
            Str(m["name"]??m["model"]) is string name && Canonical(name)==Canonical(model) &&
            (context==null || Long(m["context_length"])==context));
    }

    public async Task<Model[]> Local(CancellationToken ct,bool strictRunning=false) {
        long generation;
        lock(sync) generation=inventoryGeneration;
        using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct); timeout.CancelAfter(TimeSpan.FromSeconds(5));
        var list=await Tags(null,timeout.Token);
        JsonArray loaded=new();
        try { var ps=await Read(new(HttpMethod.Get,new Uri(upstream,"api/ps")),timeout.Token); loaded=ps["models"] as JsonArray ?? throw new SettingsException("Invalid running model inventory."); }
        catch(Exception e) when(!strictRunning && (e is HttpRequestException or SettingsException or OperationCanceledException or JsonException)) { }
        var result=list.Select(m=> {
            var name=Str(m["name"]??m["model"])!; var running=loaded.OfType<JsonObject>().FirstOrDefault(p=>Str(p["name"]??p["model"]) is string runningName && Canonical(runningName)==Canonical(name));
            var details=m["details"] as JsonObject;
            return new Model(name,Long(m["size"]),Long(running?["size_vram"]),Str(details?["parameter_size"]),Str(details?["quantization_level"]),Source:nativeEnabled?.Invoke()==true ? Str(m["source"]) ?? "native" : "ollama_reported",Digest:Str(m["digest"]),LoadedBytes:Long(running?["size"]),LoadedContext:Long(running?["context_length"]),LoadedDigest:Str(running?["digest"]),Running:running is not null,OllamaShare:nativeEnabled?.Invoke()==true ? Str(m["ollamaShare"]) : null,MoeCacheMiB:Long(running?["moe_cache_mib"]));
        }).ToArray();
        lock(sync) { if(generation!=inventoryGeneration) throw new SettingsException("Backend changed during inventory refresh."); inventory=result; inventoryAt=DateTimeOffset.UtcNow; inventoryOnline=true; }
        return result;
    }
    // Caller owns the gateway's exclusive local execution slot. Empty prompts
    // only: no user text, no synthetic generation, and no arbitrary endpoint.
    public async Task ChangeResidency(string model,int? context,int keepAlive,CancellationToken ct) {
        if(!ValidModel(model) || (context is int c && c<1) || keepAlive<0) throw new SettingsException("Invalid residency request.");
        string payload;
        if(keepAlive==0) payload=JsonSerializer.Serialize(new {model,prompt="",stream=false,keep_alive=0});
        else if(context is int ctx) payload=JsonSerializer.Serialize(new {model,prompt="",stream=false,keep_alive=$"{keepAlive}s",options=new {num_ctx=ctx}});
        else payload=JsonSerializer.Serialize(new {model,prompt="",stream=false,keep_alive=$"{keepAlive}s"});
        var response=await Read(new(HttpMethod.Post,new Uri(upstream,"api/generate")) {
            Content=new StringContent(payload,Encoding.UTF8,"application/json")
        },ct);
        if(response["done"]?.GetValue<bool>()!=true) throw new SettingsException("Residency request incomplete.");
    }
    public async Task<Model> Detail(string model,CancellationToken ct) {
        if(!ValidModel(model)) throw new SettingsException("Invalid model tag.");
        using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct); timeout.CancelAfter(TimeSpan.FromSeconds(10));
        var doc=await Read(new(HttpMethod.Post,new Uri(upstream,"api/show")){Content=JsonContent.Create(new {model})},timeout.Token);
        if(!string.IsNullOrWhiteSpace(Str(doc["remote_model"])) || !string.IsNullOrWhiteSpace(Str(doc["remote_host"])) || Strings(doc["capabilities"]).Contains("cloud")) throw new SettingsException("Cloud-backed Ollama models are not local models.");
        var details=doc["details"] as JsonObject; var info=doc["model_info"] as JsonObject;
        var context=info?.Where(x=>x.Key.EndsWith(".context_length",StringComparison.Ordinal)).Select(x=>Long(x.Value)).FirstOrDefault(x=>x.HasValue);
        var expertCount=info?.Where(x=>x.Key.EndsWith(".expert_count",StringComparison.Ordinal)).Select(x=>Long(x.Value)).FirstOrDefault(x=>x is >0);
        var expertUsedCount=info?.Where(x=>x.Key.EndsWith(".expert_used_count",StringComparison.Ordinal)).Select(x=>Long(x.Value)).FirstOrDefault(x=>x is >0);
        return new Model(model,Parameters:Str(details?["parameter_size"]),Quantization:Str(details?["quantization_level"]),Context:context,Capabilities:Strings(doc["capabilities"]),Source:nativeEnabled?.Invoke()==true ? "native" : "ollama_reported",ExpertCount:expertCount,ExpertUsedCount:expertUsedCount);
    }
    // Best-effort public web catalog, not a stable Ollama API. Only valid library
    // names and exact tags are extracted; no remote markup reaches the client.
    public static Model[] ParseLibrary(string html,string? family) {
        var pattern=family is null ? "href\\s*=\\s*[\"'](/library/[A-Za-z0-9][A-Za-z0-9_.-]*)[\"']" :
            "href\\s*=\\s*[\"'](/library/"+Regex.Escape(family)+":[A-Za-z0-9][A-Za-z0-9_.-]*)[\"']";
        return Regex.Matches(html,pattern,RegexOptions.IgnoreCase,TimeSpan.FromSeconds(1)).Select(m=>m.Groups[1].Value[9..])
            .Where(ValidModel).Distinct(StringComparer.OrdinalIgnoreCase).Take(500).Select(n=>new Model(n,Source:"ollama_public_library")).ToArray();
    }
    public async Task<Model[]> Browse(string? query,string? family,CancellationToken ct) {
        if(nativeEnabled?.Invoke()==true) {
            if(family is null) return (await HuggingFace.Search(client,query ?? "",ct)).Where(ValidModel)
                .Select(id=>new Model(id,Source:"huggingface_repository")).ToArray();
            return (await HuggingFace.Files(client,family,ct)).Where(file=>ValidModel(file.Tag))
                .Select(file=>new Model(file.Tag,Bytes:file.Size,Digest:file.Digest,Source:"huggingface")).ToArray();
        }
        if(query is {Length:>100} || family is not null && (!ValidModel(family) || family.Contains(':') || family.Contains('/'))) throw new SettingsException("Invalid library query.");
        var uri=family is null?new Uri("https://ollama.com/search?q="+Uri.EscapeDataString(query??"")):new Uri("https://ollama.com/library/"+Uri.EscapeDataString(family)+"/tags");
        var key=uri.AbsoluteUri; lock(sync) { if(remoteCache.TryGetValue(key,out var hit) && DateTimeOffset.UtcNow-hit.At<TimeSpan.FromMinutes(15)) return hit.Models; }
        using var limit=CancellationTokenSource.CreateLinkedTokenSource(ct); limit.CancelAfter(TimeSpan.FromSeconds(15));
        using var req=new HttpRequestMessage(HttpMethod.Get,uri); using var response=await client.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,limit.Token);
        if(!response.IsSuccessStatusCode) throw new SettingsException("Public catalog unavailable.");
        await using var stream=await response.Content.ReadAsStreamAsync(limit.Token); using var buffer=new MemoryStream(); var bytes=new byte[16384]; int n;
        while((n=await stream.ReadAsync(bytes,limit.Token))>0) { if(buffer.Length+n>4*1024*1024) throw new SettingsException("Public catalog too large."); buffer.Write(bytes,0,n); }
        var result=ParseLibrary(System.Text.Encoding.UTF8.GetString(buffer.ToArray()),family);
        if(result.Length==0) throw new SettingsException("No parseable library results; enter an exact tag instead.");
        lock(sync) { if(remoteCache.Count>=64) remoteCache.Remove(remoteCache.MinBy(p=>p.Value.At).Key); remoteCache[key]=(DateTimeOffset.UtcNow,result); }
        return result;
    }
    public async Task<Model> RemoteSize(string model,CancellationToken ct) {
        if(!ValidModel(model)) throw new SettingsException("Invalid model tag.");
        if(nativeEnabled?.Invoke()==true) {
            var file=await HuggingFace.Resolve(client,model,ct);
            return new Model(model,Bytes:file.Size,Digest:file.Digest,Source:"huggingface");
        }
        var canonical=Canonical(model); var parts=canonical.Split(':',2); var name=parts[0].Split('/');
        string repo=name.Length==1?"library/"+Uri.EscapeDataString(name[0]):Uri.EscapeDataString(name[0])+"/"+Uri.EscapeDataString(name[1]);
        using var limit=CancellationTokenSource.CreateLinkedTokenSource(ct); limit.CancelAfter(TimeSpan.FromSeconds(10));
        var request=new HttpRequestMessage(HttpMethod.Get,"https://registry.ollama.ai/v2/"+repo+"/manifests/"+Uri.EscapeDataString(parts[1]));
        request.Headers.Accept.ParseAdd("application/vnd.docker.distribution.manifest.v2+json");
        var doc=await Read(request,limit.Token); var layers=doc["layers"] as JsonArray ?? throw new SettingsException("Manifest layers unavailable.");
        var sizes=layers.Select(l=>Long(l?["size"])).ToArray(); long? size=sizes.All(v=>v.HasValue && v.Value<=2_000_000_000_000L) && sizes.Length<=1000?sizes.Sum(v=>v!.Value):null;
        return new Model(model,Bytes:size,Source:"public_registry_manifest");
    }
    public async Task RefreshInventory(bool reachable,CancellationToken ct) {
        if(!reachable) { lock(sync) inventoryOnline=false; return; }
        if(!await inventoryGate.WaitAsync(0,ct)) return;
        try {
            if(inventoryChecked!=0 && Stopwatch.GetElapsedTime(inventoryChecked).TotalSeconds<60) return;
            inventoryChecked=Stopwatch.GetTimestamp();
            try { await Local(ct); } catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { lock(sync) inventoryOnline=false; }
        } finally { inventoryGate.Release(); }
    }
    public Model[] CachedInventory { get { lock(sync) return inventory.ToArray(); } }
    public async Task CheckDiskSpace(string model,CancellationToken ct) {
        if((await Local(ct)).Any(m=>Canonical(m.Id).Equals(Canonical(model),StringComparison.OrdinalIgnoreCase))) return;
        long? free; lock(sync) free=hardwareAt.HasValue && DateTimeOffset.UtcNow-hardwareAt.Value<TimeSpan.FromMinutes(3)?hardware?.DiskFreeBytes:null;
        if(!free.HasValue) return;
        Model? metadata=null;
        try { metadata=await RemoteSize(model,ct); }
        catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { ct.ThrowIfCancellationRequested(); }
        if(metadata?.Bytes is long bytes && bytes>free.Value) throw new SettingsException("Estimated model download exceeds available disk space.");
    }
    public object Health(string activeModel, IEnumerable<string>? overrideModels = null) { lock(sync) {
        bool fresh=inventoryOnline && inventoryAt.HasValue && DateTimeOffset.UtcNow-inventoryAt.Value<TimeSpan.FromMinutes(2);
        bool Missing(string m)=>!string.IsNullOrWhiteSpace(m) && !inventory.Any(x=>Canonical(x.Id).Equals(Canonical(m),StringComparison.OrdinalIgnoreCase));
        var missingOverrides=fresh && overrideModels is not null
            ? overrideModels.Where(m=>!string.IsNullOrWhiteSpace(m)).Select(Canonical).Distinct(StringComparer.OrdinalIgnoreCase).Where(Missing).ToArray()
            : [];
        return new {activeModelMissing=fresh && Missing(activeModel),
            missingOverrideModels=missingOverrides,
            jobFailed=jobs.FirstOrDefault()?.State is "failed" or "interrupted" or "installed_not_selected",inventoryFresh=fresh};
    } }
    public object Hardware() { lock(sync) return new {sample=hardware,receivedAt=hardwareAt,stale=hardwareAt is null || DateTimeOffset.UtcNow-hardwareAt.Value>TimeSpan.FromMinutes(3)}; }
    public (long Total, long Used)? FreshRam() {
        lock(sync) {
            if(hardwareAt is null || DateTimeOffset.UtcNow-hardwareAt.Value>TimeSpan.FromMinutes(3)) return null;
            if(hardware is {RamTotalBytes: long total and > 0, RamFreeBytes: long free and >= 0} && free <= total) return (total, total - free);
            return null;
        }
    }
    public bool ReportHardware(AgentHardware sample) {
        static bool Bytes(long? v)=>v is null or (>=0 and <=2_000_000_000_000_000L);
        if(!Bytes(sample.RamTotalBytes)||!Bytes(sample.RamFreeBytes)||!Bytes(sample.DiskTotalBytes)||!Bytes(sample.DiskFreeBytes)||sample.Gpus is null||sample.Gpus.Length>8 || sample.Gpus.Any(g=>g is null || g.Name is not {Length:>0 and <=128} || g.Name.Any(char.IsControl) || !Bytes(g.VramTotalBytes)||!Bytes(g.VramUsedBytes)||g.TemperatureC is <0 or >150 || g.UtilizationPercent is <0 or >100)) return false;
        lock(sync) { hardware=sample;hardwareAt=DateTimeOffset.UtcNow; } return true;
    }
    public bool Cancel(Guid id) { lock(sync) { if(active is null || jobs.FirstOrDefault()?.Id!=id || jobs[0].State is not ("running" or "waiting_for_desktop")) return false; active.Cancel(); return true; } }
    public Job Begin(string model,string kind,string scenario,CancellationToken stopping,out CancellationToken token,int? calibrationContext=null,int? calibrationBudgetMiB=null) {
        if(!ValidModel(model)||kind is not ("pull" or "select" or "benchmark" or "compare" or "voice" or "delete" or "calibrate") || scenario is not ("simple" or "json" or "tool" or "context")) throw new SettingsException("Invalid local model operation.");
        lock(sync) {
            if(active is not null) throw new SettingsException("Model job already running.");
            if(jobs.FirstOrDefault()?.Kind=="storage") throw new SettingsException("Model job journal needs recovery.");
            var job=new Job(Guid.NewGuid(),Canonical(model),kind,"waiting_for_desktop",Scenario:scenario,CalibrationContext:calibrationContext,CalibrationBudgetMiB:calibrationBudgetMiB); Save(job);
            active=CancellationTokenSource.CreateLinkedTokenSource(stopping); active.CancelAfter(kind=="voice"?TimeSpan.FromMinutes(2):TimeSpan.FromDays(7)); token=active.Token; return job;
        }
    }
    public Job Running(Job job) { lock(sync) { var running=job with {State="running"}; Save(running); active?.CancelAfter(TimeSpan.FromHours(job.Kind is "pull" or "select"?6:1)); return running; } }
    public void Finish(Job job) { lock(sync) { try { Save(job); } finally { active?.Dispose(); active=null; } } }
    // Calibration is local-only, explicitly requested and isolated from other runners.
    // The operator's budget is an admission estimate, not a driver-enforced limit.
    public async Task<Job> Calibrate(Job job,RuntimeSettings cfg,DesktopProtection protection,Func<bool> allowed,CancellationToken ct) {
        const long MiB=1048576;
        if(!cfg.ExclusiveOllamaModelManagement || !cfg.DesktopProtectionEnabled || job.CalibrationContext is not int context || context is <128 or >65536 ||
            job.CalibrationBudgetMiB is not int budget || budget is <1 or >131072) throw new SettingsException("Calibration requires exclusive management, desktop protection, context and VRAM budget.");
        using var limit=CancellationTokenSource.CreateLinkedTokenSource(ct); limit.CancelAfter(TimeSpan.FromMinutes(5));
        var token=limit.Token;
        async Task<bool> NoRunners(CancellationToken t) {
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(t); timeout.CancelAfter(TimeSpan.FromSeconds(5));
            var ps=await Read(new(HttpMethod.Get,new Uri(upstream,"api/ps")),timeout.Token);
            return ps["models"] is JsonArray {Count:0};
        }
        var initial=(await Local(token,true)).SingleOrDefault(x=>Canonical(x.Id)==job.Model);
        if(initial?.Digest is not string digest || !await NoRunners(token)) throw new SettingsException("Calibration requires an installed model and an empty Ollama runner inventory.");
        var detail=await Detail(job.Model,token);
        if(detail.Context is not long supported || supported<context || detail.Capabilities?.Contains("completion")!=true) throw new SettingsException("Model does not confirm the requested context or completion capability.");
        // Validate digest and plan syntax before any GPU operation.
        _=ColdLoadPlan.Parse($"{job.Model}@{context}@{budget}@{digest}");
        if(!allowed()) throw new SettingsException("Calibration blocked by desktop protection or active gateway work.");
        if(protection.CalibrationMemory(cfg.GpuAttributionMaxAgeSeconds) is not {} baseline) throw new SettingsException("Fresh GPU telemetry is unavailable for calibration.");
        if(baseline.External>10 || baseline.Managed>10) throw new SettingsException($"GPU not idle for calibration (external {baseline.External:0.#}%, ollama {baseline.Managed:0.#}%).");
        long headroomBytes=(long)cfg.LocalPoolHeadroomMiB*MiB;
        if(baseline.Total-baseline.Used-headroomBytes<(long)budget*MiB) throw new SettingsException($"Insufficient fresh idle VRAM for calibration budget and headroom ({(baseline.Total-baseline.Used-headroomBytes)/MiB} MiB available vs {budget} MiB budget).");
        long peak=0,last=baseline.Stamp,lastUnidentifiedStamp=0; int samples=0,unidentifiedStreak=0; bool invalid=false; string? abortReason=null;
        using var monitorStop=CancellationTokenSource.CreateLinkedTokenSource(token);
        using var workStop=CancellationTokenSource.CreateLinkedTokenSource(token);
        var workToken=workStop.Token;
        var monitor=Task.Run(async()=>{
            try {
                while(!monitorStop.IsCancellationRequested) {
                    var sample=protection.CalibrationMemory(cfg.GpuAttributionMaxAgeSeconds);
                    if(!allowed()) {abortReason="Calibration stopped: desktop protection, maintenance, power, or another request interrupted calibration.";invalid=true;workStop.Cancel();return;}
                    if(sample is null) {abortReason="Calibration stopped: GPU telemetry became stale or unreliable.";invalid=true;workStop.Cancel();return;}
                    if(sample.Value.Total!=baseline.Total) {abortReason="Calibration stopped: GPU total VRAM changed.";invalid=true;workStop.Cancel();return;}
                    if(sample.Value.ConfirmedExternal>10) {abortReason=$"Calibration stopped: external GPU activity ({sample.Value.ConfirmedExternal:0.#}% > 10%).";invalid=true;workStop.Cancel();return;}
                    if(sample.Value.Unidentified>10) {
                        if(sample.Value.Stamp!=lastUnidentifiedStamp) {lastUnidentifiedStamp=sample.Value.Stamp;unidentifiedStreak++;}
                        // A newly spawned Ollama runner is classified Unidentified for its first PDH window (born > windowStart).
                        // Allow up to 2 distinct samples for process attribution to settle; abort if it persists.
                        if(unidentifiedStreak>2) {abortReason=$"Calibration stopped: persistent unidentified GPU activity ({sample.Value.Unidentified:0.#}% across {unidentifiedStreak} samples).";invalid=true;workStop.Cancel();return;}
                    } else if(sample.Value.Stamp!=lastUnidentifiedStamp) {
                        unidentifiedStreak=0;
                    }
                    if(sample.Value.Used>baseline.Total-headroomBytes) {abortReason=$"Calibration stopped: VRAM headroom exceeded ({(baseline.Total-sample.Value.Used)/MiB} MiB free < {cfg.LocalPoolHeadroomMiB} MiB headroom).";invalid=true;workStop.Cancel();return;}
                    if(sample.Value.Used-baseline.Used>(long)budget*MiB) {abortReason=$"Calibration stopped: incremental VRAM ({(sample.Value.Used-baseline.Used)/MiB} MiB) exceeded {budget} MiB budget.";invalid=true;workStop.Cancel();return;}
                    if(sample.Value.Stamp!=last) {last=sample.Value.Stamp;samples++;peak=Math.Max(peak,Math.Max(0,sample.Value.Used-baseline.Used));}
                    await Task.Delay(100,monitorStop.Token);
                }
            } catch(OperationCanceledException) when(monitorStop.IsCancellationRequested) { }
        });
        Model? resident=null;
        try {
            if(!allowed() || !await NoRunners(workToken)) throw new SettingsException("Desktop changed before calibration load.");
            await ChangeResidency(job.Model,context,45,workToken);
            // Run a fixed synthetic generation at the allocated context, never user
            // prompts or tool calls. Full-context stress is not claimed.
            var reply=await Read(new(HttpMethod.Post,new Uri(upstream,"api/generate")) {Content=JsonContent.Create(new {model=job.Model,prompt="List the first 32 positive integers separated by commas.",stream=false,keep_alive="45s",options=new {num_ctx=context,num_predict=128,temperature=0}})},workToken);
            if(reply["done"]?.GetValue<bool>()!=true || Long(reply["eval_count"]) is not >0) throw new SettingsException("Calibration inference incomplete.");
            var boundary=Stopwatch.GetTimestamp();
            var until=Stopwatch.GetTimestamp();
            while((protection.Memory(cfg.GpuAttributionMaxAgeSeconds,boundary) is null || Volatile.Read(ref samples)<2) && Stopwatch.GetElapsedTime(until)<TimeSpan.FromSeconds(15)) await Task.Delay(100,workToken);
            if(protection.Memory(cfg.GpuAttributionMaxAgeSeconds,boundary) is null) throw new SettingsException("No fresh post-generation memory sample.");
            resident=(await Local(workToken,true)).SingleOrDefault(x=>Canonical(x.Id)==job.Model);
            if(resident is null || !resident.Running || resident.Digest!=digest || resident.LoadedDigest!=digest || resident.LoadedContext!=context ||
                resident.LoadedBytes is not long bytes || bytes<=0 || resident.VramBytes is not long vram || vram<bytes) throw new SettingsException("Calibration runner digest, context or full GPU residency not verified.");
        } catch(OperationCanceledException) when(!ct.IsCancellationRequested && invalid) { throw new SettingsException(abortReason ?? "Calibration stopped: GPU protection, budget or Instant admission changed."); }
        finally { monitorStop.Cancel(); await monitor; }
        if(invalid) throw new SettingsException(abortReason ?? "Calibration stopped: GPU protection, budget or Instant admission changed.");
        if(!allowed() || samples<2 || resident?.VramBytes is not long footprint) throw new SettingsException("Insufficient valid calibration samples or desktop no longer idle.");
        // No cleanup of interrupted or ambiguous runners: their bounded keepalive
        // expires naturally. On successful verified operation only, unload under
        // the same exclusive gate and recheck identity immediately before mutation.
        var plan=ColdLoadPlan.Calibrated(job.Model,context,digest,peak,footprint,budget);
        var confirmed=(await Local(token,true)).SingleOrDefault(x=>Canonical(x.Id)==job.Model);
        if(!allowed() || confirmed is null || !confirmed.Running || confirmed.Digest!=digest || confirmed.LoadedDigest!=digest || confirmed.LoadedContext!=context)
            throw new SettingsException("Calibration runner changed before cleanup.");
        await ChangeResidency(job.Model,context,0,token);
        if(!await NoRunners(token)) throw new SettingsException("Calibration runner did not unload cleanly.");
        return job with {State="completed",CalibrationSampledPeakBytes=peak,CalibrationResidentBytes=footprint,CalibrationSamples=samples,CalibrationPlan=plan,CalibrationApplied=false,CalibrationRecommendedMiB=ColdLoadPlan.RecommendedMiB(peak,footprint),CheckPassed=true};
    }
    public async Task<Job> Execute(Job job,CancellationToken ct) {
        if(job.Kind is "pull" or "select") {
            if((await Local(ct)).Any(m=>Canonical(m.Id).Equals(job.Model,StringComparison.OrdinalIgnoreCase))) return job with {State="completed"};
            using var req=new HttpRequestMessage(HttpMethod.Post,new Uri(upstream,"api/pull")){Content=JsonContent.Create(new {model=job.Model,stream=true})};
            using var response=await client.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct);
            if(!response.IsSuccessStatusCode) throw new SettingsException("Model pull failed.");
            await using var stream=await response.Content.ReadAsStreamAsync(ct);
            using var reader=new StreamReader(stream); bool success=false; var last=Stopwatch.GetTimestamp();
            while(await reader.ReadLineAsync(ct) is string line) {
                if(line.Length>65536) throw new SettingsException("Invalid pull progress."); var node=JsonNode.Parse(line);
                if(node?["error"] is not null) throw new SettingsException("Model pull failed.");
                if(Str(node?["status"])=="success") success=true;
                job=job with {Completed=Long(node?["completed"]),Total=Long(node?["total"])};
                if(Stopwatch.GetElapsedTime(last).TotalSeconds>=1) {Save(job);last=Stopwatch.GetTimestamp();}
            }
            if(!success || !(await Local(ct)).Any(m=>Canonical(m.Id).Equals(job.Model,StringComparison.OrdinalIgnoreCase))) throw new SettingsException("Model not confirmed installed.");
        } else if(job.Kind=="delete") {
            using var req=new HttpRequestMessage(HttpMethod.Delete,new Uri(upstream,"api/delete")){Content=JsonContent.Create(new {model=job.Model})};
            using var response=await client.SendAsync(req,ct); if(!response.IsSuccessStatusCode) throw new SettingsException("Delete failed.");
            // Removing a native download can reveal the read-only Ollama tag underneath.
            if((await Local(ct)).Any(m=>Canonical(m.Id).Equals(job.Model,StringComparison.OrdinalIgnoreCase) &&
                !(nativeEnabled?.Invoke()==true && m.Source=="ollama_import"))) throw new SettingsException("Model remains installed.");
        } else {
            // Explicit benchmark only: fixed synthetic content, no actual tool execution,
            // no cloud transport, and no user conversation state.
            if(!(await Local(ct)).Any(m=>Canonical(m.Id).Equals(job.Model,StringComparison.OrdinalIgnoreCase))) throw new SettingsException("Benchmark requires an installed local model.");
            _=await Detail(job.Model,ct);
            var started=Stopwatch.GetTimestamp();
            object body; string endpoint; bool? passed=null;
            if(job.Scenario=="json") {
                endpoint="api/chat"; body=new {model=job.Model,messages=new[]{new {role="user",content="Return a JSON object with the integer result of 6 times 7 in the field result."}},format=new {type="object",properties=new {result=new {type="integer"}},required=new[]{"result"}},stream=false,options=new {num_predict=128,temperature=0},keep_alive="0s"};
            } else if(job.Scenario=="tool") {
                endpoint="api/chat"; body=new {model=job.Model,messages=new[]{new {role="user",content="Call the get_number tool with key alpha. Do not guess its result."}},tools=new[]{new {type="function",function=new {name="get_number",description="Read a number by key",parameters=new {type="object",properties=new {key=new {type="string"}},required=new[]{"key"}}}}},stream=false,options=new {num_predict=256,temperature=0},keep_alive="0s"};
            } else {
                endpoint="api/generate"; var prompt=job.Scenario=="context"?"The secret marker for this synthetic test is ZEBRA-42.\n"+string.Concat(Enumerable.Repeat("An ordinary sentence about a table and a chair. ",250))+"\nReturn the secret marker only.":"List the first ten positive integers, separated by commas.";
                body=new {model=job.Model,prompt,stream=false,options=new {num_predict=64,temperature=0},keep_alive="0s"};
            }
            var node=await Read(new(HttpMethod.Post,new Uri(upstream,endpoint)){Content=JsonContent.Create(body)},ct);
            if(node["done"]?.GetValue<bool>()!=true) throw new SettingsException("Benchmark incomplete.");
            if(job.Scenario=="json") {
                try { passed=JsonNode.Parse(node["message"]?["content"]?.GetValue<string>()??"")?["result"]?.GetValue<int>()==42; }
                catch(Exception e) when(e is JsonException or InvalidOperationException or FormatException) {passed=false;}
            } else if(job.Scenario=="tool") {
                var calls=node["message"]?["tool_calls"] as JsonArray;
                passed=calls?.Count==1 && Str(calls[0]?["function"]?["name"])=="get_number" && Str(calls[0]?["function"]?["arguments"]?["key"])=="alpha";
            } else if(job.Scenario=="context") passed=node["response"]?.GetValue<string>()?.Contains("ZEBRA-42",StringComparison.Ordinal)==true;
            var count=Long(node["eval_count"]); var duration=Long(node["eval_duration"]);
            job=job with {Seconds=Stopwatch.GetElapsedTime(started).TotalSeconds,TokensPerSecond=duration is >0 && count.HasValue?count.Value*1e9/duration.Value:null,LoadSeconds=Long(node["load_duration"])/1e9,PromptSeconds=Long(node["prompt_eval_duration"])/1e9,CheckPassed=passed};
        }
        return job with {State="completed"};
    }
}

public sealed record ModelDiscoveryRequest(string Provider,string? ApiKey);
public sealed record ModelAddRequest(string Provider,string Model,string? ApiKey,bool Confirm,bool Enable=false,bool? SupportsTools=null,bool? SupportsJson=null);
public sealed record ModelDetailRequest(string Model);
public sealed record ModelJobRequest(string Model,string Kind,bool Confirm,bool Wake=false,bool Benchmark=false,string Scenario="simple",int? CalibrationContext=null,int? CalibrationBudgetMiB=null,bool ApplyCalibration=false,VoiceInput? Voice=null);
public sealed record ModelLoadRequest(string Model,bool Confirm,int? Context=null,int? KeepAliveSeconds=null,bool Wake=false,bool UnloadOthers=false);
public sealed record ModelUnloadRequest(string? Model=null,bool Confirm=false);

public sealed record AgentGpu(string Name,long? VramTotalBytes,long? VramUsedBytes,int? TemperatureC,int? UtilizationPercent);
public sealed record AgentHardware(long? RamTotalBytes,long? RamFreeBytes,long? DiskTotalBytes,long? DiskFreeBytes,AgentGpu[] Gpus);
public sealed record ModelBrowseRequest(string? Query,string? Family);
