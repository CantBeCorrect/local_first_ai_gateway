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
    public const int MaxToolCalls = 32;
    public const int MaxToolArgumentsBytes = 256 * 1024;
    private static readonly UTF8Encoding StrictUtf8 = new(false,true);

    public static bool IsMeaningfulVisibleText(string text) {
        if(string.IsNullOrWhiteSpace(text)) return false;
        int nonWhitespace=0;
        foreach(var ch in text) {
            if(char.IsLetterOrDigit(ch)) return true;
            if(!char.IsWhiteSpace(ch)) nonWhitespace++;
        }
        return nonWhitespace>=12;
    }
    // Check declared tool names, argument objects, and a deterministic subset of
    // JSON Schema constraints (required, additionalProperties:false, primitive type, enum).
    // Full JSON Schema remains client-owned.
    public bool ValidFor(JsonObject input) {
        try {
            if(Assistant["tool_calls"] is JsonArray {Count:>0} calls) {
                if(calls.Count>MaxToolCalls || input["tools"] is not JsonArray definitions) return false;
                var declared=new Dictionary<string,JsonObject?>(StringComparer.Ordinal);
                foreach(var def in definitions) {
                    if(def?["function"] is JsonObject fn && fn["name"] is JsonValue nv && nv.TryGetValue<string>(out var name) && !string.IsNullOrWhiteSpace(name))
                        declared.TryAdd(name, fn["parameters"] as JsonObject);
                }
                var seenIds=new HashSet<string>(StringComparer.Ordinal);
                foreach(var c in calls) {
                    if(c is not JsonObject call || call["function"] is not JsonObject fn) return false;
                    var name=fn["name"]?.GetValue<string>();
                    if(name is null || !declared.TryGetValue(name, out var schema)) return false;
                    if(call["id"] is JsonValue idVal && idVal.TryGetValue<string>(out var idStr) && !string.IsNullOrEmpty(idStr) && !seenIds.Add(idStr)) return false;
                    if(fn["arguments"] is not JsonObject args) return false;
                    if(Encoding.UTF8.GetByteCount(args.ToJsonString())>MaxToolArgumentsBytes) return false;
                    if(schema is not null && !MatchesSchemaSubset(args, schema)) return false;
                }
            } else if(input["format"] is JsonObject || input["format"]?.ToString()=="json" || (input["response_format"] is JsonObject rf && (rf["type"]?.ToString() is "json_schema" or "json_object"))) {
                using var json=JsonDocument.Parse(Assistant["content"]?.GetValue<string>()??"");
                if((input["format"]?.ToString()=="json" || input["response_format"]?["type"]?.ToString()=="json_object") && json.RootElement.ValueKind!=JsonValueKind.Object) return false;
            }
            return true;
        } catch(Exception e) when(e is JsonException or InvalidOperationException or ArgumentException) { return false; }
    }
    private static bool MatchesSchemaSubset(JsonObject args, JsonObject schema) {
        if(schema["required"] is JsonArray required) {
            foreach(var item in required) {
                if(item is not JsonValue rv || !rv.TryGetValue<string>(out var key) || !args.ContainsKey(key)) return false;
            }
        }
        var props=schema["properties"] as JsonObject;
        if(schema["additionalProperties"] is JsonValue ap && ap.TryGetValue<bool>(out var allowExtra) && !allowExtra && props is not null) {
            foreach(var kv in args) if(!props.ContainsKey(kv.Key)) return false;
        }
        if(props is not null) {
            foreach(var kv in args) {
                if(props[kv.Key] is not JsonObject propSchema) continue;
                if(propSchema["type"] is JsonValue tv && tv.TryGetValue<string>(out var expectedType) && !MatchesType(kv.Value, expectedType)) return false;
                if(propSchema["enum"] is JsonArray enumValues && !enumValues.Any(e=>JsonNode.DeepEquals(e, kv.Value))) return false;
            }
        }
        return true;
    }
    private static bool MatchesType(JsonNode? value, string expectedType) => expectedType switch {
        "null" => value is null,
        "object" => value is JsonObject,
        "array" => value is JsonArray,
        "string" => value is JsonValue v && v.GetValueKind()==JsonValueKind.String,
        "boolean" => value is JsonValue v && v.GetValueKind() is JsonValueKind.True or JsonValueKind.False,
        "number" => value is JsonValue v && v.GetValueKind()==JsonValueKind.Number,
        "integer" => value is JsonValue v && v.GetValueKind()==JsonValueKind.Number && (v.TryGetValue<long>(out _) || (decimal.TryParse(v.ToJsonString(), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var d) && decimal.Truncate(d)==d)),
        _ => true
    };
    public static bool ShouldStripToolCallPreamble(string path, string? profileName) =>
        path == "/api/chat" && profileName is "instant" or "voice" or "voice-private";

    // Strip spoken pre-tool narration from buffered tool-call turns so voice clients
    // (e.g. Home Assistant Assist streaming TTS) do not start TTS on internal narration
    // before the tools execute and the final assistant reply arrives.
    public NativeChatCandidate WithoutToolCallPreamble() {
        if(Assistant["tool_calls"] is not JsonArray {Count:>0}) return this;
        if(Assistant["content"] is not JsonValue cv || !cv.TryGetValue<string>(out var text) || string.IsNullOrEmpty(text)) return this;
        var cleanedAssistant=(JsonObject)Assistant.DeepClone();
        cleanedAssistant["content"]="";
        if(!Streaming) {
            var obj=JsonNode.Parse(StrictUtf8.GetString(Body.Span))!.AsObject();
            if(obj["message"] is JsonObject msg) msg["content"]="";
            return new(Encoding.UTF8.GetBytes(obj.ToJsonString()),cleanedAssistant,false);
        }
        var kept=new StringBuilder();
        using var reader=new StringReader(StrictUtf8.GetString(Body.Span));
        while(reader.ReadLine() is string line) {
            if(string.IsNullOrWhiteSpace(line)) continue;
            var frame=JsonNode.Parse(line)!.AsObject();
            bool isDone=frame["done"]?.GetValue<bool>()==true;
            var msg=frame["message"] as JsonObject;
            bool hasCalls=msg?["tool_calls"] is JsonArray {Count:>0};
            bool hasThinking=(msg?["thinking"] is JsonValue tv && tv.TryGetValue<string>(out var t) && !string.IsNullOrEmpty(t))
                || (msg?["reasoning_content"] is JsonValue rv && rv.TryGetValue<string>(out var r) && !string.IsNullOrEmpty(r));
            if(!isDone && !hasCalls && !hasThinking) continue;
            if(msg is not null && msg.ContainsKey("content")) msg["content"]="";
            kept.Append(frame.ToJsonString()).Append('\n');
        }
        return new(Encoding.UTF8.GetBytes(kept.ToString()),cleanedAssistant,true);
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
