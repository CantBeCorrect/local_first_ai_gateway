using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

// A deliberately single-choice, stateless Chat Completions adapter. The raw
// provider bytes are preserved; the normalized assistant exists only for exact
// accepted-prefix correlation and validation, never as backend conversation state.
public static class OpenAiChatCandidate
{
    private static readonly UTF8Encoding StrictUtf8=new(false,true);
    // Only for the validated, stateless single-choice response shape. This is
    // format adaptation, not a claim that the upstream generated in real time.
    public static string AsStreamingResponse(JsonObject complete,bool includeUsage) {
        if(Parse(Encoding.UTF8.GetBytes(complete.ToJsonString()),false) is null) throw new IOException("Invalid buffered chat response.");
        var choice=complete["choices"]![0]!.AsObject();
        var delta=(JsonObject)choice["message"]!.DeepClone();
        if(delta["tool_calls"] is JsonArray calls) for(int i=0;i<calls.Count;i++) calls[i]!["index"]=i;
        JsonObject Frame(JsonArray choices) {
            var frame=new JsonObject{["object"]="chat.completion.chunk",["choices"]=choices};
            foreach(var key in new[]{"id","model","created","system_fingerprint","service_tier"}) if(complete[key] is JsonValue value) frame[key]=value.DeepClone();
            return frame;
        }
        var text=new StringBuilder();
        void Append(JsonObject frame)=>text.Append("data: ").Append(frame.ToJsonString()).Append("\n\n");
        Append(Frame(new JsonArray(new JsonObject{["index"]=0,["delta"]=delta,["finish_reason"]=null})));
        Append(Frame(new JsonArray(new JsonObject{["index"]=0,["delta"]=new JsonObject(),["finish_reason"]=choice["finish_reason"]!.DeepClone()})));
        if(includeUsage && complete["usage"] is JsonObject usage) { var frame=Frame(new JsonArray()); frame["usage"]=usage.DeepClone(); Append(frame); }
        text.Append("data: [DONE]\n\n"); return text.ToString();
    }

    public static NativeChatCandidate? Parse(ReadOnlyMemory<byte> body,bool streaming) {
        if(body.IsEmpty || body.Length>NativeChatCandidate.MaxBytes) return null;
        try {
            var accumulator=new OpenAiStreamAccumulator();
            if(streaming) {
                using var reader=new StringReader(StrictUtf8.GetString(body.Span));
                while(reader.ReadLine() is string line) accumulator.ReadLine(line);
                if(!accumulator.Done) return null;
            } else accumulator.ReadComplete(JsonNode.Parse(body.Span));
            var assistant=accumulator.Assistant();
            return assistant is null?null:new(body.ToArray(),assistant,streaming);
        } catch(Exception e) when(e is IOException or JsonException or InvalidOperationException or ArgumentException or FormatException or OverflowException) { return null; }
    }
}

public sealed class OpenAiStreamAccumulator
{
    private sealed class Call {
        public string Id=""; public string Type="";
        public StringBuilder Name=new(); public StringBuilder Arguments=new();
    }
    private readonly StringBuilder content=new();
    private readonly SortedDictionary<int,Call> calls=new();
    private string? finish;
    private bool pendingEvent, eventContent;
    public bool Done { get; private set; }
    public bool UsableText { get; private set; }
    public bool HasCalls=>calls.Count>0;
    public bool HasFinish=>finish is not null;
    public void ReadLine(string line) {
        if(string.IsNullOrWhiteSpace(line)) {
            pendingEvent=false; UsableText|=eventContent; eventContent=false; return;
        }
        if(line.StartsWith(':')) return;
        if(!line.StartsWith("data:",StringComparison.Ordinal) || pendingEvent || Done) throw new IOException("Unsupported or incomplete SSE event.");
        pendingEvent=true;
        var payload=line[5..].TrimStart();
        if(payload.TrimEnd()=="[DONE]") {
            if(finish is null) throw new IOException("SSE ended before completion.");
            Done=true; return;
        }
        ReadEnvelope(JsonNode.Parse(payload),true);
    }
    public void ReadComplete(JsonNode? node) {
        ReadEnvelope(node,false); Done=true;
    }
    private void ReadEnvelope(JsonNode? node,bool streaming) {
        if(node is not JsonObject obj || obj.ContainsKey("error") || obj["choices"] is not JsonArray choices) throw new IOException("Invalid chat response.");
        if(choices.Count==0 && streaming && finish is not null && obj["usage"] is JsonObject) return;
        if(choices.Count!=1 || choices[0] is not JsonObject choice || finish is not null) throw new IOException("Invalid choice count or completion sequence.");
        if(choice["index"] is JsonNode index && index.GetValue<int>()!=0) throw new IOException("Unexpected choice index.");
        if(choice[streaming?"delta":"message"] is not JsonObject message) throw new IOException("Missing assistant message.");
        if(message["role"] is JsonNode role && role.GetValue<string>()!="assistant" || !streaming && message["role"]?.GetValue<string>()!="assistant") throw new IOException("Invalid assistant role.");
        if(message["content"] is JsonNode text) {
            if(text is not JsonValue v || !v.TryGetValue<string>(out var value) || value is null) throw new IOException("Invalid assistant content.");
            content.Append(value); eventContent|=value.Length>0;
        }
        if(message["tool_calls"] is JsonNode tools) {
            if(tools is not JsonArray array || array.Count>32) throw new IOException("Invalid tool calls.");
            for(int i=0;i<array.Count;i++) {
                if(array[i] is not JsonObject entry) throw new IOException("Invalid tool call.");
                int number=streaming?(entry["index"]?.GetValue<int>()??throw new IOException("Tool index missing.")):i;
                if(number is <0 or >=32) throw new IOException("Tool index outside bounds.");
                if(!calls.TryGetValue(number,out var call)) calls.Add(number,call=new());
                if(entry["id"] is JsonNode id) {
                    var next=id.GetValue<string>();
                    if(call.Id.Length>0 && call.Id!=next) throw new IOException("Tool ID changed."); call.Id=next;
                }
                if(entry["type"] is JsonNode type) {
                    var next=type.GetValue<string>(); if(next!="function") throw new IOException("Server-executed tool unsupported."); call.Type=next;
                }
                if(entry["function"] is JsonObject fn) {
                    if(fn["name"] is JsonNode name) {
                        var piece=name.GetValue<string>();
                        if(call.Name.Length+piece.Length>256) throw new IOException("Tool name exceeds limit.");
                        call.Name.Append(piece);
                    }
                    if(fn["arguments"] is JsonNode args) {
                        var piece=args.GetValue<string>();
                        if(call.Arguments.Length+piece.Length>NativeChatCandidate.MaxToolArgumentsBytes) throw new IOException("Tool arguments exceed limit.");
                        call.Arguments.Append(piece);
                    }
                } else if(entry["function"] is not null || !streaming) throw new IOException("Invalid tool function.");
            }
        }
        if(choice["finish_reason"] is JsonNode reason) finish=reason.GetValue<string>();
        if(!streaming && finish is null) throw new IOException("Incomplete chat completion.");
    }
    public JsonObject? Assistant() {
        if(!Done || finish is null || (content.Length==0 && calls.Count==0)) return null;
        if(calls.Count>0 && finish!="tool_calls" && finish!="stop") return null;
        var tools=new JsonArray(); var seenIds=new HashSet<string>(StringComparer.Ordinal); int next=0;
        foreach(var (index,call) in calls) {
            if(index!=next++ || call.Id.Length==0 || !seenIds.Add(call.Id) || call.Type!="function" || call.Name.Length is <1 or >256 || JsonNode.Parse(call.Arguments.ToString()) is not JsonObject args) return null;
            tools.Add(new JsonObject { ["id"]=call.Id,["type"]="function",["function"]=new JsonObject { ["name"]=call.Name.ToString(),["arguments"]=args } });
        }
        return new JsonObject { ["role"]="assistant",["content"]=content.ToString(),["tool_calls"]=tools };
    }
}
