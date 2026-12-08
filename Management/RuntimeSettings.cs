using System.Text.Json;
using System.Text.Json.Serialization;
using LocalFirstAiGateway.Scheduling;

namespace LocalFirstAiGateway.Management;

public sealed record ProfileSettings(string Priority, int LocalWaitSeconds, bool AllowCloud, string[] ModelOrder, string SelectionStrategy = "ordered");
public sealed record CloudModel(string Id, string Model, bool Enabled = true, bool SupportsTools = true,
    bool SupportsJson = true, bool SupportsStreaming = true, string? ReasoningEffort = null,
    double? Temperature = null, int? MaxCompletionTokens = null, decimal? InputUsdPerMillion = null, decimal? OutputUsdPerMillion = null,
    int DailyBudgetCents = 0, int MonthlyBudgetCents = 0);
public sealed record CloudProvider(string Id, string Endpoint, string? ApiKey, bool Enabled, int Concurrency, CloudModel[] Models, int DailyBudgetCents = 0, int MonthlyBudgetCents = 0);
public sealed record RuntimeSettings
{
    public int QueueLimit { get; init; } = 16;
    public int PriorityAgingSeconds { get; init; } = 30;
    public string DefaultPriority { get; init; } = "normal";
    public bool InferenceEnabled { get; init; } = true;
    public int MetadataCacheSeconds { get; init; } = 60;
    public int ProbeTimeoutSeconds { get; init; } = 2;
    public int MetadataTimeoutSeconds { get; init; } = 3;
    public bool WakeEnabled { get; init; } = true;
    public int WakeTimeoutSeconds { get; init; } = 120;
    public int WakeRetrySeconds { get; init; } = 5;
    public int WakePollSeconds { get; init; } = 1;
    public string LocalModel { get; init; } = "";
    public bool CloudEnabled { get; init; }
    public int KeepAliveSeconds { get; init; } = 60;
    public int WarmupTimeoutSeconds { get; init; } = 180;
    public int WarmupCooldownSeconds { get; init; } = 10;
    public int ReadinessPollSeconds { get; init; } = 2;
    public int CloudTimeoutSeconds { get; init; } = 90;
    public int CloudConcurrency { get; init; } = 4;
    public bool SpeculativeHandoverEnabled { get; init; } = true;
    public bool ConversationAffinityEnabled { get; init; } = true;
    public int CloudPenaltyPercent { get; init; } = 10;
    public int MaxCloudGraceMilliseconds { get; init; } = 500;
    public int LocalFallbackMilliseconds { get; init; } = 3000;
    public int LocalGenerationStallSeconds { get; init; } = 10;
    public int LocalMaximumExecutionSeconds { get; init; } = 180;
    public int LocalAffinityFailureTolerance { get; init; } = 2;
    public int ReadinessFailureTolerance { get; init; } = 3;
    public bool RetainAffinityOnCloudWin { get; init; } = true;
    public int HandoverQueueWaitMilliseconds { get; init; } = 2000;
    public int ConversationAffinityMinutes { get; init; } = 30;
    public int HandoverLoserWarmupMilliseconds { get; init; } = 20000;
    public int CloudDailyBudgetCents { get; init; }
    public int CloudMonthlyBudgetCents { get; init; }
    public int UsageRetentionDays { get; init; } = 90;
    public int CostInputWeight { get; init; } = 4;
    public bool AutomaticPricingEnabled { get; init; } = true;
    public int PricingRefreshHours { get; init; } = 24;
    public int PricingMaxAgeHours { get; init; } = 168;
    public int MaintenanceLeaseSeconds { get; init; } = 300;
    public bool AutomaticUpdatesEnabled { get; init; } = true;
    public bool WindowsAutomaticUpdatesEnabled { get; init; } = true;
    public int WindowsUpdateCheckIntervalSeconds { get; init; } = 900;
    public bool WindowsUpdateBeforeRestore { get; init; } = false;
    public int UpdateCheckIntervalSeconds { get; init; } = 60;
    public bool PowerManagementEnabled { get; init; } = true;
    public string PowerRestorePolicy { get; init; } = "never";
    public int PowerIdleSeconds { get; init; } = 300;
    public int PowerMinimumAwakeSeconds { get; init; } = 60;
    public int PowerAgentPollSeconds { get; init; } = 2;
    public int PowerLeaseSeconds { get; init; } = 30;
    public int PowerWakeClaimSeconds { get; init; } = 300;
    public int PowerTransitionSeconds { get; init; } = 30;
    public bool HistoryEnabled { get; init; } = true;
    public bool HistoryContentEnabled { get; init; } = false;
    public bool HistoryInferConversations { get; init; } = true;
    public int HistoryRetentionDays { get; init; } = 30;
    public int HistoryMaxRows { get; init; } = 20000;
    public bool DeferredEnabled { get; init; } = false;
    public bool DeferredWakeAtDeadline { get; init; } = false;
    public int DeferredCapacity { get; init; } = 32;
    public int DeferredDefaultWaitSeconds { get; init; } = 3600;
    public int DeferredDeadlineGraceSeconds { get; init; } = 300;
    public int DeferredPollSeconds { get; init; } = 2;
    public int DeferredExecutionTimeoutSeconds { get; init; } = 300;
    public int DeferredRetentionHours { get; init; } = 24;
    public int DeferredMaxOutputTokens { get; init; } = 2048;
    public Dictionary<string, ProfileSettings> Profiles { get; init; } = Defaults();
    public CloudProvider[] Providers { get; init; } = [];
    public static Dictionary<string, ProfileSettings> Defaults() => new(StringComparer.Ordinal) {
        ["instant"] = new("interactive", 0, true, []), ["balanced"] = new("normal", 5, true, []),
        ["background"] = new("background", 120, true, []), ["private"] = new("background", 180, false, []),
        ["private-interactive"] = new("interactive", 180, false, [])
    };
    public static RuntimeSettings FromLegacy(IConfiguration config)
    {
        var g = config.GetSection("Gateway"); var r = config.GetSection("Routing");
        var profiles = Defaults();
        foreach (var name in profiles.Keys.ToArray()) {
            var p = profiles[name];
            profiles[name] = p with { LocalWaitSeconds = r.GetValue($"Profiles:{name}:LocalWaitSeconds", p.LocalWaitSeconds) };
        }
        var model = r["CloudModel"] ?? "";
        CloudProvider[] providers = string.IsNullOrWhiteSpace(model) ? [] : [new("legacy", r["CloudEndpoint"] ?? "https://api.openai.com/v1/chat/completions", r["CloudApiKey"], true, r.GetValue("CloudConcurrency",4), [new("default", model)])];
        return new RuntimeSettings { QueueLimit = g.GetValue("QueueLimit",16), PriorityAgingSeconds = g.GetValue("PriorityAgingSeconds",30),
            DefaultPriority = (g["DefaultPriority"] ?? "normal").Trim().ToLowerInvariant(), WakeTimeoutSeconds = g.GetValue("WakeTimeoutSeconds",120),
            InferenceEnabled = g.GetValue("InferenceEnabled",true), WakeEnabled = g.GetValue("WakeEnabled",true), WakeRetrySeconds = g.GetValue("WakeRetrySeconds",5), WakePollSeconds = g.GetValue("WakePollSeconds",1),
            MetadataCacheSeconds = g.GetValue("MetadataCacheSeconds",60), ProbeTimeoutSeconds = g.GetValue("ProbeTimeoutSeconds",2), MetadataTimeoutSeconds = g.GetValue("MetadataTimeoutSeconds",3),
            LocalModel = (r["LocalModel"] ?? "").Trim(), CloudEnabled = r.GetValue("CloudEnabled",false), KeepAliveSeconds = r.GetValue("KeepAliveSeconds",60),
            WarmupTimeoutSeconds = r.GetValue("WarmupTimeoutSeconds",180), WarmupCooldownSeconds = r.GetValue("WarmupCooldownSeconds",10), ReadinessPollSeconds = r.GetValue("ReadinessPollSeconds",2), CloudTimeoutSeconds = r.GetValue("CloudTimeoutSeconds",90), CloudConcurrency = r.GetValue("CloudConcurrency",4), SpeculativeHandoverEnabled = r.GetValue("SpeculativeHandoverEnabled",true), Profiles = profiles, Providers = providers };
    }
    public static InferencePriority Priority(string s) => s switch { "background" => InferencePriority.Background, "normal" => InferencePriority.Normal, "interactive" => InferencePriority.Interactive, _ => throw new SettingsException("Invalid priority.") };
    public static void Validate(RuntimeSettings s)
    {
        static void Range(int v,int min,int max,string name) { if(v<min || v>max) throw new SettingsException($"{name} must be {min}–{max}."); }
        static bool Id(string? id) => id is { Length: >0 and <=64 } && id.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_');
        static bool Text(string? v,int max) => !string.IsNullOrWhiteSpace(v) && v.Length <= max && !v.Any(char.IsControl);
        Range(s.QueueLimit,0,1024,nameof(s.QueueLimit)); Range(s.PriorityAgingSeconds,1,3600,nameof(s.PriorityAgingSeconds)); _ = Priority(s.DefaultPriority);
        Range(s.MetadataCacheSeconds,0,86400,nameof(s.MetadataCacheSeconds)); Range(s.ProbeTimeoutSeconds,1,60,nameof(s.ProbeTimeoutSeconds)); Range(s.MetadataTimeoutSeconds,1,60,nameof(s.MetadataTimeoutSeconds));
        Range(s.WakeTimeoutSeconds,1,1800,nameof(s.WakeTimeoutSeconds)); Range(s.WakeRetrySeconds,1,120,nameof(s.WakeRetrySeconds)); Range(s.WakePollSeconds,1,60,nameof(s.WakePollSeconds));
        Range(s.KeepAliveSeconds,1,3600,nameof(s.KeepAliveSeconds)); Range(s.WarmupTimeoutSeconds,1,1800,nameof(s.WarmupTimeoutSeconds)); Range(s.WarmupCooldownSeconds,0,3600,nameof(s.WarmupCooldownSeconds));
        Range(s.ReadinessPollSeconds,1,60,nameof(s.ReadinessPollSeconds)); Range(s.CloudTimeoutSeconds,1,600,nameof(s.CloudTimeoutSeconds)); Range(s.CloudConcurrency,1,64,nameof(s.CloudConcurrency));
        Range(s.CloudPenaltyPercent,0,100,nameof(s.CloudPenaltyPercent)); Range(s.MaxCloudGraceMilliseconds,0,10000,nameof(s.MaxCloudGraceMilliseconds));
        Range(s.LocalGenerationStallSeconds,1,120,nameof(s.LocalGenerationStallSeconds)); Range(s.LocalMaximumExecutionSeconds,1,1800,nameof(s.LocalMaximumExecutionSeconds));
        Range(s.LocalAffinityFailureTolerance,1,10,nameof(s.LocalAffinityFailureTolerance)); Range(s.ReadinessFailureTolerance,1,10,nameof(s.ReadinessFailureTolerance));
        Range(s.LocalFallbackMilliseconds,0,60000,nameof(s.LocalFallbackMilliseconds)); Range(s.HandoverQueueWaitMilliseconds,0,60000,nameof(s.HandoverQueueWaitMilliseconds)); Range(s.ConversationAffinityMinutes,1,240,nameof(s.ConversationAffinityMinutes)); Range(s.HandoverLoserWarmupMilliseconds,0,60000,nameof(s.HandoverLoserWarmupMilliseconds));
        Range(s.PowerIdleSeconds,10,7200,nameof(s.PowerIdleSeconds)); Range(s.PowerMinimumAwakeSeconds,0,7200,nameof(s.PowerMinimumAwakeSeconds));
        Range(s.PowerAgentPollSeconds,1,10,nameof(s.PowerAgentPollSeconds)); Range(s.PowerLeaseSeconds,15,300,nameof(s.PowerLeaseSeconds));
        Range(s.PowerWakeClaimSeconds,30,1800,nameof(s.PowerWakeClaimSeconds)); Range(s.PowerTransitionSeconds,10,120,nameof(s.PowerTransitionSeconds));
        if(s.PowerLeaseSeconds < 3*s.PowerAgentPollSeconds + 5) throw new SettingsException("Power lease must be at least three agent polling intervals plus five seconds.");
        if(s.PowerRestorePolicy is not ("never" or "restore_sleep_only" or "restore_previous")) throw new SettingsException("Invalid power restoration policy.");
        Range(s.CloudDailyBudgetCents,0,10000000,nameof(s.CloudDailyBudgetCents)); Range(s.CloudMonthlyBudgetCents,0,10000000,nameof(s.CloudMonthlyBudgetCents));
        Range(s.UsageRetentionDays,32,366,nameof(s.UsageRetentionDays)); Range(s.CostInputWeight,1,100,nameof(s.CostInputWeight));
        Range(s.PricingRefreshHours,1,168,nameof(s.PricingRefreshHours)); Range(s.PricingMaxAgeHours,1,720,nameof(s.PricingMaxAgeHours));
        if(s.PricingMaxAgeHours < s.PricingRefreshHours) throw new SettingsException("Maximum price age must be at least the refresh interval.");
        Range(s.MaintenanceLeaseSeconds,30,3600,nameof(s.MaintenanceLeaseSeconds)); Range(s.UpdateCheckIntervalSeconds,60,86400,nameof(s.UpdateCheckIntervalSeconds)); Range(s.WindowsUpdateCheckIntervalSeconds,60,900,nameof(s.WindowsUpdateCheckIntervalSeconds));
        Range(s.HistoryRetentionDays,1,365,nameof(s.HistoryRetentionDays)); Range(s.HistoryMaxRows,100,100000,nameof(s.HistoryMaxRows));
        Range(s.DeferredCapacity,1,128,nameof(s.DeferredCapacity)); Range(s.DeferredDefaultWaitSeconds,1,604800,nameof(s.DeferredDefaultWaitSeconds));
        Range(s.DeferredDeadlineGraceSeconds,1,3600,nameof(s.DeferredDeadlineGraceSeconds)); Range(s.DeferredPollSeconds,1,60,nameof(s.DeferredPollSeconds));
        Range(s.DeferredExecutionTimeoutSeconds,1,1800,nameof(s.DeferredExecutionTimeoutSeconds)); Range(s.DeferredRetentionHours,1,720,nameof(s.DeferredRetentionHours));
        Range(s.DeferredMaxOutputTokens,1,32768,nameof(s.DeferredMaxOutputTokens));
        if(s.LocalModel is null || (s.LocalModel.Length>0 && (!Text(s.LocalModel,256) || s.LocalModel.StartsWith("gateway-",StringComparison.OrdinalIgnoreCase)))) throw new SettingsException("Invalid local model.");
        if(s.Providers is null || s.Providers.Length>32) throw new SettingsException("Invalid provider list (maximum 32).");
        var ids = new HashSet<string>(StringComparer.Ordinal); var models = new HashSet<string>(StringComparer.Ordinal); var enabled = false;
        foreach(var p in s.Providers) {
            if(p is null || !Id(p.Id) || !ids.Add(p.Id)) throw new SettingsException("Provider IDs must be unique ASCII identifiers.");
            if(!Uri.TryCreate(p.Endpoint,UriKind.Absolute,out var uri) || string.IsNullOrEmpty(uri.Host) || (uri.Scheme!="https" && !(uri.Scheme=="http" && uri.IsLoopback)) || uri.UserInfo.Length>0 || uri.Query.Length>0 || uri.Fragment.Length>0) throw new SettingsException("Provider endpoint must be HTTPS without credentials/query/fragment (HTTP loopback for tests only).");
            if(p.ApiKey is not null && (p.ApiKey.Length>8192 || p.ApiKey.Any(char.IsWhiteSpace) || p.ApiKey.Any(char.IsControl))) throw new SettingsException("Invalid provider key.");
            if(s.CloudEnabled && p.Enabled && string.IsNullOrWhiteSpace(p.ApiKey)) throw new SettingsException("Enabled providers require a key when cloud routing is enabled.");
            Range(p.Concurrency,1,64,"Provider concurrency");
            Range(p.DailyBudgetCents,0,10000000,"Provider daily budget"); Range(p.MonthlyBudgetCents,0,10000000,"Provider monthly budget");
            if(p.Models is null || p.Models.Length>128) throw new SettingsException("Invalid model list (maximum 128 per provider).");
            foreach(var m in p.Models) {
                if(m is null || !Id(m.Id) || !models.Add(p.Id+"/"+m.Id) || !Text(m.Model,256)) throw new SettingsException("Invalid or duplicate model.");
                if(m.ReasoningEffort is not null && m.ReasoningEffort is not ("none" or "minimal" or "low" or "medium" or "high" or "xhigh")) throw new SettingsException("Invalid reasoning effort.");
                if(m.Temperature is double t && (!double.IsFinite(t) || t<0 || t>2)) throw new SettingsException("Temperature must be 0–2.");
                if(m.MaxCompletionTokens is int max) Range(max,1,1000000,"Max completion tokens");
                if(m.InputUsdPerMillion is < 0 or > 1000000 || m.OutputUsdPerMillion is < 0 or > 1000000) throw new SettingsException("Model price must be 0–1000000 USD per million tokens, or null.");
                Range(m.DailyBudgetCents,0,10000000,"Model daily budget"); Range(m.MonthlyBudgetCents,0,10000000,"Model monthly budget");
                enabled |= p.Enabled && m.Enabled;
            }
        }
        if(s.CloudEnabled && (!enabled || string.IsNullOrWhiteSpace(s.LocalModel))) throw new SettingsException("Cloud routing requires a local model and an enabled cloud model.");
        if(s.Profiles is null || !s.Profiles.Keys.ToHashSet(StringComparer.Ordinal).SetEquals(Defaults().Keys)) throw new SettingsException("Exactly the five routing profiles are required.");
        foreach(var (name,p) in s.Profiles) {
            if(p is null) throw new SettingsException("Invalid profile.");
            if(p.SelectionStrategy is not ("ordered" or "cheapest" or "fastest")) throw new SettingsException("Invalid model selection strategy.");
            _ = Priority(p.Priority); Range(p.LocalWaitSeconds,0,1800,"Local wait budget");
            if(name.StartsWith("private",StringComparison.Ordinal) && (p.AllowCloud || p.LocalWaitSeconds==0)) throw new SettingsException("Private profiles must prohibit cloud and have a positive wait budget.");
            if(p.ModelOrder is null || p.ModelOrder.Length>4096 || p.ModelOrder.Distinct(StringComparer.Ordinal).Count()!=p.ModelOrder.Length || p.ModelOrder.Any(x=>x is null || !models.Contains(x))) throw new SettingsException("Profile model order contains invalid or duplicate model IDs.");
            if(!p.AllowCloud && p.ModelOrder.Length>0) throw new SettingsException("Local-only profiles cannot specify cloud model order.");
        }
    }
    public RuntimeSettings Redacted() => this with { Providers = Providers.Select(p=>p with { ApiKey=null }).ToArray() };
    public RuntimeSettings PreserveKeys(RuntimeSettings previous) => this with { Providers = Providers.Select(p=> {
        var old = previous.Providers.FirstOrDefault(x=>x.Id==p.Id);
        // Never silently send an existing credential to a changed endpoint.
        if(p.ApiKey is null && old is not null && old.Endpoint!=p.Endpoint && !string.IsNullOrEmpty(old.ApiKey)) throw new SettingsException("Changing a provider endpoint requires explicitly replacing or clearing its key.");
        return p with { ApiKey=p.ApiKey ?? old?.ApiKey };
    }).ToArray() };
}
public sealed class SettingsException(string message) : Exception(message);
public sealed record SettingsDocument(long Revision, RuntimeSettings Settings);
public sealed class SettingsStore
{
    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web) { UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow };
    private readonly string path;
    public SettingsDocument Current { get; private set; }
    public SettingsStore(string path, RuntimeSettings legacy) {
        this.path=path;
        Current=File.Exists(path) ? JsonSerializer.Deserialize<SettingsDocument>(EncryptedSettings.Open(path,File.ReadAllBytes(path)),Json) ?? throw new SettingsException("Invalid saved settings.") : new(0,legacy);
        if(Current.Revision < 0 || Current.Settings is null) throw new SettingsException("Invalid saved settings document.");
        RuntimeSettings.Validate(Current.Settings);
    }
    public SettingsDocument Prepare(SettingsDocument submitted) {
        if(submitted.Settings is null) throw new SettingsException("Missing settings.");
        // Validate shape before key preservation; keys may intentionally be null.
        if(submitted.Settings.Providers is null || submitted.Settings.Providers.Any(p=>p is null)) throw new SettingsException("Invalid providers.");
        var settings=submitted.Settings.PreserveKeys(Current.Settings); RuntimeSettings.Validate(settings);
        return new(checked(Current.Revision+1),settings);
    }
    public void Commit(SettingsDocument doc) {
        var dir=Path.GetDirectoryName(Path.GetFullPath(path))!; Directory.CreateDirectory(dir);
        var temp=Path.Combine(dir,".settings-"+Guid.NewGuid().ToString("N"));
        try {
            var options=new FileStreamOptions { Mode=FileMode.CreateNew, Access=FileAccess.Write, Share=FileShare.None };
            if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead | UnixFileMode.UserWrite;
            using(var file=new FileStream(temp,options)) { file.Write(EncryptedSettings.Seal(path,JsonSerializer.SerializeToUtf8Bytes(doc,Json))); file.Flush(true); }
            File.Move(temp,path,true); Current=doc;
        } finally { File.Delete(temp); }
    }
    public object Public() => new { Current.Revision, settings=Current.Settings.Redacted(), configuredKeys=Current.Settings.Providers.Where(p=>!string.IsNullOrEmpty(p.ApiKey)).Select(p=>p.Id).ToArray() };
}
