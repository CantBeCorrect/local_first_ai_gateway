using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

// Narrow text-only bridge. Never pass arbitrary llama.cpp parameters (model
// paths, media, template overrides, slots, server tools) to the worker.
internal sealed class NativeChat(string path, JsonObject body)
{
    public bool Ollama => path.StartsWith("/api/", StringComparison.Ordinal);
    public bool Generate => path == "/api/generate";
    public bool Raw => path == "/v1/completions" || Generate && body["raw"]?.GetValue<bool>() == true;
    public bool Stream => body["stream"]?.GetValue<bool>() ?? Ollama;
    public string Model => body["model"]?.GetValue<string>() ?? throw new InvalidDataException();
    public bool RequiresTools => body["tools"] is JsonArray {Count: >0} ||
        body["messages"] is JsonArray messages && messages.Any(m=>m?["tool_calls"] is JsonArray {Count: >0} || m?["role"]?.ToString()=="tool");
    public bool Residency => Generate && string.IsNullOrEmpty(body["prompt"]?.GetValue<string>()) && body["images"] is null;

    static JsonArray Messages(JsonArray messages)
    {
        int sequence = 0;
        var pending = new List<(string Name,string Id)>();
        var normalized = new JsonArray();
        static bool HasToolCalls(JsonObject msg) => msg["tool_calls"] is JsonArray { Count: >0 };
        static string TextOf(JsonObject msg, string key = "content") => msg[key]?.GetValue<string>() ?? "";
        static void MergeText(JsonObject target, JsonObject incoming, string key) {
            string a = TextOf(target, key), b = TextOf(incoming, key);
            if (b.Length == 0) return;
            target[key] = a.Length == 0 ? b : a + "\n\n" + b;
        }
        foreach (var item in messages) {
            var message = item as JsonObject ?? throw new InvalidDataException();
            if (message["images"] is JsonArray { Count: >0 }) throw new InvalidDataException();
            if (message["content"] is JsonArray parts) {
                var text = new StringBuilder();
                foreach (var part in parts) {
                    if (part?["type"]?.GetValue<string>() != "text") throw new InvalidDataException();
                    text.Append(part["text"]?.GetValue<string>());
                }
                message["content"] = text.ToString();
            } else if (message["content"] is not null) _ = message["content"]!.GetValue<string>();
            if (message.Remove("thinking",out var thought)) message["reasoning_content"] = thought;
            if (message["tool_calls"] is JsonArray calls) {
                foreach (var call in calls) {
                    var fn = call?["function"] as JsonObject ?? throw new InvalidDataException();
                    string id = call!["id"]?.GetValue<string>() ?? $"call_{++sequence:D6}";
                    call["id"] = id;
                    call["type"] = "function";
                    if (fn["arguments"] is JsonObject args) fn["arguments"] = args.ToJsonString();
                    pending.Add((fn["name"]!.GetValue<string>(), id));
                }
            }
            var role = message["role"]?.GetValue<string>();
            if (role == "tool") {
                var name = message["tool_name"]?.GetValue<string>();
                var existing = message["tool_call_id"]?.GetValue<string>();
                int index = pending.FindIndex(p => existing != null ? existing == p.Id : name == null || name == p.Name);
                if (index >= 0) {
                    message["tool_call_id"] = pending[index].Id;
                    message["name"] = pending[index].Name;
                    pending.RemoveAt(index);
                } else if (existing is null) {
                    // Orphaned tool result without any matching preceding tool call.
                    continue;
                }
            } else if (role == "assistant") {
                // Drop empty assistant placeholders (e.g. left behind by duplicate_utterance_suppressed
                // or aborted turns) that break strict alternating-role Jinja templates like Gemma4.
                if (!HasToolCalls(message) && TextOf(message).Length == 0 && TextOf(message, "reasoning_content").Length == 0)
                    continue;
                if (normalized.Count > 0 && normalized[^1] is JsonObject prev &&
                    prev["role"]?.GetValue<string>() == "assistant" && !HasToolCalls(prev) && !HasToolCalls(message)) {
                    MergeText(prev, message, "content");
                    MergeText(prev, message, "reasoning_content");
                    continue;
                }
            } else if (role == "user") {
                // Coalesce consecutive user turns (e.g. after dropping an empty assistant placeholder)
                // so strict user/assistant alternating templates never fail with HTTP 400.
                if (normalized.Count > 0 && normalized[^1] is JsonObject prev &&
                    prev["role"]?.GetValue<string>() == "user") {
                    MergeText(prev, message, "content");
                    continue;
                }
            }
            normalized.Add(message.DeepClone());
        }
        return normalized;
    }

    public string Command()
    {
        if (body["images"] is not null || body["template"] is not null || body["context"] is not null ||
            body["suffix"] is not null || body["n"]?.GetValue<int>() is > 1) throw new InvalidDataException();
        var request = new JsonObject { ["model"]=Model, ["stream"]=Ollama || Stream, ["cache_prompt"]=true };
        if (Raw) request["prompt"] = body["prompt"]!.GetValue<string>();
        else if (Generate) {
            var messages = new JsonArray();
            if (body["system"] is JsonValue system) messages.Add(new JsonObject { ["role"]="system", ["content"]=system.GetValue<string>() });
            messages.Add(new JsonObject { ["role"]="user", ["content"]=body["prompt"]!.GetValue<string>() });
            request["messages"] = messages;
        } else request["messages"] = Messages(body["messages"]?.DeepClone() as JsonArray ?? throw new InvalidDataException());

        foreach (var key in new[]{"tools","tool_choice","parallel_tool_calls","response_format","stream_options","max_completion_tokens","max_tokens","reasoning_effort"})
            if (body[key] is {} value) request[key] = value.DeepClone();
        var options = Ollama ? body["options"] : body;
        foreach (var key in new[]{"temperature","top_p","top_k","min_p","seed","stop","repeat_penalty","repeat_last_n","presence_penalty","frequency_penalty"})
            if (options?[key] is {} value) request[key] = value.DeepClone();
        if (options?["num_predict"] is {} max) request["max_tokens"] = max.DeepClone();
        if (body["think"] is JsonValue think) {
            if (think.TryGetValue<bool>(out var enabled)) request["chat_template_kwargs"] = new JsonObject {["enable_thinking"]=enabled};
            else request["reasoning_effort"] = think.GetValue<string>();
        }
        if (body["format"] is JsonObject schema)
            request["response_format"] = new JsonObject {["type"]="json_schema",["json_schema"]=new JsonObject {["name"]="response",["schema"]=schema.DeepClone()}};
        else if (body["format"]?.GetValue<string>() == "json")
            request["response_format"] = new JsonObject {["type"]="json_object"};
        return (Raw ? "G" : "C") + request.ToJsonString();
    }

    readonly StringBuilder content = new(), thinking = new();
    readonly SortedDictionary<int,(StringBuilder Name,StringBuilder Args)> calls = new();
    JsonNode? timings;
    string? reason;
    readonly long started = Stopwatch.GetTimestamp();

    JsonObject Frame(string text,string thought) {
        var result = new JsonObject {["model"]=Model,["created_at"]=DateTime.UtcNow,["done"]=false};
        if (Generate) result["response"]=text;
        else result["message"]=new JsonObject {["role"]="assistant",["content"]=text};
        if (thought.Length > 0) (Generate ? result : result["message"]!)["thinking"]=thought;
        return result;
    }

    public JsonObject? Accept(JsonNode chunk) {
        if (chunk["timings"] is {} t) timings = t;
        if (chunk["choices"] is not JsonArray {Count: >0} choices) return null;
        var choice = choices[0]!;
        reason ??= choice["finish_reason"]?.GetValue<string>();
        var delta = choice["delta"];
        string text = (Raw ? choice["text"] : delta?["content"])?.GetValue<string>() ?? "";
        string thought = delta?["reasoning_content"]?.GetValue<string>() ?? "";
        if (delta?["tool_calls"] is JsonArray fragments) {
            foreach (var fragment in fragments) {
                int i = fragment?["index"]?.GetValue<int>() ?? 0;
                if (!calls.TryGetValue(i,out var pair)) calls[i]=pair=(new(),new());
                pair.Name.Append(fragment?["function"]?["name"]?.GetValue<string>());
                pair.Args.Append(fragment?["function"]?["arguments"]?.GetValue<string>());
            }
        }
        if (!Stream) { content.Append(text); thinking.Append(thought); return null; }
        return text.Length+thought.Length > 0 ? Frame(text,thought) : null;
    }

    public IEnumerable<JsonObject> Finish() {
        if (reason is null) throw new InvalidDataException();
        var result = Frame(content.ToString(),thinking.ToString());
        if (calls.Count > 0) {
            var tools = new JsonArray();
            foreach (var (index,pair) in calls) {
                var args = pair.Args.Length == 0 ? new JsonObject() : JsonNode.Parse(pair.Args.ToString()) as JsonObject;
                if (args is null || pair.Name.Length == 0) throw new InvalidDataException();
                tools.Add(new JsonObject {["function"]=new JsonObject {["index"]=index,["name"]=pair.Name.ToString(),["arguments"]=args}});
            }
            result["message"]!["tool_calls"]=tools;
            if (Stream) { yield return result; result=Frame("",""); }
        }
        result["done"]=true;
        result["done_reason"]=reason == "length" ? "length" : "stop";
        result["total_duration"]=Stopwatch.GetElapsedTime(started).Ticks*100;
        if (timings != null) {
            int cached=timings["cache_n"]?.GetValue<int>() ?? 0;
            result["prompt_eval_count"]=cached+(timings["prompt_n"]?.GetValue<int>() ?? 0);
            result["prompt_eval_cached_count"]=cached;
            result["eval_count"]=timings["predicted_n"]?.GetValue<int>();
            result["prompt_eval_duration"]=(long)((timings["prompt_ms"]?.GetValue<double>() ?? 0)*1e6);
            result["eval_duration"]=(long)((timings["predicted_ms"]?.GetValue<double>() ?? 0)*1e6);
        }
        yield return result;
    }
}
