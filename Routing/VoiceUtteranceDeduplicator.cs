using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

// Privacy-preserving, RAM-only duplicate voice utterance suppressor for Layer 2 fallback.
// Only ephemeral keyed HMAC-SHA256 digests are retained in memory; raw transcripts are never stored or logged.
public sealed class VoiceUtteranceDeduplicator(TimeProvider? timeProvider = null)
{
    private readonly TimeProvider clock = timeProvider ?? TimeProvider.System;
    private readonly byte[] key = RandomNumberGenerator.GetBytes(32);
    private readonly object gate = new();
    private readonly List<Entry> recent = [];
    private const int Capacity = 64;

    private sealed record Entry(
        string ConversationKey,
        string FullDigest,
        HashSet<string> TokenDigests,
        long Timestamp);

    public static string? ExtractLastUserMessage(JsonObject? input)
    {
        if (input?["messages"] is not JsonArray { Count: > 0 } messages) return null;
        if (messages[^1] is not JsonObject last) return null;
        if (last["role"] is not JsonValue rv || !rv.TryGetValue<string>(out var role) || role != "user") return null;
        if (last["content"] is not JsonValue cv || !cv.TryGetValue<string>(out var text) || string.IsNullOrWhiteSpace(text)) return null;
        return text;
    }

    public static List<string> Tokenize(string text)
    {
        var tokens = new List<string>();
        var current = new StringBuilder();
        foreach (var ch in text)
        {
            if (char.IsLetterOrDigit(ch))
            {
                current.Append(char.ToLowerInvariant(ch));
            }
            else if (current.Length > 0)
            {
                tokens.Add(current.ToString());
                current.Clear();
            }
        }
        if (current.Length > 0) tokens.Add(current.ToString());
        return tokens;
    }

    private string Hash(string value) =>
        Convert.ToHexString(HMACSHA256.HashData(key, Encoding.UTF8.GetBytes(value)));

    public bool TryCheckAndRecord(JsonObject? input, string conversationKey, int windowMilliseconds, out string? matchReason)
    {
        matchReason = null;
        if (windowMilliseconds <= 0 || string.IsNullOrWhiteSpace(conversationKey)) return false;

        var raw = ExtractLastUserMessage(input);
        if (raw is null) return false;

        var tokens = Tokenize(raw);
        if (tokens.Count == 0) return false;

        var fullDigest = Hash("u:" + string.Join(' ', tokens));
        var tokenDigests = new HashSet<string>(StringComparer.Ordinal);
        foreach (var tok in tokens)
            tokenDigests.Add(Hash("t:" + tok));

        var now = clock.GetTimestamp();
        var window = TimeSpan.FromMilliseconds(windowMilliseconds);

        lock (gate)
        {
            PruneLocked(now, window);

            for (int i = recent.Count - 1; i >= 0; i--)
            {
                var entry = recent[i];
                if (string.Equals(entry.ConversationKey, conversationKey, StringComparison.Ordinal))
                    continue;

                if (string.Equals(entry.FullDigest, fullDigest, StringComparison.Ordinal))
                {
                    matchReason = "exact";
                    return true;
                }

                int intersection = 0;
                foreach (var t in tokenDigests)
                {
                    if (entry.TokenDigests.Contains(t)) intersection++;
                }
                if (intersection == 0) continue;

                int union = tokenDigests.Count + entry.TokenDigests.Count - intersection;
                double jaccard = union > 0 ? (double)intersection / union : 0.0;
                if (jaccard >= 0.75)
                {
                    matchReason = "jaccard";
                    return true;
                }

                // Clipped-prefix containment: catches continuous-speech commands where a non-continuous
                // satellite clipped the opening words after the wake word while Voice PE captured the full sentence.
                int minCount = Math.Min(tokenDigests.Count, entry.TokenDigests.Count);
                if (minCount >= 2 && (double)intersection / minCount >= 0.80)
                {
                    matchReason = "containment";
                    return true;
                }
            }

            if (recent.Count >= Capacity)
                recent.RemoveAt(0);
            recent.Add(new Entry(conversationKey, fullDigest, tokenDigests, now));
            return false;
        }
    }

    private void PruneLocked(long now, TimeSpan window)
    {
        int removeCount = 0;
        while (removeCount < recent.Count && clock.GetElapsedTime(recent[removeCount].Timestamp, now) > window)
            removeCount++;
        if (removeCount > 0)
            recent.RemoveRange(0, removeCount);
    }
}
