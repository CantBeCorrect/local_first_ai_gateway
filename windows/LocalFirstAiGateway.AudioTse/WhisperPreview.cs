using System.Collections.Concurrent;

namespace LocalFirstAiGateway.AudioTse;

// A previously decoded prefix is useful only if all remaining samples are quiet.
// This is an additional guard after the gateway's VAD and end-of-turn checks.
internal sealed record WhisperPreview(Guid Id, string Session, string Language, string Model,
    float[] Samples, string Text, long Created)
{
    internal const long MaxAgeMs = 5000;
    internal const int MaxTrailingSamples = 16_000; // 1.0 s at 16 kHz (silence + Smart Turn + VoxLock flush tail)
    private const int FrameSamples = 320; // 20 ms at 16 kHz
    private const float MaxTrailingFrameRms = 0.008f; // ~-42 dBFS (matches Silero min speech RMS floor)
    private const float MaxTrailingPeak = 0.03f; // ~-30 dBFS (rejects speech plosives, tolerates room floor & STFT flush tail)

    internal bool Covers(Guid id, string session, string language, string model, ReadOnlySpan<float> final)
        => EvaluateCoverage(id, session, language, model, final).Covered;

    internal (bool Covered, string Reason) EvaluateCoverage(
        Guid id, string session, string language, string model, ReadOnlySpan<float> final, long? nowTick = null)
    {
        if (id != Id || session != Session || language != Language || model != Model)
            return (false, "meta_mismatch");
        if ((nowTick ?? Environment.TickCount64) - Created > MaxAgeMs)
            return (false, "expired");
        if (string.IsNullOrWhiteSpace(Text) || Samples.Length == 0)
            return (false, "empty");
        if (!final.StartsWith(Samples))
            return (false, "prefix_mismatch");

        var tail = final[Samples.Length..];
        if (tail.Length > MaxTrailingSamples)
            return (false, "tail_too_long");

        int offset = 0;
        while (offset < tail.Length)
        {
            int count = Math.Min(FrameSamples, tail.Length - offset);
            double sumSq = 0;
            for (int i = 0; i < count; i++)
            {
                float sample = tail[offset + i];
                if (!float.IsFinite(sample))
                    return (false, "non_finite");
                if (MathF.Abs(sample) > MaxTrailingPeak)
                    return (false, "tail_peak");
                sumSq += sample * sample;
            }
            if (count >= 64 && Math.Sqrt(sumSq / count) > MaxTrailingFrameRms)
                return (false, "tail_rms");
            offset += count;
        }
        return (true, "ok");
    }
}

internal sealed class WhisperPreviewCache
{
    private const int MaxEntries = 16;
    private readonly ConcurrentDictionary<Guid, WhisperPreview> byId = new();

    internal void Store(WhisperPreview preview, long? nowTick = null)
    {
        long now = nowTick ?? Environment.TickCount64;
        PruneExpired(now);
        if (!string.IsNullOrEmpty(preview.Session))
        {
            foreach (var kv in byId)
            {
                if (kv.Key != preview.Id && string.Equals(kv.Value.Session, preview.Session, StringComparison.Ordinal))
                    byId.TryRemove(kv.Key, out _);
            }
        }
        while (byId.Count >= MaxEntries)
        {
            var oldest = byId.OrderBy(kv => kv.Value.Created).FirstOrDefault();
            if (oldest.Key == Guid.Empty || !byId.TryRemove(oldest.Key, out _)) break;
        }
        byId[preview.Id] = preview;
    }

    internal bool TryTake(Guid id, out WhisperPreview? preview) => byId.TryRemove(id, out preview);

    internal void PruneExpired(long nowTick)
    {
        foreach (var kv in byId)
        {
            if (nowTick - kv.Value.Created > WhisperPreview.MaxAgeMs)
                byId.TryRemove(kv.Key, out _);
        }
    }

    internal void Clear() => byId.Clear();
}
