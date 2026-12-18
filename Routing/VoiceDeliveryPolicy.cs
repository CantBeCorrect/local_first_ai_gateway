using System.Text.Json.Nodes;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Routing;

public enum VoiceDeliveryMode
{
    LegacyComplete,
    EarlyTextWithTools,
    Adaptive
}

/// <summary>Resolved per-request streaming delivery policy shared by local NDJSON and cloud SSE adapters.</summary>
public sealed record ResolvedDeliveryPolicy(
    VoiceDeliveryMode Mode,
    bool AllowEarlyVisibleTextWithTools,
    bool HoldToolsUntilTerminalValidation,
    bool StructuredOutputBuffered,
    bool IsVoiceProfile,
    bool ClientStreams,
    int FirstContentBudgetMilliseconds,
    bool AdaptiveFirstContentEnabled,
    int AdaptiveFirstContentMaxMilliseconds,
    bool StripToolCallPreamble = false,
    bool AdaptiveBuffering = false,
    bool EnableReadOnlyNudge = false)
{
    public string WireMode => Mode switch
    {
        VoiceDeliveryMode.Adaptive => "adaptive",
        VoiceDeliveryMode.EarlyTextWithTools => "early_text_with_tools",
        _ => "legacy_complete"
    };

    public string EffectiveDeliveryLabel =>
        StructuredOutputBuffered ? "buffered_structured" :
        !ClientStreams ? "legacy_complete" :
        WireMode;

    public static bool IsVoiceProfileName(string? profileName) => profileName is "voice" or "voice-private";

    public static ResolvedDeliveryPolicy Resolve(RuntimeSettings cfg, string path, string? profileName, JsonObject input)
    {
        bool isVoice = IsVoiceProfileName(profileName);
        bool openAi = path == "/v1/chat/completions";
        bool clientStreams = input["stream"]?.GetValue<bool>() ?? !openAi;
        bool structured = input["format"] is not null || input["response_format"] is not null;
        bool hasTools = input["tools"] is JsonArray { Count: > 0 };
        var mode = isVoice ? cfg.VoiceDeliveryMode switch
        {
            "adaptive" => VoiceDeliveryMode.Adaptive,
            "early_text_with_tools" => VoiceDeliveryMode.EarlyTextWithTools,
            _ => VoiceDeliveryMode.LegacyComplete
        } : VoiceDeliveryMode.LegacyComplete;
        bool allowEarlyWithTools = isVoice && path == "/api/chat" && clientStreams && !structured &&
            mode is VoiceDeliveryMode.EarlyTextWithTools or VoiceDeliveryMode.Adaptive;
        bool adaptiveBuffering = allowEarlyWithTools && mode == VoiceDeliveryMode.Adaptive && hasTools;
        bool enableReadOnlyNudge = isVoice && path == "/api/chat" && !structured && hasTools &&
            mode is VoiceDeliveryMode.Adaptive or VoiceDeliveryMode.LegacyComplete;
        bool stripToolCallPreamble = NativeChatCandidate.ShouldStripToolCallPreamble(path, profileName);
        int floorMs = isVoice
            ? (cfg.Profiles.TryGetValue(profileName!, out var p) && p.LocalFallbackMilliseconds >= 0
                ? p.LocalFallbackMilliseconds
                : cfg.VoiceFirstContentMilliseconds)
            : cfg.LocalFallbackMilliseconds;
        return new ResolvedDeliveryPolicy(
            mode,
            allowEarlyWithTools,
            HoldToolsUntilTerminalValidation: true,
            StructuredOutputBuffered: structured,
            IsVoiceProfile: isVoice,
            ClientStreams: clientStreams,
            FirstContentBudgetMilliseconds: floorMs,
            AdaptiveFirstContentEnabled: isVoice ? cfg.VoiceAdaptiveFirstContentEnabled : cfg.AdaptiveFirstContentEnabled,
            AdaptiveFirstContentMaxMilliseconds: isVoice ? cfg.VoiceAdaptiveFirstContentMaxMilliseconds : cfg.AdaptiveFirstContentMaxMilliseconds,
            StripToolCallPreamble: stripToolCallPreamble,
            AdaptiveBuffering: adaptiveBuffering,
            EnableReadOnlyNudge: enableReadOnlyNudge);
    }
}
