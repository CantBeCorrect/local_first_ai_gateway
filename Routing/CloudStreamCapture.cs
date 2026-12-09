using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

// Collect a bounded, single-choice OpenAI-compatible SSE response. Timing is
// measured at receipt of complete frames, not when the buffered answer is sent.
// This is an observed output window, never a provider-side GPU timing claim.
public sealed class CloudStreamCapture(TimeProvider? timeProvider=null)
{
    private readonly TimeProvider clock=timeProvider??TimeProvider.System;
    private static readonly UTF8Encoding Utf8=new(false,true);
    private readonly OpenAiStreamAccumulator accumulator=new();
    private readonly MemoryStream line=new();
    private int bytes, outputEvents;
    private readonly JsonObject metadata=new();
    private readonly StringBuilder pendingText=new(), readyText=new(), visibleAccumulated=new();
    private readonly StringBuilder reasoningContent=new(), reasoning=new();
    public bool HasCalls => accumulator.HasCalls;
    // Only completed SSE events are eligible for downstream emission.
    public string TakeText() { var text=readyText.ToString(); readyText.Clear(); return text; }
    private long? firstOutput,lastOutput,firstContent,firstMeaningfulVisible,firstReasoning;
    public JsonObject? Usage {get;private set;}
    public string? FinishReason {get;private set;}
    public double? FirstContentSeconds(long started) => firstContent is long t?clock.GetElapsedTime(started,t).TotalSeconds:null;
    public double? FirstMeaningfulVisibleSeconds(long started) => firstMeaningfulVisible is long t?clock.GetElapsedTime(started,t).TotalSeconds:null;
    public double? FirstReasoningSeconds(long started) => firstReasoning is long t?clock.GetElapsedTime(started,t).TotalSeconds:null;
    // Avoid publishing a rate for a single event, coalesced packet, or a very
    // short window. Hidden reasoning and buffering can distort the estimate.
    public double? OutputWindowSeconds => outputEvents>=2 && firstOutput is long a && lastOutput is long b && clock.GetElapsedTime(a,b).TotalSeconds>=0.25
        ?clock.GetElapsedTime(a,b).TotalSeconds:null;
    public long? ReasoningTokens => Usage?["completion_tokens_details"]?["reasoning_tokens"] is JsonValue value && value.TryGetValue<long>(out var n) && n>=0?n:null;
    public void Feed(ReadOnlySpan<byte> chunk) {
        if(chunk.Length>NativeChatCandidate.MaxBytes-bytes) throw new IOException("Cloud stream exceeds buffer limit.");
        bytes+=chunk.Length;
        // A whole read can include several SSE events. They share the same receipt timestamp.
        var received=clock.GetTimestamp();
        while(!chunk.IsEmpty) {
            int end=chunk.IndexOf((byte)'\n');
            if(end<0) {line.Write(chunk); return;}
            line.Write(chunk[..end]); ReadLine(received); chunk=chunk[(end+1)..];
        }
    }
    private void ReadLine(long received) {
        var text=Utf8.GetString(line.GetBuffer(),0,checked((int)line.Length)).TrimEnd('\r'); line.SetLength(0);
        accumulator.ReadLine(text);
        if(string.IsNullOrWhiteSpace(text)) { readyText.Append(pendingText); pendingText.Clear(); return; }
        if(!text.StartsWith("data:",StringComparison.Ordinal)) return;
        var data=text[5..].Trim(); if(data=="[DONE]") return;
        if(JsonNode.Parse(data) is not JsonObject node) throw new IOException("Invalid cloud stream envelope.");
        foreach(var key in new[]{"id","model","created","system_fingerprint","service_tier"})
            if(!metadata.ContainsKey(key) && node[key] is JsonValue value) metadata[key]=value.DeepClone();
        if(node["usage"] is JsonObject u) Usage=(JsonObject)u.DeepClone();
        if(node["choices"] is not JsonArray {Count:1} choices || choices[0] is not JsonObject choice) return;
        if(choice["finish_reason"] is JsonValue reason) FinishReason=reason.GetValue<string>();
        if(choice["delta"] is not JsonObject delta) return;
        static bool Text(JsonNode? n)=>n is JsonValue v && v.TryGetValue<string>(out var s) && !string.IsNullOrEmpty(s);
        bool visible=Text(delta["content"]);
        if(visible) {
            firstContent??=received;
            var piece=delta["content"]!.GetValue<string>();
            pendingText.Append(piece);
            visibleAccumulated.Append(piece);
            if(firstMeaningfulVisible is null && NativeChatCandidate.IsMeaningfulVisibleText(visibleAccumulated.ToString()))
                firstMeaningfulVisible=received;
        }
        if(Text(delta["reasoning_content"])) { firstReasoning??=received; reasoningContent.Append(delta["reasoning_content"]!.GetValue<string>()); }
        if(Text(delta["reasoning"])) { firstReasoning??=received; reasoning.Append(delta["reasoning"]!.GetValue<string>()); }
        if(delta["tool_calls"] is JsonArray {Count:>0}) firstReasoning??=received;
        if(visible || Text(delta["reasoning_content"]) || Text(delta["reasoning"]) || delta["tool_calls"] is JsonArray {Count:>0}) {
            firstOutput??=received; lastOutput=received; outputEvents++;
        }
    }
    public JsonObject Complete() {
        if(line.Length>0) ReadLine(clock.GetTimestamp());
        var assistant=accumulator.Assistant()??throw new IOException("Incomplete or invalid cloud stream.");
        if(FinishReason is null) throw new IOException("Missing cloud finish reason.");
        // Recreate the existing buffered Chat Completions envelope. Tool arguments
        // use the wire-format JSON string; the native adapter validates them again.
        if(assistant["tool_calls"] is JsonArray calls) foreach(var call in calls) {
            var fn=call?["function"]?.AsObject()??throw new IOException("Invalid tool function.");
            fn["arguments"]=fn["arguments"]?.ToJsonString()??throw new IOException("Invalid tool arguments.");
        }
        if(assistant["tool_calls"] is JsonArray {Count:0}) assistant.Remove("tool_calls");
        if(reasoningContent.Length>0) assistant["reasoning_content"]=reasoningContent.ToString();
        if(reasoning.Length>0) assistant["reasoning"]=reasoning.ToString();
        var result=(JsonObject)metadata.DeepClone(); result["object"]="chat.completion";
        result["choices"]=new JsonArray(new JsonObject{["index"]=0,["message"]=assistant,["finish_reason"]=FinishReason});
        result["usage"]=Usage?.DeepClone(); return result;
    }
}
