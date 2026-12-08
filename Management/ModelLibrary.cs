using System.Net.Http.Json;
using System.Net.Http.Headers;
using System.Text.Json.Nodes;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Diagnostics;

namespace LocalFirstAiGateway.Management;

// Only the explicitly configured Ollama upstream and fixed provider endpoints
// are accessed here. No user-supplied catalog URL or upstream response is proxied.
public sealed class ModelLibrary(HttpClient client, Uri upstream, string statePath)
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
        long? Context = null, decimal? InputPrice = null, decimal? OutputPrice = null, string[]? Capabilities = null, string Source = "unknown", string? Digest = null, long? LoadedBytes = null, string? PriceSource = null);
    public sealed record Job(Guid Id, string Model, string Kind, string State, long? Completed = null, long? Total = null, string? Error = null,
        double? Seconds = null, double? TokensPerSecond = null, double? LoadSeconds = null, double? PromptSeconds = null, string Scenario = "simple", bool? CheckPassed = null);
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
    public async Task<Model[]> Local(CancellationToken ct) {
        using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct); timeout.CancelAfter(TimeSpan.FromSeconds(5));
        var tags=await Read(new(HttpMethod.Get,new Uri(upstream,"api/tags")),timeout.Token);
        if(tags["models"] is not JsonArray list) throw new SettingsException("Invalid local catalog.");
        JsonArray loaded=new();
        try { var ps=await Read(new(HttpMethod.Get,new Uri(upstream,"api/ps")),timeout.Token); loaded=ps["models"] as JsonArray ?? new(); }
        catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException) { }
        var result=list.OfType<JsonObject>().Where(m=>ValidModel(Str(m["name"]??m["model"])) && Long(m["size"])>0 && string.IsNullOrWhiteSpace(Str(m["remote_model"])) && string.IsNullOrWhiteSpace(Str(m["remote_host"]))).Take(1000).Select(m=> {
            var name=Str(m["name"]??m["model"])!; var running=loaded.OfType<JsonObject>().FirstOrDefault(p=>Str(p["name"]??p["model"])==name);
            var details=m["details"] as JsonObject;
            return new Model(name,Long(m["size"]),Long(running?["size_vram"]),Str(details?["parameter_size"]),Str(details?["quantization_level"]),Source:"ollama_reported",Digest:Str(m["digest"]),LoadedBytes:Long(running?["size"]));
        }).ToArray();
        lock(sync) { inventory=result; inventoryAt=DateTimeOffset.UtcNow; inventoryOnline=true; }
        return result;
    }
    public async Task<Model> Detail(string model,CancellationToken ct) {
        if(!ValidModel(model)) throw new SettingsException("Invalid model tag.");
        using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct); timeout.CancelAfter(TimeSpan.FromSeconds(10));
        var doc=await Read(new(HttpMethod.Post,new Uri(upstream,"api/show")){Content=JsonContent.Create(new {model})},timeout.Token);
        if(!string.IsNullOrWhiteSpace(Str(doc["remote_model"])) || !string.IsNullOrWhiteSpace(Str(doc["remote_host"])) || Strings(doc["capabilities"]).Contains("cloud")) throw new SettingsException("Cloud-backed Ollama models are not local models.");
        var details=doc["details"] as JsonObject; var info=doc["model_info"] as JsonObject;
        var context=info?.Where(x=>x.Key.EndsWith(".context_length",StringComparison.Ordinal)).Select(x=>Long(x.Value)).FirstOrDefault(x=>x.HasValue);
        return new Model(model,Parameters:Str(details?["parameter_size"]),Quantization:Str(details?["quantization_level"]),Context:context,Capabilities:Strings(doc["capabilities"]),Source:"ollama_reported");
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
    public object Health(string activeModel) { lock(sync) {
        bool fresh=inventoryOnline && inventoryAt.HasValue && DateTimeOffset.UtcNow-inventoryAt.Value<TimeSpan.FromMinutes(2);
        return new {activeModelMissing=fresh && !string.IsNullOrWhiteSpace(activeModel) && !inventory.Any(m=>Canonical(m.Id).Equals(Canonical(activeModel),StringComparison.OrdinalIgnoreCase)),
            jobFailed=jobs.FirstOrDefault()?.State is "failed" or "interrupted" or "installed_not_selected",inventoryFresh=fresh};
    } }
    public object Hardware() { lock(sync) return new {sample=hardware,receivedAt=hardwareAt,stale=hardwareAt is null || DateTimeOffset.UtcNow-hardwareAt.Value>TimeSpan.FromMinutes(3)}; }
    public bool ReportHardware(AgentHardware sample) {
        static bool Bytes(long? v)=>v is null or (>=0 and <=2_000_000_000_000_000L);
        if(!Bytes(sample.RamTotalBytes)||!Bytes(sample.RamFreeBytes)||!Bytes(sample.DiskTotalBytes)||!Bytes(sample.DiskFreeBytes)||sample.Gpus is null||sample.Gpus.Length>8 || sample.Gpus.Any(g=>g is null || g.Name is not {Length:>0 and <=128} || g.Name.Any(char.IsControl) || !Bytes(g.VramTotalBytes)||!Bytes(g.VramUsedBytes)||g.TemperatureC is <0 or >150 || g.UtilizationPercent is <0 or >100)) return false;
        lock(sync) { hardware=sample;hardwareAt=DateTimeOffset.UtcNow; } return true;
    }
    public bool Cancel(Guid id) { lock(sync) { if(active is null || jobs.FirstOrDefault()?.Id!=id || jobs[0].State is not ("running" or "waiting_for_desktop")) return false; active.Cancel(); return true; } }
    public Job Begin(string model,string kind,string scenario,CancellationToken stopping,out CancellationToken token) {
        if(!ValidModel(model)||kind is not ("pull" or "select" or "benchmark" or "delete") || scenario is not ("simple" or "json" or "tool" or "context")) throw new SettingsException("Invalid local model operation.");
        lock(sync) {
            if(active is not null) throw new SettingsException("Model job already running.");
            if(jobs.FirstOrDefault()?.Kind=="storage") throw new SettingsException("Model job journal needs recovery.");
            var job=new Job(Guid.NewGuid(),Canonical(model),kind,"waiting_for_desktop",Scenario:scenario); Save(job);
            active=CancellationTokenSource.CreateLinkedTokenSource(stopping); active.CancelAfter(TimeSpan.FromDays(7)); token=active.Token; return job;
        }
    }
    public Job Running(Job job) { lock(sync) { var running=job with {State="running"}; Save(running); active?.CancelAfter(TimeSpan.FromHours(job.Kind is "pull" or "select"?6:1)); return running; } }
    public void Finish(Job job) { lock(sync) { try { Save(job); } finally { active?.Dispose(); active=null; } } }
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
            if((await Local(ct)).Any(m=>Canonical(m.Id).Equals(job.Model,StringComparison.OrdinalIgnoreCase))) throw new SettingsException("Model remains installed.");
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
public sealed record ModelJobRequest(string Model,string Kind,bool Confirm,bool Wake=false,bool Benchmark=false,string Scenario="simple");

public sealed record AgentGpu(string Name,long? VramTotalBytes,long? VramUsedBytes,int? TemperatureC,int? UtilizationPercent);
public sealed record AgentHardware(long? RamTotalBytes,long? RamFreeBytes,long? DiskTotalBytes,long? DiskFreeBytes,AgentGpu[] Gpus);
public sealed record ModelBrowseRequest(string? Query,string? Family);
