using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace LocalFirstAiGateway.Routing;

/// <summary>Relocates Home Assistant's per-second Current time / Today's date prefix
/// out of the system prompt onto the latest user message so Ollama and cloud providers
/// can reuse the KV cache across the static system prompt and tool definitions.</summary>
public static partial class PromptCacheNormalizer
{
    [GeneratedRegex(
        @"(?:^|(?<=\n))[ \t]*((?:(?:The )?Current time(?: is|:)[ \t]+[^\r\n.!?]{1,64}(?:\.|(?=\r?\n|$)))(?:[ \t]+(?:Today's date|Current date|The current date)(?: is|:)[ \t]+[^\r\n.!?]{1,64}(?:\.|(?=\r?\n|$)))?|(?:(?:Today's date|Current date|The current date)(?: is|:)[ \t]+[^\r\n.!?]{1,64}(?:\.|(?=\r?\n|$)))(?:[ \t]+(?:The )?Current time(?: is|:)[ \t]+[^\r\n.!?]{1,64}(?:\.|(?=\r?\n|$)))?)[ \t]*(?:\r?\n)?",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex VolatileTimeDate();

    public static bool StabilizeSystemTimestamp(JsonObject input)
    {
        if (input["messages"] is not JsonArray { Count: >= 2 } messages) return false;

        // Locate the latest user message with plain string content before mutating anything.
        JsonObject? targetUser = null;
        string? targetUserText = null;
        for (int i = messages.Count - 1; i >= 0; i--)
        {
            if (messages[i] is JsonObject msg && msg["role"]?.ToString() == "user" &&
                msg["content"] is JsonValue val && val.TryGetValue<string>(out var txt) && txt is not null)
            {
                targetUser = msg;
                targetUserText = txt;
                break;
            }
        }
        if (targetUser is null || targetUserText is null) return false;

        bool hasTools = input["tools"] is JsonArray { Count: > 0 };
        var extracted = new List<string>();
        var pendingSystemUpdates = new List<(JsonObject Msg, string Cleaned)>();

        for (int i = 0; i < messages.Count; i++)
        {
            if (messages[i] is not JsonObject msg || msg["role"]?.ToString() != "system") continue;
            if (msg["content"] is not JsonValue val || !val.TryGetValue<string>(out var sysText) || string.IsNullOrEmpty(sysText)) continue;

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

        if (extracted.Count == 0 || pendingSystemUpdates.Count == 0) return false;

        var prefix = "[" + string.Join(" ", extracted) + "]";
        foreach (var (msg, cleaned) in pendingSystemUpdates)
            msg["content"] = cleaned;

        if (!targetUserText.StartsWith(prefix, StringComparison.Ordinal))
            targetUser["content"] = string.IsNullOrEmpty(targetUserText) ? prefix : $"{prefix}\n{targetUserText}";

        return true;
    }
}
