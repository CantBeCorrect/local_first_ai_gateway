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
        "ich finde zunächst",
        "ich finde zunaechst",
        "ich finde zuerst",
        "ich finde erst",
        "danach kann ich",
        "um festzustellen",
        "lass mich suchen",
        "lass mich nach",
        "lass mich kurz",
        "lass mich schauen",
        "lass mich prüfen",
        "lass mich pruefen",
        "lass mich nachsehen",
        "lass mich überprüfen",
        "lass mich ueberpruefen",
        "lass mich stattdessen",
        "lassen sie mich",
        "ich prüfe",
        "ich pruefe",
        "ich überprüfe",
        "ich ueberpruefe",
        "ich schaue",
        "ich sehe nach",
        "ich muss zuerst",
        "ich muss erst",
        "ich benötige den sensor",
        "ich benoetige den sensor",
        "ich benötige die entität",
        "ich benoetige die entitaet",
        "fenstersensor suchen",
        "sensor suchen",
        "entität suchen",
        "entitaet suchen",
        "gerät suchen",
        "geraet suchen",
        "passenden sensor",
        "passenden fenstersensor",
        "passende entität",
        "passende entitaet",
        "in welchem bereich sich",
        "in welchem raum sich",
        "finde sie im bereich",
        "einen moment",
        "moment mal",
        "moment, ich",
        "let me search",
        "let me look",
        "let me check",
        "let me find",
        "let me verify",
        "let me locate",
        "i'll search",
        "i will search",
        "i'll find",
        "i will find",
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

    private static readonly string[] FuturePromiseLeadIns =
    [
        "ich werde ",
        "ich werd ",
        "i will ",
        "i'll "
    ];

    private static readonly string[] DiscoveryVerbs =
    [
        "finden",
        "suchen",
        "prüfen",
        "pruefen",
        "überprüfen",
        "ueberpruefen",
        "nachsehen",
        "nachschauen",
        "herausfinden",
        "find",
        "search",
        "check",
        "look up",
        "locate",
        "verify"
    ];

    private static readonly string[] TechnicalNarrationMarkers =
    [
        "binary_sensor.",
        "light.",
        "switch.",
        "sensor.",
        "climate.",
        "cover.",
        "media_player.",
        "fan.",
        "vacuum.",
        "state='",
        "state=\"",
        "entity_id",
        "control(",
        "control_entities(",
        "\"action\":",
        "'action':",
        "turn_on",
        "turn_off",
        "brightness_pct",
        "relative_brightness_pct",
        "delay_seconds",
        "off_after_seconds",
        "color_name"
    ];

    private static readonly string[] ControlPromiseLeadIns =
    [
        "ich werde ",
        "ich werd ",
        "jetzt werde ich ",
        "nun werde ich ",
        "ich schalte ",
        "ich mache ",
        "ich stelle ",
        "ich dimme ",
        "ich ändere ",
        "ich aendere ",
        "ich setze ",
        "ich plane ",
        "ich aktiviere ",
        "ich deaktiviere ",
        "ich öffne ",
        "ich oeffne ",
        "ich schließe ",
        "ich schliesse ",
        "ich stoppe ",
        "ich starte ",
        "jetzt schalte ich",
        "jetzt mache ich",
        "jetzt stelle ich",
        "nun schalte ich",
        "schalte ich ",
        "mache ich ",
        "stelle ich ",
        "dimme ich ",
        "werde ich ",
        "plane ich ",
        "aktiviere ich ",
        "deaktiviere ich ",
        "öffne ich ",
        "oeffne ich ",
        "schließe ich ",
        "schliesse ich ",
        "lass mich ",
        "i will ",
        "i'll ",
        "i am going to ",
        "i'm going to ",
        "now i'll ",
        "now i will ",
        "let me ",
        "i am turning ",
        "i'm turning ",
        "i am switching ",
        "i'm switching ",
        "i am setting ",
        "i'm setting ",
        "i am dimming ",
        "i'm dimming ",
        "i am scheduling ",
        "i'm scheduling ",
        "turning on ",
        "turning off ",
        "switching on ",
        "switching off ",
        "setting the ",
        "scheduling "
    ];

    private static readonly string[] ControlActionVerbs =
    [
        "einschalten",
        "ausschalten",
        "anschalten",
        "anmachen",
        "ausmachen",
        "schalten",
        "schalte ",
        "stelle ",
        "dimme ",
        "ändere ",
        "aendere ",
        "setze ",
        "plane ",
        "aktiviere ",
        "deaktiviere ",
        "öffne ",
        "oeffne ",
        "schließe ",
        "schliesse ",
        "stoppe ",
        "starte ",
        " ein",
        " an",
        " aus",
        " um",
        "dimmen",
        "heller",
        "dunkler",
        "einstellen",
        "ändern",
        "aendern",
        "setzen",
        "planen",
        "einplanen",
        "aktivieren",
        "deaktivieren",
        "öffnen",
        "oeffnen",
        "schließen",
        "schliessen",
        "stoppen",
        "starten",
        "umschalten",
        "steuern",
        "turn on",
        "turn off",
        "switch on",
        "switch off",
        "power on",
        "power off",
        "set ",
        "dim ",
        "brighten",
        "change ",
        "adjust ",
        "schedule ",
        "control ",
        "open ",
        "close ",
        "activate",
        "deactivate",
        "start ",
        "stop ",
        "toggle",
        "brightness",
        "helligkeit",
        "farbe",
        "color",
        "temperatur",
        "temperature"
    ];

    private static readonly string[] FalseCompletionLeadIns =
    [
        "ich habe ",
        "habe ",
        "ist jetzt ",
        "sind jetzt ",
        "wurde ",
        "wurden ",
        "fertig",
        "erledigt",
        "i have ",
        "i've ",
        "done",
        "is now ",
        "are now ",
        "has been ",
        "have been "
    ];

    private static readonly string[] ControlPastParticiples =
    [
        "eingeschaltet",
        "ausgeschaltet",
        "angeschaltet",
        "angemacht",
        "ausgemacht",
        "gedimmt",
        "eingestellt",
        "geändert",
        "geaendert",
        "gesetzt",
        "geplant",
        "eingeplant",
        "eingerichtet",
        "korrigiert",
        "aktualisiert",
        "angepasst",
        "aktiviert",
        "deaktiviert",
        "geöffnet",
        "geoeffnet",
        "geschlossen",
        "gestoppt",
        "gestartet",
        "umgeschaltet",
        "wieder an",
        "wieder aus",
        "turned on",
        "turned off",
        "switched on",
        "switched off",
        "powered on",
        "powered off",
        "set to",
        "dimmed",
        "brightened",
        "changed",
        "adjusted",
        "scheduled",
        "opened",
        "closed",
        "activated",
        "deactivated",
        "started",
        "stopped",
        "toggled"
    ];

    private static readonly string[] NonActionBlockingMarkers =
    [
        "welches",
        "welche ",
        "meinst du",
        "meinen sie",
        "which one",
        "did you mean",
        "soll ich",
        "shall i",
        "should i",
        "möchtest du",
        "moechtest du",
        "willst du",
        "bestätig",
        "bestaetig",
        "confirm",
        "nicht gefunden",
        "nicht finden",
        "keine geräte",
        "keine geraete",
        "keine passenden",
        "kein passendes",
        "couldn't find",
        "could not find",
        "cannot find",
        "can't find",
        "no matching",
        "not found",
        "nicht verfügbar",
        "nicht verfuegbar",
        "unavailable",
        "kann ich nicht",
        "cannot ",
        "can't "
    ];

    private static readonly string[] AmbiguousLeadIns =
    [
        "gut, ",
        "okay, ich",
        "ok, ich",
        "klar, ich",
        "alles klar",
        "verstanden, ich",
        "fertig",
        "erledigt",
        "das ist seltsam",
        "das tut mir leid",
        "es tut mir leid",
        "tut mir leid",
        "entschuldigung",
        "entschuldige",
        "mein fehler",
        "hmm",
        "ich verstehe",
        "ich ",
        "lass mich",
        "lassen sie ",
        "sure, ",
        "okay, ",
        "ok, ",
        "alright, ",
        "sorry",
        "i'm sorry",
        "i am sorry",
        "i apologize",
        "i'm sorry",
        "i am sorry",
        "i apologize",
        "my mistake",
        "done",
        "let me",
        "i'll ",
        "i will ",
        "i'm ",
        "i am ",
        "i've ",
        "i have "
    ];

    private static readonly HashSet<string> ReadOnlyDiscoveryTools = new(StringComparer.Ordinal)
    {
        "find_entities",
        "search_entities",
        "get_area_entities",
        "get_states",
        "get_entity_states",
        "summarize_states",
        "get_history",
        "get_entity_history",
        "get_todo_items",
        "get_calendar_events",
        "get_weather_forecast",
        "search_web"
    };

    private static readonly HashSet<string> EntityDiscoveryTools = new(StringComparer.Ordinal)
    {
        "find_entities",
        "search_entities",
        "get_area_entities"
    };

    private static readonly HashSet<string> ControlWriteTools = new(StringComparer.Ordinal)
    {
        "control",
        "control_entities"
    };

    public static bool IsLikelyDiscoveryNarration(string? text)
    {
        if (string.IsNullOrWhiteSpace(text)) return false;
        var norm = text.Trim().ToLowerInvariant();
        foreach (var marker in NarrationMarkers)
        {
            if (norm.Contains(marker, StringComparison.Ordinal)) return true;
        }
        foreach (var tech in TechnicalNarrationMarkers)
        {
            if (norm.Contains(tech, StringComparison.Ordinal)) return true;
        }
        return MatchesFutureDiscoveryPromise(norm);
    }

    public static bool IsLikelyToolNarration(string? text)
    {
        if (string.IsNullOrWhiteSpace(text)) return false;
        if (IsLikelyDiscoveryNarration(text)) return true;
        var norm = text.Trim().ToLowerInvariant();
        return !ContainsBlockingNonActionCue(norm) && MatchesControlPromise(norm);
    }

    private static bool MatchesFutureDiscoveryPromise(string norm)
    {
        foreach (var lead in FuturePromiseLeadIns)
        {
            int idx = norm.IndexOf(lead, StringComparison.Ordinal);
            if (idx < 0) continue;
            var tail = norm[(idx + lead.Length)..];
            foreach (var verb in DiscoveryVerbs)
            {
                if (tail.Contains(verb, StringComparison.Ordinal)) return true;
            }
        }
        return false;
    }

    private static bool MatchesControlPromise(string norm)
    {
        foreach (var lead in ControlPromiseLeadIns)
        {
            int idx = norm.IndexOf(lead, StringComparison.Ordinal);
            if (idx < 0) continue;
            // Include the lead-in itself so phrases like "ich schalte das Licht an" or
            // "turning on the TV" match their own verb as well as trailing verbs.
            var slice = norm[idx..];
            foreach (var verb in ControlActionVerbs)
            {
                if (slice.Contains(verb, StringComparison.Ordinal)) return true;
            }
        }
        return false;
    }

    private static bool MatchesFalseCompletion(string norm)
    {
        foreach (var lead in FalseCompletionLeadIns)
        {
            int searchFrom = 0;
            while (searchFrom < norm.Length)
            {
                int idx = norm.IndexOf(lead, searchFrom, StringComparison.Ordinal);
                if (idx < 0) break;
                int tailStart = idx + lead.Length;
                searchFrom = tailStart;
                bool allowLeadingComma = lead is "done" or "fertig" or "erledigt";
                if (allowLeadingComma)
                {
                    while (tailStart < norm.Length && (norm[tailStart] == ',' || char.IsWhiteSpace(norm[tailStart])))
                        tailStart++;
                }
                int clauseEnd = norm.IndexOfAny(allowLeadingComma ? ['.', '!', '?', ';'] : ['.', '!', '?', ';', ','], tailStart);
                var tail = clauseEnd >= 0 ? norm[tailStart..clauseEnd] : norm[tailStart..];
                foreach (var part in ControlPastParticiples)
                {
                    int pIdx = tail.IndexOf(part, StringComparison.Ordinal);
                    if (pIdx < 0) continue;
                    var after = tail[(pIdx + part.Length)..];
                    // Past-state descriptions like "eingeschaltet war" / "ausgeschaltet gewesen"
                    // report historical device state rather than claiming an executed control action.
                    if (after.StartsWith(" war", StringComparison.Ordinal) ||
                        after.StartsWith(" waren", StringComparison.Ordinal) ||
                        after.StartsWith(" gewesen", StringComparison.Ordinal))
                        continue;
                    return true;
                }
            }
        }
        return false;
    }

    private static bool ContainsBlockingNonActionCue(string norm)
    {
        if (norm.EndsWith('?')) return true;
        foreach (var marker in NonActionBlockingMarkers)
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
        return IsLikelyDiscoveryNarration(text);
    }

    public static bool IsUnexecutedControlPromise(string? text)
    {
        if (string.IsNullOrWhiteSpace(text)) return false;
        var norm = text.Trim().ToLowerInvariant();
        if (ContainsBlockingNonActionCue(norm)) return false;
        foreach (var tech in TechnicalNarrationMarkers)
        {
            if (norm.Contains(tech, StringComparison.Ordinal)) return true;
        }
        return MatchesControlPromise(norm) || MatchesFalseCompletion(norm);
    }

    public static bool IsUnexecutedActionPromise(JsonObject input, string? text)
    {
        if (string.IsNullOrWhiteSpace(text)) return false;
        if (HasPostDiscoveryZeroWriteContext(input) && IsUnexecutedControlPromise(text)) return true;
        if (HasFailedControlZeroSuccessContext(input, out _) && IsUnexecutedControlPromise(text)) return true;
        if (HasZeroToolCallTurnContext(input) && IsUnexecutedControlPromise(text)) return true;
        return IsUnexecutedActionPromise(text);
    }

    public static bool ShouldHoldTextUntilTerminal(JsonObject input) =>
        HasPostDiscoveryZeroWriteContext(input) || HasFailedControlZeroSuccessContext(input, out _);

    public static bool ShouldHoldFalseCompletionInAdaptive(JsonObject input) =>
        HasZeroToolCallTurnContext(input) || ShouldHoldTextUntilTerminal(input);

    /// <summary>Returns true strictly when the current turn has executed ZERO tool calls
    /// (the latest message is from the user) and exposes a control tool in the request schema.</summary>
    public static bool HasZeroToolCallTurnContext(JsonObject input)
    {
        if (input["tools"] is not JsonArray tools || tools.Count == 0) return false;
        bool hasControlTool = false;
        foreach (var tool in tools)
        {
            var name = tool?["function"]?["name"]?.GetValue<string>();
            if (name is not null && ControlWriteTools.Contains(name))
            {
                hasControlTool = true;
                break;
            }
        }
        if (!hasControlTool) return false;
        if (input["messages"] is not JsonArray messages || messages.Count == 0) return false;
        return messages[^1] is JsonObject last && string.Equals(last["role"]?.ToString(), "user", StringComparison.OrdinalIgnoreCase);
    }

    /// <summary>Returns true strictly when the current turn (after the latest user message)
    /// completed at least one entity-discovery tool with usable results, executed zero write
    /// or non-read-only tools, and exposes a control tool in the request schema.</summary>
    public static bool HasPostDiscoveryZeroWriteContext(JsonObject input)
    {
        if (input["tools"] is not JsonArray tools || tools.Count == 0) return false;
        bool hasControlTool = false;
        foreach (var tool in tools)
        {
            var name = tool?["function"]?["name"]?.GetValue<string>();
            if (name is not null && ControlWriteTools.Contains(name))
            {
                hasControlTool = true;
                break;
            }
        }
        if (!hasControlTool) return false;

        if (input["messages"] is not JsonArray messages || messages.Count == 0) return false;
        int lastUserIndex = -1;
        for (int i = messages.Count - 1; i >= 0; i--)
        {
            if (messages[i] is JsonObject m && string.Equals(m["role"]?.ToString(), "user", StringComparison.OrdinalIgnoreCase))
            {
                lastUserIndex = i;
                break;
            }
        }
        if (lastUserIndex < 0 || lastUserIndex >= messages.Count - 1) return false;

        bool sawDiscovery = false;
        bool sawToolResult = false;
        bool lastDiscoveryUsable = false;
        var pendingTools = new Queue<string?>();

        for (int i = lastUserIndex + 1; i < messages.Count; i++)
        {
            if (messages[i] is not JsonObject msg) continue;
            var role = msg["role"]?.ToString();
            if (string.Equals(role, "assistant", StringComparison.OrdinalIgnoreCase))
            {
                pendingTools.Clear();
                if (msg["tool_calls"] is JsonArray calls && calls.Count > 0)
                {
                    foreach (var call in calls)
                    {
                        var fnName = (call as JsonObject)?["function"]?["name"]?.GetValue<string>();
                        if (string.IsNullOrWhiteSpace(fnName) || !ReadOnlyDiscoveryTools.Contains(fnName))
                            return false;
                        if (EntityDiscoveryTools.Contains(fnName))
                            sawDiscovery = true;
                        pendingTools.Enqueue(fnName);
                    }
                }
            }
            else if (string.Equals(role, "tool", StringComparison.OrdinalIgnoreCase))
            {
                var queuedTool = pendingTools.Count > 0 ? pendingTools.Dequeue() : null;
                var toolName = msg["tool_name"]?.GetValue<string>() ?? msg["name"]?.GetValue<string>() ?? queuedTool;
                if (!string.IsNullOrWhiteSpace(toolName))
                {
                    if (!ReadOnlyDiscoveryTools.Contains(toolName)) return false;
                    if (EntityDiscoveryTools.Contains(toolName))
                    {
                        sawDiscovery = true;
                        var content = msg["content"] is JsonValue cv && cv.TryGetValue<string>(out var s) ? s : msg["content"]?.ToJsonString();
                        lastDiscoveryUsable = !DiscoveryResultIsEmptyOrFailed(content);
                    }
                }
                else if (sawDiscovery)
                {
                    var content = msg["content"] is JsonValue cv && cv.TryGetValue<string>(out var s) ? s : msg["content"]?.ToJsonString();
                    lastDiscoveryUsable = !DiscoveryResultIsEmptyOrFailed(content);
                }
                sawToolResult = true;
            }
        }

        return sawDiscovery && sawToolResult && lastDiscoveryUsable;
    }

    private static bool DiscoveryResultIsEmptyOrFailed(string? content)
    {
        if (string.IsNullOrWhiteSpace(content)) return false;
        try
        {
            if (System.Text.Json.Nodes.JsonNode.Parse(content) is not JsonObject obj) return false;
            if (obj["error"] is JsonValue err && err.TryGetValue<bool>(out var isErr) && isErr) return true;
            var payload = obj["data"] as JsonObject ?? obj;
            if (payload["ok"] is JsonValue ok && ok.TryGetValue<bool>(out var isOk) && !isOk) return true;
            if (payload["ambiguous"] is JsonValue amb && amb.TryGetValue<bool>(out var isAmb) && isAmb) return true;
            if (payload["entities"] is JsonArray entities && entities.Count == 0) return true;
            return false;
        }
        catch (System.Text.Json.JsonException)
        {
            return false;
        }
    }

    /// <summary>Build a bounded single-attempt post-discovery control nudge when zero write tools
    /// have executed in the current turn after find_entities/search_entities and the model narrated
    /// or prematurely confirmed a control action in prose.</summary>
    public static bool TryBuildPostDiscoveryControlNudge(JsonObject input, string assistantText, out JsonObject? nudgedInput)
    {
        nudgedInput = null;
        if (!HasPostDiscoveryZeroWriteContext(input)) return false;
        if (!IsUnexecutedControlPromise(assistantText)) return false;
        if (input["tools"] is not JsonArray tools || tools.Count == 0) return false;
        if (input["messages"] is not JsonArray messages || messages.Count == 0) return false;

        var controlTools = new JsonArray();
        foreach (var tool in tools)
        {
            var name = tool?["function"]?["name"]?.GetValue<string>();
            if (name is not null && ControlWriteTools.Contains(name))
                controlTools.Add(tool!.DeepClone());
        }
        if (controlTools.Count == 0) return false;

        var controlName = controlTools
            .Select(t => t?["function"]?["name"]?.GetValue<string>())
            .FirstOrDefault(n => !string.IsNullOrEmpty(n)) ?? "control";
        var discoveryName = tools
            .Select(t => t?["function"]?["name"]?.GetValue<string>())
            .FirstOrDefault(n => n is "find_entities" or "search_entities") ?? "find_entities";

        var cloned = (JsonObject)input.DeepClone();
        cloned["tools"] = controlTools;
        var clonedMessages = cloned["messages"]!.AsArray();
        clonedMessages.Add(new JsonObject
        {
            ["role"] = "assistant",
            ["content"] = assistantText
        });
        clonedMessages.Add(new JsonObject
        {
            ["role"] = "user",
            ["content"] = $"Do not narrate, plan, or confirm an unexecuted device action in text. No control tool has been executed yet. Call {controlName} now using the exact entity_id from {discoveryName} (or selector) and the requested action. In German always use informal 'du', never formal 'Sie'."
        });
        nudgedInput = cloned;
        return true;
    }

    /// <summary>Returns true strictly when the current turn attempted one or more control calls,
    /// ZERO control calls succeeded, and the last control call failed with next_action="correct_parameters".
    /// Never fires if any write tool succeeded or had uncertain status.</summary>
    public static bool HasFailedControlZeroSuccessContext(JsonObject input, out string? lastHint)
    {
        lastHint = null;
        if (input["tools"] is not JsonArray tools || tools.Count == 0) return false;
        bool hasControlTool = false;
        foreach (var tool in tools)
        {
            var name = tool?["function"]?["name"]?.GetValue<string>();
            if (name is not null && ControlWriteTools.Contains(name))
            {
                hasControlTool = true;
                break;
            }
        }
        if (!hasControlTool) return false;

        if (input["messages"] is not JsonArray messages || messages.Count == 0) return false;
        int lastUserIndex = -1;
        for (int i = messages.Count - 1; i >= 0; i--)
        {
            if (messages[i] is JsonObject m && string.Equals(m["role"]?.ToString(), "user", StringComparison.OrdinalIgnoreCase))
            {
                lastUserIndex = i;
                break;
            }
        }
        if (lastUserIndex < 0 || lastUserIndex >= messages.Count - 1) return false;

        bool sawFailedControl = false;
        bool lastControlCorrectable = false;
        var pendingTools = new Queue<string?>();

        for (int i = lastUserIndex + 1; i < messages.Count; i++)
        {
            if (messages[i] is not JsonObject msg) continue;
            var role = msg["role"]?.ToString();
            if (string.Equals(role, "assistant", StringComparison.OrdinalIgnoreCase))
            {
                pendingTools.Clear();
                if (msg["tool_calls"] is JsonArray calls && calls.Count > 0)
                {
                    foreach (var call in calls)
                    {
                        pendingTools.Enqueue((call as JsonObject)?["function"]?["name"]?.GetValue<string>());
                    }
                }
            }
            else if (string.Equals(role, "tool", StringComparison.OrdinalIgnoreCase))
            {
                var queuedTool = pendingTools.Count > 0 ? pendingTools.Dequeue() : null;
                var toolName = msg["tool_name"]?.GetValue<string>() ?? msg["name"]?.GetValue<string>() ?? queuedTool;
                if (toolName is null || !ControlWriteTools.Contains(toolName)) continue;

                var content = msg["content"] is JsonValue cv && cv.TryGetValue<string>(out var s) ? s : msg["content"]?.ToJsonString();
                if (!TryParseCorrectableControlFailure(content, out var hint))
                {
                    // Any successful, partial, uncertain, or non-correctable write aborts the nudge for safety.
                    lastHint = null;
                    return false;
                }
                sawFailedControl = true;
                lastControlCorrectable = true;
                lastHint = hint;
            }
        }

        return sawFailedControl && lastControlCorrectable;
    }

    private static bool TryParseCorrectableControlFailure(string? content, out string? hint)
    {
        hint = null;
        if (string.IsNullOrWhiteSpace(content)) return false;
        try
        {
            if (JsonNode.Parse(content) is not JsonObject obj) return false;
            var payload = obj["data"] as JsonObject ?? obj;
            if (payload["ok"] is not JsonValue ok || !ok.TryGetValue<bool>(out var isOk) || isOk) return false;
            var nextAction = payload["next_action"]?.GetValue<string>();
            if (!string.Equals(nextAction, "correct_parameters", StringComparison.OrdinalIgnoreCase)) return false;
            var field = payload["field"]?.GetValue<string>();
            var rawHint = payload["hint"]?.GetValue<string>();
            hint = !string.IsNullOrWhiteSpace(rawHint)
                ? (string.IsNullOrWhiteSpace(field) ? rawHint : $"{field}: {rawHint}")
                : (string.IsNullOrWhiteSpace(field) ? null : $"Fix invalid field '{field}'.");
            return true;
        }
        catch (System.Text.Json.JsonException)
        {
            return false;
        }
    }

    /// <summary>Build a bounded single-attempt correction nudge when all control tool calls in the
    /// current turn failed with correct_parameters and the model gave up with a false confirmation.</summary>
    public static bool TryBuildFailedControlCorrectionNudge(JsonObject input, string assistantText, out JsonObject? nudgedInput)
    {
        nudgedInput = null;
        if (!HasFailedControlZeroSuccessContext(input, out var lastHint)) return false;
        if (!IsUnexecutedControlPromise(assistantText)) return false;
        if (input["tools"] is not JsonArray tools || tools.Count == 0) return false;
        if (input["messages"] is not JsonArray messages || messages.Count == 0) return false;

        var controlTools = new JsonArray();
        foreach (var tool in tools)
        {
            var name = tool?["function"]?["name"]?.GetValue<string>();
            if (name is not null && ControlWriteTools.Contains(name))
                controlTools.Add(tool!.DeepClone());
        }
        if (controlTools.Count == 0) return false;

        var controlName = controlTools
            .Select(t => t?["function"]?["name"]?.GetValue<string>())
            .FirstOrDefault(n => !string.IsNullOrEmpty(n)) ?? "control";

        var hintClause = string.IsNullOrWhiteSpace(lastHint) ? "" : $" Tool error hint: {lastHint}";
        var cloned = (JsonObject)input.DeepClone();
        cloned["tools"] = controlTools;
        var clonedMessages = cloned["messages"]!.AsArray();
        clonedMessages.Add(new JsonObject
        {
            ["role"] = "assistant",
            ["content"] = assistantText
        });
        clonedMessages.Add(new JsonObject
        {
            ["role"] = "user",
            ["content"] = $"STOP: Do NOT claim success or say you scheduled/executed the action. Your previous {controlName} call FAILED with invalid_arguments, so NOTHING was executed or scheduled.{hintClause} Fix the parameters and call {controlName} now (for multiple different actions, use actions:[{{target:{{...}}, action:...}}, ...]). If you cannot make a valid tool call, tell the user honestly that it failed. In German always use informal 'du', never formal 'Sie'."
        });
        nudgedInput = cloned;
        return true;
    }

    /// <summary>Build a bounded single-attempt nudge when the model skips tool calls completely
    /// on Round 1 and falsely confirms/promises device actions in plain text.</summary>
    public static bool TryBuildZeroToolControlNudge(JsonObject input, string assistantText, out JsonObject? nudgedInput)
    {
        nudgedInput = null;
        if (!HasZeroToolCallTurnContext(input)) return false;
        if (!IsUnexecutedControlPromise(assistantText)) return false;
        if (input["tools"] is not JsonArray tools || tools.Count == 0) return false;
        if (input["messages"] is not JsonArray messages || messages.Count == 0) return false;

        var controlName = tools
            .Select(t => t?["function"]?["name"]?.GetValue<string>())
            .FirstOrDefault(n => n is not null && ControlWriteTools.Contains(n)) ?? "control";

        var cloned = (JsonObject)input.DeepClone();
        var clonedMessages = cloned["messages"]!.AsArray();
        clonedMessages.Add(new JsonObject
        {
            ["role"] = "assistant",
            ["content"] = assistantText
        });
        clonedMessages.Add(new JsonObject
        {
            ["role"] = "user",
            ["content"] = $"STOP: You called ZERO tools, so NOTHING was executed, scheduled, or corrected. Do NOT confirm or narrate actions in text. Call {controlName} (or find_entities / manage_schedules first if needed) now. In German always use informal 'du', never formal 'Sie'."
        });
        nudgedInput = cloned;
        return true;
    }

    /// <summary>Try the safe post-discovery control nudge first (when zero writes have occurred after
    /// entity discovery), then the safe failed-control correction nudge, then the zero-tool false-confirmation nudge,
    /// otherwise fall back to the read-only discovery nudge.</summary>
    public static bool TryBuildActionNudge(JsonObject input, string assistantText, out JsonObject? nudgedInput)
    {
        if (TryBuildPostDiscoveryControlNudge(input, assistantText, out nudgedInput))
            return true;
        if (TryBuildFailedControlCorrectionNudge(input, assistantText, out nudgedInput))
            return true;
        if (TryBuildZeroToolControlNudge(input, assistantText, out nudgedInput))
            return true;
        return TryBuildReadOnlyNudge(input, assistantText, out nudgedInput);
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

        var discoveryName = readOnlyTools
            .Select(t => t?["function"]?["name"]?.GetValue<string>())
            .FirstOrDefault(n => n is "find_entities" or "search_entities")
            ?? readOnlyTools.Select(t => t?["function"]?["name"]?.GetValue<string>()).FirstOrDefault(n => !string.IsNullOrEmpty(n))
            ?? "find_entities";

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
            ["content"] = $"Do not announce searching in text. Execute the read-only discovery tool call now (e.g. {discoveryName} with query, area, or domain). In German always use informal 'du', never formal 'Sie'."
        });
        nudgedInput = cloned;
        return true;
    }
}
