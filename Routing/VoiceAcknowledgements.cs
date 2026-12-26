using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Statistics;

namespace LocalFirstAiGateway.Routing;

// Only the authenticated management handler may register a verified outcome.
// A diagnostic Assist tag alone never establishes completion.
public sealed class VoiceAcknowledgements : IDisposable
{
    // Do not retain the last utterance on an idle gateway.
    private readonly Timer cleanup;

    public VoiceAcknowledgements()
    {
        cleanup = new Timer(_ =>
        {
            lock (pending)
            {
                long now = Environment.TickCount64;
                foreach (var key in pending.Keys.Where(k => pending[k].Expires <= now).ToArray())
                    pending.Remove(key);
            }
        }, null, 1000, 1000);
    }

    public void Dispose() => cleanup.Dispose();

    private sealed record Receipt(long Expires, string Session, JsonObject Data);
    private readonly Dictionary<string, Receipt> pending = new();

    public bool Register(JsonObject doc, string session)
    {
        if (doc["conversation"]?.ToString() is not {Length:35} conversation ||
            doc["reply"]?.ToString() is not ("Done." or "Erledigt.") ||
            doc["tool"]?.ToString() is not ("control" or "control_entities") ||
            doc["result"] is not JsonObject result || !JsonNode.DeepEquals(result["ok"], JsonValue.Create(true)) ||
            result["status"]?.ToString() is not (null or "completed") ||
            result["results"] is not JsonArray { Count: 1 } rows || rows[0] is not JsonObject row ||
            row["status"]?.ToString() != "completed" ||
            !JsonNode.DeepEquals(row["service_accepted"], JsonValue.Create(true)) ||
            !JsonNode.DeepEquals(row["state_verified"], JsonValue.Create(true)) ||
            doc["arguments"] is not JsonObject arguments ||
            arguments["action"]?.ToString() is not ("turn_on" or "turn_off")) return false;
        lock (pending)
        {
            long now = Environment.TickCount64;
            if (pending.Count >= 128) return false;
            pending[conversation] = new(now + 5000, session, doc);
            return true;
        }
    }

    public string? Consume(JsonObject input, AssistContext assist, string session)
    {
        if (assist.Conversation is not string key || input["format"] is not null ||
            input["messages"] is not JsonArray {Count: >=3} messages ||
            messages[^1] is not JsonObject tool || tool["role"]?.ToString() != "tool" ||
            tool["content"] is not JsonValue content || !content.TryGetValue<string>(out var json) || json.Length > 16384 ||
            messages[^2] is not JsonObject assistant || assistant["role"]?.ToString() != "assistant" ||
            !string.IsNullOrWhiteSpace(assistant["content"]?.ToString()) ||
            assistant["tool_calls"] is not JsonArray {Count:1} calls ||
            calls[0] is not JsonObject call || call["function"] is not JsonObject function ||
            messages[^3] is not JsonObject user || user["role"]?.ToString() != "user") return null;
        lock (pending)
        {
            if (!pending.Remove(key, out var receipt) || receipt.Session != session ||
                receipt.Expires <= Environment.TickCount64) return null;
            var doc = receipt.Data;
            if (doc["satellite"]?.ToString() != assist.Satellite ||
                !JsonNode.DeepEquals(doc["model"], input["model"]) ||
                !JsonNode.DeepEquals(doc["user"], user["content"]) ||
                !JsonNode.DeepEquals(doc["tool"], function["name"]) ||
                !JsonNode.DeepEquals(doc["arguments"], function["arguments"])) return null;
            try
            {
                if (JsonNode.Parse(json) is JsonObject result &&
                    JsonNode.DeepEquals(result["error"], JsonValue.Create(false)) &&
                    JsonNode.DeepEquals(doc["result"],result["data"]))
                    return doc["reply"]!.ToString();
            }
            catch (Exception ex) when (ex is JsonException or ArgumentException or InvalidOperationException) { }
            return null;
        }
    }
}
