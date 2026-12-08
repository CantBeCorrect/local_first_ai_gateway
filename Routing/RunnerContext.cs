using System.Text.Json;
using System.Text.Json.Nodes;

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
    private readonly object gate=new();
    private sealed record Preference(string Model,int Context);
    private Preference? preference;
    private bool loaded;
    public static int? Requested(JsonObject input) => input["options"] is JsonObject options &&
        options["num_ctx"] is JsonValue v && v.TryGetValue<int>(out var n) && Valid(n) ? n : null;
    private static bool Valid(int n)=>n is >=1 and <= 2_097_152;
    public int? Learned(string model) {
        lock(gate) {
            if(!loaded) {
                loaded=true;
                try {
                    if(File.Exists(path) && new FileInfo(path).Length<=4096) {
                        var p=JsonSerializer.Deserialize<Preference>(File.ReadAllText(path));
                        if(p is not null && Valid(p.Context)) preference=p;
                    }
                } catch(Exception e) when(e is IOException or UnauthorizedAccessException or JsonException) { log.LogWarning("Runner context preference unavailable ({Type})",e.GetType().Name); }
            }
            return preference?.Model==model?preference.Context:null;
        }
    }
    public void Confirm(string model,int requested,int? resident) {
        if(!Valid(requested) || requested!=resident) return;
        lock(gate) {
            if(Learned(model)==requested) return;
            var next=new Preference(model,requested);
            string tmp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
            try {
                var options=new FileStreamOptions { Mode=FileMode.CreateNew, Access=FileAccess.Write, Share=FileShare.None };
                if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead|UnixFileMode.UserWrite;
                using(var file=new FileStream(tmp,options)) { JsonSerializer.Serialize(file,next); file.Flush(true); }
                File.Move(tmp,path,true); preference=next;
            } catch(Exception e) when(e is IOException or UnauthorizedAccessException) { log.LogWarning("Runner context preference not saved ({Type})",e.GetType().Name); }
            finally { try { File.Delete(tmp); } catch(Exception e) when(e is IOException or UnauthorizedAccessException) { } }
        }
    }
    public static int? Loaded(JsonNode? model) => model?["context_length"] is JsonValue v && v.TryGetValue<int>(out var n) && Valid(n)?n:null;
    public static bool Compatible(bool resident,int? loaded,int? required)=>resident && (required is null || loaded==required);
}
