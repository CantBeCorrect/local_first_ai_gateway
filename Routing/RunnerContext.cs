using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Routing;

// Only the bounded numeric context requirement is learned. Never persist prompts,
// arbitrary request options, headers or credentials. Unknown contexts remain unknown.
public sealed record ContextSelection(int? Requested, int? Effective, string Source) {
    public bool Authoritative => Source is "explicit" or "configured" or "learned";
    public static ContextSelection Resolve(JsonObject input,int configured,int? learned,int? resident) {
        if(input["options"] is JsonObject options && options.ContainsKey("num_ctx")) {
            var requested=RunnerContext.Requested(input);
            return new(requested,requested,requested is null?"invalid":"explicit");
        }
        if(configured>0) return new(null,configured,"configured");
        if(learned is int n) return new(null,n,"learned");
        return resident is int loaded?new(null,loaded,"resident"):new(null,null,"unknown");
    }
}

public sealed class RunnerContext(string path, ILogger log)
{
    private const int MaxEntries = 64;
    private readonly object gate=new();
    private sealed record Preference(string Model,int Context,string? Digest=null,DateTimeOffset? UpdatedAt=null);
    private sealed record StoreDocument(int Version,List<Preference> Entries);
    private readonly Dictionary<string,Preference> entries=new(StringComparer.Ordinal);
    private bool loaded;
    public static int? Requested(JsonObject input) => input["options"] is JsonObject options
        ? ReadContext(options["num_ctx"]) : null;
    private static int? ReadContext(JsonNode? node) {
        if(node is not JsonValue v || v.GetValueKind()!=JsonValueKind.Number) return null;
        if(v.TryGetValue<int>(out var n)) return Valid(n)?n:null;
        // HA's NumberSelector produces floats (e.g. 16384.0). Accept equivalent
        // whole JSON numbers, not quoted numbers, booleans or fractional values.
        // Bounding the representation to 28 characters avoids decimal rounding
        // of a long fractional mantissa into an otherwise valid integer.
        var raw=v.ToJsonString();
        if(raw.Length>28 || !decimal.TryParse(raw,NumberStyles.Float,CultureInfo.InvariantCulture,out var number)
            || number<1 || number>2_097_152 || decimal.Truncate(number)!=number) return null;
        return (int)number;
    }
    private static bool Valid(int n)=>n is >=1 and <= 2_097_152;
    private static string? NormalizeDigest(string? digest) {
        if(string.IsNullOrWhiteSpace(digest)) return null;
        var trimmed=digest.Trim();
        if(trimmed.StartsWith("sha256:",StringComparison.OrdinalIgnoreCase)) trimmed=trimmed[7..];
        return trimmed.Length>0 && trimmed.Length<=128 ? trimmed.ToLowerInvariant() : null;
    }
    private static string CanonicalKey(string model) => string.IsNullOrWhiteSpace(model) ? "" : ModelLibrary.Canonical(model.Trim());
    private void EnsureLoaded() {
        if(loaded) return;
        loaded=true;
        try {
            if(!File.Exists(path) || new FileInfo(path).Length>32768) return;
            var raw=File.ReadAllText(path);
            var node=JsonNode.Parse(raw);
            if(node is not JsonObject obj) return;
            if(obj["Entries"] is JsonArray || obj["entries"] is JsonArray) {
                var doc=JsonSerializer.Deserialize<StoreDocument>(raw, new JsonSerializerOptions(JsonSerializerDefaults.Web) { PropertyNameCaseInsensitive=true });
                if(doc?.Entries is not null) {
                    foreach(var p in doc.Entries.Take(MaxEntries)) {
                        if(p is not null && !string.IsNullOrWhiteSpace(p.Model) && Valid(p.Context)) {
                            var key=CanonicalKey(p.Model);
                            entries[key]=p with { Model=key, Digest=NormalizeDigest(p.Digest) };
                        }
                    }
                }
            } else {
                var legacy=JsonSerializer.Deserialize<Preference>(raw, new JsonSerializerOptions(JsonSerializerDefaults.Web) { PropertyNameCaseInsensitive=true });
                if(legacy is not null && !string.IsNullOrWhiteSpace(legacy.Model) && Valid(legacy.Context)) {
                    var key=CanonicalKey(legacy.Model);
                    entries[key]=legacy with { Model=key, Digest=NormalizeDigest(legacy.Digest) };
                }
            }
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException or JsonException) { log.LogWarning("Runner context preference unavailable ({Type})",e.GetType().Name); }
    }
    private void Persist() {
        var snapshot=new StoreDocument(2,entries.Values.OrderByDescending(e=>e.UpdatedAt??DateTimeOffset.MinValue).Take(MaxEntries).ToList());
        string tmp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
        try {
            var dir=Path.GetDirectoryName(Path.GetFullPath(path));
            if(!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            var options=new FileStreamOptions { Mode=FileMode.CreateNew, Access=FileAccess.Write, Share=FileShare.None };
            if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead|UnixFileMode.UserWrite;
            using(var file=new FileStream(tmp,options)) { JsonSerializer.Serialize(file,snapshot); file.Flush(true); }
            File.Move(tmp,path,true);
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException) { log.LogWarning("Runner context preference not saved ({Type})",e.GetType().Name); }
        finally { try { File.Delete(tmp); } catch(Exception e) when(e is IOException or UnauthorizedAccessException) { } }
    }
    public int? Learned(string model) => Learned(model,null);
    public int? Learned(string model,string? digest) {
        if(string.IsNullOrWhiteSpace(model)) return null;
        var key=CanonicalKey(model);
        var normDigest=NormalizeDigest(digest);
        lock(gate) {
            EnsureLoaded();
            if(!entries.TryGetValue(key,out var pref)) return null;
            if(normDigest is not null && pref.Digest is not null && !string.Equals(pref.Digest,normDigest,StringComparison.OrdinalIgnoreCase)) return null;
            return pref.Context;
        }
    }
    public void Confirm(string model,int requested,int? resident) => Confirm(model,requested,resident,null);
    public void Confirm(string model,int requested,int? resident,string? digest) {
        if(string.IsNullOrWhiteSpace(model) || !Valid(requested) || requested!=resident) return;
        var key=CanonicalKey(model);
        var normDigest=NormalizeDigest(digest);
        lock(gate) {
            EnsureLoaded();
            if(entries.TryGetValue(key,out var existing) && existing.Context==requested && existing.Digest==normDigest) return;
            if(!entries.ContainsKey(key) && entries.Count>=MaxEntries) {
                var oldest=entries.MinBy(kv=>kv.Value.UpdatedAt??DateTimeOffset.MinValue).Key;
                entries.Remove(oldest);
            }
            entries[key]=new(key,requested,normDigest,DateTimeOffset.UtcNow);
            Persist();
        }
    }
    public bool Invalidate(string model,string? newDigest=null) {
        if(string.IsNullOrWhiteSpace(model)) return false;
        var key=CanonicalKey(model);
        var normDigest=NormalizeDigest(newDigest);
        lock(gate) {
            EnsureLoaded();
            if(!entries.TryGetValue(key,out var existing)) return false;
            if(normDigest is not null && existing.Digest is not null && string.Equals(existing.Digest,normDigest,StringComparison.OrdinalIgnoreCase)) return false;
            if(!entries.Remove(key)) return false;
            Persist();
            return true;
        }
    }
    public IReadOnlyDictionary<string,(int Context,string? Digest)> Snapshot() {
        lock(gate) {
            EnsureLoaded();
            return entries.ToDictionary(kv=>kv.Key,kv=>(kv.Value.Context,kv.Value.Digest),StringComparer.Ordinal);
        }
    }
    public static int? Loaded(JsonNode? model) => ReadContext(model?["context_length"]);
    public static bool Compatible(bool resident,int? loaded,int? required)=>resident && (required is null || loaded==required);
}
