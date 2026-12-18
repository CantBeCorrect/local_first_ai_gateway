using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

/// <summary>Lightweight bilingual (DE/EN) classifier for pre-tool narration and unexecuted search/action promises.</summary>
public static class VoiceNarrationClassifier
{
    private static readonly string[] NarrationMarkers =
    [
        "ich suche",
        "suche jetzt",
        "suche die",
        "suche nach",
        "lass mich suchen",
        "lass mich nach",
        "lass mich kurz",
        "lass mich schauen",
        "lass mich prüfen",
        "lass mich pruefen",
        "lass mich stattdessen",
        "ich prüfe",
        "ich pruefe",
        "ich schaue",
        "ich sehe nach",
        "ich benötige den sensor",
        "ich benoetige den sensor",
        "ich benötige die entität",
        "ich benoetige die entitaet",
        "finde sie im bereich",
        "einen moment",
        "moment, ich",
        "let me search",
        "let me look",
        "let me check",
        "let me find",
        "i'll search",
        "i will search",
        "i'm searching",
        "i am searching",
        "i'm looking",
        "i am looking",
        "i'll check",
        "i will check",
        "searching for",
        "looking up",
        "checking the",
        "one moment",
        "just a moment",
        "hold on"
    ];

    private static readonly string[] AmbiguousLeadIns =
    [
        "gut, ich",
        "okay, ich",
        "ok, ich",
        "klar, ich",
        "alles klar, ich",
        "verstanden, ich",
        "das ist seltsam",
        "hmm",
        "ich verstehe",
        "ich ",
        "lass mich",
        "sure, ",
        "okay, ",
        "ok, ",
        "alright, ",
        "let me",
        "i'll ",
        "i will ",
        "i'm ",
        "i am "
    ];

    private static readonly HashSet<string> ReadOnlyDiscoveryTools = new(StringComparer.Ordinal)
    {
        "find_entities",
        "search_entities",
        "get_area_entities",
        "get_states",
        "get_entity_states",
        "summarize_states",
        "get_weather_forecast",
        "search_web"
    };

    public static bool IsLikelyToolNarration(string? text)
    {
        if (string.IsNullOrWhiteSpace(text)) return false;
        var norm = text.Trim().ToLowerInvariant();
        foreach (var marker in NarrationMarkers)
        {
            if (norm.Contains(marker, StringComparison.Ordinal)) return true;
        }
        return false;
    }

    public static bool IsAmbiguousLeadIn(string? text)
    {
        if (string.IsNullOrWhiteSpace(text)) return false;
        var norm = text.TrimStart().ToLowerInvariant();
        foreach (var lead in AmbiguousLeadIns)
        {
            if (norm.StartsWith(lead, StringComparison.Ordinal)) return true;
        }
        return false;
    }

    public static bool HasSentenceBoundary(string text)
    {
        for (int i = 0; i < text.Length; i++)
        {
            char c = text[i];
            if (c is '.' or '!' or '?')
            {
                if (i == text.Length - 1 || char.IsWhiteSpace(text[i + 1])) return true;
            }
        }
        return false;
    }

    public static bool IsUnexecutedActionPromise(string? text)
    {
        if (string.IsNullOrWhiteSpace(text)) return false;
        return IsLikelyToolNarration(text);
    }

    /// <summary>Build a bounded single-attempt read-only nudge payload.
    /// Strictly strips all mutating/write tools so duplicate device actions are impossible.</summary>
    public static bool TryBuildReadOnlyNudge(JsonObject input, string assistantText, out JsonObject? nudgedInput)
    {
        nudgedInput = null;
        if (!IsUnexecutedActionPromise(assistantText)) return false;
        if (input["tools"] is not JsonArray tools || tools.Count == 0) return false;
        if (input["messages"] is not JsonArray messages || messages.Count == 0) return false;

        var readOnlyTools = new JsonArray();
        foreach (var tool in tools)
        {
            var name = tool?["function"]?["name"]?.GetValue<string>();
            if (name is not null && ReadOnlyDiscoveryTools.Contains(name))
                readOnlyTools.Add(tool!.DeepClone());
        }
        if (readOnlyTools.Count == 0) return false;

        var cloned = (JsonObject)input.DeepClone();
        cloned["tools"] = readOnlyTools;
        var clonedMessages = cloned["messages"]!.AsArray();
        clonedMessages.Add(new JsonObject
        {
            ["role"] = "assistant",
            ["content"] = assistantText
        });
        clonedMessages.Add(new JsonObject
        {
            ["role"] = "user",
            ["content"] = "Do not announce searching in text. Execute the read-only discovery tool call now (e.g. find_entities with query, area, or domain)."
        });
        nudgedInput = cloned;
        return true;
    }
}
