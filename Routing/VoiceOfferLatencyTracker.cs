using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

/// <summary>Volatile, bounded voice usable-offer estimator keyed by profile, resolved
/// model/context, digest, and residency epoch. Never learns from reasoning-only or
/// unvalidated partial tool output, and never turns a zero floor into a positive wait.</summary>
public sealed class VoiceOfferLatencyTracker(TimeProvider? timeProvider = null)
{
    private readonly TimeProvider clock = timeProvider ?? TimeProvider.System;
    private readonly object gate = new();

    public sealed record Key(
        string Profile,
        string Model,
        int Context,
        string Digest,
        Guid ResidencyEpoch,
        int SizeBucket,
        bool Tools,
        bool Structured,
        bool Thinking,
        bool Continuation, bool ToolResult = false);

    private sealed record Sample(DateTimeOffset At, double Milliseconds);
    private readonly Dictionary<Key, Queue<Sample>> buckets = new();

    public static Key? For(
        string? profile,
        string? canonicalModel,
        string? digest,
        int? effectiveContext,
        Guid? residencyEpoch,
        int bytes,
        JsonObject input,
        bool continuation)
    {
        if (string.IsNullOrEmpty(profile) || string.IsNullOrEmpty(canonicalModel) ||
            residencyEpoch is not Guid epoch || epoch == Guid.Empty || bytes <= 0)
            return null;
        int context = effectiveContext is int n && n > 0 ? n : 0;
        int bucket = 1;
        while (bucket < bytes && bucket < 1 << 29) bucket *= 2;
        return new Key(
            profile,
            canonicalModel,
            context,
            digest ?? "",
            epoch,
            bucket,
            input["tools"] is JsonArray { Count: > 0 },
            input["format"] is not null || input["response_format"] is not null,
            input["think"]?.ToString() != "false",
            continuation,
            IsToolFollowup(input));
    }

    public static Key? For(
        LocalExecutionTarget? target,
        int bytes,
        JsonObject input,
        bool continuation) =>
        target is null
            ? null
            : For(target.Profile, target.CanonicalModel, target.Digest, target.EffectiveContext, target.ResidencyEpoch, bytes, input, continuation);

    // A tool response and a new spoken follow-up can have the same size, tools
    // and affinity but very different offer times. Keep their warm samples apart.
    public static bool IsToolFollowup(JsonObject input) =>
        input["messages"] is JsonArray { Count: > 0 } messages &&
        messages[^1] is JsonObject last &&
        string.Equals(last["role"]?.ToString(), "tool", StringComparison.OrdinalIgnoreCase);

    public void Clear()
    {
        lock (gate) buckets.Clear();
    }

    public void InvalidateModel(string? model)
    {
        if (string.IsNullOrWhiteSpace(model)) return;
        lock (gate)
        {
            foreach (var key in buckets.Keys.Where(k => string.Equals(k.Model, model, StringComparison.OrdinalIgnoreCase)).ToArray())
                buckets.Remove(key);
        }
    }

    public void Observe(Key? key, double? usableOfferSeconds, double? loadSeconds, bool warmBeforeDispatch)
    {
        if (key is null || !warmBeforeDispatch || usableOfferSeconds is not double s || !double.IsFinite(s) || s <= 0 || s > 60)
            return;
        if (loadSeconds is double load && (!double.IsFinite(load) || load < 0 || load > 0.5))
            return;
        lock (gate)
        {
            if (!buckets.TryGetValue(key, out var samples))
            {
                if (buckets.Count >= 128)
                    buckets.Remove(buckets.MinBy(p => p.Value.Last().At).Key);
                buckets[key] = samples = new();
            }
            samples.Enqueue(new Sample(clock.GetUtcNow(), s * 1000));
            while (samples.Count > 24) samples.Dequeue();
        }
    }

    public (int Milliseconds, int Samples) Budget(Key? key, int baseline, int maximum)
    {
        if (key is null || baseline <= 0) return (baseline, 0);
        lock (gate)
        {
            if (!buckets.TryGetValue(key, out var samples)) return (baseline, 0);
            var cutoff = clock.GetUtcNow().AddMinutes(-30);
            var data = samples.Where(s => s.At >= cutoff).Select(s => s.Milliseconds).Order().ToArray();
            if (data.Length < 3) return (baseline, data.Length);
            var p90 = data[(int)Math.Ceiling(data.Length * 0.9) - 1];
            return (Math.Clamp((int)Math.Ceiling(p90 * 1.3 + 250), baseline, Math.Max(baseline, maximum)), data.Length);
        }
    }
}
