using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace LocalFirstAiGateway.Statistics;

// Caller-supplied diagnostic labels ([lfag-v1:...]) never authorize access or wake ownership.
// One-use arbitration references ([lfag-arb-v1:...]) are stripped before inference and verified
// exclusively against the authenticated management arbitration ledger.
public sealed partial record AssistContext(string? Conversation, string? Satellite, string? ArbitrationRef = null)
{
    [GeneratedRegex(@"(?m)^\[lfag-v1:([a-f0-9]{32}|-):([a-f0-9]{64}|-)\]\r?$", RegexOptions.CultureInvariant)]
    private static partial Regex Tag();

    [GeneratedRegex(@"(?m)^\[lfag-arb-v1:([A-Za-z0-9._-]{16,128})\]\r?$", RegexOptions.CultureInvariant)]
    private static partial Regex ArbitrationTag();

    public static AssistContext? Extract(JsonObject input)
    {
        if (input["messages"] is not JsonArray messages) return null;
        string? conversation = null;
        string? satellite = null;
        string? arbitrationRef = null;
        bool matchedAny = false;
        foreach (var item in messages)
        {
            if (item is not JsonObject message || message["role"]?.ToString() != "system") continue;
            if (message["content"] is not JsonValue content || !content.TryGetValue<string>(out var text)) continue;
            var updated = text;
            var match = Tag().Match(updated);
            if (match.Success)
            {
                matchedAny = true;
                conversation ??= match.Groups[1].Value == "-" ? null : "ha-" + match.Groups[1].Value;
                satellite ??= match.Groups[2].Value == "-" ? null : match.Groups[2].Value;
                updated = Tag().Replace(updated, "");
            }
            var arbMatch = ArbitrationTag().Match(updated);
            if (arbMatch.Success)
            {
                matchedAny = true;
                arbitrationRef ??= arbMatch.Groups[1].Value;
                updated = ArbitrationTag().Replace(updated, "");
            }
            if (!ReferenceEquals(updated, text))
            {
                message["content"] = updated.TrimEnd('\r', '\n');
            }
        }
        return matchedAny ? new AssistContext(conversation, satellite, arbitrationRef) : null;
    }
}
