using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

/// <summary>Validate a complete bounded Ollama chat response without executing tools or
/// changing conversation state. The original response bytes are preserved for delivery.
/// Ordinary text streaming may select at a validated first-content frame boundary.</summary>
public sealed record NativeChatCandidate(ReadOnlyMemory<byte> Body, JsonObject Assistant, bool Streaming)
{
    public const int MaxBytes = 4 * 1024 * 1024;
    private static readonly UTF8Encoding StrictUtf8 = new(false,true);
    // Check native tool declarations and JSON syntax. Arbitrary caller-supplied JSON
    // schemas are passed to both providers; full schema validation remains client-owned.
    public bool ValidFor(JsonObject input) {
        try {
            if(Assistant["tool_calls"] is JsonArray {Count:>0} calls) {
                if(input["tools"] is not JsonArray definitions) return false;
                var allowed=definitions.Select(x=>x?["function"]?["name"]?.GetValue<string>()).Where(x=>x is not null).ToHashSet(StringComparer.Ordinal);
                if(calls.Any(c=>!allowed.Contains(c?["function"]?["name"]?.GetValue<string>()))) return false;
            } else if(input["format"] is JsonObject || input["format"]?.ToString()=="json" || (input["response_format"] is JsonObject rf && (rf["type"]?.ToString() is "json_schema" or "json_object"))) {
                using var json=JsonDocument.Parse(Assistant["content"]?.GetValue<string>()??"");
                if((input["format"]?.ToString()=="json" || input["response_format"]?["type"]?.ToString()=="json_object") && json.RootElement.ValueKind!=JsonValueKind.Object) return false;
            }
            return true;
        } catch(Exception e) when(e is JsonException or InvalidOperationException or ArgumentException) { return false; }
    }
    // Preserve native response format and terminal usage/timing fields for callers
    // that asked for JSON but whose local upstream was internally streamed.
    public NativeChatCandidate AsNonStreamingNative() {
        if(!Streaming) return this;
        JsonObject? terminal=null; var thinking=new StringBuilder();
        using var reader=new StringReader(StrictUtf8.GetString(Body.Span));
        while(reader.ReadLine() is string line) {
            if(string.IsNullOrWhiteSpace(line)) continue;
            var frame=JsonNode.Parse(line)!.AsObject(); terminal=frame;
            if(frame["message"]?["thinking"] is JsonValue v && v.TryGetValue<string>(out var part)) thinking.Append(part);
        }
        var result=terminal??throw new InvalidOperationException("Missing terminal frame.");
        var message=(JsonObject)Assistant.DeepClone();
        if(message["tool_calls"] is JsonArray {Count:0}) message.Remove("tool_calls");
        if(thinking.Length>0) message["thinking"]=thinking.ToString();
        result["message"]=message;
        return new(Encoding.UTF8.GetBytes(result.ToJsonString()),Assistant,false);
    }
    public static NativeChatCandidate? Parse(ReadOnlyMemory<byte> body, bool streaming)
    {
        if(body.IsEmpty || body.Length>MaxBytes) return null;
        try {
            var content=new StringBuilder(); var calls=new JsonArray(); bool done=false;
            bool Read(JsonNode? node) {
                if(done || node is not JsonObject obj || obj.ContainsKey("error")) return false;
                if(obj["done"] is not JsonValue end || !end.TryGetValue<bool>(out var finished)) return false;
                if(obj["message"] is JsonObject message) {
                    if(message["role"]?.GetValue<string>()!="assistant") return false;
                    if(message["content"] is JsonNode text) {
                        if(text is not JsonValue value || !value.TryGetValue<string>(out var part) || part is null) return false;
                        content.Append(part);
                    }
                    if(message["tool_calls"] is JsonNode tools) {
                        if(tools is not JsonArray list || list.Count+calls.Count>32) return false;
                        foreach(var call in list) {
                            if(call is not JsonObject entry || entry["function"] is not JsonObject fn ||
                                fn["name"] is not JsonValue name || !name.TryGetValue<string>(out var n) ||
                                string.IsNullOrWhiteSpace(n) || n.Length>256 || fn["arguments"] is not JsonObject) return false;
                            calls.Add(entry.DeepClone());
                        }
                    }
                } else if(obj["message"] is not null || !finished) return false;
                done=finished;
                if(done && calls.Count>0 && obj["done_reason"]?.GetValue<string>()=="length") return false;
                return true;
            }
            var bodyText=StrictUtf8.GetString(body.Span);
            if(streaming) {
                using var reader=new StringReader(bodyText);
                while(reader.ReadLine() is string line) {
                    if(string.IsNullOrWhiteSpace(line)) continue;
                    if(!Read(JsonNode.Parse(line))) return null;
                }
            } else if(!Read(JsonNode.Parse(bodyText))) return null;
            if(!done || (content.Length==0 && calls.Count==0)) return null;
            return new(body.ToArray(),new JsonObject{["role"]="assistant",["content"]=content.ToString(),["tool_calls"]=calls},streaming);
        } catch(Exception e) when(e is JsonException or InvalidOperationException or ArgumentException or FormatException) { return null; }
    }
}
