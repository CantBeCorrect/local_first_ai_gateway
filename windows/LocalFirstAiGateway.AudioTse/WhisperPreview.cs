namespace LocalFirstAiGateway.AudioTse;

// A previously decoded prefix is useful only if all remaining samples are quiet.
// This is an additional guard after the gateway's VAD and end-of-turn checks.
internal sealed record WhisperPreview(Guid Id, string Session, string Language, string Model,
    float[] Samples, string Text, long Created)
{
    internal bool Covers(Guid id, string session, string language, string model, ReadOnlySpan<float> final)
    {
        if (id != Id || session != Session || language != Language || model != Model ||
            Environment.TickCount64 - Created > 5000 || string.IsNullOrWhiteSpace(Text) ||
            Samples.Length == 0 || !final.StartsWith(Samples)) return false;
        foreach (float sample in final[Samples.Length..])
            if (!float.IsFinite(sample) || Math.Abs(sample) > 0.001f) return false;
        return true;
    }
}
