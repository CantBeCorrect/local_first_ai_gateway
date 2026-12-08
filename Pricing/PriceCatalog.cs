using System.Globalization;
using System.Text.Json;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Pricing;

public sealed record TokenPrice(decimal Input, decimal Output);
public sealed record CatalogSnapshot(DateTimeOffset FetchedAt, Dictionary<string,TokenPrice> Prices);
public sealed record PriceQuote(decimal? Input, decimal? Output, string Source, DateTimeOffset? FetchedAt, bool Stale);

/// <summary>Public price metadata only. Never sends credentials, model names, or inference content to catalogues.</summary>
public sealed class PriceCatalog(string path, HttpClient http, ILogger log, TimeProvider? clock = null)
{
    private readonly TimeProvider time = clock ?? TimeProvider.System;
    private readonly SemaphoreSlim gate = new(1);
    private readonly object sync = new();
    private Dictionary<string,CatalogSnapshot> snapshots = Load(path);
    private readonly Dictionary<string,string> failures = new(StringComparer.Ordinal);
    private readonly Dictionary<string,DateTimeOffset> attempts = new(StringComparer.Ordinal);
    private static readonly Dictionary<string,string> Sources = new(StringComparer.Ordinal) {
        ["litellm"] = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json",
        ["openrouter"] = "https://openrouter.ai/api/v1/models"
    };
    private static Dictionary<string,CatalogSnapshot> Load(string file) {
        try {
            if (!File.Exists(file) || new FileInfo(file).Length > 32*1024*1024) return new(StringComparer.Ordinal);
            var data = JsonSerializer.Deserialize<Dictionary<string,CatalogSnapshot>>(File.ReadAllText(file),SettingsStore.Json);
            if (data is null || data.Any(kv => !Sources.ContainsKey(kv.Key) || kv.Value is null || kv.Value.Prices is null || kv.Value.Prices.Values.Any(p=>p is null || !Valid(p.Input) || !Valid(p.Output)))) return new(StringComparer.Ordinal);
            return data;
        } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException) { return new(StringComparer.Ordinal); }
    }
    private static bool Valid(decimal price) => price is >= 0 and <= 1000000;
    // Match canonical HTTPS hosts, never provider labels or substring matches.
    public static (string Source,string Key)? Lookup(CloudProvider provider, CloudModel model) {
        if (!Uri.TryCreate(provider.Endpoint,UriKind.Absolute,out var uri) || uri.Scheme!="https" || !uri.IsDefaultPort) return null;
        var host=uri.IdnHost.ToLowerInvariant();
        if (host=="openrouter.ai") return ("openrouter",model.Model);
        var prefix=host switch { "api.openai.com"=>"openai", "generativelanguage.googleapis.com"=>"gemini", "api.anthropic.com"=>"anthropic", "api.groq.com"=>"groq", "api.deepseek.com"=>"deepseek", "api.mistral.ai"=>"mistral", "api.x.ai"=>"xai", _=>null };
        return prefix is null ? null : ("litellm",prefix+"/"+model.Model);
    }
    public static Dictionary<string,TokenPrice> Parse(string source, JsonElement root) {
        var result=new Dictionary<string,TokenPrice>(StringComparer.Ordinal);
        static bool Price(JsonElement obj,string key,out decimal value) {
            value=0;
            if (!obj.TryGetProperty(key,out var node)) return false;
            decimal unit=0;
            if (node.ValueKind==JsonValueKind.Number ? !node.TryGetDecimal(out unit) : node.ValueKind!=JsonValueKind.String || !decimal.TryParse(node.GetString(),NumberStyles.Float,CultureInfo.InvariantCulture,out unit)) return false;
            if (unit<0 || unit>1) return false;
            value=unit*1000000m; return Valid(value);
        }
        if (source=="openrouter") {
            foreach(var model in root.GetProperty("data").EnumerateArray()) {
                if (model.ValueKind!=JsonValueKind.Object || !model.TryGetProperty("id",out var id) || id.ValueKind!=JsonValueKind.String || !model.TryGetProperty("pricing",out var p) || p.ValueKind!=JsonValueKind.Object) continue;
                if (Price(p,"prompt",out var i) && Price(p,"completion",out var o)) result[id.GetString()!]=new(i,o);
            }
        } else if (source=="litellm") {
            foreach(var item in root.EnumerateObject()) {
                var p=item.Value;
                if (p.ValueKind!=JsonValueKind.Object || !p.TryGetProperty("litellm_provider",out var provider) || provider.ValueKind!=JsonValueKind.String || !Price(p,"input_cost_per_token",out var i) || !Price(p,"output_cost_per_token",out var o)) continue;
                var name=provider.GetString()!;
                // Canonical provider namespace; do not strip a different provider's prefix.
                var key=item.Name.StartsWith(name+"/",StringComparison.Ordinal) ? item.Name : name+"/"+item.Name;
                result[key]=new(i,o);
            }
        } else throw new ArgumentException("Unknown price source.");
        if (result.Count==0) throw new JsonException("Empty price catalogue.");
        return result;
    }
    public PriceQuote Quote(RuntimeSettings cfg,CloudProvider p,CloudModel m) {
        // Existing explicitly configured prices remain overrides. A partial override is unknown.
        if (m.InputUsdPerMillion is not null || m.OutputUsdPerMillion is not null) return new(m.InputUsdPerMillion,m.OutputUsdPerMillion,"manual",null,false);
        var lookup=Lookup(p,m);
        if (!cfg.AutomaticPricingEnabled || lookup is null) return new(null,null,"unknown",null,false);
        lock(sync) {
            var (source,key)=lookup.Value;
            if (!snapshots.TryGetValue(source,out var snapshot) || !snapshot.Prices.TryGetValue(key,out var price)) return new(null,null,"unknown",null,false);
            var stale=time.GetUtcNow()-snapshot.FetchedAt>TimeSpan.FromHours(cfg.PricingMaxAgeHours) || snapshot.FetchedAt>time.GetUtcNow().AddMinutes(5);
            return new(stale?null:price.Input,stale?null:price.Output,source,snapshot.FetchedAt,stale);
        }
    }
    public CloudModel Effective(RuntimeSettings cfg,CloudProvider p,CloudModel m) {
        var q=Quote(cfg,p,m); return m with {InputUsdPerMillion=q.Input,OutputUsdPerMillion=q.Output};
    }
    public object Status(RuntimeSettings cfg,CurrencyView? currency=null) {
        lock(sync) return new { enabled=cfg.AutomaticPricingEnabled, sources=Sources.Keys.Select(s=>new {source=s,lastSuccess=snapshots.GetValueOrDefault(s)?.FetchedAt,lastAttempt=attempts.TryGetValue(s,out var t)?(DateTimeOffset?)t:null,error=failures.GetValueOrDefault(s)}).ToArray(), models=cfg.Providers.SelectMany(p=>p.Models.Select(m=>{
            var quote=Quote(cfg,p,m); decimal? rate=currency is null?1m:currency.UsdToDisplay;
            return new {provider=p.Id,model=m.Id,quote,displayQuote=new {input=quote.Input*rate,output=quote.Output*rate,currency=currency?.DisplayCurrency??"USD"}};
        })).ToArray() };
    }
    public async Task RefreshAsync(RuntimeSettings cfg,bool force,CancellationToken ct) {
        if (!cfg.AutomaticPricingEnabled) return;
        if (!await gate.WaitAsync(0,ct)) return;
        try {
            var wanted=cfg.Providers.Where(p=>p.Enabled).SelectMany(p=>p.Models.Where(m=>m.Enabled && m.InputUsdPerMillion is null && m.OutputUsdPerMillion is null).Select(m=>Lookup(p,m)?.Source)).OfType<string>().Distinct().ToArray();
            foreach(var source in wanted) {
                var now=time.GetUtcNow();
                lock(sync) {
                    if (!force && attempts.TryGetValue(source,out var attempt) && now-attempt<TimeSpan.FromMinutes(5)) continue;
                    if (!force && snapshots.TryGetValue(source,out var cached) && now-cached.FetchedAt<TimeSpan.FromHours(cfg.PricingRefreshHours)) continue;
                    attempts[source]=now;
                }
                try {
                    using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct); timeout.CancelAfter(TimeSpan.FromSeconds(20));
                    using var request=new HttpRequestMessage(HttpMethod.Get,Sources[source]); request.Headers.UserAgent.ParseAdd("LocalFirstAiGateway/0.8");
                    using var response=await http.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,timeout.Token); response.EnsureSuccessStatusCode();
                    await using var stream=await response.Content.ReadAsStreamAsync(timeout.Token);
                    using var buffer=new MemoryStream(); var bytes=new byte[65536]; int n;
                    while ((n=await stream.ReadAsync(bytes.AsMemory(),timeout.Token))!=0) { if(buffer.Length+n>16*1024*1024) throw new JsonException("Price catalogue too large."); buffer.Write(bytes,0,n); }
                    using var json=JsonDocument.Parse(buffer.ToArray()); var parsed=Parse(source,json.RootElement);
                    lock(sync) {
                        var next=new Dictionary<string,CatalogSnapshot>(snapshots,StringComparer.Ordinal) {[source]=new(time.GetUtcNow(),parsed)};
                        var full=Path.GetFullPath(path); Directory.CreateDirectory(Path.GetDirectoryName(full)!); var temp=full+"."+Guid.NewGuid().ToString("N")+".tmp";
                        try { File.WriteAllText(temp,JsonSerializer.Serialize(next,SettingsStore.Json)); File.Move(temp,full,true); snapshots=next; failures.Remove(source); }
                        finally { File.Delete(temp); }
                    }
                } catch (Exception ex) when (!ct.IsCancellationRequested && ex is HttpRequestException or IOException or UnauthorizedAccessException or JsonException or InvalidOperationException or KeyNotFoundException or OperationCanceledException) {
                    lock(sync) failures[source]="refresh_failed";
                    log.LogWarning("Price catalogue refresh failed for {Source}: {Type}",source,ex.GetType().Name);
                }
            }
        } finally { gate.Release(); }
    }
    public async Task RunAsync(Func<RuntimeSettings> settings,CancellationToken ct) {
        try { while(!ct.IsCancellationRequested) { await RefreshAsync(settings(),false,ct); await Task.Delay(TimeSpan.FromSeconds(30),ct); } }
        catch(OperationCanceledException) when(ct.IsCancellationRequested) { }
    }
}
