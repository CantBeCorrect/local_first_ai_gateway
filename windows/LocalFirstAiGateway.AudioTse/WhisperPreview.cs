using System.Collections.Concurrent;

namespace LocalFirstAiGateway.AudioTse;

internal readonly record struct PreviewCoverageResult(bool Covered, string Reason, float MaxPeak, float MaxRms);

// A previously decoded prefix is useful only if all remaining samples are quiet.
// This is an additional guard after the gateway's VAD and end-of-turn checks.
internal sealed record WhisperPreview(Guid Id, string Session, string Language, string Model,
    float[] Samples, string Text, long Created)
{
    internal const long MaxAgeMs = 5000;
    internal const int MaxTrailingSamples = 16_000; // 1.0 s at 16 kHz (silence + Smart Turn + VoxLock flush tail)
    private const int FrameSamples = 320; // 20 ms at 16 kHz
    private const int VoxLockFlushTailSamples = 512; // 32 ms STFT overlap-add reflect-pad flush boundary
    private const float MaxTrailingFrameRms = 0.020f; // ~-34 dBFS (rejects speech frames, tolerates room floor & post-consonant decay)
    private const float MaxTrailingPeak = 0.10f; // ~-20 dBFS (rejects loud speech plosives, tolerates room clicks & breath transients)

    internal bool Covers(Guid id, string session, string language, string model, ReadOnlySpan<float> final)
        => EvaluateCoverage(id, session, language, model, final).Covered;

    internal PreviewCoverageResult EvaluateCoverage(
        Guid id, string session, string language, string model, ReadOnlySpan<float> final, long? nowTick = null)
    {
        if (id != Id || session != Session || language != Language || model != Model)
            return new(false, "meta_mismatch", 0f, 0f);
        if ((nowTick ?? Environment.TickCount64) - Created > MaxAgeMs)
            return new(false, "expired", 0f, 0f);
        if (string.IsNullOrWhiteSpace(Text) || Samples.Length == 0)
            return new(false, "empty", 0f, 0f);
        if (!final.StartsWith(Samples))
            return new(false, "prefix_mismatch", 0f, 0f);

        var tail = final[Samples.Length..];
        if (tail.Length > MaxTrailingSamples)
            return new(false, "tail_too_long", 0f, 0f);

        int peakCheckEnd = tail.Length > VoxLockFlushTailSamples * 2
            ? tail.Length - VoxLockFlushTailSamples
            : tail.Length;
        float maxPeak = 0f;
        float maxRms = 0f;
        string? failReason = null;

        int offset = 0;
        while (offset < tail.Length)
        {
            int count = Math.Min(FrameSamples, tail.Length - offset);
            double sumSq = 0;
            int checkedCount = 0;
            for (int i = 0; i < count; i++)
            {
                int idx = offset + i;
                float sample = tail[idx];
                if (!float.IsFinite(sample))
                    return new(false, "non_finite", maxPeak, maxRms);
                float abs = MathF.Abs(sample);
                if (abs > maxPeak) maxPeak = abs;
                if (idx < peakCheckEnd)
                {
                    if (abs > MaxTrailingPeak && failReason is null)
                        failReason = "tail_peak";
                    sumSq += sample * sample;
                    checkedCount++;
                }
            }
            if (checkedCount >= 64)
            {
                float rms = (float)Math.Sqrt(sumSq / checkedCount);
                if (rms > maxRms) maxRms = rms;
                if (rms > MaxTrailingFrameRms && failReason is null)
                    failReason = "tail_rms";
            }
            offset += count;
        }
        return failReason is null
            ? new(true, "ok", maxPeak, maxRms)
            : new(false, failReason, maxPeak, maxRms);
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

    internal bool TryTake(Guid id, string? session, out WhisperPreview? preview)
    {
        if (byId.TryRemove(id, out preview)) return true;
        if (string.IsNullOrEmpty(session)) return false;
        var match = byId
            .Where(kv => string.Equals(kv.Value.Session, session, StringComparison.Ordinal))
            .OrderByDescending(kv => kv.Value.Created)
            .FirstOrDefault();
        if (match.Key != Guid.Empty && byId.TryRemove(match.Key, out preview)) return true;
        preview = null;
        return false;
    }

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
