// Shared by the Windows service and the cross-platform power regression tests.
// A paired resume notification is advisory only; this does not establish wake ownership
// or override session-lock checks, permanent revocation, or critical resume handling.
internal static class ResumeEventPolicy
{
    internal const double PairWindowSeconds = 5;
    internal const double GraceSeconds = 5;

    internal static bool IsPairedAdvisory(bool automaticResumeObserved, double transitionAgeSeconds) =>
        automaticResumeObserved && double.IsFinite(transitionAgeSeconds) &&
        transitionAgeSeconds >= 0 && transitionAgeSeconds <= PairWindowSeconds;

    internal static string? GraceReason(double transitionAgeSeconds, double? advisoryAtSeconds)
    {
        if (advisoryAtSeconds is double advisory && transitionAgeSeconds < advisory + GraceSeconds)
            return "resume_advisory_grace";
        return transitionAgeSeconds < GraceSeconds ? "resume_grace" : null;
    }
}
