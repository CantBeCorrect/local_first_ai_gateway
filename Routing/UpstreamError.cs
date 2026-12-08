using System.Text.Json.Nodes;
namespace LocalFirstAiGateway.Routing;

// Fixed diagnostic vocabulary only: upstream errors may echo private prompts,
// credentials or paths. Never retain their arbitrary text in metadata history.
public static class UpstreamError {
    public static string Classify(int status,byte[] body) {
        if(body.Length<=65536) try {
            var message=JsonNode.Parse(body)?["error"];
            if(message is JsonValue v && v.TryGetValue<string>(out var text) && text is not null) {
                if(text.Contains("prompt is longer than the context",StringComparison.OrdinalIgnoreCase) || text.Contains("context length exceeded",StringComparison.OrdinalIgnoreCase)) return "Local context overflow: prompt exceeds the available model context.";
                if(text.Contains("out of memory",StringComparison.OrdinalIgnoreCase)) return "Local model reported insufficient memory.";
                if(text.Contains("does not support tools",StringComparison.OrdinalIgnoreCase)) return "Local model reported unsupported tool calling.";
                if(text.Contains("model",StringComparison.OrdinalIgnoreCase) && text.Contains("not found",StringComparison.OrdinalIgnoreCase)) return "Local model not found.";
            }
        } catch(Exception e) when(e is System.Text.Json.JsonException or InvalidOperationException) { }
        return $"Local upstream returned HTTP {status}.";
    }
}
