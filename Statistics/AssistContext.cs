using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace LocalFirstAiGateway.Statistics;

// Caller-supplied diagnostic labels only. Never use these to authorize access or route inference.
public sealed partial record AssistContext(string? Conversation, string? Satellite)
{
    [GeneratedRegex(@"(?m)^\[lfag-v1:([a-f0-9]{32}|-):([a-f0-9]{64}|-)\]\r?$", RegexOptions.CultureInvariant)]
    private static partial Regex Tag();

    public static AssistContext? Extract(JsonObject input)
    {
        if (input["messages"] is not JsonArray messages) return null;
        AssistContext? context = null;
        foreach (var item in messages)
        {
            if (item is not JsonObject message || message["role"]?.ToString() != "system") continue;
            if (message["content"] is not JsonValue content || !content.TryGetValue<string>(out var text)) continue;
            var match = Tag().Match(text);
            if (!match.Success) continue;
            context ??= new(match.Groups[1].Value == "-" ? null : "ha-" + match.Groups[1].Value,
                            match.Groups[2].Value == "-" ? null : match.Groups[2].Value);
            message["content"] = Tag().Replace(text, "").TrimEnd('\r', '\n');
        }
        return context;
    }
}
