using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace LocalFirstAiGateway.Routing;

/// <summary>Relocates Home Assistant's per-second Current time / Today's date prefix
/// out of the system prompt onto a user message so Ollama and cloud providers
/// can reuse the KV cache across the static system prompt and tool definitions.</summary>
public static partial class PromptCacheNormalizer
{
    private const string Val = @"(?:[^\r\n.!?]|\.(?=\S)){1,80}(?:\.(?=\s|$)|(?=\r?\n|$))";
    private const string TimeClause = @"(?:(?:The )?Current time|(?:Die )?(?:aktuelle|jetzige) (?:Uhr)?zeit)(?: is| ist|:)[ \t]+" + Val;
    private const string DateClause = @"(?:(?:Today's|Current|The current) date|(?:Das )?(?:heutige|aktuelle)s? Datum)(?: is| ist|:)[ \t]+" + Val;
    private const string CombinedClause = @"(?:(?:The )?Current date and time|(?:Das )?aktuelle(?:s)? Datum und (?:die )?(?:Uhr)?zeit)(?: is| ist|:)[ \t]+" + Val;
    private const string TodayIsClause = @"(?:Today is|Heute ist)[ \t]+(?:[^\r\n.!?]|\.(?=\S)){0,40}\d(?:[^\r\n.!?]|\.(?=\S)){0,40}(?:\.(?=\s|$)|(?=\r?\n|$))";

    [GeneratedRegex(
        @"(?:(?:^|(?<=\n))[ \t]*|(?<=[.!?])[ \t]+)(" +
        CombinedClause +
        @"|" + TimeClause + @"(?:[ \t]+(?:" + DateClause + @"|" + TodayIsClause + @"))?" +
        @"|(?:" + DateClause + @"|" + TodayIsClause + @")(?:" + @"[ \t]+" + TimeClause + @")?" +
        @")[ \t]*(?:\r?\n)?",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex VolatileTimeDate();

    [GeneratedRegex(@"\b(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\b", RegexOptions.CultureInvariant)]
    private static partial Regex ClockLikePattern();

    [GeneratedRegex(
        @"(?:^|(?<=\n))[ \t]*((?:reference=last_selection\b|Presence area hint:|pending_schedules:)[^\r\n]*)[ \t]*(?:\r?\n)?",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex VolatileDynamicHintLine();

    public static int? FindUnstabilizedTimeOffset(JsonObject input)
    {
        if (input["messages"] is not JsonArray { Count: > 0 } messages) return null;
        if (messages[0] is not JsonObject first || first["role"]?.ToString() != "system") return null;
        if (first["content"] is not JsonValue v || !v.TryGetValue<string>(out var text) || string.IsNullOrEmpty(text)) return null;
        var m = ClockLikePattern().Match(text);
        return m.Success ? m.Index : null;
    }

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
            var hintMatches = VolatileDynamicHintLine().Matches(sysText);
            if (matches.Count == 0 && hintMatches.Count == 0) continue;

            foreach (Match m in matches)
            {
                var clause = m.Groups[1].Value.Trim();
                if (!string.IsNullOrEmpty(clause)) extracted.Add(clause);
            }
            foreach (Match m in hintMatches)
            {
                var clause = m.Groups[1].Value.Trim();
                if (!string.IsNullOrEmpty(clause)) extracted.Add(clause);
            }

            var cleaned = VolatileTimeDate().Replace(sysText, m =>
            {
                bool inlineStart = m.Index > 0 && sysText[m.Index - 1] != '\n';
                if (!inlineStart) return "";
                if (m.Value.EndsWith('\n')) return "\n";
                return m.Index + m.Length < sysText.Length ? " " : "";
            });
            if (hintMatches.Count > 0)
                cleaned = VolatileDynamicHintLine().Replace(cleaned, "");
            cleaned = cleaned.Trim();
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
