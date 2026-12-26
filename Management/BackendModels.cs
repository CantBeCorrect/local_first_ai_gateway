using LocalFirstAiGateway.Scheduling;

namespace LocalFirstAiGateway.Management;

// The active selection lives in RuntimeSettings as before. Keep only the other
// backend's model-specific state alongside it, in the same encrypted commit.
public sealed record BackendModels(bool Native, string DefaultModel, string ColdLoadPlans,
    Dictionary<string, BackendModels.Selection> Profiles)
{
    public sealed record Selection(string Model, string Pool);

    public static BackendModels Capture(RuntimeSettings settings) => new(
        settings.NativeLlamaEnabled, settings.LocalModel, settings.LocalPoolColdLoadPlans,
        settings.Profiles.ToDictionary(p => p.Key, p => new Selection(p.Value.LocalModelOverride, p.Value.LocalPool)));

    public static RuntimeSettings Restore(SettingsDocument current, RuntimeSettings next, HashSet<string> installed, HashSet<string> unshared)
    {
        var saved = current.InactiveModels;
        if (saved?.Native != next.NativeLlamaEnabled) saved = null;
        bool Available(string tag) => tag.Length > 0 && installed.Contains(ModelLibrary.Canonical(tag));
        bool CanTransfer(string tag) => Available(tag) && !unshared.Contains(ModelLibrary.Canonical(tag));
        var previous = current.Settings;
        // Allow an administrator to explicitly select a destination tag in
        // the same PUT. Never silently pick an arbitrary (possibly embedding) model.
        var model = saved?.DefaultModel ?? "";
        if (next.LocalModel != previous.LocalModel) {
            model = next.LocalModel;
            if (model.Length > 0 && !Available(model))
                throw new SettingsException("The selected model is unavailable on the destination backend.");
        } else if (!Available(model)) model = CanTransfer(next.LocalModel) ? next.LocalModel : "";
        if (model.Length == 0 && next.CloudEnabled)
            throw new SettingsException("Cloud routing requires a local model. Select a shared tag or disable cloud routing before switching.");

        var profiles = new Dictionary<string, ProfileSettings>();
        foreach (var (name, profile) in next.Profiles) {
            var selection = new Selection(profile.LocalModelOverride, profile.LocalPool);
            bool carry = previous.Profiles.TryGetValue(name, out var old) && old.LocalModelOverride == selection.Model &&
                old.LocalPool == selection.Pool;
            if (carry && saved?.Profiles.TryGetValue(name, out var remembered) == true) {
                selection = remembered;
                carry = false;
            }
            bool Selectable(string tag) => carry ? CanTransfer(tag) : Available(tag);
            profiles[name] = profile with {
                LocalModelOverride = Selectable(selection.Model) ? selection.Model : "",
                LocalPool = ResidentModelManager.ParsePool(selection.Pool).All(Selectable) ? selection.Pool : ""
            };
        }
        var result = next with { LocalModel = model, Profiles = profiles, LocalPoolColdLoadPlans = saved?.ColdLoadPlans ?? "" };
        RuntimeSettings.Validate(result);
        return result;
    }
}
