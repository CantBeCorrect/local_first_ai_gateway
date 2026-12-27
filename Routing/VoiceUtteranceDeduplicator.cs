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
    private readonly List<Entry> recentResponses = [];
    private const int Capacity = 64;
    private const int MinEchoTokens = 4;
    private const int DefaultEchoWindowMs = 20_000;

    private sealed record Entry(
        string ConversationKey,
        string FullDigest,
        HashSet<string> TokenDigests,
        HashSet<string> BigramDigests,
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

    public void RecordAssistantSpeech(string? conversationKey, JsonObject? assistant, Guid? requestId = null, string? satellite = null)
    {
        if (assistant?["content"] is not JsonValue cv || !cv.TryGetValue<string>(out var text) || string.IsNullOrWhiteSpace(text))
            return;
        RecordAssistantSpeechText(conversationKey, text, requestId, satellite);
    }

    public void RecordAssistantSpeechText(string? conversationKey, string? text, Guid? requestId = null, string? satellite = null)
    {
        if (string.IsNullOrWhiteSpace(text)) return;
        var tokens = Tokenize(text);
        if (tokens.Count < MinEchoTokens) return;

        var fullDigest = Hash("u:" + string.Join(' ', tokens));
        var tokenDigests = new HashSet<string>(StringComparer.Ordinal);
        foreach (var tok in tokens)
            tokenDigests.Add(Hash("t:" + tok));
        var bigramDigests = BuildBigrams(tokens);

        var now = clock.GetTimestamp();
        lock (gate)
        {
            PruneListLocked(recentResponses, now, TimeSpan.FromMilliseconds(DefaultEchoWindowMs));
            if (recentResponses.Count >= Capacity)
                recentResponses.RemoveAt(0);
            recentResponses.Add(new Entry(conversationKey ?? "", fullDigest, tokenDigests, bigramDigests, now, requestId, satellite));
        }
    }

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
        var bigramDigests = BuildBigrams(tokens);

        var now = clock.GetTimestamp();
        var window = TimeSpan.FromMilliseconds(windowMilliseconds);
        var echoWindow = TimeSpan.FromMilliseconds(Math.Max(windowMilliseconds, DefaultEchoWindowMs));

        lock (gate)
        {
            PruneListLocked(recent, now, window);
            PruneListLocked(recentResponses, now, echoWindow);

            // Suppress cross-satellite (or immediate) TTS self-echoes where a satellite transcribes
            // the assistant's own spoken confirmation as a new user utterance.
            if (tokens.Count >= MinEchoTokens)
            {
                for (int i = recentResponses.Count - 1; i >= 0; i--)
                {
                    var resp = recentResponses[i];
                    var echoReason = MatchEcho(resp, fullDigest, tokenDigests, bigramDigests);
                    if (echoReason is null) continue;
                    matchReason = "tts_echo";
                    original = resp.RequestId;
                    elapsedMs = Math.Round(clock.GetElapsedTime(resp.Timestamp, now).TotalMilliseconds, 2);
                    return true;
                }
            }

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
            recent.Add(new Entry(conversationKey, fullDigest, tokenDigests, bigramDigests, now, requestId, satellite));
            return false;
        }
    }

    private HashSet<string> BuildBigrams(List<string> tokens)
    {
        var bigrams = new HashSet<string>(StringComparer.Ordinal);
        for (int i = 0; i + 1 < tokens.Count; i++)
            bigrams.Add(Hash("b:" + tokens[i] + " " + tokens[i + 1]));
        return bigrams;
    }

    private static string? MatchEcho(Entry entry, string fullDigest, HashSet<string> tokens, HashSet<string> bigrams)
    {
        if (Match(entry, fullDigest, tokens) is not null) return "tts_echo";
        // Tolerate 1-2 ASR glitches in a longer cross-satellite TTS echo (e.g. "Treppenhaus" -> "Treffenhaus")
        // by requiring both strong unigram containment (>= 0.70) and symmetric ordered bigram overlap (>= 0.40),
        // preventing false suppression of genuine follow-up user commands.
        int shorter = Math.Min(tokens.Count, entry.TokenDigests.Count);
        if (shorter < 6 || bigrams.Count < 5 || entry.BigramDigests.Count < 5) return null;
        int uniInter = tokens.Count(entry.TokenDigests.Contains);
        if (uniInter < 6 || (double)uniInter / shorter < 0.70) return null;
        int biInter = bigrams.Count(entry.BigramDigests.Contains);
        int longerBi = Math.Max(bigrams.Count, entry.BigramDigests.Count);
        return (double)biInter / longerBi >= 0.40 ? "tts_echo" : null;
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

    private void PruneListLocked(List<Entry> list, long now, TimeSpan window)
    {
        int removeCount = 0;
        while (removeCount < list.Count && clock.GetElapsedTime(list[removeCount].Timestamp, now) > window)
            removeCount++;
        if (removeCount > 0)
            list.RemoveRange(0, removeCount);
    }
}
