using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

public enum VoiceDedupAction
{
    Admit,
    SuppressDuplicate,
    AskClarification
}

public sealed record VoiceWakeEvidence(
    string? SharedWakeId = null,
    string? ArbitrationDecision = null,
    bool HasCorrelatedPlayback = false,
    string? Language = null);

public sealed record VoiceDedupDecision(
    VoiceDedupAction Action,
    string? Reason,
    Guid? OriginalRequestId = null,
    double? ElapsedMs = null,
    string? ClarificationReply = null)
{
    public bool Suppressed => Action == VoiceDedupAction.SuppressDuplicate;
    public bool NeedsClarification => Action == VoiceDedupAction.AskClarification;
    public bool Admitted => Action == VoiceDedupAction.Admit;
}

// Privacy-preserving, RAM-only voice utterance deduplicator and collision resolver.
// Only short-lived keyed HMAC-SHA256 digests and structural boolean flags are retained in memory;
// raw transcripts are never stored or logged.
public sealed class VoiceUtteranceDeduplicator(TimeProvider? timeProvider = null)
{
    private readonly TimeProvider clock = timeProvider ?? TimeProvider.System;
    private readonly byte[] key = RandomNumberGenerator.GetBytes(32);
    private readonly object gate = new();
    private readonly List<Entry> recent = [];
    private readonly List<Entry> recentResponses = [];
    private readonly Dictionary<string, long> clarifiedDigests = new(StringComparer.Ordinal);
    private readonly Dictionary<string, PlaybackWindow> playbackBySatellite = new(StringComparer.Ordinal);
    private readonly Dictionary<string, long> decisionCounts = new(StringComparer.Ordinal);

    private const int Capacity = 64;
    private const int MinEchoTokens = 4;
    private const int DefaultEchoWindowMs = 20_000;
    private const int PostPlaybackTailMs = 5_000;
    private const int MaxActivePlaybackMs = 60_000;

    private static readonly HashSet<string> NegationTokens = new(StringComparer.Ordinal)
    {
        "no", "not", "never", "without", "dont", "don't", "doesn't", "doesnt", "didn't", "didnt",
        "won't", "wont", "wouldn't", "wouldnt", "can't", "cant", "cannot", "isn't", "isnt",
        "aren't", "arent", "shouldn't", "shouldnt", "couldn't", "couldnt", "stop", "cancel",
        "nein", "nicht", "nichts", "nie", "niemals", "kein", "keine", "keinen", "keiner", "keines",
        "keinem", "ohne", "stopp", "abbrechen"
    };

    private static readonly HashSet<string> GermanHintTokens = new(StringComparer.Ordinal)
    {
        "bitte", "schalte", "mach", "mache", "licht", "lichter", "küche", "wohnzimmer", "schlafzimmer",
        "nicht", "kein", "keine", "und", "das", "die", "der", "den", "dem", "ein", "eine", "einen",
        "auf", "aus", "an", "grad", "prozent", "wetter", "morgen", "geschichte", "erzähl", "treppenhaus"
    };

    private sealed record Entry(
        string ConversationKey,
        string FullDigest,
        string[] OrderedTokenDigests,
        bool[] NegationFlags,
        HashSet<string> TokenDigestSet,
        HashSet<string> BigramDigests,
        long Timestamp,
        Guid? RequestId,
        string? Satellite,
        string? SharedWakeId,
        bool HasNegation);

    private sealed record PlaybackWindow(bool Active, long StartedAt, long? FinishedAt);

    private enum ComparisonKind
    {
        Distinct,
        Exact,
        HarmlessClippedSuffix
    }

    public static string? ExtractLastUserMessage(JsonObject? input)
    {
        if (input?["messages"] is not JsonArray { Count: > 0 } messages) return null;
        if (messages[^1] is not JsonObject last) return null;
        if (last["role"] is not JsonValue rv || !rv.TryGetValue<string>(out var role) || role != "user") return null;
        if (last["content"] is not JsonValue cv || !cv.TryGetValue<string>(out var text) || string.IsNullOrWhiteSpace(text)) return null;
        return text;
    }

    // Ordered tokenizer preserving negation, contractions, signs, decimals, units, and repetitions.
    // Normalizes case and whitespace while never discarding actions, targets, negations, or values.
    public static List<string> Tokenize(string text)
    {
        var tokens = new List<string>();
        if (string.IsNullOrWhiteSpace(text)) return tokens;

        int i = 0;
        int len = text.Length;
        while (i < len)
        {
            char ch = text[i];
            if (char.IsWhiteSpace(ch))
            {
                i++;
                continue;
            }

            // Signed number (+5, -5, -2.5, +10,5)
            if ((ch is '+' or '-') && i + 1 < len && char.IsDigit(text[i + 1]))
            {
                var sb = new StringBuilder();
                sb.Append(ch);
                i++;
                ConsumeNumber(text, ref i, sb);
                tokens.Add(sb.ToString());
                continue;
            }

            // Unsigned number with optional internal decimal separator (20, 21.5, 21,5)
            if (char.IsDigit(ch))
            {
                var sb = new StringBuilder();
                ConsumeNumber(text, ref i, sb);
                tokens.Add(sb.ToString());
                continue;
            }

            // Word (letters, internal digits, and internal apostrophes like don't / can't)
            if (char.IsLetter(ch))
            {
                var sb = new StringBuilder();
                while (i < len)
                {
                    char c = text[i];
                    if (char.IsLetterOrDigit(c))
                    {
                        sb.Append(char.ToLowerInvariant(c));
                        i++;
                    }
                    else if ((c is '\'' or '\u2019') && sb.Length > 0 && i + 1 < len && char.IsLetter(text[i + 1]))
                    {
                        sb.Append('\'');
                        i++;
                    }
                    else
                    {
                        break;
                    }
                }
                if (sb.Length > 0) tokens.Add(sb.ToString());
                continue;
            }

            // Degree unit (°c, °f, °)
            if (ch == '°')
            {
                if (i + 1 < len && (text[i + 1] is 'c' or 'C' or 'f' or 'F') &&
                    (i + 2 >= len || !char.IsLetterOrDigit(text[i + 2])))
                {
                    tokens.Add("°" + char.ToLowerInvariant(text[i + 1]));
                    i += 2;
                }
                else
                {
                    tokens.Add("°");
                    i++;
                }
                continue;
            }

            // Preserved unit/currency symbols
            if (ch is '%' or '€' or '$' or '£')
            {
                tokens.Add(ch.ToString());
                i++;
                continue;
            }

            // Standalone sign (+/-) not acting as a hyphen between letters (e.g. "- 5" vs "living-room")
            if (ch is '+' or '-')
            {
                bool betweenLetters = i > 0 && i + 1 < len && char.IsLetter(text[i - 1]) && char.IsLetter(text[i + 1]);
                if (!betweenLetters)
                {
                    tokens.Add(ch.ToString());
                }
                i++;
                continue;
            }

            i++;
        }

        return tokens;
    }

    private static void ConsumeNumber(string text, ref int i, StringBuilder sb)
    {
        int len = text.Length;
        while (i < len)
        {
            char c = text[i];
            if (char.IsDigit(c))
            {
                sb.Append(c);
                i++;
            }
            else if ((c is '.' or ',') && i + 1 < len && char.IsDigit(text[i + 1]))
            {
                sb.Append(c);
                i++;
            }
            else
            {
                break;
            }
        }
    }

    private string Hash(string value) =>
        Convert.ToHexString(HMACSHA256.HashData(key, Encoding.UTF8.GetBytes(value)));

    public Dictionary<string, long> GetDecisionCounts()
    {
        lock (gate) return new Dictionary<string, long>(decisionCounts, StringComparer.Ordinal);
    }

    private void CountLocked(string keyName)
    {
        decisionCounts[keyName] = decisionCounts.TryGetValue(keyName, out var c) ? c + 1 : 1;
    }

    public void RecordPlayback(string? satellite, bool active)
    {
        if (string.IsNullOrWhiteSpace(satellite)) return;
        var now = clock.GetTimestamp();
        lock (gate)
        {
            PrunePlaybackLocked(now);
            if (active)
            {
                playbackBySatellite[satellite] = new PlaybackWindow(true, now, null);
            }
            else if (playbackBySatellite.TryGetValue(satellite, out var existing))
            {
                playbackBySatellite[satellite] = existing with { Active = false, FinishedAt = now };
            }
            else
            {
                playbackBySatellite[satellite] = new PlaybackWindow(false, now, now);
            }
        }
    }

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

        var entry = BuildEntry(conversationKey ?? "", tokens, clock.GetTimestamp(), requestId, satellite, sharedWakeId: null);
        lock (gate)
        {
            PruneListLocked(recentResponses, entry.Timestamp, TimeSpan.FromMilliseconds(DefaultEchoWindowMs));
            if (recentResponses.Count >= Capacity)
                recentResponses.RemoveAt(0);
            recentResponses.Add(entry);
        }
    }

    public VoiceDedupDecision TryCheckAndRecord(
        JsonObject? input,
        string conversationKey,
        int windowMilliseconds,
        Guid? requestId = null,
        string? satellite = null,
        VoiceWakeEvidence? evidence = null)
    {
        if (windowMilliseconds <= 0 || string.IsNullOrWhiteSpace(conversationKey))
        {
            lock (gate) CountLocked("admitted_disabled");
            return new VoiceDedupDecision(VoiceDedupAction.Admit, "disabled");
        }

        var raw = ExtractLastUserMessage(input);
        if (raw is null)
        {
            lock (gate) CountLocked("admitted_non_user_turn");
            return new VoiceDedupDecision(VoiceDedupAction.Admit, "non_user_turn");
        }

        var tokens = Tokenize(raw);
        if (tokens.Count == 0)
        {
            lock (gate) CountLocked("admitted_empty_tokens");
            return new VoiceDedupDecision(VoiceDedupAction.Admit, "empty_tokens");
        }

        var now = clock.GetTimestamp();
        var current = BuildEntry(conversationKey, tokens, now, requestId, satellite, evidence?.SharedWakeId);
        var window = TimeSpan.FromMilliseconds(windowMilliseconds);
        var echoWindow = TimeSpan.FromMilliseconds(Math.Max(windowMilliseconds, DefaultEchoWindowMs));
        var lang = ResolveLanguage(evidence?.Language, input, tokens);

        lock (gate)
        {
            PruneListLocked(recent, now, window);
            PruneListLocked(recentResponses, now, echoWindow);
            PruneClarifiedLocked(now, window);
            PrunePlaybackLocked(now);

            // Explicit conflict already detected by HA before chat dispatch.
            if (string.Equals(evidence?.ArbitrationDecision, "conflict", StringComparison.Ordinal))
            {
                Entry? prior = !string.IsNullOrEmpty(evidence?.SharedWakeId)
                    ? recent.LastOrDefault(e => string.Equals(e.SharedWakeId, evidence.SharedWakeId, StringComparison.Ordinal))
                    : null;
                double? priorElapsed = prior is not null
                    ? Math.Round(clock.GetElapsedTime(prior.Timestamp, now).TotalMilliseconds, 2)
                    : null;
                string reason = prior is not null ? "shared_wake_conflict_after_dispatch" : "shared_wake_conflict";
                CountLocked("clarification_" + reason);
                return new VoiceDedupDecision(
                    VoiceDedupAction.AskClarification,
                    reason,
                    prior?.RequestId,
                    priorElapsed,
                    ClarificationText(lang, conflictAfterDispatch: prior is not null, conflictPreDispatch: prior is null));
            }

            // Explicit repeat after a clarification gets a fresh decision so clarification cannot loop.
            if (clarifiedDigests.Remove(current.FullDigest))
            {
                bool hasConflictingSharedWake = !string.IsNullOrEmpty(evidence?.SharedWakeId) &&
                    recent.Any(e => string.Equals(e.SharedWakeId, evidence.SharedWakeId, StringComparison.Ordinal));
                if (!hasConflictingSharedWake)
                {
                    AddRecentLocked(current);
                    CountLocked("admitted_clarification_repeat");
                    return new VoiceDedupDecision(VoiceDedupAction.Admit, "clarification_repeat_admitted");
                }
            }

            // Playback echo suppression requires correlated playback AND a matching utterance.
            // Generated text alone is never sufficient; changed follow-ups / interruptions are preserved.
            if (tokens.Count >= MinEchoTokens)
            {
                for (int i = recentResponses.Count - 1; i >= 0; i--)
                {
                    var resp = recentResponses[i];
                    bool correlated = (evidence?.HasCorrelatedPlayback ?? false) || IsPlaybackCorrelatedLocked(resp.Satellite, now);
                    if (!correlated) continue;
                    if (!MatchEcho(resp, current)) continue;
                    var elapsedMs = Math.Round(clock.GetElapsedTime(resp.Timestamp, now).TotalMilliseconds, 2);
                    CountLocked("suppressed_tts_echo");
                    return new VoiceDedupDecision(VoiceDedupAction.SuppressDuplicate, "tts_echo", resp.RequestId, elapsedMs);
                }
            }

            // Compare against recent user turns in the active window.
            for (int i = recent.Count - 1; i >= 0; i--)
            {
                var entry = recent[i];
                if (string.Equals(entry.ConversationKey, conversationKey, StringComparison.Ordinal))
                    continue;
                if (satellite != null && string.Equals(satellite, entry.Satellite, StringComparison.Ordinal))
                    continue;

                bool hasBothWakes = !string.IsNullOrEmpty(evidence?.SharedWakeId) && !string.IsNullOrEmpty(entry.SharedWakeId);
                bool sameSharedWake = hasBothWakes && string.Equals(evidence!.SharedWakeId, entry.SharedWakeId, StringComparison.Ordinal);
                bool distinctConfirmedWakes = hasBothWakes && !sameSharedWake;

                // Separate confirmed wakes are always admitted even with identical words.
                if (distinctConfirmedWakes) continue;

                var comparison = CompareOrdered(entry, current);
                var elapsedMs = Math.Round(clock.GetElapsedTime(entry.Timestamp, now).TotalMilliseconds, 2);

                if (sameSharedWake)
                {
                    if (comparison == ComparisonKind.Exact)
                    {
                        CountLocked("suppressed_shared_wake_exact");
                        return new VoiceDedupDecision(VoiceDedupAction.SuppressDuplicate, "shared_wake_exact", entry.RequestId, elapsedMs);
                    }
                    if (comparison == ComparisonKind.HarmlessClippedSuffix)
                    {
                        CountLocked("suppressed_shared_wake_clipped");
                        return new VoiceDedupDecision(VoiceDedupAction.SuppressDuplicate, "shared_wake_clipped", entry.RequestId, elapsedMs);
                    }

                    // One confirmed wake with conflicting final commands after the winner started dispatch:
                    // retain the winner's outcome, block the second action, and report uncertainty.
                    CountLocked("clarification_shared_wake_conflict_after_dispatch");
                    return new VoiceDedupDecision(
                        VoiceDedupAction.AskClarification,
                        "shared_wake_conflict_after_dispatch",
                        entry.RequestId,
                        elapsedMs,
                        ClarificationText(lang, conflictAfterDispatch: true, conflictPreDispatch: false));
                }

                // No reliable shared-wake link (including older clients):
                // Admit distinct complete commands. Ask before repeating an exact copy or clipped fragment.
                if (comparison == ComparisonKind.Distinct) continue;

                string reason = comparison == ComparisonKind.Exact
                    ? "missing_wake_evidence_exact"
                    : "missing_wake_evidence_clipped";
                RecordClarifiedLocked(current.FullDigest, now);
                if (comparison == ComparisonKind.HarmlessClippedSuffix)
                    RecordClarifiedLocked(entry.FullDigest, now);
                CountLocked("clarification_" + reason);
                return new VoiceDedupDecision(
                    VoiceDedupAction.AskClarification,
                    reason,
                    entry.RequestId,
                    elapsedMs,
                    ClarificationText(lang, conflictAfterDispatch: false, conflictPreDispatch: false));
            }

            // Confirmed shared-wake loser whose winner was handled before chat (e.g. native Assist).
            if (!string.IsNullOrEmpty(evidence?.SharedWakeId) &&
                string.Equals(evidence.ArbitrationDecision, "loser", StringComparison.Ordinal))
            {
                CountLocked("suppressed_shared_wake_loser");
                return new VoiceDedupDecision(VoiceDedupAction.SuppressDuplicate, "shared_wake_loser");
            }

            AddRecentLocked(current);
            CountLocked("admitted");
            return new VoiceDedupDecision(VoiceDedupAction.Admit, "admitted");
        }
    }

    private Entry BuildEntry(string conversationKey, List<string> tokens, long now, Guid? requestId, string? satellite, string? sharedWakeId)
    {
        var fullDigest = Hash("u:" + string.Join('\x1f', tokens));
        var ordered = new string[tokens.Count];
        var negFlags = new bool[tokens.Count];
        var tokenSet = new HashSet<string>(StringComparer.Ordinal);
        bool hasNegation = false;
        for (int i = 0; i < tokens.Count; i++)
        {
            var d = Hash("t:" + tokens[i]);
            ordered[i] = d;
            tokenSet.Add(d);
            if (NegationTokens.Contains(tokens[i]))
            {
                negFlags[i] = true;
                hasNegation = true;
            }
        }
        var bigrams = BuildBigrams(tokens);
        return new Entry(conversationKey, fullDigest, ordered, negFlags, tokenSet, bigrams, now, requestId, satellite, sharedWakeId, hasNegation);
    }

    private HashSet<string> BuildBigrams(List<string> tokens)
    {
        var bigrams = new HashSet<string>(StringComparer.Ordinal);
        for (int i = 0; i + 1 < tokens.Count; i++)
            bigrams.Add(Hash("b:" + tokens[i] + "\x1f" + tokens[i + 1]));
        return bigrams;
    }

    private static ComparisonKind CompareOrdered(Entry a, Entry b)
    {
        if (string.Equals(a.FullDigest, b.FullDigest, StringComparison.Ordinal))
            return ComparisonKind.Exact;

        if (IsHarmlessOrderedSuffix(a.OrderedTokenDigests, a.NegationFlags, b.OrderedTokenDigests, b.NegationFlags))
            return ComparisonKind.HarmlessClippedSuffix;

        return ComparisonKind.Distinct;
    }

    // A clipped copy must be an ordered suffix of at least 2 tokens whose omitted prefix
    // contains no negation token. Never discard actions, targets, negations, or values as filler.
    private static bool IsHarmlessOrderedSuffix(
        string[] aTokens, bool[] aNeg,
        string[] bTokens, bool[] bNeg)
    {
        if (aTokens.Length == bTokens.Length) return false;
        string[] shorter, longer;
        bool[] longerNeg;
        if (aTokens.Length < bTokens.Length)
        {
            shorter = aTokens;
            longer = bTokens;
            longerNeg = bNeg;
        }
        else
        {
            shorter = bTokens;
            longer = aTokens;
            longerNeg = aNeg;
        }

        if (shorter.Length < 2) return false;
        int offset = longer.Length - shorter.Length;

        for (int i = 0; i < offset; i++)
        {
            if (longerNeg[i]) return false;
        }
        for (int i = 0; i < shorter.Length; i++)
        {
            if (!string.Equals(longer[offset + i], shorter[i], StringComparison.Ordinal))
                return false;
        }
        return true;
    }

    private static bool MatchEcho(Entry resp, Entry candidate)
    {
        if (string.Equals(resp.FullDigest, candidate.FullDigest, StringComparison.Ordinal))
            return true;

        // Ordered suffix match on a spoken reply (at least MinEchoTokens, no negation prefix).
        if (Math.Min(resp.OrderedTokenDigests.Length, candidate.OrderedTokenDigests.Length) >= MinEchoTokens &&
            IsHarmlessOrderedSuffix(resp.OrderedTokenDigests, resp.NegationFlags, candidate.OrderedTokenDigests, candidate.NegationFlags))
            return true;

        // Tolerate 1-2 ASR glitches in a longer cross-satellite TTS echo while preserving changed
        // follow-ups and negation/polarity changes.
        if (resp.HasNegation != candidate.HasNegation) return false;
        int shorter = Math.Min(candidate.TokenDigestSet.Count, resp.TokenDigestSet.Count);
        if (shorter < 6 || candidate.BigramDigests.Count < 5 || resp.BigramDigests.Count < 5) return false;
        int uniInter = candidate.TokenDigestSet.Count(resp.TokenDigestSet.Contains);
        if (uniInter < 6 || (double)uniInter / shorter < 0.70) return false;
        int biInter = candidate.BigramDigests.Count(resp.BigramDigests.Contains);
        int longerBi = Math.Max(candidate.BigramDigests.Count, resp.BigramDigests.Count);
        return (double)biInter / longerBi >= 0.40;
    }

    private bool IsPlaybackCorrelatedLocked(string? responseSatellite, long now)
    {
        if (string.IsNullOrEmpty(responseSatellite)) return false;
        if (!playbackBySatellite.TryGetValue(responseSatellite, out var window)) return false;
        if (window.Active)
            return clock.GetElapsedTime(window.StartedAt, now).TotalMilliseconds <= MaxActivePlaybackMs;
        if (window.FinishedAt is long finished)
            return clock.GetElapsedTime(finished, now).TotalMilliseconds <= PostPlaybackTailMs;
        return false;
    }

    private void AddRecentLocked(Entry entry)
    {
        if (recent.Count >= Capacity)
            recent.RemoveAt(0);
        recent.Add(entry);
    }

    private void RecordClarifiedLocked(string digest, long now)
    {
        if (clarifiedDigests.Count >= Capacity && !clarifiedDigests.ContainsKey(digest))
        {
            var oldest = clarifiedDigests.MinBy(kv => kv.Value).Key;
            if (oldest is not null) clarifiedDigests.Remove(oldest);
        }
        clarifiedDigests[digest] = now;
    }

    private void PruneListLocked(List<Entry> list, long now, TimeSpan window)
    {
        int removeCount = 0;
        while (removeCount < list.Count && clock.GetElapsedTime(list[removeCount].Timestamp, now) > window)
            removeCount++;
        if (removeCount > 0)
            list.RemoveRange(0, removeCount);
    }

    private void PruneClarifiedLocked(long now, TimeSpan window)
    {
        if (clarifiedDigests.Count == 0) return;
        var expired = clarifiedDigests
            .Where(kv => clock.GetElapsedTime(kv.Value, now) > window)
            .Select(kv => kv.Key)
            .ToArray();
        foreach (var k in expired) clarifiedDigests.Remove(k);
    }

    private void PrunePlaybackLocked(long now)
    {
        if (playbackBySatellite.Count == 0) return;
        var expired = playbackBySatellite
            .Where(kv => kv.Value.Active
                ? clock.GetElapsedTime(kv.Value.StartedAt, now).TotalMilliseconds > MaxActivePlaybackMs
                : kv.Value.FinishedAt is long fin && clock.GetElapsedTime(fin, now).TotalMilliseconds > PostPlaybackTailMs)
            .Select(kv => kv.Key)
            .ToArray();
        foreach (var k in expired) playbackBySatellite.Remove(k);
    }

    private static string ResolveLanguage(string? explicitLanguage, JsonObject? input, List<string> tokens)
    {
        if (!string.IsNullOrWhiteSpace(explicitLanguage))
            return explicitLanguage.Trim().StartsWith("de", StringComparison.OrdinalIgnoreCase) ? "de" : "en";

        if (input?["messages"] is JsonArray messages)
        {
            foreach (var item in messages)
            {
                if (item is not JsonObject msg || msg["role"]?.ToString() != "system") continue;
                if (msg["content"] is not JsonValue cv || !cv.TryGetValue<string>(out var sys)) continue;
                if (sys.Contains("Antworte auf Deutsch", StringComparison.OrdinalIgnoreCase) ||
                    sys.Contains("niemals „Sie“", StringComparison.OrdinalIgnoreCase))
                    return "de";
            }
        }

        foreach (var tok in tokens)
        {
            if (GermanHintTokens.Contains(tok) || tok.IndexOfAny(['ä', 'ö', 'ü', 'ß']) >= 0)
                return "de";
        }
        return "en";
    }

    private static string ClarificationText(string lang, bool conflictAfterDispatch, bool conflictPreDispatch)
    {
        if (lang == "de")
        {
            if (conflictAfterDispatch)
                return "Ich habe widersprüchliche Befehle von zwei Mikrofonen gehört und die zweite Aktion nicht ausgeführt. Bitte wiederhole kurz, was ich tun soll.";
            if (conflictPreDispatch)
                return "Ich habe widersprüchliche Befehle von zwei Mikrofonen gehört und nichts ausgeführt. Bitte wiederhole kurz, was ich tun soll.";
            return "Ich habe diesen Befehl gerade zweimal kurz hintereinander gehört. Bitte wiederhole ihn kurz, wenn ich ihn noch einmal ausführen soll.";
        }

        if (conflictAfterDispatch)
            return "I heard conflicting commands from two microphones, so I did not run the second action. Please repeat what you want me to do.";
        if (conflictPreDispatch)
            return "I heard conflicting commands from two microphones, so I did not act on either. Please repeat what you want me to do.";
        return "I heard that command twice right away. Please repeat it if you want me to run it again.";
    }
}
