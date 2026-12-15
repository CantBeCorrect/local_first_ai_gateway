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
        long Timestamp,
        Guid? RequestId,
        string? Satellite);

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
        => TryCheckAndRecord(input, conversationKey, windowMilliseconds, out matchReason, null, null, out _, out _);

    public bool TryCheckAndRecord(JsonObject? input, string conversationKey, int windowMilliseconds,
        out string? matchReason, Guid? requestId, string? satellite, out Guid? original, out double? elapsedMs)
    {
        original = null;
        elapsedMs = null;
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
                if (satellite != null && satellite == entry.Satellite) continue;
                if (string.Equals(entry.ConversationKey, conversationKey, StringComparison.Ordinal))
                    continue;

                matchReason = Match(entry, fullDigest, tokenDigests);
                if (matchReason is null) continue;
                original = entry.RequestId;
                elapsedMs = Math.Round(clock.GetElapsedTime(entry.Timestamp, now).TotalMilliseconds, 2);
                return true;
            }

            if (recent.Count >= Capacity)
                recent.RemoveAt(0);
            recent.Add(new Entry(conversationKey, fullDigest, tokenDigests, now, requestId, satellite));
            return false;
        }
    }

    private static string? Match(Entry entry, string fullDigest, HashSet<string> tokens)
    {
        if (entry.FullDigest == fullDigest) return "exact";
        int intersection = tokens.Count(entry.TokenDigests.Contains);
        if (intersection == 0) return null;
        int union = tokens.Count + entry.TokenDigests.Count - intersection;
        if ((double)intersection / union >= 0.75) return "jaccard";

        // A second satellite may clip the first words after the wake word.
        int shorter = Math.Min(tokens.Count, entry.TokenDigests.Count);
        return shorter >= 2 && (double)intersection / shorter >= 0.80 ? "containment" : null;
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
