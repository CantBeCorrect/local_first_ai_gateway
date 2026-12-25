using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace LocalFirstAiGateway.Routing;

/// <summary>Relocates Home Assistant's per-second Current time / Today's date prefix
/// out of the system prompt onto a user message so Ollama and cloud providers
/// can reuse the KV cache across the static system prompt and tool definitions.</summary>
public static partial class PromptCacheNormalizer
{
    [GeneratedRegex(
        @"(?:^|(?<=\n))[ \t]*((?:(?:The )?Current time(?: is|:)[ \t]+[^\r\n.!?]{1,64}(?:\.|(?=\r?\n|$)))(?:[ \t]+(?:Today's date|Current date|The current date)(?: is|:)[ \t]+[^\r\n.!?]{1,64}(?:\.|(?=\r?\n|$)))?|(?:(?:Today's date|Current date|The current date)(?: is|:)[ \t]+[^\r\n.!?]{1,64}(?:\.|(?=\r?\n|$)))(?:[ \t]+(?:The )?Current time(?: is|:)[ \t]+[^\r\n.!?]{1,64}(?:\.|(?=\r?\n|$)))?)[ \t]*(?:\r?\n)?",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex VolatileTimeDate();

    public static bool StabilizeSystemTimestamp(JsonObject input) => StabilizeSystemTimestamp(input, null);

    internal static bool StabilizeSystemTimestamp(JsonObject input, Func<string, int, int>? placeTimestamp)
    {
        if (input["messages"] is not JsonArray { Count: >= 2 } messages) return false;

        int latestUser = -1;
        string? leadingSystem = null;
        bool hasTools = input["tools"] is JsonArray { Count: > 0 };
        var extracted = new List<string>();
        var pendingSystemUpdates = new List<(JsonObject Msg, string Cleaned)>();

        for (int i = 0; i < messages.Count; i++)
        {
            if (messages[i] is not JsonObject msg) continue;
            var role = msg["role"]?.ToString();
            if (role == "user" && msg["content"] is JsonValue user && user.TryGetValue<string>(out _))
                latestUser = i;
            if (role != "system") continue;
            // Only a single leading system message has stable absolute message
            // indices. Conversation correlation intentionally ignores system roles.
            if (i != 0) leadingSystem = null;
            if (msg["content"] is not JsonValue val || !val.TryGetValue<string>(out var sysText) || string.IsNullOrEmpty(sysText)) continue;
            if (i == 0) leadingSystem = sysText;

            var matches = VolatileTimeDate().Matches(sysText);
            if (matches.Count == 0) continue;

            foreach (Match m in matches)
            {
                var clause = m.Groups[1].Value.Trim();
                if (!string.IsNullOrEmpty(clause)) extracted.Add(clause);
            }

            var cleaned = VolatileTimeDate().Replace(sysText, "").TrimStart('\r', '\n');
            if (string.IsNullOrWhiteSpace(cleaned) && !hasTools) return false;
            pendingSystemUpdates.Add((msg, cleaned));
        }

        if (latestUser < 0 || extracted.Count == 0) return false;

        int index = leadingSystem is not null && placeTimestamp is not null
            ? placeTimestamp(leadingSystem, latestUser) : latestUser;
        if (messages[index] is not JsonObject targetUser || targetUser["role"]?.ToString() != "user" ||
            targetUser["content"] is not JsonValue content || !content.TryGetValue<string>(out var targetUserText))
            return false;

        var prefix = "[" + string.Join(" ", extracted) + "]";
        foreach (var (msg, cleaned) in pendingSystemUpdates)
            msg["content"] = cleaned;

        if (!targetUserText.StartsWith(prefix, StringComparison.Ordinal))
            targetUser["content"] = string.IsNullOrEmpty(targetUserText) ? prefix : $"{prefix}\n{targetUserText}";

        return true;
    }
}
