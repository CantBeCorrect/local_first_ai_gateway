using System.Text.Json;
using System.Text.Json.Serialization;
using LocalFirstAiGateway.Scheduling;

namespace LocalFirstAiGateway.Management;

public sealed record ProfileSettings(string Priority, int LocalWaitSeconds, bool AllowCloud, string[] ModelOrder, string SelectionStrategy = "ordered", int CloudPenaltyPercent = -1, int MaxCloudGraceMilliseconds = -1, int HandoverQueueWaitMilliseconds = -1, int LocalFallbackMilliseconds = -1, bool QueueFirst = false, string LocalPool = "", int EventuallyPassiveSeconds = 0, int EventuallyGraceSeconds = 0, int EventuallyCompletionSeconds = 0, string EventuallyWake = "inherit", string LocalModelOverride = "", int LocalMaximumExecutionSeconds = 0, int CloudTimeoutSeconds = 0);
public sealed record CloudModel(string Id, string Model, bool Enabled = true, bool SupportsTools = true,
    bool SupportsJson = true, bool SupportsStreaming = true, string? ReasoningEffort = null,
    double? Temperature = null, int? MaxCompletionTokens = null, decimal? InputUsdPerMillion = null, decimal? OutputUsdPerMillion = null,
    int DailyBudgetCents = 0, int MonthlyBudgetCents = 0, bool SupportsStreamUsage = true);
public sealed record CloudProvider(string Id, string Endpoint, string? ApiKey, bool Enabled, int Concurrency, CloudModel[] Models, int DailyBudgetCents = 0, int MonthlyBudgetCents = 0);
public sealed record RuntimeSettings
{
    public bool CloudNativeStreamingEnabled { get; init; } = true;
    public bool DesktopProtectionEnabled { get; init; } = false;
    public int ExternalGpuThresholdPercent { get; init; } = 70;
    public int GpuAttributionMaxAgeSeconds { get; init; } = 8;
    public int DesktopRecoverySeconds { get; init; } = 15;
    public int LocalPoolHeadroomMiB { get; init; } = 2048;
    // A cold-load plan is bound to an exact installed digest, allocated context,
    // and administrator-measured conservative peak VRAM (MiB).
    public string LocalPoolColdLoadPlans { get; init; } = "";
    public bool NativeLlamaEnabled { get; init; } = false;
    public int NativeLlamaGpuLayers { get; init; } = -1;
    public int NativeLlamaThreads { get; init; } = 0;
    public int NativeLlamaContextTokens { get; init; } = 8192;
    public string NativeLlamaMoeCacheMode { get; init; } = "auto";
    public int NativeLlamaMoeCacheMiB { get; init; } = 0;
    public int NativeLlamaMoeCpuLayers { get; init; } = -1;
    public int NativeLlamaMoeCacheCpuSharePercent { get; init; } = 0;
    public int NativeLlamaMoeVramReserveMiB { get; init; } = 0;
    public bool NativeLlamaMoeCacheWarmup { get; init; } = true;
    public string NativeLlamaMoeDirectIo { get; init; } = "auto";
    public bool ExclusiveOllamaModelManagement { get; init; } = false;
    public bool LocalPoolIdleEvictionEnabled { get; init; } = false;
    public bool GamingModelEvictionEnabled { get; init; } = false;
    public int InstantModelResidencySeconds { get; init; } = 60;
    public int VoiceConversationHoldSeconds { get; init; } = 0;
    public int VoiceSessionMaxSeconds { get; init; } = 180;
    public string VoiceGpuMode { get; init; } = "auto";
    public int VoiceLlmReserveMiB { get; init; } = 0;
    public bool VoiceGpuConcurrentWhisper { get; init; } = false;
    public bool VoicePrefillEnabled { get; init; } = false;
    public bool VoicePrefillColdOnly { get; init; } = true;
    public int VoicePrefillMaxTokens { get; init; } = 8192;
    public int VoicePrefillBatchTokens { get; init; } = 256;
    public int VoicePrefillYieldMs { get; init; } = 150;
    public int VoicePrefillTimeoutMs { get; init; } = 3000;
    public string VoicePreparationMode { get; init; } = "off";
    public string VoicePreparationProfile { get; init; } = "voice";
    public int VoicePreparationContextTokens { get; init; } = 0;
    public int VoicePreparationTtlSeconds { get; init; } = 30;
    public int VoicePreparationCooldownSeconds { get; init; } = 15;
    public int PerformanceRetentionDays { get; init; } = 90;
    public int VoiceTelemetryRetentionDays { get; init; } = 14;
    public int VoiceTelemetryMaxRows { get; init; } = 5000;
    public bool AudioPipelineEnabled { get; init; } = true;
    public bool AudioSileroVadEnabled { get; init; } = true;
    public bool AudioSmartTurnEnabled { get; init; } = true;
    public bool AudioSmartTurnDesktopEnabled { get; init; } = true;
    public bool AudioSpeakerGateEnabled { get; init; } = true;
    // Retain the original serialized field names for saved settings and older integrations.
    // The Windows VoxLock provider runs on CPU. Only legacy/custom providers use the VRAM guard.
    public bool AudioGpuTseEnabled { get; init; } = true;
    public bool AudioDesktopSttEnabled { get; init; } = true;
    public bool AudioDesktopSttGpuEnabled { get; init; } = true;
    public string AudioDesktopSttModel { get; init; } = "large-v3-turbo-q5_0";
    public string AudioLocalSttEngine { get; init; } = "wyoming";
    public int AudioLocalParakeetThreads { get; init; } = 0;
    public int AudioDesktopSttGraceMs { get; init; } = 500;
    public int AudioDesktopSttTimeoutMs { get; init; } = 2000;
    public int AudioDesktopSttMinFreeVramMiB { get; init; } = 1536;
    public int AudioMaxListenSeconds { get; init; } = 15;
    public int AudioSileroThresholdPercent { get; init; } = 50;
    public int AudioSileroMinSilenceMs { get; init; } = 350;
    public int AudioSileroMinSpeechMs { get; init; } = 160;
    public int AudioSileroMinSpeechRmsDbfs { get; init; } = -42;
    public int AudioSmartTurnThresholdPercent { get; init; } = 65;
    public int AudioSmartTurnMaxWaitMs { get; init; } = 3000;
    public int AudioSmartTurnTrailingSilenceMs { get; init; } = 200;
    public int AudioSmartTurnRecheckIntervalMs { get; init; } = 300;
    public int AudioSmartTurnTimeoutMs { get; init; } = 150;
    public int AudioSmartTurnColdBoostMs { get; init; } = 60;
    public int AudioSmartTurnColdBoostTurns { get; init; } = 2;
    public int AudioSpeakerGateThresholdPercent { get; init; } = 55;
    public int AudioSpeakerGateAnchorMs { get; init; } = 800;
    public int AudioSpeakerGateMismatchMs { get; init; } = 600;
    public int AudioSpeakerGateTimeoutMs { get; init; } = 150;
    public int AudioVoxLockChunkMs { get; init; } = 100;
    public bool AudioEarlySttEnabled { get; init; } = false;
    public bool AudioEarlySttReuse { get; init; } = false;
    public bool VoiceLocalAcknowledgements { get; init; } = true;
    public int AudioGpuTseTimeoutMs { get; init; } = 150;
    public int AudioGpuTseMinFreeVramMiB { get; init; } = 1536;
    public int AudioUpstreamSttTimeoutSeconds { get; init; } = 10;
    public string AudioSpeakerAnchorMode { get; init; } = "onset_only";
    public string AudioUpstreamSttEndpoint { get; init; } = "";
    public bool AudioClipRetentionEnabled { get; init; } = false;
    public int AudioClipQueueCapacity { get; init; } = 8;
    public int AudioClipQueueMiB { get; init; } = 16;
    public int AudioClipRetentionDays { get; init; } = 14;
    public int AudioClipMaxCount { get; init; } = 100;
    public int AudioClipMaxSeconds { get; init; } = 32;
    public bool PreemptBufferedForInstant { get; init; } = false;
    public int InstantQueueReserve { get; init; } = 3;
    public int BufferedPreemptionRetryLimit { get; init; } = 3;
    public bool PreemptDeferredForInstant { get; init; } = false;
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
    public int WarmupContextTokens { get; init; } = 0;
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
    public bool AdaptiveFirstContentEnabled { get; init; } = false;
    public int AdaptiveFirstContentMaxMilliseconds { get; init; } = 10000;
    public string VoiceRoutingMode { get; init; } = "speculative";
    public int VoiceFirstContentMilliseconds { get; init; } = 750;
    public bool VoiceAdaptiveFirstContentEnabled { get; init; } = true;
    public int VoiceAdaptiveFirstContentMaxMilliseconds { get; init; } = 2000;
    public string VoiceProgressExtensionScope { get; init; } = "local_affinity";
    public int VoiceActiveProgressMaxMilliseconds { get; init; } = 4500;
    public string VoiceDeliveryMode { get; init; } = "adaptive";
    public int VoiceDuplicateUtteranceWindowMilliseconds { get; init; } = 4000;
    public int VoiceResponseTargetWords { get; init; } = 0;
    public int LocalGenerationStallSeconds { get; init; } = 10;
    public int LocalMaximumExecutionSeconds { get; init; } = 180;
    public int LocalAffinityFailureTolerance { get; init; } = 2;
    public int ReadinessFailureTolerance { get; init; } = 3;
    public bool RetainAffinityOnCloudWin { get; init; } = true;
    public int HandoverQueueWaitMilliseconds { get; init; } = 2000;
    public int ConversationAffinityMinutes { get; init; } = 30;
    public int HandoverLoserWarmupMilliseconds { get; init; } = 20000;
    public string Currency { get; init; } = "USD";
    public int ElectricityPsuEfficiencyPercent { get; init; } = 88;
    public int UsdToEurRateMicros { get; init; }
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
        ["instant"] = new("instant", 0, true, [], QueueFirst:true), ["interactive"] = new("interactive", 5, true, [], QueueFirst:true),
        ["voice"] = new("instant", 0, true, [], QueueFirst:true), ["voice-private"] = new("instant", 180, false, [], QueueFirst:true),
        ["eventually"] = new("background", 0, true, []),
        ["background"] = new("background", 120, true, [], LocalMaximumExecutionSeconds:600, CloudTimeoutSeconds:600), ["private"] = new("background", 180, false, [], LocalMaximumExecutionSeconds:600),
        ["private-interactive"] = new("interactive", 180, false, [])
    };
    public static bool IsPrivateProfile(string name) => name.StartsWith("private", StringComparison.Ordinal) || name == "voice-private";
    public static string CanonicalProfile(string name) => name=="balanced" ? "interactive" : name;
    // Migrate exact historical schemas (5-profile v1.4.2 and 6-profile v1.5.x) to the
    // canonical 8-profile schema. Unknown/mixed profile sets still fail validation.
    // Copy the old Background allowlist, not a broader provider set, for new Eventually jobs.
    public RuntimeSettings MigrateProfiles() {
        if(Profiles is null) return this;
        var keys=Profiles.Keys.ToHashSet(StringComparer.Ordinal);
        bool legacyFive=keys.SetEquals(new[]{"instant","balanced","background","private","private-interactive"});
        bool legacySix=keys.SetEquals(new[]{"instant","interactive","eventually","background","private","private-interactive"});
        if(!legacyFive && !legacySix) return this;
        if(Profiles.Values.Any(p=>p is null)) throw new SettingsException("Invalid legacy profile.");
        var migrated=new Dictionary<string,ProfileSettings>(Profiles,StringComparer.Ordinal);
        if(legacyFive) {
            migrated["interactive"]=migrated["balanced"]; migrated.Remove("balanced");
            var background=migrated["background"];
            migrated["eventually"]=new("background",0,background.AllowCloud,background.ModelOrder,background.SelectionStrategy);
        }
        var defaults=Defaults();
        migrated.TryAdd("voice",defaults["voice"]);
        migrated.TryAdd("voice-private",defaults["voice-private"]);
        return this with {Profiles=migrated};
    }
    // Instant and voice profiles use absolute Instant priority; keep the persisted/UI
    // values consistent with the effective router without altering unrelated profiles.
    public RuntimeSettings NormalizeInstantPriority() {
        bool fixInstant=Profiles["instant"].Priority!="instant";
        bool fixVoice=Profiles["voice"].Priority!="instant";
        bool fixVoicePrivate=Profiles["voice-private"].Priority!="instant" || Profiles["voice-private"].AllowCloud;
        if(!fixInstant && !fixVoice && !fixVoicePrivate) return this;
        var profiles=new Dictionary<string,ProfileSettings>(Profiles,StringComparer.Ordinal);
        if(fixInstant) profiles["instant"]=profiles["instant"] with {Priority="instant"};
        if(fixVoice) profiles["voice"]=profiles["voice"] with {Priority="instant"};
        if(fixVoicePrivate) profiles["voice-private"]=profiles["voice-private"] with {Priority="instant",AllowCloud=false};
        return this with {Profiles=profiles};
    }
    public static RuntimeSettings FromLegacy(IConfiguration config)
    {
        var g = config.GetSection("Gateway"); var r = config.GetSection("Routing");
        var profiles = Defaults();
        foreach (var name in profiles.Keys.ToArray()) {
            var p = profiles[name];
            var legacyWait=name=="interactive" ? r.GetValue("Profiles:balanced:LocalWaitSeconds",p.LocalWaitSeconds) : p.LocalWaitSeconds;
            profiles[name] = p with { LocalWaitSeconds = name=="eventually" ? 0 : r.GetValue($"Profiles:{name}:LocalWaitSeconds", legacyWait) };
        }
        var model = r["CloudModel"] ?? "";
        CloudProvider[] providers = string.IsNullOrWhiteSpace(model) ? [] : [new("legacy", r["CloudEndpoint"] ?? "https://api.openai.com/v1/chat/completions", r["CloudApiKey"], true, r.GetValue("CloudConcurrency",4), [new("default", model)])];
        return new RuntimeSettings { CloudNativeStreamingEnabled = r.GetValue("CloudNativeStreamingEnabled",true), QueueLimit = g.GetValue("QueueLimit",16), PriorityAgingSeconds = g.GetValue("PriorityAgingSeconds",30),
            DefaultPriority = (g["DefaultPriority"] ?? "normal").Trim().ToLowerInvariant(), WakeTimeoutSeconds = g.GetValue("WakeTimeoutSeconds",120),
            InferenceEnabled = g.GetValue("InferenceEnabled",true), WakeEnabled = g.GetValue("WakeEnabled",true), WakeRetrySeconds = g.GetValue("WakeRetrySeconds",5), WakePollSeconds = g.GetValue("WakePollSeconds",1),
            MetadataCacheSeconds = g.GetValue("MetadataCacheSeconds",60), ProbeTimeoutSeconds = g.GetValue("ProbeTimeoutSeconds",2), MetadataTimeoutSeconds = g.GetValue("MetadataTimeoutSeconds",3),
            VoiceGpuMode = r["VoiceGpuMode"] ?? "auto", VoiceLlmReserveMiB = r.GetValue("VoiceLlmReserveMiB",0),
            VoiceGpuConcurrentWhisper = r.GetValue("VoiceGpuConcurrentWhisper",false),
            VoicePrefillYieldMs = r.GetValue("VoicePrefillYieldMs",150),
            VoicePrefillColdOnly = r.GetValue("VoicePrefillColdOnly",true),
            VoicePrefillEnabled = r.GetValue("VoicePrefillEnabled",false), VoicePrefillMaxTokens = r.GetValue("VoicePrefillMaxTokens",8192),
            VoicePrefillBatchTokens = r.GetValue("VoicePrefillBatchTokens",256), VoicePrefillTimeoutMs = r.GetValue("VoicePrefillTimeoutMs",3000),
            NativeLlamaEnabled = r.GetValue("NativeLlamaEnabled",false),
            NativeLlamaGpuLayers = r.GetValue("NativeLlamaGpuLayers",-1),
            NativeLlamaThreads = r.GetValue("NativeLlamaThreads",0),
            NativeLlamaContextTokens = r.GetValue("NativeLlamaContextTokens",8192),
            NativeLlamaMoeCacheMode = (r["NativeLlamaMoeCacheMode"] ?? "auto").Trim().ToLowerInvariant(),
            NativeLlamaMoeCacheMiB = r.GetValue("NativeLlamaMoeCacheMiB",0),
            NativeLlamaMoeCpuLayers = r.GetValue("NativeLlamaMoeCpuLayers",-1),
            NativeLlamaMoeCacheCpuSharePercent = r.GetValue("NativeLlamaMoeCacheCpuSharePercent",0),
            NativeLlamaMoeVramReserveMiB = r.GetValue("NativeLlamaMoeVramReserveMiB",0),
            NativeLlamaMoeCacheWarmup = r.GetValue("NativeLlamaMoeCacheWarmup",true),
            NativeLlamaMoeDirectIo = (r["NativeLlamaMoeDirectIo"] ?? "auto").Trim().ToLowerInvariant(),
            LocalModel = (r["LocalModel"] ?? "").Trim(), CloudEnabled = r.GetValue("CloudEnabled",false), KeepAliveSeconds = r.GetValue("KeepAliveSeconds",60), WarmupContextTokens=r.GetValue("WarmupContextTokens",0),
            WarmupTimeoutSeconds = r.GetValue("WarmupTimeoutSeconds",180), WarmupCooldownSeconds = r.GetValue("WarmupCooldownSeconds",10), ReadinessPollSeconds = r.GetValue("ReadinessPollSeconds",2), CloudTimeoutSeconds = r.GetValue("CloudTimeoutSeconds",90), CloudConcurrency = r.GetValue("CloudConcurrency",4), SpeculativeHandoverEnabled = r.GetValue("SpeculativeHandoverEnabled",true),
            VoiceRoutingMode = (r["VoiceRoutingMode"] ?? "speculative").Trim(), VoiceFirstContentMilliseconds = r.GetValue("VoiceFirstContentMilliseconds",750), VoiceAdaptiveFirstContentEnabled = r.GetValue("VoiceAdaptiveFirstContentEnabled",true), VoiceAdaptiveFirstContentMaxMilliseconds = r.GetValue("VoiceAdaptiveFirstContentMaxMilliseconds",2000), VoiceProgressExtensionScope = (r["VoiceProgressExtensionScope"] ?? "local_affinity").Trim(), VoiceActiveProgressMaxMilliseconds = r.GetValue("VoiceActiveProgressMaxMilliseconds",4500), VoiceDeliveryMode = (r["VoiceDeliveryMode"] ?? "adaptive").Trim(), VoiceDuplicateUtteranceWindowMilliseconds = r.GetValue("VoiceDuplicateUtteranceWindowMilliseconds",4000),
            PerformanceRetentionDays = Math.Clamp(config.GetValue("Management:PerformanceRetentionDays",90), 0, 730),
            Profiles = profiles, Providers = providers };
    }
    public static InferencePriority Priority(string s) => s switch { "background" => InferencePriority.Background, "normal" => InferencePriority.Normal, "interactive" => InferencePriority.Interactive, "instant" => InferencePriority.Instant, _ => throw new SettingsException("Invalid priority.") };
    public static void Validate(RuntimeSettings s)
    {
        static void Range(int v,int min,int max,string name) { if(v<min || v>max) throw new SettingsException($"{name} must be {min}–{max}."); }
        static bool Id(string? id) => id is { Length: >0 and <=64 } && id.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_');
        static bool Text(string? v,int max) => !string.IsNullOrWhiteSpace(v) && v.Length <= max && !v.Any(char.IsControl);
        Range(s.ExternalGpuThresholdPercent,1,100,nameof(s.ExternalGpuThresholdPercent)); Range(s.GpuAttributionMaxAgeSeconds,3,60,nameof(s.GpuAttributionMaxAgeSeconds)); Range(s.DesktopRecoverySeconds,0,120,nameof(s.DesktopRecoverySeconds));
        Range(s.LocalPoolHeadroomMiB,0,131072,nameof(s.LocalPoolHeadroomMiB));
        Range(s.InstantModelResidencySeconds,0,3600,nameof(s.InstantModelResidencySeconds));
        Range(s.VoiceConversationHoldSeconds,0,120,nameof(s.VoiceConversationHoldSeconds)); Range(s.VoiceSessionMaxSeconds,30,900,nameof(s.VoiceSessionMaxSeconds));
        if(s.VoiceGpuMode is not ("auto" or "exclusive" or "legacy")) throw new SettingsException("Invalid voice GPU mode.");
        Range(s.VoiceLlmReserveMiB,0,131072,nameof(s.VoiceLlmReserveMiB));
        Range(s.VoicePrefillMaxTokens,64,65536,nameof(s.VoicePrefillMaxTokens));
        Range(s.VoicePrefillBatchTokens,32,2048,nameof(s.VoicePrefillBatchTokens));
        Range(s.VoicePrefillYieldMs,10,2000,nameof(s.VoicePrefillYieldMs));
        Range(s.VoicePrefillTimeoutMs,100,30000,nameof(s.VoicePrefillTimeoutMs));
        if(s.VoicePreparationMode is not ("off" or "awake_only" or "wake_and_prepare")) throw new SettingsException("Voice preparation mode must be off, awake_only or wake_and_prepare.");
        Range(s.VoicePreparationContextTokens,0,2097152,nameof(s.VoicePreparationContextTokens));
        Range(s.VoicePreparationTtlSeconds,5,300,nameof(s.VoicePreparationTtlSeconds));
        Range(s.VoicePreparationCooldownSeconds,0,600,nameof(s.VoicePreparationCooldownSeconds));
        Range(s.PerformanceRetentionDays,0,730,nameof(s.PerformanceRetentionDays));
        Range(s.AudioClipQueueCapacity,1,64,nameof(s.AudioClipQueueCapacity));
        Range(s.AudioClipQueueMiB,1,128,nameof(s.AudioClipQueueMiB));
        Range(s.VoiceTelemetryRetentionDays,1,365,nameof(s.VoiceTelemetryRetentionDays));
        Range(s.VoiceTelemetryMaxRows,100,100000,nameof(s.VoiceTelemetryMaxRows));
        Range(s.AudioMaxListenSeconds,3,60,nameof(s.AudioMaxListenSeconds));
        Range(s.AudioSileroThresholdPercent,10,95,nameof(s.AudioSileroThresholdPercent));
        Range(s.AudioSileroMinSilenceMs,100,2000,nameof(s.AudioSileroMinSilenceMs));
        Range(s.AudioSileroMinSpeechMs,0,1000,nameof(s.AudioSileroMinSpeechMs));
        Range(s.AudioSileroMinSpeechRmsDbfs,-70,-20,nameof(s.AudioSileroMinSpeechRmsDbfs));
        Range(s.AudioSmartTurnThresholdPercent,20,95,nameof(s.AudioSmartTurnThresholdPercent));
        Range(s.AudioSmartTurnMaxWaitMs,200,5000,nameof(s.AudioSmartTurnMaxWaitMs));
        Range(s.AudioSmartTurnTrailingSilenceMs,0,1000,nameof(s.AudioSmartTurnTrailingSilenceMs));
        Range(s.AudioSmartTurnRecheckIntervalMs,0,2000,nameof(s.AudioSmartTurnRecheckIntervalMs));
        Range(s.AudioSmartTurnTimeoutMs,30,1000,nameof(s.AudioSmartTurnTimeoutMs));
        Range(s.AudioSmartTurnColdBoostMs,0,1000,nameof(s.AudioSmartTurnColdBoostMs));
        Range(s.AudioSmartTurnColdBoostTurns,0,20,nameof(s.AudioSmartTurnColdBoostTurns));
        Range(s.AudioSpeakerGateThresholdPercent,20,90,nameof(s.AudioSpeakerGateThresholdPercent));
        Range(s.AudioSpeakerGateAnchorMs,400,2000,nameof(s.AudioSpeakerGateAnchorMs));
        Range(s.AudioSpeakerGateMismatchMs,200,2000,nameof(s.AudioSpeakerGateMismatchMs));
        Range(s.AudioSpeakerGateTimeoutMs,30,1000,nameof(s.AudioSpeakerGateTimeoutMs));
        Range(s.AudioVoxLockChunkMs,50,250,nameof(s.AudioVoxLockChunkMs));
        if (s.AudioVoxLockChunkMs % 10 != 0) throw new SettingsException("VoxLock batch must be a multiple of 10 ms.");
        Range(s.AudioGpuTseTimeoutMs,30,1000,nameof(s.AudioGpuTseTimeoutMs));
        Range(s.AudioGpuTseMinFreeVramMiB,512,16384,nameof(s.AudioGpuTseMinFreeVramMiB));
        Range(s.AudioDesktopSttGraceMs,0,5000,nameof(s.AudioDesktopSttGraceMs));
        Range(s.AudioDesktopSttTimeoutMs,500,10000,nameof(s.AudioDesktopSttTimeoutMs));
        Range(s.AudioDesktopSttMinFreeVramMiB,512,16384,nameof(s.AudioDesktopSttMinFreeVramMiB));
        if(s.AudioDesktopSttModel is not ("large-v3-turbo-q5_0" or "medium-q5_0" or "small-q5_1" or "parakeet-tdt-0.6b-v3" or "canary-1b-v2")) throw new SettingsException("Audio desktop STT model must be large-v3-turbo-q5_0, medium-q5_0, small-q5_1, parakeet-tdt-0.6b-v3 or canary-1b-v2.");
        if(s.AudioLocalSttEngine is not ("wyoming" or "parakeet_tdt_v3" or "canary_1b_v2")) throw new SettingsException("Audio local STT engine must be wyoming, parakeet_tdt_v3 or canary_1b_v2.");
        Range(s.AudioLocalParakeetThreads,0,64,nameof(s.AudioLocalParakeetThreads));
        Range(s.AudioUpstreamSttTimeoutSeconds,2,30,nameof(s.AudioUpstreamSttTimeoutSeconds));
        Range(s.AudioClipRetentionDays,1,365,nameof(s.AudioClipRetentionDays));
        Range(s.AudioClipMaxCount,10,5000,nameof(s.AudioClipMaxCount));
        Range(s.AudioClipMaxSeconds,5,120,nameof(s.AudioClipMaxSeconds));
        if(s.AudioSpeakerAnchorMode is not ("onset_only" or "enrolled_preferred" or "enrolled_only")) throw new SettingsException("Audio speaker anchor mode must be onset_only, enrolled_preferred or enrolled_only.");
        if(s.AudioUpstreamSttEndpoint is null || s.AudioUpstreamSttEndpoint.Length>255) throw new SettingsException("Invalid audio upstream STT endpoint.");
        if(s.AudioUpstreamSttEndpoint.Length>0) {
            if(s.AudioUpstreamSttEndpoint.Any(char.IsWhiteSpace) || s.AudioUpstreamSttEndpoint.Any(char.IsControl) ||
               !Uri.TryCreate(s.AudioUpstreamSttEndpoint,UriKind.Absolute,out var sttUri) ||
               sttUri.Scheme!="tcp" || string.IsNullOrEmpty(sttUri.Host) || sttUri.Port is <1 or >65535 ||
               sttUri.UserInfo.Length>0 || sttUri.AbsolutePath is not ("" or "/") || sttUri.Query.Length>0 || sttUri.Fragment.Length>0)
                throw new SettingsException("Audio upstream STT endpoint must be empty or tcp://host:port.");
        }
        _ = ColdLoadPlan.Parse(s.LocalPoolColdLoadPlans);
        if(s.LocalPoolIdleEvictionEnabled && !s.ExclusiveOllamaModelManagement) throw new SettingsException("Idle eviction requires exclusive Ollama model management.");
        if(s.GamingModelEvictionEnabled && (!s.ExclusiveOllamaModelManagement || !s.DesktopProtectionEnabled)) throw new SettingsException("Gaming eviction requires exclusive Ollama management and desktop protection.");
        Range(s.InstantQueueReserve,0,32,nameof(s.InstantQueueReserve)); Range(s.BufferedPreemptionRetryLimit,0,20,nameof(s.BufferedPreemptionRetryLimit));
        Range(s.QueueLimit,0,1024,nameof(s.QueueLimit)); Range(s.PriorityAgingSeconds,1,3600,nameof(s.PriorityAgingSeconds)); _ = Priority(s.DefaultPriority);
        Range(s.MetadataCacheSeconds,0,86400,nameof(s.MetadataCacheSeconds)); Range(s.ProbeTimeoutSeconds,1,60,nameof(s.ProbeTimeoutSeconds)); Range(s.MetadataTimeoutSeconds,1,60,nameof(s.MetadataTimeoutSeconds));
        Range(s.WakeTimeoutSeconds,1,1800,nameof(s.WakeTimeoutSeconds)); Range(s.WakeRetrySeconds,1,120,nameof(s.WakeRetrySeconds)); Range(s.WakePollSeconds,1,60,nameof(s.WakePollSeconds));
        Range(s.NativeLlamaGpuLayers,-1,1024,nameof(s.NativeLlamaGpuLayers));
        Range(s.NativeLlamaThreads,0,256,nameof(s.NativeLlamaThreads));
        Range(s.NativeLlamaContextTokens,128,2097152,nameof(s.NativeLlamaContextTokens));
        if(s.NativeLlamaMoeCacheMode is not ("auto" or "cuda_only" or "manual" or "off")) throw new SettingsException("Native llama MoE cache mode must be auto, cuda_only, manual or off.");
        Range(s.NativeLlamaMoeCacheMiB,0,131072,nameof(s.NativeLlamaMoeCacheMiB));
        Range(s.NativeLlamaMoeCpuLayers,-1,1024,nameof(s.NativeLlamaMoeCpuLayers));
        Range(s.NativeLlamaMoeCacheCpuSharePercent,0,100,nameof(s.NativeLlamaMoeCacheCpuSharePercent));
        Range(s.NativeLlamaMoeVramReserveMiB,0,131072,nameof(s.NativeLlamaMoeVramReserveMiB));
        if(s.NativeLlamaMoeDirectIo is not ("auto" or "on" or "off")) throw new SettingsException("Native llama MoE direct IO must be auto, on or off.");
        Range(s.WarmupContextTokens,0,2097152,nameof(s.WarmupContextTokens)); Range(s.KeepAliveSeconds,1,3600,nameof(s.KeepAliveSeconds)); Range(s.WarmupTimeoutSeconds,1,1800,nameof(s.WarmupTimeoutSeconds)); Range(s.WarmupCooldownSeconds,0,3600,nameof(s.WarmupCooldownSeconds));
        Range(s.ReadinessPollSeconds,1,60,nameof(s.ReadinessPollSeconds)); Range(s.CloudTimeoutSeconds,1,3600,nameof(s.CloudTimeoutSeconds)); Range(s.CloudConcurrency,1,64,nameof(s.CloudConcurrency));
        Range(s.CloudPenaltyPercent,0,100,nameof(s.CloudPenaltyPercent)); Range(s.MaxCloudGraceMilliseconds,0,10000,nameof(s.MaxCloudGraceMilliseconds));
        Range(s.LocalGenerationStallSeconds,1,120,nameof(s.LocalGenerationStallSeconds)); Range(s.LocalMaximumExecutionSeconds,1,3600,nameof(s.LocalMaximumExecutionSeconds));
        Range(s.LocalAffinityFailureTolerance,1,10,nameof(s.LocalAffinityFailureTolerance)); Range(s.ReadinessFailureTolerance,1,10,nameof(s.ReadinessFailureTolerance));
        Range(s.AdaptiveFirstContentMaxMilliseconds,0,60000,nameof(s.AdaptiveFirstContentMaxMilliseconds)); Range(s.VoiceResponseTargetWords,0,120,nameof(s.VoiceResponseTargetWords));
        if(s.VoiceRoutingMode is not ("speculative" or "local_when_ready")) throw new SettingsException("Voice routing mode must be speculative or local_when_ready.");
        Range(s.VoiceFirstContentMilliseconds,0,10000,nameof(s.VoiceFirstContentMilliseconds));
        Range(s.VoiceAdaptiveFirstContentMaxMilliseconds,0,10000,nameof(s.VoiceAdaptiveFirstContentMaxMilliseconds));
        if(s.VoiceAdaptiveFirstContentEnabled && s.VoiceAdaptiveFirstContentMaxMilliseconds<s.VoiceFirstContentMilliseconds) throw new SettingsException("Voice adaptive max first-content wait must be at least the floor.");
        if(s.VoiceProgressExtensionScope is not ("off" or "local_affinity_tools" or "local_affinity" or "all_warm")) throw new SettingsException("Voice progress extension scope must be off, local_affinity_tools, local_affinity or all_warm.");
        Range(s.VoiceActiveProgressMaxMilliseconds,0,15000,nameof(s.VoiceActiveProgressMaxMilliseconds));
        if(s.VoiceDeliveryMode is not ("adaptive" or "early_text_with_tools" or "legacy_complete")) throw new SettingsException("Voice delivery mode must be adaptive, early_text_with_tools or legacy_complete.");
        Range(s.VoiceDuplicateUtteranceWindowMilliseconds,0,10000,nameof(s.VoiceDuplicateUtteranceWindowMilliseconds));
        Range(s.LocalFallbackMilliseconds,0,60000,nameof(s.LocalFallbackMilliseconds)); Range(s.HandoverQueueWaitMilliseconds,0,60000,nameof(s.HandoverQueueWaitMilliseconds)); Range(s.ConversationAffinityMinutes,1,240,nameof(s.ConversationAffinityMinutes)); Range(s.HandoverLoserWarmupMilliseconds,0,60000,nameof(s.HandoverLoserWarmupMilliseconds));
        Range(s.PowerIdleSeconds,10,7200,nameof(s.PowerIdleSeconds)); Range(s.PowerMinimumAwakeSeconds,0,7200,nameof(s.PowerMinimumAwakeSeconds));
        Range(s.PowerAgentPollSeconds,1,10,nameof(s.PowerAgentPollSeconds)); Range(s.PowerLeaseSeconds,15,300,nameof(s.PowerLeaseSeconds));
        Range(s.PowerWakeClaimSeconds,30,1800,nameof(s.PowerWakeClaimSeconds)); Range(s.PowerTransitionSeconds,10,120,nameof(s.PowerTransitionSeconds));
        if(s.PowerLeaseSeconds < 3*s.PowerAgentPollSeconds + 5) throw new SettingsException("Power lease must be at least three agent polling intervals plus five seconds.");
        if(s.PowerRestorePolicy is not ("never" or "restore_sleep_only" or "restore_previous")) throw new SettingsException("Invalid power restoration policy.");
        if(s.Currency is not ("USD" or "EUR")) throw new SettingsException("Currency must be USD or EUR.");
        Range(s.ElectricityPsuEfficiencyPercent,50,100,nameof(s.ElectricityPsuEfficiencyPercent));
        if(s.UsdToEurRateMicros!=0 && (s.UsdToEurRateMicros is <10000 or >10000000)) throw new SettingsException("USD to EUR rate override must be zero or 10000–10000000 millionths.");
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
        if(s.Profiles is null || !s.Profiles.Keys.ToHashSet(StringComparer.Ordinal).SetEquals(Defaults().Keys)) throw new SettingsException("Exactly the eight canonical routing profiles are required. Balanced is a model alias for Interactive.");
        if(string.IsNullOrWhiteSpace(s.VoicePreparationProfile) || !s.Profiles.ContainsKey(s.VoicePreparationProfile) || s.VoicePreparationProfile=="eventually") throw new SettingsException("Voice preparation profile must reference an active non-eventually profile.");
        foreach(var (name,p) in s.Profiles) {
            if(p is null) throw new SettingsException("Invalid profile.");
            if(p.LocalModelOverride is null || (p.LocalModelOverride.Length>0 && !ModelLibrary.ValidModel(p.LocalModelOverride))) throw new SettingsException("Invalid profile local model override.");
            if(p.LocalPool is null || p.LocalPool.Length>255) throw new SettingsException("Local pool must be a comma-separated model list of at most 255 characters.");
            if(p.LocalModelOverride.Length>0 && p.LocalPool.Length>0) throw new SettingsException("Profile local model override cannot be combined with a local pool.");
            var rawPool=p.LocalPool.Split(',',StringSplitOptions.RemoveEmptyEntries|StringSplitOptions.TrimEntries);
            if(rawPool.Length>16 || rawPool.Any(m=>!ModelLibrary.ValidModel(m)) || rawPool.Select(ModelLibrary.Canonical).Distinct(StringComparer.OrdinalIgnoreCase).Count()!=rawPool.Length || p.LocalPool.Length>0 && rawPool.Length==0) throw new SettingsException("Invalid or duplicate local pool model.");
            if(p.SelectionStrategy is not ("ordered" or "cheapest" or "fastest")) throw new SettingsException("Invalid model selection strategy.");
            _ = Priority(p.Priority); Range(p.LocalWaitSeconds,0,1800,"Local wait budget");
            Range(p.CloudPenaltyPercent,-1,100,"Profile cloud penalty"); Range(p.MaxCloudGraceMilliseconds,-1,10000,"Profile cloud grace");
            Range(p.HandoverQueueWaitMilliseconds,-1,60000,"Profile handover queue wait"); Range(p.LocalFallbackMilliseconds,-1,60000,"Profile first-content wait");
            Range(p.EventuallyPassiveSeconds,0,604800,"Eventually passive wait (0 inherits)");
            Range(p.EventuallyGraceSeconds,0,3600,"Eventually local grace (0 inherits)");
            Range(p.EventuallyCompletionSeconds,0,3600,"Eventually completion budget (0 inherits)");
            Range(p.LocalMaximumExecutionSeconds,0,3600,"Profile local maximum execution seconds (0 inherits)");
            Range(p.CloudTimeoutSeconds,0,3600,"Profile cloud timeout seconds (0 inherits)");
            if(p.EventuallyWake is not ("inherit" or "enabled" or "disabled")) throw new SettingsException("Invalid Eventually wake policy.");
            if(name!="eventually" && (p.EventuallyPassiveSeconds!=0 || p.EventuallyGraceSeconds!=0 || p.EventuallyCompletionSeconds!=0 || p.EventuallyWake!="inherit")) throw new SettingsException("Eventually timing is only valid on the Eventually profile.");
            if(name=="eventually" && (p.Priority!="background" || p.LocalWaitSeconds!=0 || p.LocalPool.Length!=0 || p.LocalModelOverride.Length!=0 || p.QueueFirst || p.CloudPenaltyPercent!=-1 || p.MaxCloudGraceMilliseconds!=-1 || p.HandoverQueueWaitMilliseconds!=-1 || p.LocalFallbackMilliseconds!=-1 || p.LocalMaximumExecutionSeconds!=0)) throw new SettingsException("Eventually uses durable deadline settings and the captured default local model; only its cloud policy and durable timing are configurable here.");
            if(IsPrivateProfile(name) && (p.AllowCloud || p.LocalWaitSeconds==0 || p.CloudTimeoutSeconds!=0)) throw new SettingsException("Private profiles must prohibit cloud and have a positive wait budget.");
            if(p.ModelOrder is null || p.ModelOrder.Length>4096 || p.ModelOrder.Distinct(StringComparer.Ordinal).Count()!=p.ModelOrder.Length || p.ModelOrder.Any(x=>x is null || !models.Contains(x))) throw new SettingsException("Profile model order contains invalid or duplicate model IDs.");
            if(!p.AllowCloud && p.ModelOrder.Length>0) throw new SettingsException("Local-only profiles cannot specify cloud model order.");
        }
    }
    public string LocalModelFor(string profile) {
        var canonical=CanonicalProfile(profile);
        if(Profiles.TryGetValue(canonical,out var p) && !string.IsNullOrWhiteSpace(p.LocalModelOverride)) return ModelLibrary.Canonical(p.LocalModelOverride);
        return string.IsNullOrWhiteSpace(LocalModel)?"":ModelLibrary.Canonical(LocalModel);
    }
    public int LocalMaximumExecutionSecondsFor(string? profile) {
        if(string.IsNullOrWhiteSpace(profile)) return LocalMaximumExecutionSeconds;
        var canonical=CanonicalProfile(profile);
        return Profiles.TryGetValue(canonical,out var p) && p.LocalMaximumExecutionSeconds>0 ? p.LocalMaximumExecutionSeconds : LocalMaximumExecutionSeconds;
    }
    public int CloudTimeoutSecondsFor(string? profile) {
        if(string.IsNullOrWhiteSpace(profile)) return CloudTimeoutSeconds;
        var canonical=CanonicalProfile(profile);
        return Profiles.TryGetValue(canonical,out var p) && p.CloudTimeoutSeconds>0 ? p.CloudTimeoutSeconds : CloudTimeoutSeconds;
    }
    public Routing.HandoverPolicy HandoverPolicyFor(string profile) {
        var canonical=CanonicalProfile(profile);
        var p=Profiles[canonical];
        var defaultFallback=canonical is "voice" or "voice-private" ? VoiceFirstContentMilliseconds : LocalFallbackMilliseconds;
        return new(p.CloudPenaltyPercent<0?CloudPenaltyPercent:p.CloudPenaltyPercent,
            p.MaxCloudGraceMilliseconds<0?MaxCloudGraceMilliseconds:p.MaxCloudGraceMilliseconds,
            p.LocalFallbackMilliseconds<0?defaultFallback:p.LocalFallbackMilliseconds,
            LocalGenerationStallSeconds,p.HandoverQueueWaitMilliseconds<0?HandoverQueueWaitMilliseconds:p.HandoverQueueWaitMilliseconds);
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
public sealed record SettingsDocument(long Revision, RuntimeSettings Settings)
{
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public BackendModels? InactiveModels { get; init; }
}
public sealed class SettingsStore
{
    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web) { UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow };
    private readonly string path;
    public SettingsDocument Current { get; private set; }
    private readonly bool nativeOnly;
    public SettingsStore(string path, RuntimeSettings legacy, bool nativeOnly=false) {
        this.nativeOnly=nativeOnly;
        this.path=path;
        if (File.Exists(path))
        {
            var bytes = EncryptedSettings.Open(path, File.ReadAllBytes(path));
            Current = Deserialize(bytes, legacy) ?? throw new SettingsException("Invalid saved settings.");
        }
        else Current = new(0, legacy);
        if(Current.Revision < 0 || Current.Settings is null) throw new SettingsException("Invalid saved settings document.");
        // An explicitly configured standalone endpoint also takes precedence
        // over a saved dual-install switch. No startup rewrite of the store.
        if (nativeOnly) Current=Current with {Settings=Current.Settings with {NativeLlamaEnabled=true}};
        Current=Current with {Settings=Current.Settings.MigrateProfiles()};
        RuntimeSettings.Validate(Current.Settings);
        Current=Current with {Settings=Current.Settings.NormalizeInstantPriority()};
    }
    // Older files lack these fields. Honor an existing Management override until
    // a runtime value is persisted. An explicit zero must survive a restart and
    // settings PUTs from clients that predate the performance archive.
    public static SettingsDocument? Deserialize(byte[] bytes, RuntimeSettings fallback)
    {
        var doc = JsonSerializer.Deserialize<SettingsDocument>(bytes, Json);
        if (doc?.Settings is not { } s) return doc;
        using var json = JsonDocument.Parse(bytes);
        var settings = json.RootElement.EnumerateObject().Last(p => p.Name.Equals("settings", StringComparison.OrdinalIgnoreCase)).Value;
        bool Has(string field) => settings.EnumerateObject().Any(p => p.Name.Equals(field, StringComparison.OrdinalIgnoreCase));
        return doc with { Settings = s with {
            NativeLlamaEnabled = Has(nameof(s.NativeLlamaEnabled)) ? s.NativeLlamaEnabled : fallback.NativeLlamaEnabled,
            NativeLlamaGpuLayers = Has(nameof(s.NativeLlamaGpuLayers)) ? s.NativeLlamaGpuLayers : fallback.NativeLlamaGpuLayers,
            NativeLlamaThreads = Has(nameof(s.NativeLlamaThreads)) ? s.NativeLlamaThreads : fallback.NativeLlamaThreads,
            NativeLlamaContextTokens = Has(nameof(s.NativeLlamaContextTokens)) ? s.NativeLlamaContextTokens : fallback.NativeLlamaContextTokens,
            NativeLlamaMoeCacheMode = Has(nameof(s.NativeLlamaMoeCacheMode)) ? s.NativeLlamaMoeCacheMode : fallback.NativeLlamaMoeCacheMode,
            NativeLlamaMoeCacheMiB = Has(nameof(s.NativeLlamaMoeCacheMiB)) ? s.NativeLlamaMoeCacheMiB : fallback.NativeLlamaMoeCacheMiB,
            NativeLlamaMoeCpuLayers = Has(nameof(s.NativeLlamaMoeCpuLayers)) ? s.NativeLlamaMoeCpuLayers : fallback.NativeLlamaMoeCpuLayers,
            NativeLlamaMoeCacheCpuSharePercent = Has(nameof(s.NativeLlamaMoeCacheCpuSharePercent)) ? s.NativeLlamaMoeCacheCpuSharePercent : fallback.NativeLlamaMoeCacheCpuSharePercent,
            NativeLlamaMoeVramReserveMiB = Has(nameof(s.NativeLlamaMoeVramReserveMiB)) ? s.NativeLlamaMoeVramReserveMiB : fallback.NativeLlamaMoeVramReserveMiB,
            NativeLlamaMoeCacheWarmup = Has(nameof(s.NativeLlamaMoeCacheWarmup)) ? s.NativeLlamaMoeCacheWarmup : fallback.NativeLlamaMoeCacheWarmup,
            NativeLlamaMoeDirectIo = Has(nameof(s.NativeLlamaMoeDirectIo)) ? s.NativeLlamaMoeDirectIo : fallback.NativeLlamaMoeDirectIo,
            PerformanceRetentionDays = Has(nameof(s.PerformanceRetentionDays)) ? s.PerformanceRetentionDays : fallback.PerformanceRetentionDays,
            AudioClipQueueCapacity = Has(nameof(s.AudioClipQueueCapacity)) ? s.AudioClipQueueCapacity : fallback.AudioClipQueueCapacity,
            AudioClipQueueMiB = Has(nameof(s.AudioClipQueueMiB)) ? s.AudioClipQueueMiB : fallback.AudioClipQueueMiB
        }};
    }

    public SettingsDocument Prepare(SettingsDocument submitted) {
        if(submitted.Settings is null) throw new SettingsException("Missing settings.");
        if(nativeOnly && !submitted.Settings.NativeLlamaEnabled)
            throw new SettingsException("The standalone desktop has no Ollama endpoint. Configure an Ollama upstream to use both backends.");
        // Validate shape before key preservation; keys may intentionally be null.
        if(submitted.Settings.Providers is null || submitted.Settings.Providers.Any(p=>p is null)) throw new SettingsException("Invalid providers.");
        var settings=submitted.Settings.PreserveKeys(Current.Settings); RuntimeSettings.Validate(settings);
        return new(checked(Current.Revision+1),settings.NormalizeInstantPriority()) {
            // Never accept the inactive selection from an API client.
            InactiveModels = settings.NativeLlamaEnabled == Current.Settings.NativeLlamaEnabled
                ? Current.InactiveModels : BackendModels.Capture(Current.Settings)
        };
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
