using Microsoft.AspNetCore.Http;
using System.Security.Cryptography;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

public static class ConversationPrivacy
{
    public const string HeaderName = "X-Gateway-Privacy";
    public const string ScopeHeaderName = "X-Gateway-Privacy-Scope";
    public const string LocalOnlyHeaderValue = "local-only";
    public const string ZeroLogHeaderValue = "zero-log";
    public const string TaintKey = "_gateway_privacy";
    public const string TaintValue = "local_only";

    public static bool TryParsePrivacyHeader(IHeaderDictionary headers, out bool localOnly, out bool zeroLog)
    {
        localOnly = false;
        zeroLog = false;
        if (!headers.TryGetValue(HeaderName, out var values)) return true;
        if (values.Count != 1) return false;
        var raw = values.ToString();
        if (raw == LocalOnlyHeaderValue)
        {
            localOnly = true;
            return true;
        }
        if (raw == ZeroLogHeaderValue)
        {
            localOnly = true;
            zeroLog = true;
            return true;
        }
        return false;
    }

    public static bool IsZeroLog(IHeaderDictionary headers)
        => TryParsePrivacyHeader(headers, out _, out var zeroLog) && zeroLog;

    private static readonly JsonSerializerOptions CanonicalJsonOptions = new()
    {
        WriteIndented = false,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    public static bool HasLocalOnlyTaint(JsonObject? input)
    {
        if (input?["messages"] is not JsonArray messages) return false;
        foreach (var item in messages)
        {
            if (item is not JsonObject msg) continue;
            if (!TryGetString(msg["role"], out var role) || role != "tool") continue;
            JsonObject? payload = msg["content"] as JsonObject;
            if (payload is null && TryGetString(msg["content"], out var text) && !string.IsNullOrWhiteSpace(text))
            {
                try { payload = JsonNode.Parse(text) as JsonObject; }
                catch (Exception ex) when (ex is JsonException or InvalidOperationException or ArgumentException) { }
            }
            if (payload is null) continue;
            if (IsTaintMarker(payload)) return true;
            if (payload["data"] is JsonObject data && IsTaintMarker(data)) return true;
        }
        return false;
    }

    public static string ToolCallFingerprint(string name, JsonNode? arguments)
    {
        JsonObject? rawObj = arguments as JsonObject;
        if (rawObj is null && TryGetString(arguments, out var encoded))
        {
            var trimmed = encoded.Trim();
            if (trimmed.Length > 0)
            {
                try { rawObj = JsonNode.Parse(trimmed) as JsonObject; }
                catch (Exception ex) when (ex is JsonException or InvalidOperationException or ArgumentException) { }
            }
        }

        var clean = new JsonObject();
        if (rawObj is not null)
        {
            foreach (var pair in rawObj)
            {
                if (pair.Value is null) continue;
                var val = pair.Value;
                if (TryGetString(val, out var strVal))
                {
                    if (strVal.Length == 0) continue;
                    if ((strVal.StartsWith('{') && strVal.EndsWith('}')) ||
                        (strVal.StartsWith('[') && strVal.EndsWith(']')))
                    {
                        try
                        {
                            var parsed = JsonNode.Parse(strVal);
                            if (parsed is JsonObject or JsonArray) val = parsed;
                        }
                        catch (Exception ex) when (ex is JsonException or InvalidOperationException or ArgumentException) { }
                    }
                }
                clean[pair.Key] = val.DeepClone();
            }
        }

        var canonical = Canonicalize(clean, 0);
        var canonicalJson = canonical.ToJsonString(CanonicalJsonOptions);
        var hash = SHA256.HashData(Encoding.UTF8.GetBytes($"{name}\n{canonicalJson}"));
        return Convert.ToHexString(hash).ToLowerInvariant();
    }

    public static IReadOnlyList<string> ExtractToolCallFingerprints(JsonObject? assistant)
        => ExtractToolCallFingerprintsFromArray(assistant?["tool_calls"] as JsonArray);

    public static IReadOnlyList<string> ExtractToolCallFingerprintsFromArray(JsonArray? calls)
    {
        if (calls is null || calls.Count == 0) return [];
        var fps = new List<string>(calls.Count);
        foreach (var item in calls)
        {
            if (item is not JsonObject call || call["function"] is not JsonObject fn) continue;
            if (!TryGetString(fn["name"], out var name) || string.IsNullOrEmpty(name)) continue;
            try
            {
                fps.Add(ToolCallFingerprint(name, fn["arguments"]));
            }
            catch (Exception ex) when (ex is JsonException or InvalidOperationException or ArgumentException) { }
        }
        return fps;
    }

    private static bool IsTaintMarker(JsonObject obj)
        => TryGetString(obj[TaintKey], out var val) && val == TaintValue;

    private static bool TryGetString(JsonNode? node, out string value)
    {
        if (node is JsonValue v && v.TryGetValue<string>(out var s) && s is not null)
        {
            value = s;
            return true;
        }
        value = "";
        return false;
    }

    private static JsonNode Canonicalize(JsonNode? node, int depth)
    {
        if (depth > 32) throw new InvalidOperationException("Tool arguments too deep.");
        if (node is JsonObject obj)
        {
            var sorted = new JsonObject();
            foreach (var pair in obj.OrderBy(p => p.Key, StringComparer.Ordinal))
                sorted[pair.Key] = pair.Value is null ? null : Canonicalize(pair.Value, depth + 1);
            return sorted;
        }
        if (node is JsonArray array)
            return new JsonArray(array.Select(item => item is null ? null : Canonicalize(item, depth + 1)).ToArray());
        if (node is JsonValue v)
        {
            if (v.TryGetValue<bool>(out var b)) return JsonValue.Create(b);
            if (v.TryGetValue<long>(out var l)) return JsonValue.Create(l);
            if (v.TryGetValue<double>(out var d))
            {
                if (double.IsFinite(d) && d == Math.Truncate(d) && d >= -9223372036854775808.0 && d < 9223372036854775808.0)
                    return JsonValue.Create((long)d);
                return JsonValue.Create(d);
            }
        }
        return node?.DeepClone() ?? JsonValue.Create<string?>(null)!;
    }
}

public sealed class ToolCallRouteLedger(TimeProvider? clock = null)
{
    private const int MaxEntries = 512;
    private static readonly TimeSpan Ttl = TimeSpan.FromSeconds(60);

    private sealed class Entry
    {
        public int LocalCount;
        public bool CloudPoisoned;
        public DateTimeOffset Expires;
    }

    private readonly TimeProvider time = clock ?? TimeProvider.System;
    private readonly object gate = new();
    private readonly Dictionary<string, Entry> entries = new(StringComparer.Ordinal);

    public void Record(string route, string fingerprint)
    {
        if (!IsValidFingerprint(fingerprint)) return;
        var fp = fingerprint.ToLowerInvariant();
        var now = time.GetUtcNow();
        lock (gate)
        {
            Prune(now);
            if (!entries.TryGetValue(fp, out var entry))
            {
                if (entries.Count >= MaxEntries)
                    entries.Remove(entries.MinBy(p => p.Value.Expires).Key);
                entry = new Entry();
                entries[fp] = entry;
            }
            entry.Expires = now + Ttl;
            if (string.Equals(route, "cloud", StringComparison.OrdinalIgnoreCase))
            {
                entry.CloudPoisoned = true;
                entry.LocalCount = 0;
            }
            else if (string.Equals(route, "local", StringComparison.OrdinalIgnoreCase) && !entry.CloudPoisoned)
            {
                entry.LocalCount++;
            }
        }
    }

    public void RecordFromAssistant(string route, JsonObject? assistant)
    {
        foreach (var fp in ConversationPrivacy.ExtractToolCallFingerprints(assistant))
            Record(route, fp);
    }

    public void RecordFromToolCalls(string route, JsonArray? calls)
    {
        foreach (var fp in ConversationPrivacy.ExtractToolCallFingerprintsFromArray(calls))
            Record(route, fp);
    }

    public string VerifyAndConsume(string? fingerprint)
    {
        if (string.IsNullOrWhiteSpace(fingerprint)) return "unknown";
        var normalized = fingerprint.Trim().ToLowerInvariant();
        if (!IsValidFingerprint(normalized)) return "unknown";
        var now = time.GetUtcNow();
        lock (gate)
        {
            Prune(now);
            if (!entries.TryGetValue(normalized, out var entry)) return "unknown";
            if (entry.CloudPoisoned) return "cloud";
            if (entry.LocalCount > 0)
            {
                entry.LocalCount--;
                if (entry.LocalCount == 0) entries.Remove(normalized);
                return "local";
            }
            entries.Remove(normalized);
            return "unknown";
        }
    }

    public void Clear()
    {
        lock (gate) entries.Clear();
    }

    public static bool IsValidFingerprint(string? fingerprint)
        => fingerprint is { Length: 64 } s && s.All(static c => (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'));

    private void Prune(DateTimeOffset now)
    {
        foreach (var key in entries.Where(p => p.Value.Expires <= now).Select(p => p.Key).ToArray())
            entries.Remove(key);
    }
}
