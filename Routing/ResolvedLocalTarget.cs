namespace LocalFirstAiGateway.Routing;

// Immutable local target captured at request admission. Digest and residency epoch
// remain null until verified from /api/ps; updating evidence never silently changes
// the selected canonical model, profile, or configuration revision.
public sealed record ResolvedLocalTarget(
    string Profile,
    string CanonicalModel,
    string? Digest,
    int? EffectiveContext,
    string ContextSource,
    long ConfigRevision,
    Guid? ResidencyEpoch,
    bool AuthoritativeContext = false)
{
    public bool IsPoolBacked => string.IsNullOrEmpty(CanonicalModel);

    public ResolvedLocalTarget WithContext(ContextSelection selection) => this with
    {
        EffectiveContext = selection.Effective,
        ContextSource = selection.Source
    };

    public ResolvedLocalTarget WithResidency(string? digest, Guid? residencyEpoch) => this with
    {
        Digest = string.IsNullOrWhiteSpace(digest) ? Digest : digest,
        ResidencyEpoch = residencyEpoch ?? ResidencyEpoch
    };
}
