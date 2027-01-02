using LocalFirstAiGateway.Audio;
using LocalFirstAiGateway.Deferred;
using LocalFirstAiGateway.Statistics;
using LocalFirstAiGateway.Pricing;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Routing;
using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Scheduling;
using LocalFirstAiGateway.Power;
using LocalFirstAiGateway.Web;
using Microsoft.AspNetCore.Http.Features;

// Explicit offline recovery command: never print or overwrite plaintext credentials.
if(args.Length==3 && args[0]=="--export-rollback-settings") {
    EncryptedSettings.ExportForRollback(args[1],args[2]); return;
}
var builder = WebApplication.CreateBuilder(args);
var logBuffer = new LogRingBuffer();
builder.Logging.AddProvider(new RingBufferLoggerProvider(logBuffer));
builder.WebHost.ConfigureKestrel(o => o.Limits.MaxRequestBodySize = 64 * 1024 * 1024);
var config = builder.Configuration.GetSection("Gateway");
if (!Uri.TryCreate(config["Upstream"], UriKind.Absolute, out var upstream)
    || (upstream.Scheme != "http" && upstream.Scheme != "https")
    || string.IsNullOrEmpty(upstream.Host))
    throw new InvalidOperationException("Configure Gateway:Upstream with an absolute HTTP(S) URL.");
var macText = config["Mac"];
if (string.IsNullOrWhiteSpace(macText))
    throw new InvalidOperationException("Configure Gateway:Mac with the target computer's MAC address.");
var mac = Convert.FromHexString(macText.Replace(":", "").Replace("-", ""));
if (mac.Length != 6 || mac.All(b => b == 0)) throw new InvalidOperationException("Invalid MAC address.");
if (!IPAddress.TryParse(config["Broadcast"], out var broadcast) || broadcast.AddressFamily != AddressFamily.InterNetwork)
    throw new InvalidOperationException("Configure Gateway:Broadcast with an IPv4 broadcast address.");
var allowedNetworks = (config.GetSection("AllowedNetworks").Get<string[]>() ?? [])
    .Select(System.Net.IPNetwork.Parse).ToArray();
if (allowedNetworks.Any(network => network.BaseAddress.AddressFamily != AddressFamily.InterNetwork))
    throw new InvalidOperationException("Gateway:AllowedNetworks must contain IPv4 CIDR ranges.");
var cacheDir = config["CacheDirectory"]!;
Directory.CreateDirectory(cacheDir);
using var client = new HttpClient(new SocketsHttpHandler {
    ConnectTimeout = TimeSpan.FromSeconds(2), PooledConnectionIdleTimeout = TimeSpan.FromSeconds(15),
    AllowAutoRedirect = false, UseProxy = false, UseCookies = false
}) { Timeout = Timeout.InfiniteTimeSpan };
var store = new SettingsStore(builder.Configuration["Management:StateFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".settings.json",
    RuntimeSettings.FromLegacy(builder.Configuration), nativeOnly: upstream.Port==11437);
var settings = store.Current.Settings;
var agentToken = builder.Configuration["PowerAgent:Token"];
if (settings.NativeLlamaEnabled && string.IsNullOrEmpty(agentToken))
    throw new InvalidOperationException("Set PowerAgent:Token to the desktop pairing token for native inference.");
var nativeTransport = new NativeDesktopTransport(upstream, agentToken, () => Volatile.Read(ref settings)) {
    InnerHandler = new SocketsHttpHandler {
        ConnectTimeout = TimeSpan.FromSeconds(2), PooledConnectionIdleTimeout = TimeSpan.FromSeconds(15),
        AllowAutoRedirect = false, UseProxy = false, UseCookies = false
    }
};
using var localClient = new HttpClient(nativeTransport) { Timeout = Timeout.InfiniteTimeSpan };
var desktopProtection=new DesktopProtection();
var gpuWork=new GpuWorkTracker();
var runnerCancellation=new RunnerCancellation();
var models = new ModelLibrary(localClient,upstream,Path.TrimEndingDirectorySeparator(cacheDir)+".model-jobs.json",()=>Volatile.Read(ref settings).NativeLlamaEnabled);
var residentModels=new ResidentModelManager(models,desktopProtection);
GamingEvictionStatus gamingEviction=new("disabled",0,null,null);
Task? modelWork=null;
VoiceAudio? voiceAudio=null;
var scheduler = new InferenceScheduler(settings.QueueLimit, TimeSpan.FromSeconds(settings.PriorityAgingSeconds), preemptDeferredForInstant:settings.PreemptDeferredForInstant,preemptBufferedForInstant:settings.PreemptBufferedForInstant,instantQueueReserve:settings.InstantQueueReserve,voiceHoldSeconds:settings.VoiceConversationHoldSeconds,voiceSessionMaxSeconds:settings.VoiceSessionMaxSeconds);
var defaultPriority = RuntimeSettings.Priority(settings.DefaultPriority);
var admission = new object();
var operations = new Operations(windowsUpdatePath: Path.TrimEndingDirectorySeparator(cacheDir)+".windows-update-reservation");
var installedVersionFile = Path.Combine(AppContext.BaseDirectory,".release-version");
var installedVersion = File.Exists(installedVersionFile) ? File.ReadAllText(installedVersionFile).Trim() : null;
var updaterStatusPath = builder.Configuration["Management:UpdaterStatusFile"] ?? "/var/lib/local-first-ai-gateway-updater-public/status.json";
var admitted = 0;
var switchingBackend = false;
long metadataRevalidateTicks=0;
var inferenceAdmitted = 0;
// Guarded by admission. A bounded detached attempt may survive a compatible
// continuation; unrelated, higher-priority or local-only work can preempt it.
BackgroundPreparation? losingLocalWarmup = null;
void ReconcileBackground(string path,string? conversation,int? context,InferencePriority priority,bool cloudPermitted,Guid epoch,bool allowShare=true) {
    lock(admission) {
        if(losingLocalWarmup is not {} work || (allowShare && work.CanShare(path,conversation,context,priority,cloudPermitted,epoch))) return;
        work.Cancel("new_inference"); losingLocalWarmup=null;
    }
}
var detachedWarmups=new List<Task>();
if (!string.IsNullOrEmpty(agentToken) && agentToken.Length < 32) throw new InvalidOperationException("Power agent token must contain at least 32 characters.");
var agentHash = string.IsNullOrEmpty(agentToken) ? null : SHA256.HashData(Encoding.UTF8.GetBytes(agentToken));

var managementToken = builder.Configuration["Management:Token"];
if (!string.IsNullOrEmpty(managementToken) && managementToken.Length < 32) throw new InvalidOperationException("Management token must contain at least 32 characters.");
var tokenHash = string.IsNullOrEmpty(managementToken) ? null : SHA256.HashData(Encoding.UTF8.GetBytes(managementToken));
var inferenceToken = builder.Configuration["Inference:Token"];
if (!string.IsNullOrEmpty(inferenceToken) && (inferenceToken.Length < 32 || inferenceToken.Any(char.IsWhiteSpace) || inferenceToken == managementToken || inferenceToken == agentToken))
    throw new InvalidOperationException("Inference token must be distinct, at least 32 characters and contain no whitespace.");
var inferenceHash = string.IsNullOrEmpty(inferenceToken) ? null : SHA256.HashData(Encoding.UTF8.GetBytes(inferenceToken));
using var wakeLock = new SemaphoreSlim(1);
using var wakeProbeSignal = new SemaphoreSlim(0, 1);
using var gpuAttributionSignal = new SemaphoreSlim(0, 1);
void PulseSignal(SemaphoreSlim signal) { try { if (signal.CurrentCount == 0) signal.Release(); } catch (ObjectDisposedException) { } catch (SemaphoreFullException) { } }
var app = builder.Build();
var log = app.Logger;
var power = new PowerCoordinator(agentHash is not null, log: message => log.LogInformation("{PowerDecision}",message));
var exchangeRates=new ExchangeRates(Path.TrimEndingDirectorySeparator(cacheDir)+".exchange-rates.json",client,log);
var usage = new UsageLedger(builder.Configuration["Management:UsageFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".usage.json", log,exchangeRate:cfg=>exchangeRates.View(cfg).UsdToEur);
var electricity = new ElectricityTracker();
var conversations = new ConversationTracker();
var utteranceDeduplicator = new VoiceUtteranceDeduplicator();
using var arbitrationLedger = new VoiceArbitrationLedger();
using var acknowledgements = new VoiceAcknowledgements();
var toolRouteLedger = new ToolCallRouteLedger();
var localLatency = new LocalLatencyTracker();
var voiceLatency = new VoiceOfferLatencyTracker();
RunnerContext ContextFor(bool native) => new(Path.TrimEndingDirectorySeparator(cacheDir) +
    (native ? ".native-runner-context.json" : ".runner-context.json"), log);
var runnerContext=ContextFor(settings.NativeLlamaEnabled);
var release = installedVersion ?? "v" + typeof(PerformanceStamp).Assembly.GetName().Version!.ToString(3);
// Do not take the admission lock while holding either SQLite store lock.
int ArchiveDays() => Volatile.Read(ref settings).PerformanceRetentionDays;
var activeStamp = new PerformanceStamp(release,store.Current.Revision,null,null,null);
PerformanceStamp Stamp() => Volatile.Read(ref activeStamp);
var history = new RequestHistory(builder.Configuration["Management:HistoryFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".history.sqlite3", log) { Stamp = Stamp, Series = new(false, ArchiveDays) };
var voiceRuns = new VoiceRunTelemetryStore(builder.Configuration["Management:VoiceRunsFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".voice-runs.sqlite3", log) { Stamp = Stamp, Series = new(true, ArchiveDays) };
var voiceAudioClips = new VoiceAudioClipStore(builder.Configuration["Management:VoiceAudioClipsFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".voice-audio-clips.sqlite3", log);
await using var clipWriter = new VoiceClipWriter(voiceAudioClips,log);
var voicePrep = new VoicePreparationCoordinator();
Guid? whisperPreloadedForWakeId = null;
var prefill = new VoicePrefill();
var deferred = new DeferredStore(builder.Configuration["Management:DeferredFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".deferred.json", log);
// Active durable attempts stay registered until their transport drains. Guarded by admission.
var deferredAttempts = new Dictionary<(Guid Id,string Route),CancellationTokenSource>();
using var deferredLocalSignal = new DeferredSignal();
using var deferredCloudSignal = new DeferredSignal();
void SignalDeferred() { deferredLocalSignal.Pulse(); deferredCloudSignal.Pulse(); }
var pricing = new PriceCatalog(builder.Configuration["Management:PricingFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".pricing.json",client,log);
RuntimeSettings CurrentSettings() { lock(admission) return settings; }
var pricingPoll = pricing.RunAsync(CurrentSettings,app.Lifetime.ApplicationStopping);
var exchangePoll=exchangeRates.RunAsync(CurrentSettings,app.Lifetime.ApplicationStopping);
using var localGate = new SemaphoreSlim(1);
var pollLifetime = CancellationTokenSource.CreateLinkedTokenSource(app.Lifetime.ApplicationStopping);
void OnModelInvalidated(string model) { localLatency.InvalidateModel(model); voiceLatency.InvalidateModel(model); conversations.InvalidateModel(model); }
var configuredAudioModelsDir = config["AudioModelsDirectory"] ?? Path.Combine(cacheDir, "audio-models");
var configuredAudioTseEndpoint = config["AudioTseEndpoint"];
var audioModelHttpClient = new HttpClient(new SocketsHttpHandler
{
    AllowAutoRedirect = true,
    MaxAutomaticRedirections = 5,
    UseProxy = false,
    UseCookies = false
})
{ Timeout = TimeSpan.FromMinutes(3) };
audioModelHttpClient.DefaultRequestHeaders.UserAgent.ParseAdd("LocalFirstAiGateway");
var audioModelManager = new AudioModelManager(configuredAudioModelsDir, audioModelHttpClient, log);
var wyomingStt = new WyomingSttClient();
var desktopAudioClient = new HttpDesktopAudioClient(client);
AudioPipelineCoordinator? audioPipeline = null;
var voiceGpu=new VoiceGpuArbiter(client,agentToken,models,()=>audioPipeline?.AgentTseState()??default);
nativeTransport.Gpu=voiceGpu;
async Task<IAsyncDisposable?> BeforeModelLoad(string model,int? context,CancellationToken ct) {
    var cfg=CurrentSettings();
    if(voiceGpu.Supported(cfg)) return await voiceGpu.Reserve(model,context,cfg.NativeLlamaEnabled,cfg,ct);
    if(audioPipeline!=null) {
        if(audioPipeline.AgentTseState().Report?.Provider=="VoxLock-CPU")
            await audioPipeline.UnloadDesktopWhisperGpuAsync(cfg,"model_load",ct);
        else await audioPipeline.NotifyModelLoadStartingAsync(cfg,"model_load",ct);
    }
    return null;
}
var router = new HybridRouter(settings, client, upstream, localGate,
    ct => EnsureAwake(ct, null), pollLifetime.Token, log, usage, pricing, WaitForPowerTransition, AllowWarmup, WaitForGpuCapacity, gpuWork.Enter, deferredLocalSignal.Pulse, CaptureGamingColdLoad, ConfirmGamingColdLoad,runnerContext,gpuWork.MarkCancelled,residentModels,desktopProtection,Probe,OnModelInvalidated,BeforeModelLoad,localClient);
var readinessPoll = router.PollAsync();
(RuntimeSettings Settings, HybridRouter Router) CurrentSnapshot() { lock(admission) return (settings, router); }
VoxLockEligibility EvaluateVoxLockEligibility(RuntimeSettings cfg) {
    if (!cfg.AudioPipelineEnabled) return new(false, "pipeline_disabled", null, null, null);
    if (!cfg.AudioGpuTseEnabled) return new(false, "disabled", null, null, null);
    bool hasExplicitOverride = !string.IsNullOrWhiteSpace(configuredAudioTseEndpoint);
    HybridRouter observedRouter;
    bool agentOnline;
    bool windowsUpdating;
    DesktopProtectionStatus prot;
    lock (admission) {
        observedRouter = router;
        agentOnline = power.AgentOnline(cfg);
        prot = ProtectionStatus();
        windowsUpdating = operations.WindowsUpdateActive;
    }
    if (!hasExplicitOverride && !agentOnline) return new(false, "pc_asleep", null, null, null);
    if (prot.BlockLocal || windowsUpdating) return new(false, "desktop_protected", null, null, null);
    var (tseOnline, agentEndpoint, agentReport) = audioPipeline?.AgentTseState() ?? (false, null, null);
    bool isCpuProvider = !hasExplicitOverride && string.Equals(agentReport?.Provider, "VoxLock-CPU", StringComparison.OrdinalIgnoreCase);
    long? freeVramMiB = null;
    if (desktopProtection.Memory(cfg.GpuAttributionMaxAgeSeconds) is { } mem)
        freeVramMiB = Math.Max(0, (mem.Total - mem.Used) / 1_048_576L);
    else if (agentReport?.FreeVramMiB is long reportedFree)
        freeVramMiB = reportedFree;
    if (!isCpuProvider) {
        if (observedRouter.Warming) return new(false, "llm_warming", null, null, freeVramMiB);
        if (!observedRouter.LatestReady && !observedRouter.HasAnyResidentModel) return new(false, "llm_not_resident", null, null, freeVramMiB);
        bool sidecarAlreadyRunning = !hasExplicitOverride && agentReport is { SidecarRunning: true };
        int effectiveMinFreeVramMiB = sidecarAlreadyRunning
            ? Math.Max(512, cfg.AudioGpuTseMinFreeVramMiB - 512)
            : cfg.AudioGpuTseMinFreeVramMiB;
        if (freeVramMiB is long free && free < effectiveMinFreeVramMiB)
            return new(false, "vram_insufficient", null, null, free);
        if (freeVramMiB is null && cfg.DesktopProtectionEnabled)
            return new(false, "vram_unknown", null, null, null);
    }
    var endpoint = hasExplicitOverride ? configuredAudioTseEndpoint : (tseOnline ? agentEndpoint : null);
    if (string.IsNullOrWhiteSpace(endpoint))
        return new(false, "tse_unavailable", null, null, freeVramMiB);
    if (!hasExplicitOverride && agentReport is { ModelReady: false })
        return new(false, "tse_model_missing", endpoint, agentToken, freeVramMiB);
    return new(true, null, endpoint, agentToken, freeVramMiB);
}
audioPipeline = new AudioPipelineCoordinator(
    audioModelManager,
    wyomingStt,
    desktopAudioClient,
    EvaluateVoxLockEligibility,
    log,
    telemetry => {
        var cfg = CurrentSettings();
        bool hasUnprocessed = cfg.AudioClipRetentionEnabled && telemetry.UnprocessedPcm is { Length: >= 2 };
        bool hasProcessed = cfg.AudioClipRetentionEnabled && telemetry.ProcessedPcm is { Length: >= 2 };
        var runKey = voiceRuns.RecordAudioTurn(
            telemetry.SatelliteEntity,
            telemetry.VoiceRunId,
            telemetry.EndpointReason,
            telemetry.ListenMs,
            telemetry.EndpointLatencyMs,
            telemetry.SmartTurnMs,
            telemetry.SpeakerGateMs,
            telemetry.GpuTseUsed,
            telemetry.GpuTseSkipReason,
            telemetry.UpstreamSttMs,
            cfg.VoiceTelemetryRetentionDays,
            cfg.VoiceTelemetryMaxRows,
            telemetry.VoiceSessionId,
            hasUnprocessed,
            hasProcessed,
            telemetry.SttBackend,
            telemetry.SmartTurnBackend,
            telemetry.SmartTurnProbability,
            telemetry.SmartTurnEvaluations, telemetry.Pauses, telemetry.Selection, telemetry.Preview);
        if (cfg.AudioClipRetentionEnabled && !string.IsNullOrWhiteSpace(runKey) && (hasUnprocessed || hasProcessed))
            clipWriter.TryQueue(runKey,telemetry,cfg);
    },
    enterGpuWork: gpuWork.Enter,
    agentBearerTokenProvider: () => agentToken, prefill: prefill);
_ = Task.Run(() => audioPipeline.PreloadLocalSttAsync(CurrentSettings(), app.Lifetime.ApplicationStopping));
var inference = new HashSet<string>(EndpointPolicy.InferencePaths,StringComparer.Ordinal);
var discovery = new HashSet<string>(StringComparer.Ordinal) {
    "/api/tags", "/api/version", "/v1/models"
};
var hop = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
    "Connection", "Keep-Alive", "Transfer-Encoding", "TE", "Trailer", "Upgrade",
    "Proxy-Authenticate", "Proxy-Authorization", "Proxy-Connection", "Server"
};

// LAN only. Do not trust X-Forwarded-For supplied by clients.
app.Use(async (ctx, next) => {
    var ip = ctx.Connection.RemoteIpAddress;
    if (ip?.IsIPv4MappedToIPv6 == true) ip = ip.MapToIPv4();
    if (ip is null || (!IPAddress.IsLoopback(ip) &&
        !(ip.AddressFamily == AddressFamily.InterNetwork && allowedNetworks.Any(network => network.Contains(ip))))) {
        ctx.Response.StatusCode = 403;
        return;
    }
    await next(ctx);
});
// A separate agent credential cannot change settings or access management endpoints.
app.Use(async (ctx, next) => {
    if (!ctx.Request.Path.StartsWithSegments("/gateway/agent")) { await next(ctx); return; }
    ctx.Response.Headers.CacheControl = "no-store";
    if (agentHash is null) { await Error(ctx, 503, "Power agent API disabled."); return; }
    var auth = ctx.Request.Headers.Authorization; var value = auth.ToString();
    if (auth.Count != 1 || !value.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase) ||
        !CryptographicOperations.FixedTimeEquals(agentHash, SHA256.HashData(Encoding.UTF8.GetBytes(value[7..])))) {
        await Error(ctx, 401, "Agent authentication required."); return;
    }
    long maxAgentBytes = ctx.Request.Path.Equals("/gateway/agent/logs", StringComparison.OrdinalIgnoreCase) ? 262_144 : 4096;
    var size = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if (size is { IsReadOnly: false }) size.MaxRequestBodySize = maxAgentBytes;
    if (ctx.Request.ContentLength is { } len && len > maxAgentBytes) { await Error(ctx, 413, "Agent report too large."); return; }
    await next(ctx);
});
// Management is opt-in. Never expose the bearer token or API keys in responses.
app.Use(async (ctx, next) => {
    if (ctx.Request.Path.StartsWithSegments("/gateway/manage") || ctx.Request.Path.StartsWithSegments("/gateway/audio")) {
        ctx.Response.Headers.CacheControl = "no-store";
        if (tokenHash is null) { await Error(ctx, 503, "Management API is disabled."); return; }
        var auth = ctx.Request.Headers.Authorization;
        var value = auth.ToString();
        if (auth.Count != 1 || !value.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase) ||
            !CryptographicOperations.FixedTimeEquals(tokenHash, SHA256.HashData(Encoding.UTF8.GetBytes(value[7..])))) {
            await Error(ctx, 401, "Management authentication required."); return;
        }
        var version = ctx.Request.Headers["X-Gateway-Integration"].ToString();
        var schema = ctx.Request.Headers["X-Gateway-Entity-Schema"].ToString();
        if (Operations.ValidRelease(version) && schema is "simple" or "standard" or "extended" or "extended_compact" or "off")
            lock (admission) Volatile.Write(ref activeStamp,activeStamp with { Integration=version, Schema=schema });
        await next(ctx); return;
    }
    if (ctx.Request.Path.StartsWithSegments("/gateway/agent")) { await next(ctx); return; }
    // Separate optional inference credential, including discovery. Never forward it upstream.
    var path = ctx.Request.Path.Value ?? "";
    if (inferenceHash is not null && (inference.Contains(path) || discovery.Contains(path) || (path is "/api/show" or "/api/ps") || path.StartsWith("/v1/models/",StringComparison.Ordinal))) {
        var auth = ctx.Request.Headers.Authorization; var value = auth.ToString();
        if (auth.Count != 1 || !value.StartsWith("Bearer ",StringComparison.OrdinalIgnoreCase) ||
            !CryptographicOperations.FixedTimeEquals(inferenceHash,SHA256.HashData(Encoding.UTF8.GetBytes(value[7..])))) {
            ctx.Response.Headers["WWW-Authenticate"] = "Bearer"; await Error(ctx,401,"Inference authentication required."); return;
        }
    }
    // Hold a logical admission lease for all proxy requests. Config commits are allowed only
    // when no work (including independent warmup) can observe partially replaced settings.
    var isWork = HttpMethods.IsPost(ctx.Request.Method) && inference.Contains(ctx.Request.Path.Value ?? "");
    bool blocked;
    lock (admission) {
        blocked = switchingBackend || (isWork && operations.GatewayBlocked);
        if (!blocked) {
            admitted++;
            if (isWork) {
                prefill.Cancel();
                inferenceAdmitted++;
                if (!operations.WindowsUpdateActive) power.ObserveWork(true);
            }
        }
    }
    var observed = CurrentSettings();
    var requestStamp = Stamp();
    bool isZeroLog = ConversationPrivacy.IsZeroLog(ctx.Request.Headers);
    if (isZeroLog) {
        ctx.Response.Headers.CacheControl = "no-store";
        ctx.Response.Headers[ConversationPrivacy.ScopeHeaderName] = ConversationPrivacy.ZeroLogHeaderValue;
    }
    RequestObservation? observation = null;
    var voiceSession = isWork && !isZeroLog ? scheduler.VoiceProcessingSession() : null;
    var voiceCorrelation = isWork && !isZeroLog ? scheduler.VoiceCorrelationSession() : null;
    if (isWork && !isZeroLog && (voiceSession is not null || voiceCorrelation is not null || observed.HistoryEnabled || ctx.Request.Path == "/api/chat" || ctx.Request.Path == "/v1/chat/completions")) {
        observation = new RequestObservation(ctx, observed.HistoryEnabled && observed.HistoryContentEnabled);
        observation.SetToolRouteObserver((route, calls) => toolRouteLedger.RecordFromToolCalls(route, calls));
        if (voiceCorrelation is not null) {
            observation.SatelliteKey = voiceCorrelation.Satellite;
            observation.VoiceRunKey = VoiceRunTelemetryStore.KeyFor(voiceCorrelation.Satellite, voiceCorrelation.Id, voiceCorrelation.RunId);
            observation.VoiceCorrelationQuality = "inferred_unique";
        }
        ctx.Items[typeof(RequestObservation)] = observation;
        ctx.Response.Headers["X-Gateway-Request-Id"] = observation.Id.ToString();
    }
    bool failed = false;
    try {
        if (blocked) { await Error(ctx,503,"Gateway is draining or in maintenance mode."); return; }
        await next(ctx);
    } catch { failed = true; throw; }
    finally {
      try {
        if (voiceSession is {} voice && observation?.Priority=="instant" && !failed && !ctx.RequestAborted.IsCancellationRequested && ctx.Response.StatusCode is >=200 and <300)
            scheduler.EstimateVoiceSpeech(voice.Satellite,voice.Id,observation.AnswerWordCount ?? (int)Math.Min(240,observation.OutputTokens.GetValueOrDefault()*0.8));
        if (observation is not null && !ctx.Items.ContainsKey("durable-admission-released")) {
            var row = observation.Complete(ctx.Response.StatusCode,ctx.RequestAborted.IsCancellationRequested,failed);
            if (observed.HistoryEnabled) history.Record(row with { WithTools = observation.HasToolsInput, Stamp = requestStamp },observed.HistoryRetentionDays,observed.HistoryMaxRows);
            if (observation.VoiceRunKey is not null) {
                voiceRuns.CorrelateGatewayRequest(row, observation.VoiceRunKey, observation.VoiceCorrelationQuality ?? "inferred_unique", observation.IsContinuation, observation.HasToolsInput, observed.VoiceTelemetryRetentionDays, observed.VoiceTelemetryMaxRows);
            }
        }
      } finally { observation?.MarkHistoryPersisted(); if (!blocked && !ctx.Items.ContainsKey("durable-admission-released")) lock (admission) {
        admitted--;
        if (isWork) { inferenceAdmitted--; power.ObserveWork(PowerBusy()); deferredLocalSignal.Pulse(); }
    } } }
});
app.MapPost("/gateway/manage/voice/session", async (HttpContext ctx) => {
    var size = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if (size is { IsReadOnly: false }) size.MaxRequestBodySize = 16384;
    if (ctx.Request.ContentLength is > 16384) return Results.Json(new { error = "Voice session report too large." }, statusCode: 413);
    VoiceRunEventInput? report;
    string? validationError = null;
    Guid? parsedReqId = null;
    try {
        using var buffer = new MemoryStream(); var bytes = new byte[4096]; int n;
        while ((n = await ctx.Request.Body.ReadAsync(bytes.AsMemory(), ctx.RequestAborted)) != 0) {
            if (buffer.Length + n > 16384) return Results.Json(new { error = "Voice session report too large." }, statusCode: 413);
            buffer.Write(bytes, 0, n);
        }
        report = JsonSerializer.Deserialize<VoiceRunEventInput>(buffer.ToArray(), SettingsStore.Json);
    } catch (JsonException) { return Results.BadRequest(new { error = "Invalid voice session report." }); }
    if (report is null || !VoiceRunTelemetryStore.ValidEvent(report, out parsedReqId, out validationError))
        return Results.BadRequest(new { error = validationError ?? "Invalid voice session report." });

    bool deduplicated;
    double voiceHoldRemainingSeconds;
    Guid? prefillTicket=null;
    string prepOutcome = "none";
    string prepMode;
    int voiceHoldSeconds;
    int voiceTelemetryRetentionDays, voiceTelemetryMaxRows;
    int historyRetentionDays, historyMaxRows;
    lock(admission) {
        if (report.Profile is not null && (!settings.Profiles.ContainsKey(RuntimeSettings.CanonicalProfile(report.Profile)) || RuntimeSettings.CanonicalProfile(report.Profile) == "eventually"))
            return Results.BadRequest(new { error = "Invalid voice session profile." });
        var outcome = scheduler.ReportVoiceSession(report.Satellite, report.Session, report.Phase, report.Sequence, report.RunId, report.Profile, report.GroupKey, report.ArbitrationOutcome);
        if(!outcome.Accepted) return Results.BadRequest(new {error="Invalid voice session report or session limit reached."});
        deduplicated = outcome.Deduplicated;
        if(!deduplicated && (report.Phase is "processing" or "responding" || scheduler.ActiveListeningCount()==0)) prefill.Cancel();
        if(outcome.TriggerPreparation && !deduplicated && report.Phase=="listening" && scheduler.ActiveListeningCount()>=1 &&
           report.IsAnnouncement!=true && report.ContinuousListening!=true && report.IsWakeWordStartup!=true &&
           report.ArbitrationOutcome is not ("rejected" or "expired") && !switchingBackend && !operations.Blocked &&
           !power.Pending && inferenceAdmitted==0 && !ProtectionStatus().BlockLocal)
            prefillTicket=prefill.Offer(report.Satellite,report.Session,settings);
        if (outcome.CancelPreparation) {
            if (voicePrep.CancelPending("session_released_or_ended")) router.CancelProactiveWarmup();
        }
        if (outcome.TriggerPreparation && !outcome.Deduplicated) {
            var prepProfile = report.Profile is not null ? RuntimeSettings.CanonicalProfile(report.Profile) : settings.VoicePreparationProfile;
            var targetModel = router.TargetModelForProfile(prepProfile);
            var prepCtx = settings.VoicePreparationContextTokens > 0
                ? settings.VoicePreparationContextTokens
                : router.SelectContext(new JsonObject(), targetModel).Effective;
            bool isNonCapture = report.IsAnnouncement == true || report.ContinuousListening == true || report.IsWakeWordStartup == true;
            bool blocked = switchingBackend || operations.Blocked;
            bool powerPending = power.Pending;
            var protection = ProtectionStatus();
            bool protectionBlocked = protection.BlockLocal && !(settings.VoicePreparationMode == "wake_and_prepare" && settings.WakeEnabled && protection.State == "unknown");
            bool alreadyReady = !string.IsNullOrWhiteSpace(targetModel) && router.ReadyFor(targetModel, prepCtx);
            bool alreadyWarming = !string.IsNullOrWhiteSpace(targetModel) && router.IsModelPreparing(targetModel);
            bool busyReal = inferenceAdmitted > 0 || scheduler.Snapshot().Active;
            var decision = voicePrep.Evaluate(settings, report.Satellite, report.Session, report.Phase, isNonCapture, protectionBlocked, powerPending, blocked, alreadyReady, alreadyWarming, busyReal);
            prepOutcome = decision.Outcome;
            if (decision.ShouldStart && !string.IsNullOrWhiteSpace(targetModel)) {
                var prepCancel = voicePrep.BeginAttempt(targetModel);
                var activeRouter = router;
                var ttl = TimeSpan.FromSeconds(settings.VoicePreparationTtlSeconds);
                bool instantPrep = prepProfile is "instant" or "voice" or "voice-private";
                var prepTask = Task.Run(async () => {
                    bool ok = false;
                    try {
                        ok = await activeRouter.StartWarmupForModel(targetModel, force: false, observer: null, requiredContext: prepCtx, learnContext: prepCtx is not null, allowWakeOverride: decision.AllowWake, isProactivePrep: true, instant: instantPrep, ttl: ttl, externalCancel: prepCancel);
                        if (ok) {
                            RuntimeSettings? preloadCfg = null;
                            lock (admission) {
                                // Only preload Whisper GPU after a gateway-initiated wake (never on manual PC wakes).
                                if (power.OwnershipState == "claimed" && power.CurrentWakeId is Guid wakeId &&
                                    wakeId != whisperPreloadedForWakeId && !ProtectionStatus().BlockLocal && !operations.Blocked) {
                                    whisperPreloadedForWakeId = wakeId;
                                    preloadCfg = settings;
                                }
                            }
                            if (preloadCfg is not null)
                                _ = audioPipeline.PreloadDesktopWhisperGpuAsync(preloadCfg, "gateway_wake_voice_prep", app.Lifetime.ApplicationStopping);
                        }
                    } finally {
                        voicePrep.CompleteAttempt(ok, activeRouter.WarmupStage);
                    }
                });
                detachedWarmups.RemoveAll(t => t.IsCompleted);
                detachedWarmups.Add(prepTask);
            }
        }
        voiceHoldRemainingSeconds = scheduler.Snapshot().VoiceHoldRemainingSeconds;
        prepMode = settings.VoicePreparationMode;
        voiceHoldSeconds = settings.VoiceConversationHoldSeconds;
        voiceTelemetryRetentionDays = settings.VoiceTelemetryRetentionDays;
        voiceTelemetryMaxRows = settings.VoiceTelemetryMaxRows;
        historyRetentionDays = settings.HistoryRetentionDays;
        historyMaxRows = settings.HistoryMaxRows;
        power.ObserveWork(PowerBusy()); deferredLocalSignal.Pulse();
    }
    // Track correlated playback and expire stale arbitration references on terminal phases.
    if (report.Phase == "responding" || report.PlaybackStartMonotonic is not null) {
        utteranceDeduplicator.RecordPlayback(report.Satellite, active: true);
    }
    if (report.PlaybackFinishMonotonic is not null || report.Phase is "idle" or "idle_estimated" or "release" or "cancelled" or "error") {
        utteranceDeduplicator.RecordPlayback(report.Satellite, active: false);
    }
    if (report.Phase is "idle" or "idle_estimated" or "release" or "cancelled" or "expired" or "error") {
        arbitrationLedger.Clear(report.Satellite, report.Session);
    }
    // Persist SQLite telemetry outside the global admission lock so disk I/O never stalls inference or heartbeats.
    var run = voiceRuns.ObserveEvent(report, parsedReqId, prepOutcome, voiceTelemetryRetentionDays, voiceTelemetryMaxRows);
    if (parsedReqId is Guid reqId && run?.GatewayRequestId == reqId && run.CorrelationQuality == "explicit" &&
        history.BindVoiceRun(reqId, run, historyRetentionDays, historyMaxRows) is {} histRow) {
        voiceRuns.CorrelateGatewayRequest(histRow, run.RunKey, "explicit", histRow.Continued ?? (histRow.Handover?.Mode is "local_affinity" or "resident_local_first"), histRow.WithTools == true, voiceTelemetryRetentionDays, voiceTelemetryMaxRows);
    }
    return Results.Json(new {
        accepted = true,
        deduplicated,
        voiceHoldRemainingSeconds,
        preparationOutcome = prepOutcome,
        prefillTicket,
        capabilities = new { protocolVersion = 1, runEvents = true, endpointTiming = true, deviceActionTiming = true, arbitrationDecisions = true, preparationMode = prepMode, holdSeconds = voiceHoldSeconds }
    });
});
app.MapPost("/gateway/manage/voice/prefill", async (PrefillInput input,CancellationToken ct) => {
    RuntimeSettings cfg;
    HybridRouter selected;
    CancellationTokenSource? work;
    lock(admission) {
        cfg=settings;
        selected=router;
        work=prefill.Start(input,cfg,ct);
    }
    if(work==null) return Results.Json(new {outcome="stale"});
    string outcome="skipped";
    string? reason=null;
    string? detail=null;
    string? targetModel=null;
    int count=0;
    bool held=false,dispatched=false,released=true;
    var startedAt=System.Diagnostics.Stopwatch.GetTimestamp();
    bool Allowed() {
        var session=scheduler.VoiceSessionFor(input.Satellite);
        return ReferenceEquals(settings,cfg) && session is {Phase:"listening"} && session.Id==input.Session &&
            scheduler.ActiveListeningCount()>=1 && !scheduler.Snapshot().Active && inferenceAdmitted==0 &&
            !operations.Blocked && !power.Pending && !switchingBackend && !ProtectionStatus().BlockLocal;
    }
    try {
        var alias=selected.Resolve(input.Alias);
        var profile=alias?.Name;
        var session=scheduler.VoiceSessionFor(input.Satellite);
        var expected=RuntimeSettings.CanonicalProfile(session?.Profile??cfg.VoicePreparationProfile);
        var model=selected.TargetModelForProfile(expected);
        targetModel=model;
        if(string.IsNullOrEmpty(model) || !cfg.Profiles.TryGetValue(expected,out var target) || target.LocalPool.Length!=0 ||
            (profile==null ? !HybridRouter.MatchesModel(input.Alias,model) : profile!=expected))
            { outcome="profile_mismatch"; reason=$"alias={input.Alias} expected={expected}"; return Results.Json(new {outcome,reason}); }
        var body=input.Prepare(model,profile=="instant",cfg);
        if(body==null) return Results.BadRequest();
        // Let normal voice preparation finish. Never load a model, change
        // context, wake a desktop or queue behind a foreground request here.
        long lastReadinessProbe = 0;
        while(true) {
            work.Token.ThrowIfCancellationRequested();
            bool readyNow;
            lock(admission) {
                if(!Allowed()) { outcome="busy"; reason="not_allowed_while_waiting"; return Results.Json(new {outcome,reason}); }
                readyNow = selected.ReadyFor(model,input.Context);
                if(readyNow && localGate.Wait(0)) {
                    held=true; admitted++; power.ObserveWork(true); break;
                }
            }
            if(!readyNow && (lastReadinessProbe==0 || System.Diagnostics.Stopwatch.GetElapsedTime(lastReadinessProbe).TotalMilliseconds >= 250)) {
                lastReadinessProbe = System.Diagnostics.Stopwatch.GetTimestamp();
                try { await selected.RefreshReadiness(work.Token); } catch (Exception) when (!work.Token.IsCancellationRequested) { }
            }
            await Task.Delay(25,work.Token);
        }
        using var tracked=gpuWork.Enter();
        dispatched=true;
        using var dispatchCts=CancellationTokenSource.CreateLinkedTokenSource(ct);
        using var yieldSignal=work.Token.Register(() => {
            dispatchCts.CancelAfter(TimeSpan.FromMilliseconds(Math.Max(50,cfg.VoicePrefillYieldMs)));
            _ = Task.Run(async () => {
                using var drainTimeout=new CancellationTokenSource(TimeSpan.FromMilliseconds(Math.Max(50,cfg.VoicePrefillYieldMs)));
                try { await nativeTransport.DrainAsync(drainTimeout.Token); } catch {}
            });
        });
        var res=await models.PrefillDetailed(body,false,dispatchCts.Token);
        if(res.Ok) {
            count=res.Tokens;
            if(work.IsCancellationRequested) {
                outcome="yielded";
                reason=count>0 ? "yielded_partial" : "cancelled_or_timeout";
            } else {
                outcome=count>0?"prepared":"no_prefix";
            }
            dispatched=false; // Already cleanly completed on the worker.
        } else if(res.StatusCode==409 && res.Reason=="already_warm") {
            outcome="already_warm";
            reason=res.Reason;
        } else if(res.StatusCode==409 && res.Reason=="worker_busy") {
            outcome="busy";
            reason=res.Reason;
        } else {
            outcome="unavailable";
            reason=res.Reason;
            detail=res.Detail;
        }
    } catch(OperationCanceledException) { outcome="yielded"; reason="cancelled_or_timeout"; }
    catch(Exception e) when(e is SettingsException or HttpRequestException or JsonException or IOException or InvalidOperationException) {
        outcome="unavailable";
        reason=e.GetType().Name;
    } finally {
        if(dispatched && work.IsCancellationRequested) {
            using var timeout=new CancellationTokenSource(TimeSpan.FromMilliseconds(cfg.VoicePrefillYieldMs));
            try { await nativeTransport.DrainAsync(timeout.Token); }
            catch(Exception e) when(e is OperationCanceledException or HttpRequestException or IOException) { released=false; }
        }
        lock(admission) {
            prefill.Finish(outcome,count,released,reason);
            if(held) { admitted--; localGate.Release(); power.ObserveWork(PowerBusy()); SignalDeferred(); }
        }
        var elapsedMs=Math.Round(System.Diagnostics.Stopwatch.GetElapsedTime(startedAt).TotalMilliseconds,1);
        if(outcome=="unavailable")
            log.LogWarning("Voice prefill unavailable: model={Model} ctx={Context} reason={Reason} detail={Detail} elapsedMs={ElapsedMs}",
                targetModel??input.Alias,input.Context,reason??"unknown",detail??"none",elapsedMs);
        else
            log.LogInformation("Voice prefill completed: outcome={Outcome} tokens={Tokens} model={Model} ctx={Context} reason={Reason} elapsedMs={ElapsedMs}",
                outcome,count,targetModel??input.Alias,input.Context,reason??"ok",elapsedMs);
    }
    return Results.Json(new {outcome,reason,tokens=count});
});
app.MapGet("/gateway/manage/voice/runs", (int? limit, int? offset, string? route, string? outcome, string? profile, string? model) => {
    var cfg = CurrentSettings();
    if (limit is < 1 or > 200 || offset is < 0 or > 100000 || new[] { route, outcome, profile, model }.Any(v => v is { Length: > 128 }))
        return Results.BadRequest(new { error = "Invalid voice runs filter." });
    return Results.Json(voiceRuns.List(limit ?? 50, offset ?? 0, route, outcome, profile, model, cfg.VoiceTelemetryRetentionDays, cfg.VoiceTelemetryMaxRows,
        voiceAudioClips, cfg.AudioClipRetentionDays, cfg.AudioClipMaxCount));
});
app.MapGet("/gateway/manage/voice/runs/{runKey}/audio/{variant}", (HttpContext ctx, string runKey, string variant) => {
    if (string.IsNullOrWhiteSpace(runKey) || runKey.Length > 256 || runKey.Any(char.IsControl))
        return Results.BadRequest(new { error = "Invalid voice run key." });
    if (variant is not ("unprocessed" or "processed"))
        return Results.BadRequest(new { error = "Audio variant must be 'unprocessed' or 'processed'." });
    var cfg = CurrentSettings();
    var clip = voiceAudioClips.TryGetAudioClip(runKey, variant, cfg.AudioClipRetentionDays, cfg.AudioClipMaxCount);
    if (clip is null) return Results.NotFound(new { error = "Audio clip not found." });
    ctx.Response.Headers.CacheControl = "no-store";
    return Results.Bytes(clip.Bytes, clip.ContentType);
});
app.MapDelete("/gateway/manage/voice/runs", (bool? confirm) => {
    if (confirm != true) return Results.BadRequest(new { error = "Explicit confirmation required." });
    clipWriter.Delete(null);
    return Results.Json(new { deleted = voiceRuns.Delete(null) });
});
app.MapDelete("/gateway/manage/voice/runs/{runKey}", (string runKey) => {
    if (string.IsNullOrWhiteSpace(runKey) || runKey.Length > 256 || runKey.Any(char.IsControl))
        return Results.BadRequest(new { error = "Invalid voice run key." });
    clipWriter.Delete(runKey);
    return Results.Json(new { deleted = voiceRuns.Delete(runKey) });
});
app.MapPost("/gateway/manage/voice/verified", async (HttpContext ctx) => {
    if (!CurrentSettings().VoiceLocalAcknowledgements || ctx.Request.ContentLength is not (> 0 and <= 16384))
        return Results.BadRequest();
    try {
        var doc = await JsonNode.ParseAsync(ctx.Request.Body, cancellationToken:ctx.RequestAborted) as JsonObject;
        var session = doc?["satellite"] is JsonValue sv && sv.TryGetValue<string>(out var satellite)
            ? scheduler.VoiceSessionFor(satellite) : null;
        return Results.Json(new {registered=session is not null && acknowledgements.Register(doc!,session.Id)});
    } catch (Exception ex) when (ex is JsonException or ArgumentException or InvalidOperationException) {
        return Results.BadRequest();
    }
});
app.MapPost("/gateway/manage/voice/arbitration", async (HttpContext ctx) => {
    var size = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if (size is { IsReadOnly: false }) size.MaxRequestBodySize = 8192;
    if (ctx.Request.ContentLength is > 8192) return Results.Json(new { error = "Voice arbitration payload too large." }, statusCode: 413);
    try {
        using var buffer = new MemoryStream(); var bytes = new byte[4096]; int n;
        while ((n = await ctx.Request.Body.ReadAsync(bytes.AsMemory(), ctx.RequestAborted)) != 0) {
            if (buffer.Length + n > 8192) return Results.Json(new { error = "Voice arbitration payload too large." }, statusCode: 413);
            buffer.Write(bytes, 0, n);
        }
        var reg = JsonSerializer.Deserialize<VoiceArbitrationRegistration>(buffer.ToArray(), SettingsStore.Json);
        if (reg is null || !arbitrationLedger.Register(reg))
            return Results.BadRequest(new { error = "Invalid voice arbitration registration." });
        return Results.Json(new { registered = true, activeReferences = arbitrationLedger.ActiveCount });
    } catch (JsonException) {
        return Results.BadRequest(new { error = "Invalid voice arbitration payload." });
    }
});
app.MapDelete("/gateway/manage/voice/arbitration", (HttpContext ctx) => {
    string? sat = ctx.Request.Query.TryGetValue("satellite", out var sv) && sv.Count == 1 ? sv.ToString() : null;
    string? sess = ctx.Request.Query.TryGetValue("session", out var ssv) && ssv.Count == 1 ? ssv.ToString() : null;
    string? runId = ctx.Request.Query.TryGetValue("runId", out var rv) && rv.Count == 1 ? rv.ToString() : null;
    int cleared = arbitrationLedger.Clear(sat, sess, runId);
    return Results.Json(new { cleared });
});
app.MapPost("/gateway/manage/tool-route-check", async (HttpContext ctx) => {
    var size = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if (size is { IsReadOnly: false }) size.MaxRequestBodySize = 512;
    if (ctx.Request.ContentLength is > 512) return Results.Json(new { error = "Tool route check request too large." }, statusCode: 413);
    JsonObject? payload;
    try {
        using var buffer = new MemoryStream(); var bytes = new byte[512]; int n;
        while ((n = await ctx.Request.Body.ReadAsync(bytes.AsMemory(), ctx.RequestAborted)) != 0) {
            if (buffer.Length + n > 512) return Results.Json(new { error = "Tool route check request too large." }, statusCode: 413);
            buffer.Write(bytes, 0, n);
        }
        payload = JsonNode.Parse(buffer.ToArray()) as JsonObject;
    } catch (Exception ex) when (ex is JsonException or InvalidOperationException) {
        return Results.BadRequest(new { error = "Invalid tool route check payload." });
    }
    var fingerprint = payload?["fingerprint"] is JsonValue fv && fv.TryGetValue<string>(out var fp) ? fp : null;
    if (!ToolCallRouteLedger.IsValidFingerprint(fingerprint))
        return Results.BadRequest(new { error = "Invalid tool call fingerprint." });
    return Results.Json(new { route = toolRouteLedger.VerifyAndConsume(fingerprint) });
});
app.MapGet("/gateway/manage/settings", () => { lock (admission) return Results.Json(store.Public()); });
app.MapPut("/gateway/manage/settings", async (HttpContext ctx) => {
    if (ctx.Request.ContentLength is > 1048576) return Results.Json(new { error="Settings payload too large." },statusCode:413);
    SettingsDocument? submitted;
    try {
        // Bound chunked as well as fixed-length request bodies.
        using var buffer = new MemoryStream(); var bytes = new byte[8192]; int n;
        while ((n = await ctx.Request.Body.ReadAsync(bytes.AsMemory(), ctx.RequestAborted)) != 0) {
            if (buffer.Length + n > 1048576) return Results.Json(new { error="Settings payload too large." },statusCode:413);
            buffer.Write(bytes,0,n);
        }
        var raw=buffer.ToArray();
        submitted = SettingsStore.Deserialize(raw, CurrentSettings());
        // A pre-currency client must not reset an active EUR budget by omitting the new field.
        if(CurrentSettings().Currency=="EUR") {
            var incoming=(JsonNode.Parse(raw) as JsonObject)?.FirstOrDefault(p=>string.Equals(p.Key,"settings",StringComparison.OrdinalIgnoreCase)).Value as JsonObject;
            if(incoming is null || !incoming.Any(p=>string.Equals(p.Key,"currency",StringComparison.OrdinalIgnoreCase))) return Results.BadRequest(new {error="Explicit currency required for EUR settings."});
        }
    } catch (JsonException) { return Results.Json(new { error="Invalid settings JSON." },statusCode:400); }
    if (submitted is null || submitted.Settings is null) return Results.BadRequest(new { error="Settings document required." });
    if(submitted.Settings.Currency=="EUR" && submitted.Settings.UsdToEurRateMicros==0 && exchangeRates.View(submitted.Settings).UsdToEur is null && submitted.Revision==store.Current.Revision)
        await exchangeRates.RefreshAsync(true,ctx.RequestAborted);
    SettingsDocument updated;
    SettingsDocument previous;
    lock(admission) {
        if (PrepareSettings(submitted,out updated) is {} error) return error;
        previous=store.Current;
        if (updated.Settings.NativeLlamaEnabled == settings.NativeLlamaEnabled) return CommitSettings(updated);
        // Reserve admission and the execution slot without holding a monitor
        // over desktop I/O. Heartbeats and status remain available throughout.
        if (operations.Blocked || modelWork is {IsCompleted:false} || deferred.HasPending ||
            deferredAttempts.Count!=0 || runnerCancellation.Pending || detachedWarmups.Any(t=>!t.IsCompleted) ||
            !localGate.Wait(0)) return Results.Conflict(new {error="Finish pending desktop work before switching backends."});
        switchingBackend=true; admitted++; inferenceAdmitted++; power.ObserveWork(true);
    }
    try {
        using var limit=CancellationTokenSource.CreateLinkedTokenSource(ctx.RequestAborted,app.Lifetime.ApplicationStopping);
        limit.CancelAfter(TimeSpan.FromSeconds(8));
        if (previous.Settings.NativeLlamaEnabled) await nativeTransport.ShareAsync(limit.Token);
        var (installed,unshared)=await models.HandoffInventory(updated.Settings.NativeLlamaEnabled,limit.Token);
        updated=updated with { Settings=BackendModels.Restore(previous,updated.Settings,installed,unshared) };
        if (previous.Settings.NativeLlamaEnabled) await nativeTransport.UnloadAsync(limit.Token);
        else await models.ReleaseOllama(previous.Settings,limit.Token);
        limit.Token.ThrowIfCancellationRequested();
        lock(admission) return CommitSettings(updated);
    } catch (SettingsException ex) {
        return Results.Conflict(new {error=ex.Message});
    } catch (Exception ex) when (ex is HttpRequestException or OperationCanceledException or IOException or JsonException or InvalidOperationException) {
        log.LogWarning("Desktop backend handoff failed ({Type}).",ex.GetType().Name);
        return Results.Conflict(new {error="Could not verify the destination or release the active backend. Check both desktop services and retry."});
    } finally {
        lock(admission) {
            router.InvalidateReadiness();
            switchingBackend=false; admitted--; inferenceAdmitted--; localGate.Release();
            power.ObserveWork(PowerBusy()); SignalDeferred();
        }
    }
});
// Internal settings updates may change models but never switch transports.
IResult ApplySettings(SettingsDocument submitted) {
    lock(admission) {
        if (PrepareSettings(submitted,out var updated) is {} error) return error;
        if (updated.Settings.NativeLlamaEnabled!=settings.NativeLlamaEnabled)
            return Results.Conflict(new {error="Backend change requires a desktop handoff."});
        return CommitSettings(updated);
    }
}
IResult? PrepareSettings(SettingsDocument submitted, out SettingsDocument updated) {
    updated = submitted;
    if (submitted.Revision != store.Current.Revision) return Results.Conflict(new { error="Configuration revision changed; reload settings." });
    if (operations.DeploymentActive || operations.WindowsUpdateActive || power.Pending || admitted != 0 || router.Warming || router.CloudActive != 0 || scheduler.Snapshot().Active) return Results.Conflict(new { error="Gateway busy; retry when idle." });
    try {
        updated = store.Prepare(submitted);
        if (updated.Settings.NativeLlamaEnabled && string.IsNullOrEmpty(agentToken))
            throw new SettingsException("Native llama.cpp requires a paired Windows agent (PowerAgent:Token).");
        var rate=exchangeRates.View(updated.Settings.Currency=="EUR"?updated.Settings:settings).UsdToEur;
        updated=updated with {Settings=CurrencyBudget.Migrate(settings,updated.Settings,rate)};
        RuntimeSettings.Validate(updated.Settings);
    }
    catch (SettingsException ex) { return Results.BadRequest(new { error=ex.Message }); }
    return null;
}
// Caller holds admission and has validated the document, including the target inventory.
IResult CommitSettings(SettingsDocument updated) {
    var nextLifetime = CancellationTokenSource.CreateLinkedTokenSource(app.Lifetime.ApplicationStopping);
    var nextContext = switchingBackend ? ContextFor(updated.Settings.NativeLlamaEnabled) : runnerContext;
    var nextResidentModels = new ResidentModelManager(models,desktopProtection);
    var nextRouter = new HybridRouter(updated.Settings, client, upstream, localGate, ct => EnsureAwake(ct, null), nextLifetime.Token, log, usage, pricing, WaitForPowerTransition, AllowWarmup, WaitForGpuCapacity, gpuWork.Enter, deferredLocalSignal.Pulse, CaptureGamingColdLoad, ConfirmGamingColdLoad,nextContext,gpuWork.MarkCancelled,nextResidentModels,desktopProtection,Probe,OnModelInvalidated,BeforeModelLoad,localClient);
    var nextScheduler = new InferenceScheduler(updated.Settings.QueueLimit, TimeSpan.FromSeconds(updated.Settings.PriorityAgingSeconds), preemptDeferredForInstant:updated.Settings.PreemptDeferredForInstant,preemptBufferedForInstant:updated.Settings.PreemptBufferedForInstant,instantQueueReserve:updated.Settings.InstantQueueReserve,voiceHoldSeconds:updated.Settings.VoiceConversationHoldSeconds,voiceSessionMaxSeconds:updated.Settings.VoiceSessionMaxSeconds);
    try { store.Commit(updated); }
    catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or CryptographicException) { nextLifetime.Dispose(); return Results.Json(new { error="Unable to persist configuration." },statusCode:500); }
    Volatile.Write(ref activeStamp,activeStamp with { Revision=updated.Revision });
    var oldLifetime = pollLifetime; var oldPoll = readinessPoll;
    if (!updated.Settings.PowerManagementEnabled) power.Disable();
    voicePrep.CancelPending("settings_changed"); voicePrep.ResetCooldown();
    conversations.Clear(); // Always re-evaluate privacy and affinity after a settings change.
    var next = updated.Settings;
    if (settings.NativeLlamaEnabled != next.NativeLlamaEnabled ||
        (settings.NativeLlamaEnabled && (settings.NativeLlamaGpuLayers != next.NativeLlamaGpuLayers ||
         settings.NativeLlamaThreads != next.NativeLlamaThreads || settings.NativeLlamaContextTokens != next.NativeLlamaContextTokens ||
         settings.NativeLlamaMoeCacheMode != next.NativeLlamaMoeCacheMode || settings.NativeLlamaMoeCacheMiB != next.NativeLlamaMoeCacheMiB ||
         settings.NativeLlamaMoeCpuLayers != next.NativeLlamaMoeCpuLayers || settings.NativeLlamaMoeCacheCpuSharePercent != next.NativeLlamaMoeCacheCpuSharePercent ||
         settings.NativeLlamaMoeVramReserveMiB != next.NativeLlamaMoeVramReserveMiB || settings.NativeLlamaMoeCacheWarmup != next.NativeLlamaMoeCacheWarmup ||
         settings.NativeLlamaMoeDirectIo != next.NativeLlamaMoeDirectIo))) {
        localLatency.Clear();
        voiceLatency.Clear();
    } else nextRouter.PreserveCalibrationFrom(router, localLatency, voiceLatency);
    if(switchingBackend || settings.LocalModel!=updated.Settings.LocalModel || !settings.Profiles.SequenceEqual(updated.Settings.Profiles)) Interlocked.Exchange(ref metadataRevalidateTicks,DateTime.UtcNow.Ticks);
    power.CancelManualRestore();
    if (!updated.Settings.AudioClipRetentionEnabled || settings.AudioClipRetentionDays!=updated.Settings.AudioClipRetentionDays
        || settings.AudioClipMaxSeconds!=updated.Settings.AudioClipMaxSeconds || settings.AudioClipMaxCount!=updated.Settings.AudioClipMaxCount)
        clipWriter.CancelPending();
    Volatile.Write(ref settings, updated.Settings); residentModels=nextResidentModels; scheduler = nextScheduler; defaultPriority = RuntimeSettings.Priority(settings.DefaultPriority);
    if (switchingBackend) models.InvalidateInventory();
    runnerContext=nextContext; router = nextRouter; pollLifetime = nextLifetime; readinessPoll = router.PollAsync();
    oldLifetime.Cancel(); _ = oldPoll.ContinueWith(_ => oldLifetime.Dispose(), TaskScheduler.Default);
    SignalDeferred();
    return Results.Json(store.Public());
}
// Administrator-only model library. No discovery or job endpoint is exposed on the inference API.
app.MapGet("/gateway/manage/models", async (CancellationToken ct) => {
    var cfg=CurrentSettings(); ModelLibrary.Model[] local=[]; bool online=false;
    try { local=await models.Local(ct); online=true; } catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { }
    return Results.Json(new {online,canBenchmarkVoice=!string.IsNullOrEmpty(agentToken),canCompareBackends=upstream.Port!=11437 && !string.IsNullOrEmpty(agentToken),nativeLlamaEnabled=cfg.NativeLlamaEnabled,nativeLlamaMoeCacheMode=cfg.NativeLlamaMoeCacheMode,local=online?local:models.CachedInventory,activeModel=cfg.LocalModel,
        overrides=cfg.Profiles.Where(p=>!string.IsNullOrWhiteSpace(p.Value.LocalModelOverride)).ToDictionary(p=>p.Key,p=>ModelLibrary.Canonical(p.Value.LocalModelOverride)),
        jobs=models.Jobs,
        providers=ModelLibrary.Providers.Select(p=>new {p.Id,p.Name,keyConfigured=cfg.Providers.Any(x=>x.Endpoint==p.Endpoint && ModelLibrary.ValidKey(x.ApiKey))}),
        configured=cfg.Providers.SelectMany(p=>p.Models.Select(m=>new {provider=p.Id,providerPreset=ModelLibrary.Providers.FirstOrDefault(x=>x.Endpoint==p.Endpoint)?.Id,model=m.Model,m.Enabled,price=pricing.Quote(cfg,p,m)})),
        performance=history.ModelPerformance(),hardware=models.Hardware(),desktopProtection=ProtectionStatus()});
});
app.MapPost("/gateway/manage/models/discover", async (ModelDiscoveryRequest request,CancellationToken ct) => {
    var provider=ModelLibrary.Providers.FirstOrDefault(p=>p.Id==request.Provider);
    if(provider is null) return Results.BadRequest(new {error="Unknown provider."});
    var cfg=CurrentSettings(); var key=request.ApiKey??cfg.Providers.FirstOrDefault(p=>p.Endpoint==provider.Endpoint)?.ApiKey;
    if(!ModelLibrary.ValidKey(key)) return Results.BadRequest(new {error="Provider key required."});
    try {
        var discovered=await models.Discover(provider,key!,ct);
        var target=cfg.Providers.FirstOrDefault(p=>p.Endpoint==provider.Endpoint)??new CloudProvider(provider.Id,provider.Endpoint,null,false,1,[]);
        return Results.Json(new {models=discovered.Select(m=> {
            var quote=pricing.Quote(cfg,target,new CloudModel("catalog",m.Id));
            return m with {InputPrice=m.InputPrice??quote.Input,OutputPrice=m.OutputPrice??quote.Output,PriceSource=m.PriceSource??quote.Source};
        })});
    }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { return Results.Json(new {error="Provider discovery failed."},statusCode:502); }
});
app.MapPost("/gateway/manage/models/cloud", async (ModelAddRequest request,CancellationToken ct) => {
    var provider=ModelLibrary.Providers.FirstOrDefault(p=>p.Id==request.Provider);
    if(provider is null || request.Model is not {Length:>0 and <=256} || !request.Confirm) return Results.BadRequest(new {error="Confirm provider/model selection."});
    SettingsDocument snapshot; lock(admission) snapshot=store.Current;
    var cfg=snapshot.Settings; var existing=cfg.Providers.FirstOrDefault(p=>p.Endpoint==provider.Endpoint);
    var key=request.ApiKey??existing?.ApiKey;
    if(!ModelLibrary.ValidKey(key)) return Results.BadRequest(new {error="Provider key required."});
    ModelLibrary.Model? model;
    try { model=(await models.Discover(provider,key!,ct)).FirstOrDefault(m=>m.Id==request.Model); }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { return Results.Json(new {error="Provider validation failed."},statusCode:502); }
    if(model is null) return Results.BadRequest(new {error="Model is not in provider catalog."});
    if(existing?.Models.Any(m=>m.Model==model.Id)==true) return Results.Conflict(new {error="Model already configured."});
    var id=existing?.Id??provider.Id;
    if(existing is null && cfg.Providers.Any(p=>p.Id==id)) return Results.Conflict(new {error="Provider ID already in use."});
    var mid="model-"+Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(model.Id)))[..16].ToLowerInvariant();
    // Catalog inclusion alone is not consent to spend. Enable only on explicit request.
    if(request.Enable && existing is {Enabled:false} && existing.Models.Any(m=>m.Enabled)) return Results.Conflict(new {error="Review disabled provider before enabling additional models."});
    var added=new CloudModel(mid,model.Id,request.Enable,request.SupportsTools??(model.Capabilities?.Contains("tools")==true),request.SupportsJson??(model.Capabilities?.Contains("json")==true),true);
    var target=existing is null?new CloudProvider(id,provider.Endpoint,key,request.Enable,2,[added]):existing with {ApiKey=key,Enabled=existing.Enabled||request.Enable,Models=[..existing.Models,added]};
    CloudProvider[] nextProviders=existing is null?[..cfg.Providers,target]:cfg.Providers.Select(p=>p.Id==id?target:p).ToArray();
    return ApplySettings(new SettingsDocument(snapshot.Revision,cfg with {Providers=nextProviders}));
});
app.MapPost("/gateway/manage/models/browse", async (ModelBrowseRequest request,CancellationToken ct) => {
    try { return Results.Json(new {models=await models.Browse(request.Query,request.Family,ct)}); }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException or System.Text.RegularExpressions.RegexMatchTimeoutException) { return Results.Json(new {error="Public catalog unavailable. Enter an exact model tag."},statusCode:502); }
});
app.MapPost("/gateway/manage/models/remote-size", async (ModelDetailRequest request,CancellationToken ct) => {
    try { return Results.Json(await models.RemoteSize(request.Model,ct)); }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { return Results.Json(new ModelLibrary.Model(request.Model,Source:"unknown")); }
});
app.MapPost("/gateway/manage/models/detail", async (ModelDetailRequest request,CancellationToken ct) => {
    try { return Results.Json(await models.Detail(request.Model,ct)); }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { return Results.BadRequest(new {error="Model details unavailable."}); }
});
app.MapPost("/gateway/manage/models/voice-audio", async (VoiceAck ack,CancellationToken ct) => {
    VoiceAudio? audio;
    lock(admission) audio=voiceAudio;
    if(audio==null || audio.Job!=ack.Job) return Results.Json(new {finished=true});
    return Results.Json(await audio.Exchange(ack,ct));
});
app.MapPost("/gateway/manage/models/job", (ModelJobRequest request) => {
    if(!request.Confirm || !ModelLibrary.ValidModel(request.Model) || request.Kind is not ("select" or "pull" or "benchmark" or "compare" or "voice" or "delete" or "calibrate")) return Results.BadRequest(new {error="Confirm valid model operation."});
    lock(admission) {
        if(switchingBackend || modelWork is {IsCompleted:false}) return Results.Conflict(new {error="Another model job is pending."});
        if(request.Kind=="voice" ? string.IsNullOrEmpty(agentToken) || request.Voice?.Valid()!=true : request.Voice!=null)
            return Results.BadRequest(new {error="Invalid voice benchmark or unpaired desktop."});
        if(request.Kind=="compare" && (upstream.Port==11437 || string.IsNullOrEmpty(agentToken)))
            return Results.BadRequest(new {error="Backend comparison requires a paired dual installation."});
        if(request.Kind=="calibrate" && (!settings.DesktopProtectionEnabled || !settings.ExclusiveOllamaModelManagement || request.CalibrationContext is not (>=128 and <=65536) || request.CalibrationBudgetMiB is not (>=1 and <=131072)))
            return Results.BadRequest(new {error="Calibration requires exclusive Ollama management, desktop protection, an explicit context and VRAM budget."});
        bool IsActiveModel()=>(!string.IsNullOrEmpty(settings.LocalModel) && ModelLibrary.Canonical(settings.LocalModel).Equals(ModelLibrary.Canonical(request.Model),StringComparison.OrdinalIgnoreCase)) || settings.Profiles.Values.Any(p=>(!string.IsNullOrEmpty(p.LocalModelOverride) && ModelLibrary.Canonical(p.LocalModelOverride).Equals(ModelLibrary.Canonical(request.Model),StringComparison.OrdinalIgnoreCase)) || ResidentModelManager.ParsePool(p.LocalPool).Contains(ModelLibrary.Canonical(request.Model),StringComparer.OrdinalIgnoreCase)) || router.IsModelPreparing(request.Model);
        if(request.Kind=="delete" && (IsActiveModel() || deferred.HasPendingModel(request.Model))) return Results.Conflict(new {error="Active or deferred model cannot be deleted."});
        ModelLibrary.Job job; CancellationToken token;
        try { job=models.Begin(request.Model,request.Kind,request.Scenario,app.Lifetime.ApplicationStopping,out token,request.CalibrationContext,request.CalibrationBudgetMiB); }
        catch(Exception e) when(e is SettingsException or IOException or UnauthorizedAccessException) { return Results.Conflict(new {error="Unable to start model operation."}); }
        var previous=settings.LocalModel;
        var audio=request.Voice?.Synthesize==true ? new VoiceAudio(job.Id) : null;
        voiceAudio=audio;
        modelWork=Task.Run(async()=>{
            var result=job; bool held=false; long? calibrationRevision=null;
            try {
                // Waiting jobs do not inhibit sleep or reserve the inference slot.
                while(!token.IsCancellationRequested) {
                    bool reachable=request.Wake||await Probe(token);
                    if(reachable && AllowWarmup()) lock(admission) {
                        if(request.Kind=="delete" && (IsActiveModel()||deferred.HasPendingModel(request.Model))) throw new SettingsException("Model in use.");
                        if(!operations.Blocked && !power.Pending && admitted==0 && !PowerBusy() && localGate.Wait(0)) {
                            held=true; admitted++; inferenceAdmitted++; power.ObserveWork(true);
                        }
                    }
                    if(held) break;
                    await Task.Delay(TimeSpan.FromSeconds(5),token);
                }
                token.ThrowIfCancellationRequested();
                job=models.Running(job);
                if(!(request.Wake?await EnsureAwake(token,null):await Probe(token))) throw new SettingsException("Desktop unavailable.");
                if(!await WaitForGpuCapacity(token)) throw new SettingsException("Desktop GPU capacity protected.");
                if(job.Kind is "select" or "pull") await models.CheckDiskSpace(job.Model,token);
                if(job.Kind is "compare" or "voice") {
                    string? CompareBlockReason() {
                        lock(admission) {
                            if(operations.Blocked) return "operations_blocked";
                            if(power.Pending) return "power_pending";
                            if(inferenceAdmitted!=1) return $"inference_admitted={inferenceAdmitted}";
                            if(scheduler.Snapshot().Active) return "incoming_work";
                            var st=ProtectionStatus();
                            // A freshly spawned Ollama or native llama.cpp runner is classified Unidentified for its first
                            // PDH observation window (born > windowStart); BackendComparison's Guard enforces the streak cap.
                            if(st.BlockLocal && st.State!="unidentified_busy") return $"desktop_protection:{st.State}:{st.Reason}";
                            return null;
                        }
                    }
                    bool Allowed() => CompareBlockReason() is null;
                    using var trackedGpuWork=gpuWork.Enter();
                    result=await models.CompareBackends(job,settings,desktopProtection,Allowed,token,request.Voice,audio,
                        onCancelReason: reason => log.LogWarning("Backend comparison ({Kind} {Model}) stopped: {Reason}", job.Kind, job.Model, reason),
                        blockReason: CompareBlockReason);
                } else if(job.Kind=="calibrate") {
                    RuntimeSettings cfg; lock(admission) { cfg=settings; calibrationRevision=store.Current.Revision; }
                    bool CalibrationAllowed() { lock(admission) { var st=ProtectionStatus(); return !operations.Blocked && !power.Pending && inferenceAdmitted==1 && !scheduler.Snapshot().Active && (!st.BlockLocal || st.State=="unidentified_busy"); } }
                    using var trackedGpuWork=gpuWork.Enter();
                    result=await models.Calibrate(job,cfg,desktopProtection,CalibrationAllowed,token);
                } else using(var trackedGpuWork=job.Kind=="benchmark"?gpuWork.Enter():null) result=await models.Execute(job,token);
                if(job.Kind=="select") {
                    var details=await models.Detail(job.Model,token);
                    if(details.Capabilities is {Length:>0} caps && !caps.Contains("completion")) throw new SettingsException("Selected model does not advertise completion capability.");
                    if(request.Benchmark) {
                        if(!await WaitForGpuCapacity(token)) throw new SettingsException("Desktop GPU capacity protected.");
                        using var benchmarkGpuWork=gpuWork.Enter();
                        var benchmark=await models.Execute(job with {Kind="benchmark"},token);
                        result=result with {Seconds=benchmark.Seconds,TokensPerSecond=benchmark.TokensPerSecond,LoadSeconds=benchmark.LoadSeconds,PromptSeconds=benchmark.PromptSeconds,CheckPassed=benchmark.CheckPassed};
                        if(benchmark.CheckPassed==false) result=result with {State="installed_not_selected",Error="benchmark_check_failed"};
                    }
                }
            } catch(OperationCanceledException) { result=job with {State="cancelled",Error="cancelled_or_timed_out"}; }
            catch(SettingsException e) { result=job with {State="failed",Error=e.Message}; }
            catch(Exception e) { log.LogWarning("Model operation failed ({Type})",e.GetType().Name); result=job with {State="failed",Error="model_operation_failed"}; }
            finally {
                lock(admission) {
                    voiceAudio=null;
                    audio?.Finish();
                    if(held) {
                        if(job.Kind is "calibrate" or "compare" or "voice") router.InvalidateReadiness();
                        localGate.Release(); admitted--; inferenceAdmitted--;
                        power.ObserveWork(PowerBusy());
                        Interlocked.Exchange(ref metadataRevalidateTicks,DateTime.UtcNow.Ticks);
                        SignalDeferred();
                    }
                }
            }
            try {
                if(job.Kind=="calibrate" && request.ApplyCalibration && result.State=="completed" && result.CalibrationPlan is string candidate) {
                    // Apply only against the exact settings revision used for the test.
                    // If traffic/configuration races us, retain the result for manual review.
                    lock(admission) {
                        if(!token.IsCancellationRequested && calibrationRevision==store.Current.Revision && admitted==0 && !PowerBusy() && !operations.Blocked && !power.Pending) {
                            try {
                                var plans=ColdLoadPlan.ReplaceCalibration(settings.LocalPoolColdLoadPlans,candidate);
                                var applied=ApplySettings(new SettingsDocument(store.Current.Revision,settings with {LocalPoolColdLoadPlans=plans}));
                                result=result with {CalibrationApplied=applied is IStatusCodeHttpResult code && (code.StatusCode??200)==200};
                            } catch(SettingsException) { /* preserve result, including plan, for manual review */ }
                        }
                    }
                }
                if(job.Kind=="select" && result.State=="completed") {
                    bool selected=false;
                    for(int i=0;i<120 && !token.IsCancellationRequested;i++) {
                        lock(admission) {
                            if(token.IsCancellationRequested || settings.LocalModel!=previous || (previous!=job.Model && deferred.HasPendingModel(previous))) break;
                            if(!operations.Blocked && !power.Pending && admitted==0 && !PowerBusy()) {
                                var applied=ApplySettings(new SettingsDocument(store.Current.Revision,settings with {LocalModel=job.Model}));
                                selected=applied is IStatusCodeHttpResult code && (code.StatusCode??200)==200;
                                break;
                            }
                        }
                        await Task.Delay(500,app.Lifetime.ApplicationStopping);
                    }
                    if(!selected) result=result with {State="installed_not_selected",Error="activation_busy_or_settings_changed"};
                }
            } catch(Exception e) { log.LogWarning("Model activation failed ({Type})",e.GetType().Name); result=job.Kind=="calibrate"?result with {CalibrationApplied=false}:result with {State="installed_not_selected",Error="activation_failed"}; }
            finally { try { models.Finish(result); } catch(Exception e) { log.LogWarning("Model job state persistence failed ({Type})",e.GetType().Name); } }
        });
        return Results.Json(job);
    }
});
app.MapPost("/gateway/manage/models/job/{id:guid}/cancel", (Guid id) => models.Cancel(id)?Results.Json(new {cancelled=true}):Results.Conflict(new {error="Job no longer running."}));
app.MapPost("/gateway/manage/models/load", async (ModelLoadRequest request, CancellationToken ct) => {
    if(!request.Confirm || !ModelLibrary.ValidModel(request.Model) ||
       request.Context is not (null or (>=128 and <=65536)) ||
       request.KeepAliveSeconds is not (null or (>=1 and <=86400)))
        return Results.BadRequest(new {error="Confirm a valid local model load request."});
    var canonical=ModelLibrary.Canonical(request.Model);
    RuntimeSettings cfg;
    bool held=false;
    bool requestedBackend;
    lock(admission) {
        if(switchingBackend) return Results.Conflict(new {error="Desktop backend is changing."});
        requestedBackend=settings.NativeLlamaEnabled;
    }
    using var gateWait=CancellationTokenSource.CreateLinkedTokenSource(ct,app.Lifetime.ApplicationStopping);
    gateWait.CancelAfter(TimeSpan.FromSeconds(5));
    try {
        await localGate.WaitAsync(gateWait.Token); held=true;
    } catch(OperationCanceledException) when(!ct.IsCancellationRequested) {
        return Results.Conflict(new {error="Local execution slot is busy."});
    }
    lock(admission) {
        if(operations.Blocked || power.Pending || settings.NativeLlamaEnabled!=requestedBackend) { localGate.Release(); return Results.Conflict(new {error="Gateway is in maintenance, changing power state or switching backends."}); }
        cfg=settings; admitted++; inferenceAdmitted++; power.ObserveWork(true);
    }
    IDisposable? reservation=null;
    try {
        using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct,app.Lifetime.ApplicationStopping);
        timeout.CancelAfter(TimeSpan.FromSeconds(Math.Max(cfg.WarmupTimeoutSeconds,60)));
        var token=timeout.Token;
        if(!(request.Wake ? await EnsureAwake(token,null) : await Probe(token)))
            return Results.Json(new {error="Desktop Ollama is unavailable."},statusCode:503);
        if(ProtectionStatus().BlockLocal)
            return Results.Conflict(new {error="Desktop GPU is currently protected."});
        try { _=await models.Detail(canonical,token); }
        catch(SettingsException e) { return Results.BadRequest(new {error=e.Message}); }
        var inventory=await models.Local(token,strictRunning:true);
        var target=inventory.FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==canonical);
        if(target is null) return Results.BadRequest(new {error="Model is not installed locally."});
        var evicted=new List<string>();
        int keepAlive=request.KeepAliveSeconds ?? cfg.KeepAliveSeconds;
        int? effectiveContext=request.Context;
        if(effectiveContext is null) {
            try {
                var plans=ColdLoadPlan.Parse(cfg.LocalPoolColdLoadPlans);
                if(plans.TryGetValue(canonical,out var calPlan) && calPlan.Matches(target.Digest)) effectiveContext=calPlan.Context;
            } catch(SettingsException) { }
        }
        bool alreadyLoaded=target.Running && (effectiveContext is null || target.LoadedContext==effectiveContext);
        if(request.UnloadOthers) {
            foreach(var other in inventory.Where(m=>m.Running && ModelLibrary.Canonical(m.Id)!=canonical)) {
                var otherId=ModelLibrary.Canonical(other.Id);
                using(var work=gpuWork.Enter()) await models.ChangeResidency(otherId,(int?)other.LoadedContext,0,token);
                residentModels.ForgetOwnership(otherId);
                router.InvalidateReadiness(otherId);
                evicted.Add(otherId);
            }
        }
        ModelLibrary.Model? before=null;
        if(!alreadyLoaded) {
            await using var claim=await BeforeModelLoad(canonical,effectiveContext,token);
            if(!request.UnloadOthers && cfg.ExclusiveOllamaModelManagement && cfg.DesktopProtectionEnabled) {
                bool StillAllowed()=>!ProtectionStatus().BlockLocal;
                var plan=await residentModels.PrepareSingleModelLoad(canonical,effectiveContext,cfg,instant:true,isProactivePrep:false,StillAllowed,gpuWork.Enter,token);
                foreach(var ev in plan.EvictedModels) { router.InvalidateReadiness(ev); evicted.Add(ev); }
                if(!plan.Proceed) return Results.Conflict(new {error=plan.BlockReason ?? "vram_blocked",evicted=evicted.ToArray()});
                before=plan.ColdLoadTarget;
                reservation=plan.Reservation;
                effectiveContext=plan.EffectiveContext ?? effectiveContext;
            } else {
                before=await CaptureGamingColdLoad(canonical,token);
            }
            if(ProtectionStatus().BlockLocal) return Results.Conflict(new {error="Desktop GPU is currently protected.",evicted=evicted.ToArray()});
            using(var work=gpuWork.Enter()) await models.ChangeResidency(canonical,effectiveContext,keepAlive,token);
            if(before is not null) await ConfirmGamingColdLoad(before,token);
        } else if(request.KeepAliveSeconds is not null) {
            using(var work=gpuWork.Enter()) await models.ChangeResidency(canonical,(int?)target.LoadedContext,keepAlive,token);
        }
        var after=await models.Local(token,strictRunning:true);
        await router.RefreshReadiness(token);
        var loaded=after.FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==canonical);
        return Results.Json(new {loaded=loaded?.Running==true,model=canonical,alreadyLoaded,context=loaded?.LoadedContext ?? effectiveContext,keepAliveSeconds=keepAlive,vramBytes=loaded?.VramBytes,evicted=evicted.ToArray()});
    } catch(SettingsException e) {
        return Results.BadRequest(new {error=e.Message});
    } catch(Exception e) when(e is HttpRequestException or IOException or OperationCanceledException or JsonException) {
        return Results.Json(new {error="Model load failed."},statusCode:503);
    } finally {
        reservation?.Dispose();
        if(held) lock(admission) { localGate.Release(); admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy()); SignalDeferred(); }
    }
});
app.MapPost("/gateway/manage/models/unload", async (ModelUnloadRequest request, CancellationToken ct) => {
    if(!request.Confirm || (!string.IsNullOrWhiteSpace(request.Model) && !ModelLibrary.ValidModel(request.Model)))
        return Results.BadRequest(new {error="Confirm a valid local model unload request."});
    string? canonical=string.IsNullOrWhiteSpace(request.Model) ? null : ModelLibrary.Canonical(request.Model);
    bool held=false;
    bool requestedBackend;
    lock(admission) {
        if(switchingBackend) return Results.Conflict(new {error="Desktop backend is changing."});
        requestedBackend=settings.NativeLlamaEnabled;
    }
    using var gateWait=CancellationTokenSource.CreateLinkedTokenSource(ct,app.Lifetime.ApplicationStopping);
    gateWait.CancelAfter(TimeSpan.FromSeconds(5));
    try {
        await localGate.WaitAsync(gateWait.Token); held=true;
    } catch(OperationCanceledException) when(!ct.IsCancellationRequested) {
        return Results.Conflict(new {error="Local execution slot is busy."});
    }
    lock(admission) {
        if(operations.Blocked || power.Pending || settings.NativeLlamaEnabled!=requestedBackend) { localGate.Release(); return Results.Conflict(new {error="Gateway is in maintenance, changing power state or switching backends."}); }
        admitted++; inferenceAdmitted++; power.ObserveWork(true);
    }
    try {
        using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct,app.Lifetime.ApplicationStopping);
        timeout.CancelAfter(TimeSpan.FromSeconds(30));
        var token=timeout.Token;
        if(!await Probe(token)) return Results.Json(new {error="Desktop Ollama is unavailable."},statusCode:503);
        var inventory=await models.Local(token,strictRunning:true);
        var targets=canonical is not null
            ? inventory.Where(m=>m.Running && ModelLibrary.Canonical(m.Id)==canonical).ToArray()
            : inventory.Where(m=>m.Running).ToArray();
        var unloaded=new List<string>();
        foreach(var target in targets) {
            var id=ModelLibrary.Canonical(target.Id);
            using(var work=gpuWork.Enter()) await models.ChangeResidency(id,(int?)target.LoadedContext,0,token);
            residentModels.ForgetOwnership(id);
            router.InvalidateReadiness(id);
            unloaded.Add(id);
        }
        await models.Local(token,strictRunning:true);
        await router.RefreshReadiness(token);
        return Results.Json(new {unloaded=unloaded.ToArray(),alreadyUnloaded=unloaded.Count==0,model=canonical});
    } catch(SettingsException e) {
        return Results.BadRequest(new {error=e.Message});
    } catch(Exception e) when(e is HttpRequestException or IOException or OperationCanceledException or JsonException) {
        return Results.Json(new {error="Model unload failed."},statusCode:503);
    } finally {
        if(held) lock(admission) { localGate.Release(); admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy()); SignalDeferred(); }
    }
});
// Waiting requests only: active local/cloud work is never interrupted by these controls.
app.MapPost("/gateway/manage/queue/{id:guid}/cancel", (Guid id) => {
    lock(admission) return scheduler.Cancel(id) ? Results.Json(new {cancelled=true}) : Results.Conflict(new {error="Request is no longer waiting."});
});
app.MapPost("/gateway/manage/queue/{id:guid}/priority/{priority}", (Guid id,string priority) => {
    if(!TryPriority(priority,out var p)) return Results.BadRequest(new {error="Invalid priority."});
    lock(admission) return scheduler.Reprioritize(id,p) ? Results.Json(new {updated=true}) : Results.Conflict(new {error="Request is no longer waiting."});
});
app.MapPost("/gateway/manage/queue/clear", () => { lock(admission) return Results.Json(new {cancelled=scheduler.ClearWaiting()}); });
app.MapPost("/gateway/manage/power/wake", (Func<HttpContext,Task<IResult>>)(async ctx => {
    if(ctx.Request.Query["confirm"]!="true") return Results.BadRequest(new {error="Confirmation required."});
    lock(admission) {
        if(!settings.WakeEnabled || operations.Blocked || power.Pending || PowerBusy() || admitted!=0) return Results.Conflict(new {error="Wake not available while busy, disabled or in maintenance.",reason=!settings.WakeEnabled ? "wake_disabled" : power.Pending ? "transition_pending" : "gateway_busy_or_maintenance"});
        power.NoteManualWake(); admitted++; inferenceAdmitted++;
    }
    try { await SendWakePacket(ctx.RequestAborted); return Results.Json(new {requested=true,action="wake",automaticRestore=false}); }
    finally { lock(admission) { admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy()); } }
}));
app.MapPost("/gateway/manage/power/restore/{action}", (string action,bool? confirm) => {
    if(confirm!=true || action is not ("sleep" or "shutdown")) return Results.BadRequest(new {error="Explicit confirmation and valid action required."});
    lock(admission) {
        if(operations.Blocked || !power.RequestRestore(settings,action,PowerBusy() || ProtectionStatus().BlockLocal)) return Results.Conflict(new {error="Unsafe or unavailable restoration.", reason=power.RestoreBlockReason(settings,PowerBusy() || operations.Blocked || ProtectionStatus().BlockLocal) is "eligible" or "waiting_for_idle_or_minimum_awake" ? "requested_action_not_eligible" : power.RestoreBlockReason(settings,PowerBusy() || operations.Blocked || ProtectionStatus().BlockLocal)});
        return Results.Json(new {requested=true,action});
    }
});
app.MapPost("/gateway/manage/power/manual/{action}", (string action,bool? confirm) => {
    if(confirm!=true || action is not ("sleep" or "shutdown")) return Results.BadRequest(new {error="Explicit confirmation and valid action required."});
    lock(admission) {
        var busy=PowerBusy() || operations.Blocked || ProtectionStatus().BlockLocal;
        if(!power.RequestManual(settings,action,busy)) return Results.Conflict(new {error="Manual power unavailable.",reason=power.ManualBlockReason(settings,busy)});
        return Results.Json(new {requested=true,action});
    }
});
app.MapPost("/gateway/manage/maintenance/start", () => { lock(admission) { operations.StartMaintenance(settings.MaintenanceLeaseSeconds); return Results.Json(operations.Status(installedVersion,updaterStatusPath)); } });
app.MapPost("/gateway/manage/maintenance/stop", () => { lock(admission) { operations.StopMaintenance(); return Results.Json(operations.Status(installedVersion,updaterStatusPath)); } });
app.MapGet("/gateway/manage/deployment", () => { lock(admission) return Results.Json(operations.Status(installedVersion,updaterStatusPath)); });
app.MapPost("/gateway/manage/deployment/check", () => { lock(admission) { operations.RequestCheck(); return Results.Json(new {requested=true}); } });
app.MapPost("/gateway/manage/windows-update/check", () => { lock(admission) { if(!settings.WindowsAutomaticUpdatesEnabled) return Results.Conflict(new {error="Windows automatic updates disabled."}); operations.RequestWindowsCheck(); return Results.Json(new {requested=true}); } });
app.MapPost("/gateway/manage/deployment/poll", () => { lock(admission) return Results.Json(new {check=operations.ClaimCheck(settings)}); });
app.MapPost("/gateway/manage/deployment/prepare", () => {
    lock(admission) {
        var id=operations.BeginDeployment(settings.MaintenanceLeaseSeconds,GatewayWorkBusy() || power.Pending);
        return id is Guid lease ? Results.Json(new {leaseId=lease}) : Results.Conflict(new {error="Gateway busy or deployment already reserved."});
    }
});
app.MapPost("/gateway/manage/deployment/release/{id:guid}", (Guid id) => { lock(admission) return Results.Json(new {released=operations.EndDeployment(id)}); });
app.MapGet("/gateway/manage/logs", (string? source, string? level, string? since, string? until, string? contains, string? category, int? limit) => {
    var now = DateTimeOffset.UtcNow;
    if (!LogRingBuffer.TryParseSince(since, now, out var sinceUtc))
        return Results.BadRequest(new { error = "Invalid 'since' timestamp or duration." });
    if (!LogRingBuffer.TryParseSince(until, now, out var untilUtc))
        return Results.BadRequest(new { error = "Invalid 'until' timestamp or duration." });
    return Results.Json(logBuffer.Query(source, level, sinceUtc, untilUtc, contains, category, limit ?? 200));
});
using var performanceReader = new SemaphoreSlim(1,1);
app.MapPost("/gateway/manage/performance", async (PerformanceFilter query, CancellationToken ct) => {
    var fields = Workload.For(null,null,null,null,null,null,false,null,null,null,null).Fields();
    if (query.Days is < 1 or > 730 || query.GroupBy is null || !fields.ContainsKey(query.GroupBy)
        || query.Filters?.Any(f=>!fields.ContainsKey(f.Key) || f.Value is null or { Length: > 256 })==true)
        return Results.BadRequest(new {error="Invalid performance comparison."});
    if (!await performanceReader.WaitAsync(0,ct)) return Results.Conflict(new {error="Report already running."});
    try {
        var report=new PerformanceReport(query, Stamp());
        history.CollectPerformance(report,ct);
        voiceRuns.CollectPerformance(report,ct);
        return Results.Json(report.Result(clipWriter.Status()));
    } finally { performanceReader.Release(); }
});
app.MapPut("/gateway/manage/history/{id:guid}/feedback", (Guid id,TurnFeedback feedback) => {
    if (!feedback.Valid()) return Results.BadRequest(new {error="Invalid feedback."});
    return history.Rate(id,feedback) ? Results.Json(new {saved=true}) : Results.NotFound(new {error="Request expired."});
});
app.MapGet("/gateway/manage/history", (int? limit,int? offset,string? conversation,string? source,string? route,string? outcome) => {
    var cfg=CurrentSettings();
    if(limit is <1 or >200 || offset is <0 or >100000 || new[]{conversation,source,route,outcome}.Any(v=>v is {Length:>128})) return Results.BadRequest(new {error="Invalid history filter."});
    try {
        var page = history.List(limit ?? 50, offset ?? 0, conversation, source, route, outcome,
            cfg.HistoryRetentionDays, cfg.HistoryMaxRows, exchangeRates.View(cfg));
        voiceRuns.AttachPlayback(page.Requests, cfg.VoiceTelemetryRetentionDays, cfg.VoiceTelemetryMaxRows, voiceAudioClips, cfg.AudioClipRetentionDays, cfg.AudioClipMaxCount);
        return Results.Json(page);
    }
    catch (Exception ex) when (ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException or JsonException) { return Results.Json(new {error="History unavailable."},statusCode:503); }
});
app.MapGet("/gateway/manage/history/{id:guid}/content", (Guid id) => {
    try { var cfg=CurrentSettings(); var content=history.Content(id,cfg.HistoryRetentionDays,cfg.HistoryMaxRows); return content is null ? Results.NotFound(new {error="History record not found."}) : Results.Json(content); }
    catch (Exception ex) when(ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException or JsonException) { return Results.Json(new {error="History unavailable."},statusCode:503); }
});
app.MapGet("/gateway/manage/history/{id:guid}/audio/{variant}", (HttpContext ctx, Guid id, string variant) => {
    if (variant is not ("unprocessed" or "processed"))
        return Results.BadRequest(new { error = "Audio variant must be 'unprocessed' or 'processed'." });
    try {
        var cfg = CurrentSettings();
        var runKey = history.GetVoiceRunKey(id);
        if (string.IsNullOrWhiteSpace(runKey)) return Results.NotFound(new { error = "Audio clip not found." });
        var clip = voiceAudioClips.TryGetAudioClip(runKey, variant, cfg.AudioClipRetentionDays, cfg.AudioClipMaxCount);
        if (clip is null) return Results.NotFound(new { error = "Audio clip not found." });
        ctx.Response.Headers.CacheControl = "no-store";
        return Results.Bytes(clip.Bytes, clip.ContentType);
    }
    catch (Exception ex) when (ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException) { return Results.Json(new { error = "Audio clip unavailable." }, statusCode: 503); }
});
app.MapDelete("/gateway/manage/history/{id:guid}", (Guid id) => {
    try {
        var runKey = history.GetVoiceRunKey(id);
        var deleted = history.Delete(id);
        if (!string.IsNullOrWhiteSpace(runKey)) clipWriter.Delete(runKey);
        return Results.Json(new {deleted});
    }
    catch (Exception ex) when(ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException) { return Results.Json(new {error="History unavailable."},statusCode:503); }
});
app.MapDelete("/gateway/manage/history", (bool? confirm) => {
    if(confirm!=true) return Results.BadRequest(new {error="Explicit confirmation required."});
    try { conversations.Clear(); clipWriter.Delete(null); return Results.Json(new {deleted=history.Delete(null)}); }
    catch (Exception ex) when(ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException) { return Results.Json(new {error="History unavailable."},statusCode:503); }
});
app.MapGet("/gateway/manage/pricing", () => { var cfg=CurrentSettings(); return Results.Json(pricing.Status(cfg,exchangeRates.View(cfg))); });
app.MapPost("/gateway/manage/metadata/revalidate", () => {
    lock(admission) {
        if(admitted!=0 || operations.DeploymentActive || operations.WindowsUpdateActive) return Results.Conflict(new {error="Gateway busy; retry when idle."});
        Interlocked.Exchange(ref metadataRevalidateTicks,DateTime.UtcNow.Ticks);
        return Results.Json(new {requested=true});
    }
});
app.MapPost("/gateway/manage/pricing/refresh", (Func<HttpContext,Task<IResult>>)(async ctx => {
    var cfg=CurrentSettings();
    await pricing.RefreshAsync(cfg,true,ctx.RequestAborted);
    if(cfg.UsdToEurRateMicros==0) await exchangeRates.RefreshAsync(true,ctx.RequestAborted);
    return Results.Json(pricing.Status(cfg,exchangeRates.View(cfg)));
}));
app.MapGet("/gateway/manage/electricity/status", () => Results.Json(electricity.Status(CurrentSettings())));
app.MapPost("/gateway/manage/electricity/telemetry", (Func<HttpContext,Task<IResult>>)(async ctx => {
    if (!ctx.Request.HasJsonContentType()) return Results.Json(new { error = "JSON payload required." }, statusCode: 415);
    ElectricityTelemetry? payload;
    try { payload = await ctx.Request.ReadFromJsonAsync<ElectricityTelemetry>(SettingsStore.Json, ctx.RequestAborted); }
    catch (JsonException) { return Results.BadRequest(new { error = "Invalid electricity telemetry." }); }
    catch (BadHttpRequestException ex) { return Results.Json(new { error = "Invalid electricity telemetry." }, statusCode: ex.StatusCode); }
    if (payload is null) return Results.BadRequest(new { error = "Electricity telemetry required." });
    var cfg = CurrentSettings();
    electricity.UpdateTelemetry(payload);
    var cur = electricity.CurrentTelemetry;
    usage.UpdateDailyBasePriceShare(cfg, cur.BasePriceMonthly, cur.HouseDailyEnergyKwh, cur.Currency ?? cfg.Currency);
    return Results.Json(electricity.Status(cfg));
}));
// Deferred payloads/results are accessible only to authenticated management clients.
app.MapGet("/gateway/manage/deferred", () => { lock(admission) return Results.Json(deferred.Status(settings)); });
app.MapPost("/gateway/manage/deferred", (Func<HttpContext,Task<IResult>>)(async ctx => {
    if (!ctx.Request.HasJsonContentType()) return Results.Json(new {error="JSON submission required."},statusCode:415);
    var size=ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if(size is { IsReadOnly:false }) size.MaxRequestBodySize=65536;
    if(ctx.Request.ContentLength is >65536) return Results.Json(new {error="Submission too large."},statusCode:413);
    DeferredSubmission? submission;
    try { submission=await ctx.Request.ReadFromJsonAsync<DeferredSubmission>(SettingsStore.Json,ctx.RequestAborted); }
    catch(JsonException) { return Results.BadRequest(new {error="Invalid submission."}); }
    catch(BadHttpRequestException ex) { return Results.Json(new {error="Invalid submission."},statusCode:ex.StatusCode); }
    if(submission is null) return Results.BadRequest(new {error="Submission required."});
    lock(admission) {
        if(switchingBackend || operations.Blocked) return Results.Conflict(new {error="Gateway in maintenance."});
        if(submission.Id is Guid id && deferredAttempts.Keys.Any(k=>k.Id==id)) return Results.Conflict(new {error="Previous attempt still draining."});
        try { var job=deferred.Submit(settings,submission); SignalDeferred(); return Results.Json(DeferredStore.Public(job)); }
        catch(SettingsException ex) { return Results.BadRequest(new {error=ex.Message}); }
    }
}));
app.MapGet("/gateway/manage/deferred/{id:guid}", (Guid id) => {
    lock(admission) {
        var j=deferred.Find(id);
        return j is null ? Results.NotFound(new {error="Job not found."}) : Results.Json(new {job=DeferredStore.Public(j),result=j.Result});
    }
});
app.MapPost("/gateway/manage/deferred/{id:guid}/cancel", (Guid id) => {
    lock(admission) {
        try {
            if(!deferred.Cancel(id)) return Results.Conflict(new {error="Job no longer waiting."});
            CancelDeferredTransport(id,"wake"); CancelDeferredTransport(id,"local-queue"); SignalDeferred();
            return Results.Json(new {cancelled=true});
        }
        catch(SettingsException ex) { return Results.Conflict(new {error=ex.Message}); }
    }
});
app.MapDelete("/gateway/manage/deferred/{id:guid}", (Guid id) => {
    lock(admission) {
        if(deferredAttempts.Keys.Any(k=>k.Id==id)) return Results.Conflict(new {error="Job transport still draining."});
        try { return deferred.Delete(id) ? Results.Json(new {deleted=true}) : Results.Conflict(new {error="Only terminal jobs can be deleted."}); }
        catch(SettingsException ex) { return Results.Conflict(new {error=ex.Message}); }
    }
});
// The agent credential grants only a narrowly scoped Windows update reservation,
// never general management access. All admissions and the reservation share one lock.
app.MapPost("/gateway/agent/update/check", (WindowsUpdateReport report) => {
    if(!Operations.ValidRelease(report.InstalledVersion) || (report.TargetVersion is not null && !Operations.ValidRelease(report.TargetVersion)) ||
       report.State is not ("checking" or "up_to_date" or "disabled" or "downloading" or "deferred" or "installing" or "installed" or "failed" or "recovery_required" or "signature_failed" or "updater_refresh_failed"))
        return Results.BadRequest(new {error="Invalid Windows update report."});
    lock(admission) {
        operations.ReportWindowsUpdate(report.InstalledVersion,report.TargetVersion,report.State,report.VerifiedVersion,report.CertificateFingerprint,report.CertificateExpiry,report.RuntimeVersion,report.FailureStage);
        return Results.Json(new {enabled=settings.WindowsAutomaticUpdatesEnabled, gatewayVersion=installedVersion, localModel=settings.LocalModel, nativeLlamaEnabled=settings.NativeLlamaEnabled, reservationActive=operations.WindowsUpdateActive});
    }
});
app.MapPost("/gateway/agent/update/prepare", (WindowsUpdateRequest request) => {
    if(request.Id==Guid.Empty || !Operations.ValidRelease(request.TargetVersion)) return Results.BadRequest(new {error="Invalid update request."});
    lock(admission) {
        if(operations.WindowsLease==request.Id) return Results.Json(new {reserved=true,localModel=settings.LocalModel,nativeLlamaEnabled=settings.NativeLlamaEnabled});
        if(!settings.WindowsAutomaticUpdatesEnabled || request.TargetVersion!=installedVersion || string.IsNullOrWhiteSpace(settings.LocalModel) ||
           !operations.BeginWindowsUpdate(request.Id,PowerBusy() || power.Pending || admitted!=0))
            return Results.Conflict(new {error="Windows update disabled, gateway version changed or gateway busy."});
        return Results.Json(new {reserved=true,localModel=settings.LocalModel,nativeLlamaEnabled=settings.NativeLlamaEnabled});
    }
});
app.MapPost("/gateway/agent/update/release/{id:guid}", (Guid id) => {
    lock(admission) return Results.Json(new {released=operations.EndWindowsUpdate(id), reservationActive=operations.WindowsUpdateActive});
});
app.MapGet("/gateway/manage/windows-update", () => { lock(admission) return Results.Json(new {reservationId=operations.WindowsLease}); });
app.MapPost("/gateway/manage/windows-update/release/{id:guid}", (Guid id) => { lock(admission) return Results.Json(new {released=operations.EndWindowsUpdate(id)}); });
app.MapPost("/gateway/agent/gpu-attribution", (GpuAttribution sample) => {
    var cfg = CurrentSettings();
    if(!desktopProtection.Report(sample,gpuWork.OverlappedRecentWork(TimeSpan.FromMilliseconds(Math.Clamp(sample.ObservationWindowMilliseconds,0,15000)+Math.Clamp(sample.CollectionMilliseconds,0,10000)+2000),cfg.ExclusiveOllamaModelManagement),cfg.ExternalGpuThresholdPercent,cfg.GpuAttributionMaxAgeSeconds)) return Results.BadRequest(new {error="Invalid GPU attribution sample."});
    if(sample.Reliable && sample.EffectiveProtectedPercent is <=10 && sample.CollectionMilliseconds<=cfg.GpuAttributionMaxAgeSeconds*1000 && sample.ManagedOllamaPercent is double managed) runnerCancellation.ObserveSample(System.Diagnostics.Stopwatch.GetTimestamp(),managed,sample.ObservationWindowMilliseconds,sample.CollectionMilliseconds);
    else runnerCancellation.InvalidateSamples();
    bool externalBusy = false;
    bool localWorkActive = false;
    lock(admission) {
        localWorkActive = PowerBusy();
        deferredLocalSignal.Pulse();
        var protection=ProtectionStatus();
        if(protection.BlockLocal) prefill.Cancel();
        if(protection.State=="external_busy") {
            externalBusy = true;
            router.CancelWarmupForExternalActivity();
            if(losingLocalWarmup is {} work) { work.Cancel("external_gpu_activity"); losingLocalWarmup=null; }
        }
    }
    if (externalBusy) {
        var (_, _, extReport) = audioPipeline.AgentTseState();
        _ = string.Equals(extReport?.Provider, "VoxLock-CPU", StringComparison.OrdinalIgnoreCase)
            ? audioPipeline.UnloadDesktopWhisperGpuAsync(cfg, "desktop_protection_external_busy", app.Lifetime.ApplicationStopping)
            : audioPipeline.NotifyModelLoadStartingAsync(cfg, "desktop_protection_external_busy", app.Lifetime.ApplicationStopping);
    }
    electricity.ObserveGpuPower(sample.GpuPowerMilliwatts, localWorkActive);
    PulseSignal(gpuAttributionSignal);
    PulseSignal(wakeProbeSignal);
    return Results.Json(new {received=true});
});
app.MapPost("/gateway/agent/audio-tse", (HttpContext ctx, AgentAudioTseReport report) => {
    if (report.Port is < 1024 or > 65535) return Results.BadRequest(new { error = "Invalid audio TSE port." });
    string host;
    if (!string.IsNullOrWhiteSpace(report.ListenAddress) &&
        IPAddress.TryParse(report.ListenAddress, out var parsedListen) &&
        !IPAddress.IsLoopback(parsedListen) &&
        !parsedListen.Equals(IPAddress.Any) &&
        !parsedListen.Equals(IPAddress.IPv6Any))
    {
        host = parsedListen.ToString();
    }
    else if (!string.IsNullOrWhiteSpace(upstream.Host) &&
             (!IPAddress.TryParse(upstream.Host, out var parsedUpstream) || !IPAddress.IsLoopback(parsedUpstream)))
    {
        host = upstream.Host;
    }
    else
    {
        var remote = ctx.Connection.RemoteIpAddress;
        if (remote?.IsIPv4MappedToIPv6 == true) remote = remote.MapToIPv4();
        host = remote is not null && !IPAddress.IsLoopback(remote) ? remote.ToString() : upstream.Host;
    }
    var endpointUrl = $"http://{host}:{report.Port}";
    audioPipeline.ReportAgentTseStatus(report, endpointUrl);
    return Results.Json(new { received = true, endpointUrl });
});
app.MapGet("/gateway/manage/audio/status", () => Results.Json(audioPipeline.Status(CurrentSettings())));
app.MapPost("/gateway/manage/audio/external-stt", async (HttpContext ctx) => {
    var size = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if (size is { IsReadOnly: false }) size.MaxRequestBodySize = 8192;
    if (ctx.Request.ContentLength is > 8192) return Results.BadRequest(new { error = "Payload too large." });
    JsonObject? body;
    try {
        body = await JsonSerializer.DeserializeAsync<JsonObject>(ctx.Request.Body, SettingsStore.Json, ctx.RequestAborted);
    } catch (JsonException) { return Results.BadRequest(new { error = "Invalid JSON." }); }
    var sttBackend = body?["sttBackend"]?.GetValue<string>()?.Trim();
    if (string.IsNullOrEmpty(sttBackend) || sttBackend.Length > 64 || sttBackend.Any(c => !char.IsLetterOrDigit(c) && c != '_' && c != '-'))
        return Results.BadRequest(new { error = "Invalid sttBackend." });
    var endpointReason = body?["endpointReason"]?.GetValue<string>()?.Trim();
    if (string.IsNullOrEmpty(endpointReason) || endpointReason.Length > 64) endpointReason = "external_stt";
    double listenMs = body?["listenMs"] is JsonValue lv && lv.TryGetValue<double>(out var lm) && double.IsFinite(lm) && lm >= 0 ? Math.Min(lm, 300_000) : 0;
    double sttMs = body?["upstreamSttMs"] is JsonValue sv && sv.TryGetValue<double>(out var sm) && double.IsFinite(sm) && sm >= 0 ? Math.Min(sm, 300_000) : 0;
    var skipReason = body?["gpuTseSkipReason"]?.GetValue<string>()?.Trim();
    if (skipReason is { Length: > 64 }) skipReason = skipReason[..64];
    var sat = body?["satellite"]?.GetValue<string>()?.Trim();
    var runId = body?["voiceRunId"]?.GetValue<string>()?.Trim();
    var sessionId = body?["voiceSessionId"]?.GetValue<string>()?.Trim();
    audioPipeline.RecordExternalSttTurn(sttBackend, endpointReason, listenMs, sttMs, skipReason, sat, runId, sessionId);
    return Results.Json(new { ok = true });
});
app.MapPost("/gateway/manage/audio/models/download", async (CancellationToken ct) => {
    var cfg = CurrentSettings();
    var modelsResult = await audioModelManager.EnsureModelsDownloadedAsync(ct, includeParakeet: cfg.AudioLocalSttEngine == "parakeet_tdt_v3", includeCanary: cfg.AudioLocalSttEngine == "canary_1b_v2");
    var winTseModel = await audioPipeline.DownloadWindowsTseModelAsync(configuredAudioTseEndpoint, agentToken, ct, cfg.AudioDesktopSttModel);
    return Results.Json(new { models = modelsResult, windowsTseModel = winTseModel, status = audioPipeline.Status(CurrentSettings()) });
});
app.MapPost("/gateway/audio/stt/stream", async (HttpContext ctx) => {
    var cfg = CurrentSettings();
    var size = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if (size is { IsReadOnly: false }) size.MaxRequestBodySize = 4 * 1024 * 1024;
    var lang = ctx.Request.Headers["X-Audio-Language"].ToString().Trim();
    int sampleRate = int.TryParse(ctx.Request.Headers["X-Audio-Sample-Rate"].ToString(), out var sr) && sr > 0 ? sr : AudioConstants.SampleRate;
    if (sampleRate != AudioConstants.SampleRate)
        return Results.BadRequest(new { error = "Only 16000 Hz 16-bit mono PCM is supported." });
    var satellite = ctx.Request.Headers["X-Satellite-Entity"].ToString().Trim();
    var conversationId = ctx.Request.Headers["X-Conversation-Id"].ToString().Trim();
    var voiceRunId = ctx.Request.Headers["X-Voice-Run-Id"].ToString().Trim();
    var voiceSessionId = ctx.Request.Headers["X-Voice-Session-Id"].ToString().Trim();
    var upstreamSttHeader = ctx.Request.Headers["X-Audio-Upstream-Stt"].ToString().Trim();
    if (!string.IsNullOrEmpty(upstreamSttHeader)) {
        if (upstreamSttHeader.Length > 255 || upstreamSttHeader.Any(char.IsWhiteSpace) || upstreamSttHeader.Any(char.IsControl) ||
            !Uri.TryCreate(upstreamSttHeader, UriKind.Absolute, out var sttUri) || sttUri.Scheme != "tcp" ||
            string.IsNullOrEmpty(sttUri.Host) || sttUri.Port is < 1 or > 65535)
            return Results.BadRequest(new { error = "Invalid X-Audio-Upstream-Stt header." });
    }
    var req = new AudioStreamRequest(
        string.IsNullOrEmpty(lang) ? null : lang,
        sampleRate,
        string.IsNullOrEmpty(satellite) ? null : satellite,
        string.IsNullOrEmpty(conversationId) ? null : conversationId,
        string.IsNullOrEmpty(voiceRunId) ? null : voiceRunId,
        string.IsNullOrEmpty(upstreamSttHeader) ? null : upstreamSttHeader,
        string.IsNullOrEmpty(voiceSessionId) ? null : voiceSessionId, clipWriter.Generation);
    try {
        var result = await audioPipeline.ProcessAudioStreamAsync(ctx.Request.Body, req, cfg, ctx.RequestAborted);
        return Results.Json(result);
    } catch (InvalidOperationException ex) {
        return Results.BadRequest(new { error = ex.Message });
    } catch (OperationCanceledException) when (ctx.RequestAborted.IsCancellationRequested) {
        return Results.StatusCode(499);
    } catch (Exception ex) {
        var resolvedEndpoint = !string.IsNullOrWhiteSpace(cfg.AudioUpstreamSttEndpoint) ? cfg.AudioUpstreamSttEndpoint : req.UpstreamSttEndpointOverride;
        log.LogWarning("Audio STT stream failed for {Endpoint} ({Type}): {Message}", resolvedEndpoint ?? "(unset)", ex.GetType().Name, ex.Message);
        return Results.Json(new { error = "Audio STT pipeline failed." }, statusCode: 502);
    }
});
app.MapPost("/gateway/agent/logs", (AgentLogBatchRequest batch) => {
    var accepted = logBuffer.IngestAgentBatch(batch, out var error);
    return accepted < 0 ? Results.BadRequest(new { error }) : Results.Json(new { accepted });
});
app.MapPost("/gateway/agent/hardware", (AgentHardware sample) => models.ReportHardware(sample)?Results.Json(new {received=true}):Results.BadRequest(new {error="Invalid hardware sample."}));
app.MapPost("/gateway/agent/heartbeat",
    (Func<HttpContext, Task<IResult>>)(ctx => AgentEndpoint(ctx, false)));

app.MapPost("/gateway/agent/restore",
    (Func<HttpContext, Task<IResult>>)(ctx => AgentEndpoint(ctx, true)));
app.MapGet("/", () => Results.Text("Ollama is running"));
app.MapGet("/private", PrivateChatPage.WriteAsync);
app.MapGet("/health", () => Results.Json(new { status = "ok", service = "local-first-ai-gateway" }));
app.MapGet("/gateway/status", async (CancellationToken ct) => {
    var reachable = await Probe(ct);
    await models.RefreshInventory(reachable,ct);
    object powerStatus, deploymentStatus, deferredStatus, desktopProtectionStatus; bool powerPending, workActive, desktopWorkActive; RuntimeSettings observed; HybridRouter observedRouter; QueueSnapshot snapshot;
    lock (admission) { observed=settings; observedRouter=router; snapshot=scheduler.Snapshot(); desktopProtectionStatus=ProtectionStatus(); powerStatus = power.Status(settings,PowerBusy() || operations.Blocked || ProtectionStatus().BlockLocal,operations.DelayForWindowsUpdate(settings,installedVersion)); powerPending = power.Pending; desktopWorkActive=PowerBusy(); workActive=GatewayWorkBusy(); deploymentStatus=operations.Status(installedVersion,updaterStatusPath); deferredStatus=deferred.Status(settings); }
    return Results.Json(new { ollamaReachable = reachable, assistContextV1 = observedRouter.Enabled, voiceArbitrationRefV1 = observedRouter.Enabled, voiceLocalAcknowledgements = observed.VoiceLocalAcknowledgements, queue = snapshot.Queue,
        voiceDedupDecisions = utteranceDeduplicator.GetDecisionCounts(),
        active = workActive || powerPending, desktopWorkActive,
        localModelReady = observedRouter.LatestReady, warmupStage = observedRouter.WarmupStage, runnerContext=observedRouter.RunnerStatus(),
        cloudActive = observedRouter.CloudActive, cloudEnabled = observedRouter.CloudEnabled, inferenceAuthRequired = inferenceHash is not null, power = powerStatus, usage = usage.Snapshot(observed), electricity = electricity.Status(observed), pricing=pricing.Status(observed,exchangeRates.View(observed)), exchangeRate=exchangeRates.View(observed), deployment=deploymentStatus, deferred=deferredStatus, modelHealth=models.Health(observed.LocalModel, observed.Profiles.Values.Select(p=>p.LocalModelOverride).Where(m=>!string.IsNullOrWhiteSpace(m))), localModels=models.CachedInventory.Take(64).Select(m=>new {id=m.Id,running=m.Running,vramBytes=m.VramBytes,loadedContext=m.LoadedContext}).ToArray(), desktopProtection=desktopProtectionStatus, voiceHoldRemainingSeconds=snapshot.VoiceHoldRemainingSeconds, voiceSessionCount=snapshot.VoiceSessionCount, voicePreparation=voicePrep.Status(observed,observedRouter.TargetModelForProfile(observed.VoicePreparationProfile)), voicePrefill=prefill.Status(), voiceTelemetry=voiceRuns.Summary(observed.VoiceTelemetryRetentionDays,observed.VoiceTelemetryMaxRows), audio=audioPipeline.Status(observed),audioPersistence=clipWriter.Status(), cancellationEvidence=runnerCancellation.Snapshot(), gamingEviction=Volatile.Read(ref gamingEviction) });
});
// Metadata only; do not expose prompts, model request bodies or client addresses.
app.MapGet("/gateway/queue", (HttpContext ctx) => {
    ctx.Response.Headers.CacheControl = "no-store";
    lock (admission) {
        var snap = scheduler.Snapshot();
        // Match the deployment/power admission guard: the scheduler may release its
        // lease before request-history persistence and detached cleanup finish.
        return Results.Json(new { snap.Queue, active = GatewayWorkBusy() || power.Pending || models.Jobs.FirstOrDefault()?.State=="running", desktopWorkActive=PowerBusy(),
            snap.QueueLimit, snap.InstantQueueReserve, snap.InstantDisplacements, snap.InstantRejections, snap.ReadyQueue, snap.DisplacedQueue, snap.InstantRestorations, snap.DurableQueue, snap.VoiceHoldRemainingSeconds, snap.VoiceSessionCount, voicePreparation=voicePrep.Status(settings,router.TargetModelForProfile(settings.VoicePreparationProfile)), cancellationEvidence=runnerCancellation.Snapshot(), snap.ActiveRequest, snap.Waiting, cloudActive = router.CloudActive,
            cloudRequests = router.CloudRequests, sampledAt = DateTimeOffset.UtcNow, localModelReady = router.LatestReady, warmupStage = router.WarmupStage });
    }
});
app.MapGet("/gateway/statistics", () => Results.Json(usage.Snapshot(CurrentSettings())));
app.MapGet("/gateway/profiles", () => {
    var (cfg, activeRouter) = CurrentSnapshot();
    return Results.Json(activeRouter.Profiles.Select(p => {
        var hasProfile = cfg.Profiles.TryGetValue(p.Value.Name, out var ps);
        return new {
            model = p.Key, profile = p.Value.Name, priority = p.Value.Priority.ToString().ToLowerInvariant(),
            localWaitSeconds = p.Value.LocalWaitSeconds, allowCloud = p.Value.AllowCloud,
            cloudEnabled = activeRouter.CloudEnabled, cloudConsentRequired=p.Value.Name=="eventually",
            localModel = activeRouter.TargetModelForProfile(p.Value.Name),
            localModelOverride = ps?.LocalModelOverride ?? "",
            localPool = hasProfile ? ps!.LocalPool : ""
        };
    }));
});
app.MapFallback("{**path}", async ctx => {
    var (fallbackSettings, fallbackRouter) = CurrentSnapshot();
    var path = ctx.Request.Path.Value ?? "";
    var method = ctx.Request.Method;
    var ct = ctx.RequestAborted;
    var isInference = HttpMethods.IsPost(method) && inference.Contains(path);
    var isShow = HttpMethods.IsPost(method) && path == "/api/show";
    var isDiscovery = isShow || (HttpMethods.IsGet(method) && (discovery.Contains(path) || path.StartsWith("/v1/models/", StringComparison.Ordinal)));
    var isPs = HttpMethods.IsGet(method) && path == "/api/ps";
    // A logical alias is configured, not downloadable. Advertise it even with no local inventory.
    if (HttpMethods.IsGet(method) && path.StartsWith("/v1/models/",StringComparison.Ordinal) && fallbackRouter.Resolve(path[11..]) is not null) {
        await ctx.Response.WriteAsJsonAsync(new {id=path[11..],@object="model",owned_by="local-first-ai-gateway",created=0},ct); return;
    }
    if (!isInference && !isDiscovery && !isPs) { await Error(ctx, 404, "Endpoint not enabled by gateway."); return; }
    if (isInference && !fallbackSettings.InferenceEnabled) { await Error(ctx, 503, "Inference is disabled by the administrator."); return; }
    // Never wake the desktop for cached metadata or /api/ps polling.
    try {
        byte[]? body = null;
        string? metadataAlias = null;
        if (isShow) {
            using var ms = new MemoryStream();
            var buf = new byte[4096];
            int n;
            while ((n = await ctx.Request.Body.ReadAsync(buf.AsMemory(), ct)) != 0) {
                if (ms.Length + n > 65536) { await Error(ctx, 413, "Model metadata request too large."); return; }
                await ms.WriteAsync(buf.AsMemory(0, n), ct);
            }
            body = ms.ToArray();
            if (router.Enabled && !ctx.Request.Headers.ContainsKey("Content-Encoding")) {
                try {
                    var metadata = JsonNode.Parse(body) as JsonObject;
                    if (metadata is not null) {
                        var field = metadata.ContainsKey("model") ? "model" : "name";
                        var model = metadata[field]?.GetValue<string>();
                        var resolvedProfile = router.Resolve(model);
                        var showTarget = resolvedProfile is not null ? router.TargetModelForProfile(resolvedProfile.Name) : "";
                        if (string.IsNullOrEmpty(showTarget)) showTarget = router.LocalModel;
                        if (resolvedProfile is not null && !string.IsNullOrEmpty(showTarget)) {
                            metadataAlias = model; metadata[field] = showTarget;
                        }
                        // HA/Ollama clients vary in property order, legacy name vs model,
                        // and whether verbose=false is explicit. Share cache entries for
                        // equivalent modern show requests, not for unknown parameters.
                        if (!string.IsNullOrWhiteSpace(model) &&
                            !(metadata.ContainsKey("model") && metadata.ContainsKey("name")) &&
                            metadata.All(p => p.Key is "model" or "name" or "verbose") &&
                            (!metadata.ContainsKey("verbose") || metadata["verbose"] is JsonValue verbose && verbose.TryGetValue<bool>(out _))) {
                            var canonical = new JsonObject { ["model"] = metadataAlias is null ? model : showTarget };
                            if (metadata["verbose"]?.GetValue<bool>() == true) canonical["verbose"] = true;
                            body = JsonSerializer.SerializeToUtf8Bytes(canonical);
                        } else if (metadataAlias is not null) {
                            body = JsonSerializer.SerializeToUtf8Bytes(metadata);
                        }
                    }
                } catch (Exception ex) when (ex is JsonException or InvalidOperationException) {
                    await Error(ctx, 400, "Invalid model metadata request."); return;
                }
            }
        }
        if (isDiscovery) {
            var key = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes((fallbackSettings.NativeLlamaEnabled ? "native " : "") + method + " " + path + ctx.Request.QueryString + " " + Convert.ToHexString(SHA256.HashData(body ?? Array.Empty<byte>())))));
            var file = Path.Combine(cacheDir, key + ".json");
            if (File.Exists(file) && File.GetLastWriteTimeUtc(file).Ticks >= Interlocked.Read(ref metadataRevalidateTicks) && DateTime.UtcNow - File.GetLastWriteTimeUtc(file) < TimeSpan.FromSeconds(settings.MetadataCacheSeconds)) {
                await Cached(ctx, file, "HIT", ct, path, metadataAlias); return;
            }
            using var fast = CancellationTokenSource.CreateLinkedTokenSource(ct);
            fast.CancelAfter(TimeSpan.FromSeconds(settings.MetadataTimeoutSeconds));
            HttpResponseMessage? response = null;
            byte[]? payload = null;
            try {
                using var req = MakeRequest(ctx, body);
                response = await localClient.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, fast.Token);
                payload = await response.Content.ReadAsByteArrayAsync(fast.Token);
            } catch (Exception ex) when (!ct.IsCancellationRequested && (ex is HttpRequestException or OperationCanceledException or IOException)) {
                response?.Dispose(); response = null;
            }
            if (response is not null) {
                using (response) {
                    if (response.IsSuccessStatusCode && payload!.Length <= 4 * 1024 * 1024) {
                        try {
                            var temp = file + "." + Guid.NewGuid().ToString("N") + ".tmp";
                            try { await File.WriteAllBytesAsync(temp, payload!, ct); File.Move(temp, file, true); }
                            finally { File.Delete(temp); }
                        } catch (IOException ex) { log.LogWarning(ex, "Metadata cache write failed"); }
                    }
                    if (!response.IsSuccessStatusCode && await AliasInventoryFallback(ctx,path,ct)) return;
                    ctx.Response.StatusCode = (int)response.StatusCode;
                    ctx.Response.ContentType = response.Content.Headers.ContentType?.ToString() ?? "application/json";
                    ctx.Response.Headers["X-Gateway-Cache"] = "MISS";
                    await ctx.Response.Body.WriteAsync(response.IsSuccessStatusCode ? DecorateMetadata(payload!, path, metadataAlias) : payload!, ct);
                }
                return;
            }
            if (File.Exists(file)) { await Cached(ctx, file, "STALE", ct, path, metadataAlias); return; }
            if (await AliasInventoryFallback(ctx,path,ct)) return;
            await Error(ctx, 503, "Desktop unavailable and metadata not cached. Wake the desktop once to populate the cache.");
            return;
        }
        if (isPs) {
            using var fast = CancellationTokenSource.CreateLinkedTokenSource(ct);
            fast.CancelAfter(TimeSpan.FromSeconds(settings.MetadataTimeoutSeconds));
            await Forward(ctx, null, fast.Token); return;
        }
        var priority = defaultPriority;
        if (ctx.Request.Headers.TryGetValue("X-Gateway-Priority", out var requestedPriority)
            && (requestedPriority.Count != 1 || !TryPriority(requestedPriority.ToString(), out priority))) {
            await Error(ctx, 400, "X-Gateway-Priority must be background, normal, interactive or instant."); return;
        }
        RoutingProfile? profile = null;
        JsonObject? input = null;
        string? alias = null;
        if (router.Enabled) {
            // Buffer only when routing aliases are configured. Never infer cloud consent from priority or body contents.
            if (ctx.Request.Headers.ContainsKey("Content-Encoding")) { await Error(ctx, 415, "Compressed inference bodies are not supported with routing aliases enabled."); return; }
            try {
                using var ms = new MemoryStream();
                await ctx.Request.Body.CopyToAsync(ms, ct);
                body = ms.ToArray();
                input = JsonNode.Parse(body) as JsonObject;
                alias = input?["model"]?.GetValue<string>();
                profile = router.Resolve(alias);
            } catch (Exception ex) when (ex is JsonException or InvalidOperationException) {
                await Error(ctx, 400, "Invalid inference JSON."); return;
            }
        }
        if (!ConversationPrivacy.TryParsePrivacyHeader(ctx.Request.Headers, out bool localOnly, out bool zeroLog)) {
            await Error(ctx, 400, "X-Gateway-Privacy only accepts local-only or zero-log."); return;
        }
        if (zeroLog) {
            ctx.Response.Headers.CacheControl = "no-store";
            ctx.Response.Headers[ConversationPrivacy.ScopeHeaderName] = ConversationPrivacy.ZeroLogHeaderValue;
        }
        bool inputTainted = !zeroLog && ConversationPrivacy.HasLocalOnlyTaint(input);
        if (inputTainted) localOnly = true;
        var observation = zeroLog ? null : RequestObservation.Get(ctx);
        var assist = !zeroLog && input is not null && path == "/api/chat" ? AssistContext.Extract(input) : null;
        if (assist is not null) {
            body = JsonSerializer.SerializeToUtf8Bytes(input);
            if (observation is not null) {
                var session = assist.Satellite is string satellite ? scheduler.VoiceSessionFor(satellite) : null;
                observation.SatelliteKey = assist.Satellite;
                observation.VoiceRunKey = session is null ? null : VoiceRunTelemetryStore.KeyFor(session.Satellite, session.Id, session.RunId);
                observation.VoiceCorrelationQuality = assist.Satellite is null ? null : "ha_device";
            }
        }
        var endpointPolicy=EndpointPolicy.For(path);
        int privateFallbackWait = settings.Profiles.TryGetValue(profile?.Name is "instant" or "voice" ? "voice-private" : "private-interactive", out var privProf) ? privProf.LocalWaitSeconds : 180;
        (profile,priority)=endpointPolicy.ResolveAdmission(profile,priority,ctx.Request.Headers.ContainsKey("X-Gateway-Priority"),localOnly,(inputTainted || zeroLog) ? privateFallbackWait : 0);
        long configRevision; lock(admission) configRevision=store.Current.Revision;
        var target = router.ResolveTarget(profile, input, configRevision, alias);
        observation?.ApplyTarget(target);
        if(profile?.Name=="eventually") {
            if (zeroLog) { await Error(ctx, 400, "Zero-log privacy mode cannot use the deferred eventually profile."); return; }
            ReconcileBackground(path,null,null,priority,false,router.ResidencyEpoch);
            if(!endpointPolicy.DurableText) { await Error(ctx,400,"Eventually is not supported for this endpoint; use a synchronous profile or an explicit local model."); return; }
            await SubmitSynchronousEventually(ctx,input!,profile,alias!,observation,ct); return;
        }
        // A voice hint is only an opt-in presentation preference. It cannot grant
        // cloud permission or change priority, and raw/private profiles are untouched.
        if(!zeroLog && input is not null && path=="/api/chat" && profile?.Name=="instant" && settings.VoiceResponseTargetWords>0 &&
            (ctx.Request.Headers.TryGetValue("X-Gateway-Source",out var voiceSource) && voiceSource.Count==1 && voiceSource.ToString()=="voice" || scheduler.VoiceProcessingSession() is not null))
            VoiceResponsePolicy.Apply(input,settings.VoiceResponseTargetWords);
        if (observation is not null) {
            observation.RequestedModel=alias is {Length:>0 and <=256} && !alias.Any(char.IsControl) ? alias : null;
            observation.Profile=profile?.Name ?? "local"; observation.Priority=priority.ToString().ToLowerInvariant(); observation.CloudAllowed=profile?.AllowCloud ?? false;
            if(input is not null) observation.ObserveInput(input);
            if(input is not null && (path is "/api/chat" or "/v1/chat/completions"))
                observation.Correlate(conversations,input,$"{ctx.Connection.RemoteIpAddress}|{observation.Source}|{alias}|{target.CanonicalModel}",
                    settings.SpeculativeHandoverEnabled && settings.ConversationAffinityEnabled && profile?.AllowCloud==true,
                    settings.ConversationAffinityMinutes,settings.HistoryInferConversations);
            if (settings.HistoryInferConversations) observation.LabelAssistConversation(assist?.Conversation);
            bool privacyTainted = inputTainted || observation.InheritedPrivacyTaint;
            if (privacyTainted) {
                if (!localOnly) {
                    localOnly = true;
                    (profile, priority) = endpointPolicy.ResolveAdmission(profile, priority, ctx.Request.Headers.ContainsKey("X-Gateway-Priority"), true, privateFallbackWait);
                    target = router.ResolveTarget(profile, input, configRevision, alias);
                    observation.ApplyTarget(target);
                    observation.Profile = profile?.Name ?? "local";
                    observation.Priority = priority.ToString().ToLowerInvariant();
                }
                observation.CloudAllowed = false;
                observation.PrivacyTainted = true;
                ctx.Response.Headers["X-Gateway-Privacy-Scope"] = "local-only";
            }
        } else if (inputTainted) {
            ctx.Response.Headers["X-Gateway-Privacy-Scope"] = "local-only";
        }
        // Evidence-based voice duplicate suppression and clarification (zero GPU work, €0 cloud cost).
        // Diagnostic [lfag-v1:...] labels never authorize wake ownership; only authenticated one-use
        // arbitration references ([lfag-arb-v1:...]) carry shared-wake decisions.
        bool isVoiceDedupEligible = !zeroLog
            && settings.VoiceDuplicateUtteranceWindowMilliseconds > 0
            && path == "/api/chat"
            && input is not null
            && (profile?.Name is "voice" or "voice-private"
                || (profile?.Name == "instant"
                    && ((ctx.Request.Headers.TryGetValue("X-Gateway-Source", out var dedupSrc) && dedupSrc.Count == 1 && dedupSrc.ToString() == "voice")
                        || scheduler.Snapshot().VoiceSessionCount > 0)));
        if (isVoiceDedupEligible) {
            var activeSession = assist?.Satellite is string satKey ? scheduler.VoiceSessionFor(satKey) : null;
            var arbEvidence = assist?.ArbitrationRef is string arbRef
                ? arbitrationLedger.Consume(arbRef, assist.Satellite, activeSession?.Id, activeSession?.RunId)
                : null;
            var wakeEvidence = arbEvidence is not null
                ? new VoiceWakeEvidence(SharedWakeId: arbEvidence.WakeId, ArbitrationDecision: arbEvidence.Decision)
                : null;
            var dedupConversationKey = observation?.ConversationId
                ?? (ctx.Request.Headers.TryGetValue("X-Gateway-Conversation-Id", out var explicitConv) && explicitConv.Count == 1 ? explicitConv.ToString() : null)
                ?? Guid.NewGuid().ToString("N");
            var dedupDecision = utteranceDeduplicator.TryCheckAndRecord(
                input,
                dedupConversationKey,
                settings.VoiceDuplicateUtteranceWindowMilliseconds,
                observation?.Id,
                assist?.Satellite,
                wakeEvidence);
            if (dedupDecision.Suppressed) {
                ctx.Response.Headers["X-Gateway-Deduplicated"] = "duplicate-utterance";
                ctx.Response.Headers["X-Gateway-Route"] = "deduplicated";
                if (observation is not null) {
                    observation.DuplicateOf = dedupDecision.OriginalRequestId;
                    observation.DuplicateDelayMs = dedupDecision.ElapsedMs;
                    observation.Reason = "duplicate_utterance_suppressed";
                    observation.CommitRoute = "deduplicated";
                    observation.CommitReason = dedupDecision.Reason ?? "duplicate";
                    observation.CloudDispatchCount = 0;
                    observation.TerminalStatus = "completed";
                }
                var nowUtc = DateTimeOffset.UtcNow;
                var emptyPayload = new {
                    model = alias ?? target.CanonicalModel ?? "",
                    created_at = nowUtc,
                    message = new { role = "assistant", content = "" },
                    done = true,
                    done_reason = "stop",
                    prompt_eval_count = 0,
                    eval_count = 0
                };
                bool wantsStream = input!["stream"] is not JsonValue sv || !sv.TryGetValue<bool>(out var sb) || sb;
                if (wantsStream) {
                    ctx.Response.ContentType = "application/x-ndjson";
                    await ctx.Response.WriteAsync(JsonSerializer.Serialize(emptyPayload) + "\n", ct);
                } else {
                    await ctx.Response.WriteAsJsonAsync(emptyPayload, ct);
                }
                return;
            }
            if (dedupDecision.NeedsClarification) {
                ctx.Response.Headers["X-Gateway-Route"] = "clarification";
                if (observation is not null) {
                    observation.DuplicateOf = dedupDecision.OriginalRequestId;
                    observation.DuplicateDelayMs = dedupDecision.ElapsedMs;
                    observation.Reason = "voice_clarification_requested";
                    observation.CommitRoute = "clarification";
                    observation.CommitReason = dedupDecision.Reason ?? "clarification";
                    observation.CloudDispatchCount = 0;
                    observation.TerminalStatus = "completed";
                }
                var nowUtc = DateTimeOffset.UtcNow;
                var clarifyPayload = new {
                    model = alias ?? target.CanonicalModel ?? "",
                    created_at = nowUtc,
                    message = new { role = "assistant", content = dedupDecision.ClarificationReply ?? "" },
                    done = true,
                    done_reason = "stop",
                    prompt_eval_count = 0,
                    eval_count = 0
                };
                bool wantsStream = input!["stream"] is not JsonValue sv || !sv.TryGetValue<bool>(out var sb) || sb;
                if (wantsStream) {
                    ctx.Response.ContentType = "application/x-ndjson";
                    await ctx.Response.WriteAsync(JsonSerializer.Serialize(clarifyPayload) + "\n", ct);
                } else {
                    await ctx.Response.WriteAsJsonAsync(clarifyPayload, ct);
                }
                return;
            }
        }
        if (!zeroLog && settings.VoiceLocalAcknowledgements && profile?.Name is ("voice" or "voice-private") &&
            assist?.Satellite is string ackSatellite && scheduler.VoiceSessionFor(ackSatellite) is {} ackSession &&
            acknowledgements.Consume(input!, assist, ackSession.Id) is string reply) {
            const string route = "verified_acknowledgement";
            ctx.Response.Headers["X-Gateway-Route"] = route;
            if (observation is not null) {
                observation.CommitRoute = observation.Reason = observation.CommitReason = route;
                observation.CloudDispatchCount = 0;
                observation.TerminalStatus = "completed";
            }
            var frame = new { model=alias, created_at=DateTime.UtcNow, message=new { role="assistant",content=reply },
                done=true, done_reason="stop", prompt_eval_count=0, eval_count=0 };
            if (input!["stream"] is JsonValue flag && flag.TryGetValue<bool>(out var streamAck) && !streamAck)
                await ctx.Response.WriteAsJsonAsync(frame, ct);
            else {
                ctx.Response.ContentType = "application/x-ndjson";
                await ctx.Response.WriteAsync(JsonSerializer.Serialize(frame)+"\n", ct);
            }
            return;
        }
        // Stabilize the KV-cache prefix after history capture, conversation correlation, and
        // duplicate utterance suppression so per-second HA timestamps in the system prompt
        // do not invalidate Ollama/cloud caching of the static instructions and tool schemas.
        if (input is not null && path == "/api/chat") {
            bool stabilized = observation?.StabilizeSystemTimestamp(input) ?? PromptCacheNormalizer.StabilizeSystemTimestamp(input);
            if (stabilized) {
                body = JsonSerializer.SerializeToUtf8Bytes(input);
            } else if (!zeroLog && profile?.Name is "voice" or "voice-private" && PromptCacheNormalizer.FindUnstabilizedTimeOffset(input) is int timeOffset) {
                log.LogInformation("PromptCacheNormalizer found unstabilized clock-like pattern in voice system prompt at charOffset={Offset}", timeOffset);
            }
        }
        // Classify before deciding to interrupt a detached local attempt. The
        // current request still has its own admission, consent and deadline.
        ContextSelection? contextSelection=profile is not null && !target.IsPoolBacked && (path is "/api/chat" or "/api/generate")
            ?router.SelectContext(input!, target.CanonicalModel):null;
        if(contextSelection?.Source=="invalid") { await Error(ctx,400,"Invalid local num_ctx option."); return; }
        if(contextSelection is not null) {
            target = target.WithContext(contextSelection) with { AuthoritativeContext = contextSelection.Authoritative };
            observation?.ApplyTarget(target);
            router.RecordRequestedContext(target.CanonicalModel, contextSelection);
        }
        ResolvedDeliveryPolicy? deliveryPolicy=profile is not null && path=="/api/chat"
            ? ResolvedDeliveryPolicy.Resolve(settings,path,profile.Name,input!)
            : null;
        var targetEpoch = target.ResidencyEpoch ?? router.ResidencyEpochFor(target.CanonicalModel);
        ReconcileBackground(path,observation?.PreparationConversation,target.EffectiveContext,priority,
            profile?.AllowCloud==true && router.CloudEnabled,targetEpoch,allowShare:!ResolvedDeliveryPolicy.IsVoiceProfileName(profile?.Name));
        // Buffered inference has no tool execution and no published stream. Only
        // this explicitly opted-in path can be transparently replayed on preemption.
        bool windowsUpdatingEarly; lock (admission) windowsUpdatingEarly = operations.WindowsUpdateActive;
        if(!zeroLog && settings.PreemptBufferedForInstant && priority!=InferencePriority.Instant && input is not null && body is not null && CanPreemptBuffered(path,input) &&
           profile is null) {
            if(windowsUpdatingEarly) { await Error(ctx,503,"Gateway is draining or in maintenance mode."); return; }
            await RunPreemptibleGeneration(ctx,body,input,null,priority,observation,ct);
            return;
        }
        if (endpointPolicy.UsesNativeLocalDispatch(profile)) {
            if(windowsUpdatingEarly) { await Error(ctx,503,"Gateway is draining or in maintenance mode."); return; }
            // Native-only adapters must not call /api/generate to warm an embedding
            // or other non-chat model. Keep the requested protocol intact and let
            // the actual native inference operation load its model if necessary.
            string? selected=null;
            if(profile is not null) {
                if(settings.Profiles[profile.Name].LocalPool.Length>0) { await Error(ctx,400,"Local model pools are not supported for this endpoint."); return; }
                selected=target.CanonicalModel;
                var native=(JsonObject)input!.DeepClone(); native["model"]=selected;
                body=JsonSerializer.SerializeToUtf8Bytes(native);
            }
            await DispatchNativeLocal(ctx,body,profile,priority,observation,selected,ct);
            return;
        }
        // UsesNativeLocalDispatch is true for every raw model.
        if(profile is null) throw new InvalidOperationException("Missing hybrid routing profile.");
        var id = observation?.Id ?? Guid.NewGuid();
        if (!zeroLog) ctx.Response.Headers["X-Gateway-Request-Id"] = id.ToString();
        var effectiveLocalModel = !string.IsNullOrEmpty(target.CanonicalModel) ? target.CanonicalModel : router.LocalModel;
        var local = (JsonObject)input!.DeepClone(); local["model"] = effectiveLocalModel;
        if(scheduler.Snapshot().VoiceSessionCount>0 && priority==InferencePriority.Instant && (path is "/api/chat" or "/api/generate") && local["keep_alive"] is null) {
            int holdResidency = settings.VoiceConversationHoldSeconds>0 ? settings.VoiceSessionMaxSeconds+settings.VoiceConversationHoldSeconds : 0;
            local["keep_alive"]=$"{Math.Max(settings.KeepAliveSeconds,Math.Max(settings.InstantModelResidencySeconds,holdResidency))}s";
        }
        var requiredContext=target.EffectiveContext;
        var learnContext=contextSelection?.Authoritative==true;
        // Preserve the selected context's numeric value, but normalize the wire
        // representation to an integer for Ollama (HA can send 16384.0).
        if(requiredContext is int chosen && (local["options"] is null or JsonObject)) {
            if(local["options"] is null) local["options"]=new JsonObject();
            if(local["options"] is JsonObject options) options["num_ctx"]=chosen;
        }
        var localBody = JsonSerializer.SerializeToUtf8Bytes(local);
        var reason = "local_wait_timeout";
        // A shared warm-up is deliberately independent of the client and the scheduler lease.
        bool powerTransition, windowsUpdating;
        lock (admission) { powerTransition = power.Pending; windowsUpdating = operations.WindowsUpdateActive; }
        if (windowsUpdating && (!profile.AllowCloud || !router.CloudEnabled)) {
            await Error(ctx, 503, "Gateway is draining or in maintenance mode."); return;
        }
        // An established conversation gets one bounded live recheck if the cached
        // readiness observation is stale. Never wake merely because a request is slow.
        if(!windowsUpdating && observation?.LocalAffinity==true && !router.ReadyFor(effectiveLocalModel, requiredContext) && !router.ConfirmedUnavailableFor(effectiveLocalModel) && !powerTransition)
            await router.RefreshReadiness(ct);
        // Local-only callers with a cached ready model should recheck an uncertain
        // probe before starting a shared warm-up. Otherwise the zero-wait path can
        // race its own forced warm-up for localGate and reject healthy local work.
        // RefreshReadiness only probes /api/ps; it never wakes or loads a model.
        if (!windowsUpdating && (!profile.AllowCloud || !router.CloudEnabled) && router.ReadyFor(effectiveLocalModel, requiredContext) && router.ReadinessUncertainFor(effectiveLocalModel) && !powerTransition && !ProtectionStatus().BlockLocal)
            await router.RefreshReadiness(ct);
        var protection=ProtectionStatus();
        bool desktopProtected=windowsUpdating || (protection.BlockLocal && (protection.State!="unknown" || router.ReadyFor(effectiveLocalModel, requiredContext)));
        if(windowsUpdating) reason="windows_update";
        else if(desktopProtected) reason="desktop_"+protection.State;
        var residentPool=settings.Profiles[profile.Name].LocalPool;
        if(residentPool.Length>0 && (path!="/api/chat" || !CanSpeculateChat(path,input!))) { await Error(ctx,400,"Experimental resident model pools support native Ollama chat only."); return; }
        if(residentPool.Length>0 && !desktopProtected && !powerTransition) {
            await SpeculateChat(ctx,input!,localBody,alias!,profile,priority,id,observation,ct,residentPool,target:target,deliveryPolicy:deliveryPolicy); return;
        }
        // A pool is an explicit allowlist. Never silently use the legacy default.
        if(residentPool.Length>0 && powerTransition) { desktopProtected=true; reason="power_transition"; }
        if(observation is not null && deliveryPolicy is not null && observation.DeliveryMode is null)
            observation.DeliveryMode=deliveryPolicy.EffectiveDeliveryLabel;
        var deferWarm=priority!=InferencePriority.Instant && scheduler.Snapshot().VoiceHoldRemainingSeconds>0;
        bool coldInstant=priority==InferencePriority.Instant && profile.LocalWaitSeconds==0 && profile.AllowCloud && router.CloudEnabled && residentPool.Length==0 && !desktopProtected && (powerTransition || !router.ReadyFor(effectiveLocalModel, requiredContext));
        var warm = desktopProtected || deferWarm ? Task.FromResult(false) : router.StartWarmupForModel(effectiveLocalModel, powerTransition || ((!profile.AllowCloud || !router.CloudEnabled) && router.ReadinessUncertainFor(effectiveLocalModel)),observation,requiredContext,learnContext,instant:priority==InferencePriority.Instant);
        // Only cloud-consenting native chat foreground profiles (and warm voice aliases) participate.
        // Deferred, legacy private, raw model and background routing retain their original admission rules.
        bool isVoiceProfile=ResolvedDeliveryPolicy.IsVoiceProfileName(profile.Name);
        bool speculativeProfile=(settings.SpeculativeHandoverEnabled && profile.AllowCloud && router.CloudEnabled && profile.Name is "instant" or "interactive" or "voice")
            || (isVoiceProfile && path=="/api/chat");
        if (!zeroLog && !coldInstant && !desktopProtected && speculativeProfile && endpointPolicy.ChatArbitration && CanSpeculateChat(path,input!) && router.ReadyFor(effectiveLocalModel, requiredContext) && !powerTransition) {
            await SpeculateChat(ctx,input!,localBody,alias!,profile,priority,id,observation,ct,contextSelection:contextSelection,target:target,deliveryPolicy:deliveryPolicy);
            return;
        }
        var replayable=!zeroLog && settings.PreemptBufferedForInstant && priority!=InferencePriority.Instant && endpointPolicy.BufferedReplay && CanPreemptBuffered(path,input!);
        var localMaxExecSeconds=settings.LocalMaximumExecutionSecondsFor(profile.Name);
        var original=System.Diagnostics.Stopwatch.GetTimestamp(); var submitted=DateTimeOffset.UtcNow; int preemptions=0;
        using var requestDeadline=CancellationTokenSource.CreateLinkedTokenSource(ct);
        if(replayable) requestDeadline.CancelAfter(TimeSpan.FromSeconds(localMaxExecSeconds));
        while(true) {
        using (var budget = CancellationTokenSource.CreateLinkedTokenSource(requestDeadline.Token)) {
            bool held = false;
            InferenceScheduler.Lease? lease = null;
            bool forward = false;
            long? queueStart=null, readyStart=null;
            void EndQueue() { if(queueStart is long t && observation is not null) { observation.QueueStartSeconds=observation.Offset(t); observation.QueueWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(t).TotalSeconds; } queueStart=null; }
            void EndReady() { if(readyStart is long t && observation is not null) { observation.ReadinessStartSeconds=observation.Offset(t); observation.LocalReadyWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(t).TotalSeconds; } readyStart=null; }
            try {
                if (desktopProtected) { /* no local allocation while desktop protected */ }
                else if(coldInstant) { reason=powerTransition?"power_transition":router.ReadyForModel(effectiveLocalModel)?"runner_context_mismatch":"model_not_ready"; }
                else if (preemptions==0 && !EndpointPolicy.AllowBoundedQueueWait(settings,profile,priority,router.ReadyFor(effectiveLocalModel, requiredContext) && scheduler.Snapshot().Active)) {
                    if (powerTransition) reason = "power_transition";
                    else if (!router.ReadyFor(effectiveLocalModel, requiredContext)) reason = router.ReadyForModel(effectiveLocalModel)?"runner_context_mismatch":"model_not_ready";
                    else {
                        queueStart=System.Diagnostics.Stopwatch.GetTimestamp();
                        var pending = scheduler.AcquireAsync(path, priority, budget.Token, profile.Name, profile.AllowCloud, profile.LocalWaitSeconds, id,bufferedPreemptible:replayable,originalTimestamp:original,originalEnqueuedAt:submitted,retryPreempted:preemptions>0);
                        if (!pending.IsCompleted) budget.Cancel();
                        lease = await pending; EndQueue();
                        if (lease is not null && await localGate.WaitAsync(0, ct)) {
                            held = true; forward = router.ReadyFor(effectiveLocalModel, requiredContext);
                        }
                        if (!forward) reason = "local_busy";
                    }
                } else {
                    var waitMillis=EndpointPolicy.QueueWaitMilliseconds(settings,profile);
                    budget.CancelAfter(TimeSpan.FromMilliseconds(waitMillis));
                    queueStart=System.Diagnostics.Stopwatch.GetTimestamp();
                    lease = await scheduler.AcquireAsync(path, priority, budget.Token, profile.Name, profile.AllowCloud, profile.LocalWaitSeconds, id,bufferedPreemptible:replayable,originalTimestamp:original,originalEnqueuedAt:submitted,retryPreempted:preemptions>0); EndQueue();
                    if (lease is null) reason = "queue_full";
                    else {
                        lease.SetStage("waiting_for_model"); readyStart=System.Diagnostics.Stopwatch.GetTimestamp();
                        if(deferWarm) warm=router.StartWarmupForModel(effectiveLocalModel, powerTransition || ((!profile.AllowCloud || !router.CloudEnabled) && router.ReadinessUncertainFor(effectiveLocalModel)),observation,requiredContext,learnContext,instant:priority==InferencePriority.Instant);
                        // Warm-up never acquires the scheduler lease, so this cannot deadlock.
                        while (await warm.WaitAsync(budget.Token)) {
                            await localGate.WaitAsync(budget.Token); held = true;
                            if (router.ReadyFor(effectiveLocalModel, requiredContext)) { forward = true; break; }
                            localGate.Release(); held = false;
                            warm = router.StartWarmupForModel(effectiveLocalModel,observer:observation,requiredContext:requiredContext,learnContext:learnContext,instant:priority==InferencePriority.Instant);
                            await Task.Delay(50, budget.Token);
                        }
                        if (!forward) reason = "warmup_failed";
                    }
                }
            } catch (OperationCanceledException) when (!ct.IsCancellationRequested) { reason = profile.LocalWaitSeconds == 0 ? "local_busy" : "local_wait_timeout"; }
            catch { if (held) localGate.Release(); lease?.Dispose(); throw; }
            finally { EndQueue(); EndReady(); }
            try {
                bool winUpdNow; lock (admission) winUpdNow = operations.WindowsUpdateActive;
                if(forward && (winUpdNow || ProtectionStatus().BlockLocal)) { forward=false; reason=winUpdNow?"windows_update":"desktop_"+ProtectionStatus().State; }
                if (forward) {
                    ct.ThrowIfCancellationRequested();
                    lease!.SetStage("forwarding");
                    ctx.Response.Headers["X-Gateway-Route"] = "local";
                    // Do not replay an inference POST in the cloud after dispatch (even on failure).
                    if(!replayable) {
                        using var localDeadline=CancellationTokenSource.CreateLinkedTokenSource(ct);
                        localDeadline.CancelAfter(TimeSpan.FromSeconds(localMaxExecSeconds));
                        try { await ForwardLocal(ctx, localBody, localDeadline.Token, effectiveLocalModel, confirmContext:learnContext?requiredContext:null, instant:priority==InferencePriority.Instant, deliveryPolicy:deliveryPolicy); return; }
                        catch(OperationCanceledException) when(localDeadline.IsCancellationRequested && !ct.IsCancellationRequested) {
                            if(!ctx.Response.HasStarted) await Error(ctx,504,"Local execution deadline exceeded.");
                            else ctx.Abort();
                            return;
                        }
                    }
                    using var execution=CancellationTokenSource.CreateLinkedTokenSource(requestDeadline.Token,lease!.PreemptionToken);
                    using var buffer=new BoundedResponseBuffer(NativeChatCandidate.MaxBytes);
                    var isolated=new DefaultHttpContext(); isolated.RequestServices=app.Services;
                    isolated.Request.Method=ctx.Request.Method; isolated.Request.Path=ctx.Request.Path; isolated.Request.QueryString=ctx.Request.QueryString; isolated.Request.ContentType=ctx.Request.ContentType;
                    isolated.Response.Body=buffer; isolated.RequestAborted=execution.Token;
                    var attempt=new RequestObservation(isolated){Profile=profile.Name,RequestedModel=alias,CloudAllowed=profile.AllowCloud}; isolated.Items[typeof(RequestObservation)]=attempt;
                    try {
                        try { _=await models.Detail(effectiveLocalModel,execution.Token); }
                        catch(SettingsException) { reason="local_model_unverified"; break; }
                        await ForwardLocal(isolated,localBody,execution.Token,effectiveLocalModel,confirmContext:learnContext?requiredContext:null,instant:priority==InferencePriority.Instant);
                    } catch(Exception e) when(lease.PreemptionToken.IsCancellationRequested && (e is OperationCanceledException or HttpRequestException or IOException)) {
                        await VerifyCancelledRunner();
                        if(requestDeadline.IsCancellationRequested) break;
                        if(++preemptions>settings.BufferedPreemptionRetryLimit) { reason="preemption_retry_limit"; break; }
                        if(runnerCancellation.Pending) { reason="runner_cancellation_unverified"; break; }
                        continue;
                    }
                    JsonObject? answer=null;
                    if(isolated.Response.StatusCode is >=200 and <300) {
                        if(path=="/api/generate") {
                            try { var doc=JsonNode.Parse(buffer.ToArray()); if(doc?["done"]?.GetValue<bool>()==true && doc["response"] is JsonValue text && text.TryGetValue<string>(out _)) answer=new JsonObject{["content"]=text.DeepClone()}; }
                            catch(Exception e) when(e is JsonException or InvalidOperationException) { }
                        } else {
                            var candidate=path=="/api/chat"?NativeChatCandidate.Parse(buffer.ToArray(),false):OpenAiChatCandidate.Parse(buffer.ToArray(),false);
                            if(candidate is not null && candidate.ValidFor(input!)) answer=candidate.Assistant;
                        }
                        if(answer is null) { await Error(ctx,502,"Invalid buffered local response."); return; }
                    }
                    if(observation is not null) {
                        observation.AdoptWinner(attempt,preemptions>0?"local_after_preemption":"local_buffered",observation.Attempts+attempt.Attempts);
                        if(answer is not null) observation.ObserveAnswer(answer);
                    }
                    ctx.Response.StatusCode=isolated.Response.StatusCode;
                    foreach(var header in isolated.Response.Headers) ctx.Response.Headers[header.Key]=header.Value;
                    ctx.Response.Headers["X-Gateway-Preemptions"]=preemptions.ToString(System.Globalization.CultureInfo.InvariantCulture);
                    await ctx.Response.Body.WriteAsync(buffer.ToArray(),ct); return;
                }
            } finally { if (held) localGate.Release(); lease?.Dispose(); }
        }
        break;
        }
        if(requestDeadline.IsCancellationRequested && !ct.IsCancellationRequested) { await Error(ctx,504,"Local execution deadline exceeded."); return; }
        ct.ThrowIfCancellationRequested();
        if (observation is not null) {
            observation.Reason=reason;
            if(observation.LocalAffinity) {
                bool resourceFallback=reason=="windows_update" || reason.StartsWith("desktop_",StringComparison.Ordinal);
                bool keep=settings.RetainAffinityOnCloudWin && (resourceFallback || !router.ConfirmedUnavailableFor(effectiveLocalModel) && !powerTransition);
                observation.AffinityAfter=keep; observation.AffinityFailuresAfter=keep?observation.LocalAffinityFailures:0;
                observation.AffinityDecision=resourceFallback && keep?"retained_desktop_protected":powerTransition?"power_transition":!router.ReadyForModel(effectiveLocalModel) && router.ConfirmedUnavailableFor(effectiveLocalModel)?"model_unloaded":keep?"retained_after_cloud_win":"retention_disabled";
            }
        }
        if (zeroLog) {
            await Error(ctx, 503, "Local execution unavailable; cloud fallback is prohibited in zero-log privacy mode.");
            return;
        }
        await router.CloudAsync(ctx, input!, alias!, profile, id, reason, ct, deliveryPolicy: deliveryPolicy);
        if(observation?.LocalAffinity==true) observation.Handover=new HandoverMetrics("local_affinity",null,observation.ExecutionSeconds,settings.HandoverPolicyFor(profile.Name).CloudPenaltyPercent,true,
            observation.AffinityAfter==true && observation.DispatchSucceeded==true,false,observation.Attempts>0,observation.EstimatedApiCostUsd,
            observation.DispatchSucceeded==true?"valid":"invalid_or_failed",FallbackTrigger:reason,AffinityDecision:observation.AffinityDecision,ConsecutiveLocalFailures:observation.AffinityFailuresAfter);
    } catch (QueueCancelledException) {
        // Explicit cancellation is never interpreted as a cloud-eligible timeout.
        if (!ct.IsCancellationRequested && !ctx.Response.HasStarted) await Error(ctx,409,"Request cancelled by gateway administrator.");
    } catch (OperationCanceledException) when (ct.IsCancellationRequested) {
        // Client disconnected. Disposing upstream response/request cancels proxy work.
    } catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException or SocketException) {
        if (!ConversationPrivacy.IsZeroLog(ctx.Request.Headers))
            log.LogWarning(ex, "Upstream request failed for {Path}", path);
        if (!ctx.Response.HasStarted) { ctx.Response.Clear(); await Error(ctx, 502, "Ollama upstream unavailable."); }
        else ctx.Abort();
    }
});
var cancellationRecovery=CancellationRecoveryLoop(app.Lifetime.ApplicationStopping);
var gamingEvictionLoop=GamingEvictionLoop(app.Lifetime.ApplicationStopping);
var deferredPoll=DeferredLoopAsync(app.Lifetime.ApplicationStopping);
var deferredCloudPoll=DeferredCloudLoopAsync(app.Lifetime.ApplicationStopping);
var historyPoll=HistoryLoopAsync(app.Lifetime.ApplicationStopping);
await app.RunAsync();
await cancellationRecovery;
await gamingEvictionLoop;
Task[] remainingWarmups; lock(admission) remainingWarmups=detachedWarmups.ToArray();
await Task.WhenAll(remainingWarmups);
if(modelWork is not null) await modelWork;
await Task.WhenAll(deferredPoll,deferredCloudPoll);
await historyPoll;
await readinessPoll;
await pricingPoll;
await exchangePoll;
pollLifetime.Dispose();

JsonArray DeferredMessages(DeferredJob job) {
    var messages=new JsonArray();
    if(job.Messages is not null) {
        foreach(var m in job.Messages) messages.Add(new JsonObject{["role"]=m.Role,["content"]=m.Content});
    } else {
        if(!string.IsNullOrEmpty(job.System)) messages.Add(new JsonObject{["role"]="system",["content"]=job.System});
        messages.Add(new JsonObject{["role"]="user",["content"]=job.Prompt});
    }
    return messages;
}
async Task SubmitSynchronousEventually(HttpContext ctx,JsonObject input,RoutingProfile profile,string alias,RequestObservation? observed,CancellationToken ct) {
    var path=ctx.Request.Path.Value!;
    var nativeGenerate=path=="/api/generate";
    if(!nativeGenerate && path is not ("/api/chat" or "/v1/chat/completions")) { await Error(ctx,400,"Eventually supports buffered text chat and generation only."); return; }
    // Do not silently drop tool calls, images, options, structured output, or streaming.
    string? prompt=null,system=null; DeferredMessage[]? messages=null;
    bool BoolFalse(JsonNode? n)=>n is JsonValue v && v.TryGetValue<bool>(out var b) && !b;
    bool TextNode(JsonNode? n)=>n is JsonValue v && v.TryGetValue<string>(out _);
    if((path.StartsWith("/api/",StringComparison.Ordinal) || input.ContainsKey("stream")) && !BoolFalse(input["stream"])) { await Error(ctx,400,"Eventually requires stream:false (buffered output)."); return; }
    if(nativeGenerate) {
        if(input.Any(p=>p.Key is not ("model" or "prompt" or "system" or "stream")) || !TextNode(input["prompt"]) || input["system"] is not null && !TextNode(input["system"])) { await Error(ctx,400,"Eventually generation supports model, prompt, system and stream:false only."); return; }
        prompt=input["prompt"]!.GetValue<string>(); system=input["system"]?.GetValue<string>();
    } else {
        if(input.Any(p=>p.Key is not ("model" or "messages" or "stream")) || input["messages"] is not JsonArray arr || arr.Any(m=>m is not JsonObject o || o.Count!=2 || !TextNode(o["role"]) || !TextNode(o["content"]))) { await Error(ctx,400,"Eventually chat supports text-only role/content messages and buffered output; tools and other options are unsupported."); return; }
        messages=arr.Select(m=>new DeferredMessage(m!["role"]!.GetValue<string>(),m["content"]!.GetValue<string>())).ToArray();
        if(!DeferredStore.ValidMessages(messages)) { await Error(ctx,400,"Invalid Eventually message sequence or size."); return; }
    }
    // Alias selection alone does not grant durable cloud consent. Privacy can only tighten it.
    bool consent=false;
    if(ctx.Request.Headers.TryGetValue("X-Gateway-Cloud-Consent",out var h)) {
        if(h.Count!=1 || h.ToString()!="allow") { await Error(ctx,400,"X-Gateway-Cloud-Consent only accepts allow."); return; }
        consent=profile.AllowCloud;
    }
    var id=Guid.NewGuid();
    if(ctx.Request.Headers.TryGetValue("X-Gateway-Deferred-Id",out var suppliedId) && (suppliedId.Count!=1 || !Guid.TryParse(suppliedId.ToString(),out id) || id==Guid.Empty)) { await Error(ctx,400,"X-Gateway-Deferred-Id must be a nonempty UUID."); return; }
    DeferredJob? job=null; string? failure=null; bool duplicate=false;
    if(observed is not null) { observed.RequestedModel=alias; observed.Profile="eventually"; observed.Priority="background"; observed.CloudAllowed=consent; observed.ObserveInput(input); }
    lock(admission) {
        try {
            if(operations.Blocked) throw new SettingsException("Gateway in maintenance.");
            if(deferred.Find(id) is not null || deferredAttempts.Keys.Any(k=>k.Id==id)) { duplicate=true; throw new SettingsException("Deferred ID already exists; query authenticated management status instead."); }
            job=deferred.Submit(settings,new(prompt,system,Id:id,Policy:"eventually",AllowCloud:consent,Messages:messages));
            // Durable passive waiting must not occupy foreground admission, inhibit sleep,
            // or prevent the deferred local worker from taking an idle slot.
            ctx.Items["durable-admission-released"]=true; admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy()); SignalDeferred();
        } catch(SettingsException ex) { failure=ex.Message; }
    }
    if(job is null) { await Error(ctx,duplicate?409:503,failure??"Eventually submission unavailable."); return; }
    ctx.Response.Headers["X-Gateway-Request-Id"]=id.ToString(); ctx.Response.Headers["X-Gateway-Deferred-Id"]=id.ToString(); ctx.Response.Headers.CacheControl="no-store";
    // Disconnect does not delete a durable job. Only authenticated management can retrieve it later.
    using var lifetime=CancellationTokenSource.CreateLinkedTokenSource(ct,app.Lifetime.ApplicationStopping);
    ct=lifetime.Token;
    while(true) {
        ct.ThrowIfCancellationRequested();
        DeferredJob? current; bool healthy;
        lock(admission) { current=deferred.Find(id); healthy=deferred.Healthy; }
        if(!healthy || current is null) { await Error(ctx,503,"Eventually result unavailable."); return; }
        if(current.State=="completed" && current.Result is string result) {
            ctx.Response.Headers["X-Gateway-Route"]=current.Winner??"local";
            if(observed is not null) { observed.Reason="durable_result"; observed.ObserveAnswer(new JsonObject{["role"]="assistant",["content"]=result}); }
            var completed=current.FinishedAt??DateTimeOffset.UtcNow;
            if(nativeGenerate) await ctx.Response.WriteAsJsonAsync(new {model=alias,created_at=completed,response=result,done=true,done_reason=current.FinishReason},ct);
            else if(path=="/api/chat") await ctx.Response.WriteAsJsonAsync(new {model=alias,created_at=completed,message=new {role="assistant",content=result},done=true,done_reason=current.FinishReason},ct);
            else await ctx.Response.WriteAsJsonAsync(new {id=$"chatcmpl-{id:N}",@object="chat.completion",created=completed.ToUnixTimeSeconds(),model=alias,choices=new[]{new {index=0,message=new {role="assistant",content=result},finish_reason=current.FinishReason}}},ct);
            return;
        }
        if(current.State is not ("waiting" or "running")) { await Error(ctx,current.State=="expired"?504:503,$"Eventually job {current.State}; inspect authenticated deferred status."); return; }
        // Independent of worker maintenance and configuration changes, enforce the HTTP wait bound.
        if(DateTimeOffset.UtcNow>=job.ExpiresAt) { await Error(ctx,504,"Eventually hard deadline reached."); return; }
        await Task.Delay(250,ct);
    }
}
async Task HistoryLoopAsync(CancellationToken stopping) {
    try { while(!stopping.IsCancellationRequested) {
        var cfg=CurrentSettings(); history.Sweep(cfg.HistoryRetentionDays,cfg.HistoryMaxRows);
        voiceRuns.Sweep(cfg.VoiceTelemetryRetentionDays,cfg.VoiceTelemetryMaxRows);
        voiceAudioClips.Sweep(cfg.AudioClipRetentionDays,cfg.AudioClipMaxCount);
        await Task.Delay(TimeSpan.FromMinutes(15),stopping);
    } } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
}
// All calls to PowerBusy are made under the admission lock, including the final power authorization.
// Cloud-only durable work participates in maintenance admission but never in desktop power accounting.
bool PowerBusy() { var snap=scheduler.Snapshot(); return inferenceAdmitted != 0 || prefill.Running || router.Warming || snap.Active || snap.VoiceHoldRemainingSeconds>0; }
bool GatewayWorkBusy() => PowerBusy() || deferredAttempts.Count!=0 || router.CloudActive!=0;
TimeSpan DeferredCheckDelay() { lock(admission) return deferred.NextCheckDelay(settings); }
// One eligible durable job may wait in the scheduler, with a separate cloud worker.
// Both workers commit through the same admission lock/store.
void CancelDeferredTransport(Guid id,string route) {
    if(deferredAttempts.TryGetValue((id,route),out var cancellation)) {
        try { cancellation.Cancel(); } catch(AggregateException ex) { log.LogWarning("Deferred cancellation failed ({Type})",ex.GetType().Name); }
    }
}
void CommitDeferredAttempt(DeferredJob job,string route,string state,string? result,string? error,bool countPreemption=true,string? finishReason=null) {
    try {
        var final=deferred.CompleteAttempt(job.Id,route,state,result,error,countPreemption,finishReason);
        if(final is null || final.State is not ("waiting" or "running")) {
            CancelDeferredTransport(job.Id,route=="local"?"cloud":"local");
            CancelDeferredTransport(job.Id,"wake");
            CancelDeferredTransport(job.Id,"local-queue");
        }
    } catch(SettingsException) {
        // A failed durable commit is never reported as a successful result.
        CancelDeferredTransport(job.Id,route=="local"?"cloud":"local");
        CancelDeferredTransport(job.Id,"wake");
        CancelDeferredTransport(job.Id,"local-queue");
    }
}

async Task DeferredLoopAsync(CancellationToken stopping) {
    try {
        while (!stopping.IsCancellationRequested) {
            await deferredLocalSignal.WaitAsync(DeferredCheckDelay(),stopping);
            DeferredJob? job=null,wakeJob=null,queuedJob=null; InferenceScheduler.Lease? lease=null; RuntimeSettings? cfg=null;
            CancellationTokenSource? attemptCancel=null,wakeCancel=null,queueCancel=null;
            Task<InferenceScheduler.Lease?>? pendingLease=null;
            // A successful version probe distinguishes an online cold model from
            // a sleeping desktop. This probe cannot wake the desktop or reserve GPU time.
            bool probe=false, reachable=false;
            lock(admission) {
                try {
                    deferred.Sweep(settings);
                    if(!deferred.Healthy || !settings.DeferredEnabled || !settings.InferenceEnabled || operations.Blocked || power.Pending) continue;
                    probe=!router.Ready && deferred.LocalCandidate(DateTimeOffset.UtcNow,false) is not null;
                } catch(SettingsException) { continue; }
            }
            if(probe) reachable=await Probe(stopping);
            lock(admission) {
                try {
                    deferred.Sweep(settings);
                    if(!deferred.Healthy || !settings.DeferredEnabled || !settings.InferenceEnabled || operations.Blocked || power.Pending) continue;
                    var now=DateTimeOffset.UtcNow;
                    // Legacy jobs retain their historical warm-model-only behavior.
                    var candidate=router.ReadyForModel(settings.LocalModel) ? deferred.LocalCandidate(now,true) : reachable ? deferred.LocalCandidate(now,false) : null;
                    if(candidate is null) {
                        var wakeCandidate=deferred.WakeCandidate(now,settings.WakeEnabled,settings.DeferredWakeAtDeadline);
                        if(wakeCandidate is not null && wakeCandidate.Model==settings.LocalModel && AllowWarmup() && !PowerBusy()) {
                            if(wakeCandidate.Policy is null) _=router.StartWarmup();
                            else {
                                wakeJob=wakeCandidate; wakeCancel=CancellationTokenSource.CreateLinkedTokenSource(stopping);
                                deferredAttempts.Add((wakeJob.Id,"wake"),wakeCancel);
                                admitted++; inferenceAdmitted++; power.ObserveWork(true);
                            }
                        }
                    } else {
                        if(ProtectionStatus().BlockLocal) continue;
                        queuedJob=candidate;
                        queueCancel=CancellationTokenSource.CreateLinkedTokenSource(stopping);
                        var remaining=candidate.ExpiresAt-now;
                        if(remaining<=TimeSpan.Zero) { queueCancel.Dispose(); continue; }
                        queueCancel.CancelAfter(remaining);
                        // The persistent record stays waiting until a real local lease and GPU gate are held.
                        // Age from earliest eligibility, not from this polling iteration or a retry.
                        var ageSeconds=Math.Max(0,(now-candidate.NotBefore).TotalSeconds);
                        var stamp=System.Diagnostics.Stopwatch.GetTimestamp()-(long)(ageSeconds*System.Diagnostics.Stopwatch.Frequency);
                        deferredAttempts.Add((candidate.Id,"local-queue"),queueCancel);
                        admitted++; // maintenance/configuration lease, not desktop power demand
                        pendingLease=scheduler.AcquireAsync(candidate.Messages is null?"/api/generate":"/api/chat",InferencePriority.Background,queueCancel.Token,
                            "deferred",candidate.AllowCloud,null,candidate.Id,originalTimestamp:stamp,originalEnqueuedAt:candidate.NotBefore,durableAdmission:true);
                    }
                } catch(SettingsException) { continue; } // Store marks itself unhealthy and stops execution.
            }
            if(wakeJob is not null && wakeCancel is not null) {
                // Eventually wakes only the desktop, without reserving the GPU or loading
                // a model ahead of a newly arrived Instant. The normal shared wakeLock
                // coalesces this with foreground wake attempts.
                try {
                    var wakeUntil=wakeJob.AllowCloud?wakeJob.CloudEligibleAt!.Value:wakeJob.ExpiresAt;
                    var remaining=wakeUntil-DateTimeOffset.UtcNow;
                    if(remaining>TimeSpan.Zero) {
                        using var wakeDeadline=CancellationTokenSource.CreateLinkedTokenSource(wakeCancel.Token);
                        wakeDeadline.CancelAfter(remaining);
                        try { _=await EnsureAwake(wakeDeadline.Token,null); }
                        catch(OperationCanceledException) when(!stopping.IsCancellationRequested) { }
                        catch(Exception ex) when(ex is HttpRequestException or SocketException or IOException) { log.LogWarning("Deferred wake failed ({Type})",ex.GetType().Name); }
                    }
                } finally { lock(admission) {
                    deferredAttempts.Remove((wakeJob.Id,"wake")); wakeCancel.Dispose();
                    admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy());
                } }
                continue;
            }
            if(queuedJob is not null && queueCancel is not null && pendingLease is not null) {
                bool held=false, explicitQueueCancel=false;
                try {
                    lease=await pendingLease;
                    if(lease is null) continue;
                    // A promoted durable request may still race warmup or maintenance. Do not hold the
                    // admission lock across network work or while waiting for the local gate.
                    lock(admission) {
                        var current=deferred.Find(queuedJob.Id);
                        if(queueCancel.IsCancellationRequested || !deferred.Healthy || !settings.DeferredEnabled || !settings.InferenceEnabled ||
                           operations.Blocked || power.Pending || ProtectionStatus().BlockLocal || current is null ||
                           current.State is not ("waiting" or "running") || current.LocalActive || current.LocalDone ||
                           DateTimeOffset.UtcNow>=current.ExpiresAt || !localGate.Wait(0)) continue;
                        held=true;
                        job=deferred.StartAttempt(current.Id,"local");
                        if(job.Model!=settings.LocalModel) { CommitDeferredAttempt(job,"local","failed",null,"local_model_changed"); job=null; continue; }
                        attemptCancel=CancellationTokenSource.CreateLinkedTokenSource(stopping,lease.PreemptionToken);
                        deferredAttempts.Add((job.Id,"local"),attemptCancel);
                        cfg=settings; admitted++; inferenceAdmitted++; power.ObserveWork(true);
                    }
                } catch(QueueCancelledException) { explicitQueueCancel=true; }
                  catch(OperationCanceledException) when(queueCancel.IsCancellationRequested) { }
                  catch(SettingsException) { }
                finally {
                    lock(admission) {
                        if(explicitQueueCancel) {
                            // Explicit queue cancellation must not silently resubmit a waiting job.
                            // If cloud has already started, cancel only the local branch.
                            try { deferred.CancelLocalQueue(queuedJob.Id); } catch(SettingsException) { }
                        }
                        deferredAttempts.Remove((queuedJob.Id,"local-queue")); queueCancel.Dispose(); admitted--;
                        if(cfg is null) { if(held) localGate.Release(); lease?.Dispose(); lease=null; attemptCancel?.Dispose(); }
                        power.ObserveWork(PowerBusy());
                    }
                }
            }
            if(job is null || lease is null || cfg is null || attemptCancel is null) continue;
            string state="failed", error="local_inference_failed"; string? result=null,finishReason=null;
            var started=System.Diagnostics.Stopwatch.GetTimestamp(); bool dispatched=false;
            long? inputTokens=null, outputTokens=null; double? reportedLoad=null; int? responseStatus=null;
            var startedAt=DateTimeOffset.UtcNow;
            try {
                lease.SetStage("forwarding");
                using var timeout=CancellationTokenSource.CreateLinkedTokenSource(attemptCancel.Token);
                var remaining=job.ExpiresAt-DateTimeOffset.UtcNow;
                if(remaining<=TimeSpan.Zero) { state="expired"; error="deadline_expired"; continue; }
                timeout.CancelAfter(TimeSpan.FromTicks(Math.Min(remaining.Ticks,TimeSpan.FromSeconds(cfg.DeferredExecutionTimeoutSeconds).Ticks)));
                var ct=timeout.Token;
                var body=new JsonObject{["model"]=job.Model,["prompt"]=job.Prompt,["system"]=job.System??"",["stream"]=false,["keep_alive"]=$"{cfg.KeepAliveSeconds}s",["options"]=new JsonObject{["num_predict"]=cfg.DeferredMaxOutputTokens}};
                if(job.Messages is not null) { body.Remove("prompt"); body.Remove("system"); body["messages"]=DeferredMessages(job); }
                if(!cfg.Profiles.Values.Any(p=>p.LocalPool.Length>0) && router.SelectContext(body, job.Model).Effective is int requested)
                    body["options"]!["num_ctx"]=requested;
                if(ProtectionStatus().BlockLocal) { state="preempted"; error="desktop_protected"; continue; }
                if(job.Policy=="eventually") {
                    // Do not call EnsureAwake here: the desktop may have slept since
                    // the passive probe. Never send text to a cloud-backed Ollama tag.
                    if(!await Probe(ct)) { state="preempted"; error="desktop_unavailable"; continue; }
                }
                try { _=await models.Detail(job.Model,ct); }
                catch(SettingsException) { error="local_model_unverified"; continue; }
                if(job.Policy=="eventually") {
                    if(cfg.Profiles.Values.Any(p=>p.LocalPool.Length>0)) {
                        // Preserve the exact submitted model, but do not bypass the
                        // calibrated pool allocator in a multi-model installation.
                        var chat=new JsonObject{["model"]=job.Model,["messages"]=DeferredMessages(job),["options"]=body["options"]!.DeepClone(),["keep_alive"]=body["keep_alive"]!.DeepClone()};
                        ResidentModelManager.Selection? selected=null;
                        try { selected=await residentModels.Select(chat,job.Model,cfg,ct,false,()=>!ProtectionStatus().BlockLocal,gpuWork.Enter); }
                        catch(SettingsException) { }
                        if(selected is null) { state="preempted"; error="deferred_pool_unavailable"; continue; }
                        body["model"]=selected.Model; body["options"]=selected.Body["options"]!.DeepClone();
                        if(selected.Body["keep_alive"] is JsonNode keep) body["keep_alive"]=keep.DeepClone();
                    }
                    if(ProtectionStatus().BlockLocal) { state="preempted"; error="desktop_protected"; continue; }
                }
                if(ProtectionStatus().BlockLocal) { state="preempted"; error="desktop_protected"; continue; }
                ct.ThrowIfCancellationRequested();
                var beforeLoad=await CaptureGamingColdLoad(body["model"]!.GetValue<string>(),ct);
                if(ProtectionStatus().BlockLocal) { state="preempted"; error="desktop_protected"; continue; }
                using var req=new HttpRequestMessage(HttpMethod.Post,new Uri(upstream,job.Messages is null?"api/generate":"api/chat")) {
                    Content=new StringContent(body.ToJsonString(),Encoding.UTF8,"application/json")
                };
                using var trackedGpuWork=gpuWork.Enter();
                dispatched=true;
                using var response=await localClient.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct); responseStatus=(int)response.StatusCode;
                if(response.IsSuccessStatusCode) {
                    using var buffer=new MemoryStream(); await using var stream=await response.Content.ReadAsStreamAsync(ct);
                    var bytes=new byte[8192]; int n;
                    while((n=await stream.ReadAsync(bytes.AsMemory(),ct))!=0) {
                        if(buffer.Length+n>DeferredStore.MaxResultBytes) throw new IOException("Deferred response too large.");
                        buffer.Write(bytes,0,n);
                    }
                    var doc=JsonNode.Parse(buffer.ToArray());
                    if(doc?["prompt_eval_count"] is JsonValue promptCount && promptCount.TryGetValue<long>(out var input) && input>=0) inputTokens=input;
                    if(doc?["eval_count"] is JsonValue evalCount && evalCount.TryGetValue<long>(out var output) && output>=0) outputTokens=output;
                    if(doc?["load_duration"] is JsonValue loadDuration && loadDuration.TryGetValue<long>(out var load) && load>=0) reportedLoad=load/1e9;
                    if(doc?["done"]?.GetValue<bool>()==true && (job.Messages is null ? doc["response"] : doc["message"]?["content"]) is JsonValue text && (job.Messages is null || (doc["message"]?["tool_calls"] is null or JsonArray {Count:0}) && doc["message"]?["role"]?.GetValue<string>()=="assistant") && text.TryGetValue<string>(out var answer) && answer is not null && Encoding.UTF8.GetByteCount(answer)<=65536) {
                        if(DateTimeOffset.UtcNow>=job.ExpiresAt) { state="expired"; error="deadline_expired"; }
                        else { result=answer; state="completed"; error=""; finishReason=doc["done_reason"] is JsonValue endReason && endReason.TryGetValue<string>(out var endText)?endText:null; }
                    } else error="invalid_local_response";
                    if(state=="completed" && beforeLoad is not null) await ConfirmGamingColdLoad(beforeLoad,ct);
                }
            } catch(OperationCanceledException) {
                error=stopping.IsCancellationRequested ? "restart" : lease.PreemptionToken.IsCancellationRequested ? "instant_preemption" : "execution_timeout";
                if(stopping.IsCancellationRequested) state="interrupted";
                else if(DateTimeOffset.UtcNow>=job.ExpiresAt) { state="expired"; error="deadline_expired"; }
                else if(lease.PreemptionToken.IsCancellationRequested) state="preempted";
                else if(attemptCancel.IsCancellationRequested) { state="cancelled"; error="other_route_committed"; }
            }
              catch(Exception ex) when(ex is HttpRequestException or IOException or JsonException or InvalidOperationException) { log.LogWarning("Deferred inference failed ({Type})",ex.GetType().Name); }
            finally {
                if(dispatched && lease.PreemptionToken.IsCancellationRequested && state!="completed") await VerifyCancelledRunner();
                bool finalRecord=false,transportSuccess=state=="completed";
                lock(admission) {
                    var before=deferred.Find(job.Id);
                    CommitDeferredAttempt(job,"local",state,result,error.Length==0?null:error,error=="instant_preemption",finishReason);
                    var after=deferred.Find(job.Id);
                    finalRecord=before is {LocalActive:true} && after is not null && after.State is not ("waiting" or "running") && (after.Winner is null || after.Winner=="local");
                    if(before?.Winner=="cloud") { state="superseded"; error="cloud_winner"; }
                    if(!deferred.Healthy) { state="failed"; error="deferred_store_unavailable"; }
                }
                try {
                    var duration=System.Diagnostics.Stopwatch.GetElapsedTime(started).TotalSeconds;
                    var rowId=finalRecord?job.Id:Guid.NewGuid();
                    LocalElectricityCost? localElec=null;
                    if(dispatched) {
                        string ownState; Guid? ownWake;
                        lock(admission) { ownState=power.OwnershipState; ownWake=power.CurrentWakeId; }
                        localElec=electricity.RecordLocalTurn(rowId,started,duration,cfg,ownState,ownWake);
                        var curElec=electricity.CurrentTelemetry;
                        usage.Local(cfg,transportSuccess,duration,localElec?.ActiveKwh??0,localElec?.ActiveCost??0m,localElec?.Currency,curElec.BasePriceMonthly,curElec.HouseDailyEnergyKwh);
                    }
                    if(cfg.HistoryEnabled) {
                        var finishedAt=DateTimeOffset.UtcNow;
                        history.Record(new HistoryRow(rowId,job.CreatedAt,startedAt,finishedAt,job.Messages is null?"/api/generate":"/api/chat",null,"deferred",job.Model,job.Policy??"deferred","background",job.AllowCloud,
                            dispatched?"local":null,null,dispatched?job.Model:null,error.Length==0?"deferred_execution":error,
                            Math.Max(0,(startedAt-job.CreatedAt).TotalSeconds),duration,Math.Max(0,(finishedAt-job.CreatedAt).TotalSeconds),inputTokens,outputTokens,
                            dispatched?0m:null,dispatched?1:0,responseStatus??0,state,ReportedLoadSeconds:reportedLoad,LocalElectricityCost:localElec),cfg.HistoryRetentionDays,cfg.HistoryMaxRows);
                    }
                }
                finally {
                    lock(admission) {
                        deferredAttempts.Remove((job.Id,"local")); attemptCancel.Dispose();
                        localGate.Release(); lease.Dispose(); admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy());
                        if(finalRecord || state=="completed") SignalDeferred();
                    }
                }
            }
        }
    } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
}
// Exactly one durable cloud attempt at a time; it uses the ordinary shared provider
// slots, budgets, pricing, allowlists and adapter. It does not acquire the GPU lease.
async Task DeferredCloudLoopAsync(CancellationToken stopping) {
    try {
        while(!stopping.IsCancellationRequested) {
            await deferredCloudSignal.WaitAsync(DeferredCheckDelay(),stopping);
            DeferredJob? job=null; RuntimeSettings? cfg=null; HybridRouter? activeRouter=null; CancellationTokenSource? attemptCancel=null;
            lock(admission) {
                try {
                    deferred.Sweep(settings);
                    if(!deferred.Healthy || !settings.DeferredEnabled || !settings.InferenceEnabled || operations.Blocked || !settings.CloudEnabled) continue;
                    var candidate=deferred.CloudCandidate(DateTimeOffset.UtcNow,j=>settings.Profiles[j.EffectiveCloudProfile].AllowCloud);
                    if(candidate is null) continue;
                    job=deferred.StartAttempt(candidate.Id,"cloud");
                    attemptCancel=CancellationTokenSource.CreateLinkedTokenSource(stopping);
                    deferredAttempts.Add((job.Id,"cloud"),attemptCancel);
                    cfg=settings; activeRouter=router; admitted++;
                } catch(SettingsException) { continue; }
            }
            if(job is null || cfg is null || activeRouter is null || attemptCancel is null) continue;
            string state="failed",error="cloud_inference_failed"; string? result=null,finishReason=null;
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(attemptCancel.Token);
            using var buffer=new BoundedResponseBuffer(DeferredStore.MaxResultBytes);
            var isolated=new DefaultHttpContext(); isolated.RequestServices=app.Services;
            isolated.Request.Method="POST"; isolated.Request.Path="/v1/chat/completions"; isolated.RequestAborted=timeout.Token;
            isolated.Response.Body=buffer;
            var observation=new RequestObservation(isolated){Profile="eventually",Priority="background",RequestedModel=job.Model,CloudAllowed=true};
            isolated.Items[typeof(RequestObservation)]=observation;
            var startedAt=DateTimeOffset.UtcNow;
            try {
                var remaining=job.ExpiresAt-DateTimeOffset.UtcNow;
                if(remaining<=TimeSpan.Zero) { state="expired"; error="deadline_expired"; continue; }
                timeout.CancelAfter(TimeSpan.FromTicks(Math.Min(remaining.Ticks,TimeSpan.FromSeconds(cfg.DeferredExecutionTimeoutSeconds).Ticks)));
                var messages=DeferredMessages(job);
                var input=new JsonObject{["model"]=job.Model,["messages"]=messages,["stream"]=false,["max_completion_tokens"]=cfg.DeferredMaxOutputTokens};
                // Old consenting records retain the Background policy; new records use Eventually.
                var cloudProfile=job.EffectiveCloudProfile;
                await activeRouter.CloudAsync(isolated,input,$"gateway-{cloudProfile}:latest",new RoutingProfile(cloudProfile,InferencePriority.Background,0,job.AllowCloud && cfg.Profiles[cloudProfile].AllowCloud),job.Id,"eventually_deadline",timeout.Token);
                timeout.Token.ThrowIfCancellationRequested();
                if(isolated.Response.StatusCode==429) { state="busy"; error="cloud_capacity_or_budget"; }
                else if(isolated.Response.StatusCode is >=200 and <300) {
                    var candidate=OpenAiChatCandidate.Parse(buffer.ToArray(),false);
                    if(candidate is not null && candidate.ValidFor(input) && candidate.Assistant["content"] is JsonValue text && text.TryGetValue<string>(out var answer) && answer is not null && Encoding.UTF8.GetByteCount(answer)<=65536) {
                        result=answer; state="completed"; error=""; finishReason=JsonNode.Parse(buffer.ToArray())?["choices"]?[0]?["finish_reason"]?.GetValue<string>();
                    } else error="invalid_cloud_response";
                }
            } catch(OperationCanceledException) {
                if(stopping.IsCancellationRequested) { state="interrupted"; error="restart"; }
                else if(DateTimeOffset.UtcNow>=job.ExpiresAt) { state="expired"; error="deadline_expired"; }
                else if(attemptCancel.IsCancellationRequested) { state="cancelled"; error="other_route_committed"; }
                else error="execution_timeout";
            } catch(Exception ex) when(ex is HttpRequestException or IOException or JsonException or InvalidOperationException) {
                log.LogWarning("Deferred cloud inference failed ({Type})",ex.GetType().Name);
            } finally {
                bool finalRecord=false;
                lock(admission) {
                    var before=deferred.Find(job.Id);
                    CommitDeferredAttempt(job,"cloud",state,result,error.Length==0?null:error,finishReason:finishReason);
                    var after=deferred.Find(job.Id);
                    finalRecord=before is {CloudActive:true} && after is not null && after.State is not ("waiting" or "running") && (after.Winner is null || after.Winner=="cloud");
                    if(before?.Winner=="local") { state="superseded"; error="local_winner"; }
                    if(!deferred.Healthy) { state="failed"; error="deferred_store_unavailable"; }
                }
                try {
                    if(cfg.HistoryEnabled) {
                        var row=observation.Complete(isolated.Response.StatusCode,false,state!="completed") with {
                            Id=finalRecord?job.Id:Guid.NewGuid(),SubmittedAt=job.CreatedAt,Endpoint=job.Messages is null?"/api/generate":"/api/chat",Source="deferred",Outcome=state,
                            Reason=error.Length==0?"eventually_deadline":error,TotalSeconds=Math.Max(0,(DateTimeOffset.UtcNow-job.CreatedAt).TotalSeconds),
                            PreDispatchSeconds=Math.Max(0,(startedAt-job.CreatedAt).TotalSeconds)};
                        history.Record(row,cfg.HistoryRetentionDays,cfg.HistoryMaxRows);
                    }
                } finally {
                    lock(admission) {
                        deferredAttempts.Remove((job.Id,"cloud")); attemptCancel.Dispose(); admitted--; deferredLocalSignal.Pulse();
                        if(finalRecord || state=="completed") deferredCloudSignal.Pulse();
                    }
                }
            }
        }
    } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
}
async Task VerifyCancelledRunner() {
    runnerCancellation.Begin();
    using var timeout=CancellationTokenSource.CreateLinkedTokenSource(app.Lifetime.ApplicationStopping);
    timeout.CancelAfter(TimeSpan.FromSeconds(5));
    try {
        while(runnerCancellation.Pending) {
            await ProbeCancelledInventory(timeout.Token);
            if(runnerCancellation.Pending) await Task.Delay(250,timeout.Token);
        }
    } catch(OperationCanceledException) { runnerCancellation.Timeout(); }
}
async Task ProbeCancelledInventory(CancellationToken ct) {
    if(!runnerCancellation.Pending) return;
    try {
        using var response=await localClient.GetAsync(new Uri(upstream,"api/ps"),ct);
        if(response.IsSuccessStatusCode && JsonNode.Parse(await response.Content.ReadAsStringAsync(ct))?["models"] is JsonArray {Count:0}) runnerCancellation.ObserveInventory(true);
    } catch(Exception e) when(e is HttpRequestException or IOException or JsonException or InvalidOperationException) { }
}
async Task CancellationRecoveryLoop(CancellationToken ct) {
    try { while(!ct.IsCancellationRequested) {
        await Task.Delay(1000,ct);
        if(!runnerCancellation.Pending || !await localGate.WaitAsync(0,ct)) continue;
        try { using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct); timeout.CancelAfter(2000); await ProbeCancelledInventory(timeout.Token); }
        catch(OperationCanceledException) when(!ct.IsCancellationRequested) { }
        finally { localGate.Release(); }
    }} catch(OperationCanceledException) when(ct.IsCancellationRequested) { }
}
Task<ModelLibrary.Model?> CaptureGamingColdLoad(string model,CancellationToken ct)=>residentModels.CaptureColdLoad(model,settings,ct);
Task ConfirmGamingColdLoad(ModelLibrary.Model? before,CancellationToken ct)=>residentModels.ConfirmColdLoad(before,settings,ct);
async Task GamingEvictionLoop(CancellationToken ct) {
    // Low-priority maintenance, never a wake request. Attempt each configured
    // model only once per busy episode; an unknown sample cannot reset the episode.
    var attempted=new HashSet<string>(StringComparer.Ordinal);
    int count=0; long? previousSample=null; int busySamples=0;
    void State(string state,string? model=null,string? reason=null) => Volatile.Write(ref gamingEviction,new GamingEvictionStatus(state,count,model,reason));
    try { while(!ct.IsCancellationRequested) {
        await Task.Delay(1000,ct);
        RuntimeSettings cfg; bool held=false;
        lock(admission) {
            cfg=settings;
            var status=ProtectionStatus();
            if(!cfg.GamingModelEvictionEnabled || !cfg.ExclusiveOllamaModelManagement || !cfg.DesktopProtectionEnabled) {
                attempted.Clear(); previousSample=null; busySamples=0; State("disabled"); continue;
            }
            if(status.State is "available" or "gateway_busy") { attempted.Clear(); previousSample=null; busySamples=0; State("idle"); continue; }
            if(!GamingEvictionPolicy.Eligible(cfg,status,gpuWork.Active,runnerCancellation.Pending) || desktopProtection.CalibrationMemory(cfg.GpuAttributionMaxAgeSeconds) is not {} sample) {
                previousSample=null; busySamples=0; State("waiting",reason:status.State); continue;
            }
            if(sample.Stamp!=previousSample) { previousSample=sample.Stamp; busySamples++; }
            if(busySamples<2 || operations.Blocked || power.Pending || router.Warming || scheduler.Snapshot().Active || !localGate.Wait(0)) continue;
            // Prevent concurrent reconfiguration / restoration / model management.
            held=true; admitted++; inferenceAdmitted++; power.ObserveWork(true);
        }
        try {
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct); timeout.CancelAfter(TimeSpan.FromSeconds(15));
            var token=timeout.Token;
            bool Allowed() { lock(admission) return !ct.IsCancellationRequested && !operations.Blocked && !power.Pending && ReferenceEquals(cfg,settings) && GamingEvictionPolicy.Eligible(cfg,ProtectionStatus(),gpuWork.Active,runnerCancellation.Pending); }
            if(!Allowed()) continue;
            var inventory=await models.Local(token,true);
            var candidate=inventory.FirstOrDefault(m=>GamingEvictionPolicy.Candidate(cfg,m,residentModels.Owns(m)) && !attempted.Contains(ModelLibrary.Canonical(m.Id)));
            if(candidate is null) { if(attempted.Count==0) State("no_eligible_models"); continue; }
            var model=ModelLibrary.Canonical(candidate.Id);
            // Scope is explicitly configured, positively gateway-owned runners;
            // never adopt a preexisting runner, even in exclusive mode.
            attempted.Add(model);
            _=await models.Detail(model,token);
            var current=(await models.Local(token,true)).FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==model);
            if(current is null || !GamingEvictionPolicy.Candidate(cfg,current,residentModels.Owns(current)) || current.Digest!=candidate.Digest || !Allowed()) { State("skipped",model,"inventory_or_gpu_changed"); continue; }
            State("evicting",model);
            // Once unload starts, old ownership is no longer evidence, even if
            // the response times out. A later cold load must earn ownership again.
            residentModels.ForgetOwnership(model);
            using(var work=gpuWork.Enter()) await models.ChangeResidency(model,checked((int)current.LoadedContext!.Value),0,token);
            router.InvalidateReadiness();
            var after=await models.Local(token,true);
            if(after.Any(m=>ModelLibrary.Canonical(m.Id)==model && m.Running) || !after.Any(m=>ModelLibrary.Canonical(m.Id)==model)) { State("unverified",model,"runner_inventory_not_confirmed"); continue; }
            count++; State("evicted",model);
        } catch(OperationCanceledException) when(!ct.IsCancellationRequested) { router.InvalidateReadiness(); State("unverified",reason:"timeout"); }
        catch(Exception e) when(e is SettingsException or HttpRequestException or IOException or JsonException or InvalidOperationException or OverflowException) { router.InvalidateReadiness(); State("unverified",reason:e.GetType().Name); }
        finally { if(held) lock(admission) { localGate.Release(); admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy()); SignalDeferred(); } }
    }} catch(OperationCanceledException) when(ct.IsCancellationRequested) { }
}
DesktopProtectionStatus ProtectionStatus() {
    var cfg=settings; var status=desktopProtection.Status(cfg.DesktopProtectionEnabled,cfg.ExternalGpuThresholdPercent,cfg.GpuAttributionMaxAgeSeconds,cfg.DesktopRecoverySeconds,gpuWork.Active);
    if(status.RamTotalBytes is null && models.FreshRam() is { } ram) status=status with {RamTotalBytes=ram.Total,RamUsedBytes=ram.Used};
    return runnerCancellation.Pending?status with {State="runner_unverified",BlockLocal=true,Reason="cancelled_runner_not_observed_idle"}:status;
}
bool AllowWarmup() { var state=ProtectionStatus(); return !state.BlockLocal || state.State=="unknown"; }
async Task<bool> WaitForGpuCapacity(CancellationToken ct) {
    // Wake is allowed with stale telemetry, but no GPU work starts until a fresh report.
    var start=System.Diagnostics.Stopwatch.GetTimestamp();
    while(true) {
        ct.ThrowIfCancellationRequested(); var state=ProtectionStatus();
        if(!state.BlockLocal) return true;
        if(state.State!="unknown" || System.Diagnostics.Stopwatch.GetElapsedTime(start)>TimeSpan.FromSeconds(8)) return false;
        await gpuAttributionSignal.WaitAsync(TimeSpan.FromMilliseconds(250),ct);
    }
}
async Task WaitForPowerTransition(CancellationToken ct) {
    while (true) {
        double seconds; lock (admission) seconds = power.PendingSeconds;
        if (seconds <= 0) return;
        await Task.Delay(TimeSpan.FromMilliseconds(Math.Max(10, seconds*1000)), ct);
    }
}
async Task<IResult> AgentEndpoint(HttpContext ctx, bool authorize) {
    if (!ctx.Request.HasJsonContentType()) return Results.Json(new { error="JSON report required." },statusCode:415);
    AgentReport? report;
    try { report = await ctx.Request.ReadFromJsonAsync<AgentReport>(cancellationToken:ctx.RequestAborted); }
    catch (JsonException) { return Results.BadRequest(new { error="Invalid agent report." }); }
    catch (BadHttpRequestException ex) { return Results.Json(new { error="Invalid agent report." },statusCode:ex.StatusCode); }
    if (report is null) return Results.BadRequest(new { error="Agent report required." });
    string? syncOwnState = null; Guid? syncWakeId = null; RuntimeSettings? syncCfg = null;
    IResult result;
    lock (admission) {
        try {
            if(!PowerCoordinator.SupportsProtocol(report.ProtocolVersion)) {
                power.ObserveIncompatibleProtocol(report.ProtocolVersion,report.TransitionId);
                operations.ObserveProtocol(false);
                syncOwnState=power.OwnershipState; syncWakeId=power.CurrentWakeId; syncCfg=settings;
                result = Results.BadRequest(new {error="Unsupported agent protocol; power commands disabled.",minimumProtocol=1,maximumProtocol=2});
            }
            else if (authorize) {
                var act = power.Authorize(settings, report, PowerBusy() || operations.Blocked || ProtectionStatus().BlockLocal,operations.DelayForWindowsUpdate(settings,installedVersion));
                syncOwnState=power.OwnershipState; syncWakeId=power.CurrentWakeId; syncCfg=settings;
                result = Results.Json(new { action=act });
            }
            else {
                var directive=power.Heartbeat(settings, report, PowerBusy() || operations.Blocked || ProtectionStatus().BlockLocal,operations.DelayForWindowsUpdate(settings,installedVersion));
                syncOwnState=power.OwnershipState; syncWakeId=power.CurrentWakeId; syncCfg=settings;
                operations.ObserveProtocol(true);
                deferredLocalSignal.Pulse();
                PulseSignal(wakeProbeSignal);
                if (Operations.ValidRelease(report.AgentVersion)) Volatile.Write(ref activeStamp,activeStamp with { Agent=report.AgentVersion });
                var notify=operations.ShouldNotifyWindows(settings,installedVersion,report.AgentVersion,directive.RestoreAction=="none");
                // Do not delay or cancel already authorized power operations for a mere check.
                result = Results.Json(directive with { CheckForUpdate=notify && directive.RestoreAction=="none" });
            }
        } catch (SettingsException ex) { return Results.BadRequest(new { error=ex.Message }); }
    }
    if (syncOwnState is not null && syncCfg is not null) SyncElectricityWake(syncCfg, syncOwnState, syncWakeId);
    return result;
}
void SyncElectricityWake(RuntimeSettings cfg, string ownershipState, Guid? wakeId) {
    var amortized = electricity.SyncWakeOwnership(ownershipState, wakeId, cfg);
    if (amortized is null) return;
    if (amortized.TurnUpdates.Count > 0) history.UpdateLocalElectricityCosts(amortized.TurnUpdates);
    var cur = electricity.CurrentTelemetry;
    usage.RecordLocalWakeOverhead(cfg, amortized.WakeCooldownKwh, amortized.WakeCooldownCost, amortized.Currency, cur.BasePriceMonthly, cur.HouseDailyEnergyKwh);
}
async Task<bool> Probe(CancellationToken ct) {
    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
    timeout.CancelAfter(TimeSpan.FromSeconds(settings.ProbeTimeoutSeconds));
    try {
        using var response = await localClient.GetAsync(new Uri(upstream, "api/version"), HttpCompletionOption.ResponseHeadersRead, timeout.Token);
        return response.IsSuccessStatusCode;
    } catch (Exception ex) when (!ct.IsCancellationRequested && (ex is HttpRequestException or OperationCanceledException or IOException)) { return false; }
}
async Task SendWakePacket(CancellationToken ct) {
    var packet=new byte[102]; Array.Fill(packet,(byte)0xff,0,6);
    for(int i=0;i<16;i++) Buffer.BlockCopy(mac,0,packet,6+i*6,6);
    using var udp=new UdpClient(AddressFamily.InterNetwork){EnableBroadcast=true};
    await udp.SendAsync(packet.AsMemory(),new IPEndPoint(broadcast,9),ct);
}
async Task<bool> EnsureAwake(CancellationToken ct, InferenceScheduler.Lease? lease) {
    await WaitForPowerTransition(ct);
    bool knownAsleep;
    lock (admission) knownAsleep = power.Configured && !power.AgentOnline(settings);
    if (!knownAsleep && await Probe(ct)) return true;
    if (!settings.WakeEnabled) return knownAsleep && await Probe(ct);
    lease?.SetStage("waiting_for_upstream");
    bool waitedForLock = !wakeLock.Wait(0);
    if (waitedForLock) await wakeLock.WaitAsync(ct);
    try {
        // Only re-probe inside wakeLock if another caller held the lock (it may have woken the PC).
        if (waitedForLock && await Probe(ct)) return true;
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(settings.WakeTimeoutSeconds));
        var token = timeout.Token;
        var nextWake = DateTimeOffset.MinValue;
        bool wakeIntentNoted=false;
        try {
            while (true) {
                token.ThrowIfCancellationRequested();
                if (DateTimeOffset.UtcNow >= nextWake) {
                    if(!wakeIntentNoted) {
                        string ws; Guid? wid; RuntimeSettings wcfg;
                        lock(admission) { power.NoteWake(settings); ws=power.OwnershipState; wid=power.CurrentWakeId; wcfg=settings; }
                        SyncElectricityWake(wcfg, ws, wid);
                        wakeIntentNoted=true;
                    }
                    try { await SendWakePacket(token); }
                    catch {
                        string ws; Guid? wid; RuntimeSettings wcfg;
                        lock(admission) { power.WakeSendFailed(); ws=power.OwnershipState; wid=power.CurrentWakeId; wcfg=settings; }
                        SyncElectricityWake(wcfg, ws, wid);
                        throw;
                    }
                    log.LogInformation("Wake-on-LAN packet sent to {Broadcast}", broadcast);
                    nextWake = DateTimeOffset.UtcNow.AddSeconds(settings.WakeRetrySeconds);
                }
                if (await Probe(token)) { log.LogInformation("Ollama is available"); return true; }
                await wakeProbeSignal.WaitAsync(TimeSpan.FromSeconds(settings.WakePollSeconds), token);
            }
        } catch (OperationCanceledException) when (!ct.IsCancellationRequested) { return false; }
    } finally { wakeLock.Release(); }
}
HttpRequestMessage MakeRequest(HttpContext ctx, byte[]? body) {
    // Fixed destination; only explicitly allowed paths reach this method.
    var url = new Uri(upstream, ctx.Request.Path.ToUriComponent() + ctx.Request.QueryString.ToUriComponent());
    var request = new HttpRequestMessage(new HttpMethod(ctx.Request.Method), url);
    if (HttpMethods.IsPost(ctx.Request.Method)) {
        request.Content = body is null ? new StreamContent(ctx.Request.Body) : new ByteArrayContent(body);
        request.Content.Headers.TryAddWithoutValidation("Content-Type", ctx.Request.ContentType ?? "application/json");
        if (body is null && ctx.Request.ContentLength is long length) request.Content.Headers.ContentLength = length;
        if (ctx.Request.Headers.TryGetValue("Content-Encoding", out var encoding)) request.Content.Headers.TryAddWithoutValidation("Content-Encoding", encoding.ToArray());
    }
    if (ctx.Request.Headers.TryGetValue("Accept", out var accept)) request.Headers.TryAddWithoutValidation("Accept", accept.ToArray());
    return request;
}
bool CanSpeculateChat(string path,JsonObject input) {
    if(path is not ("/api/chat" or "/v1/chat/completions") || input["messages"] is not JsonArray) return false;
    if(input["stream"] is JsonNode stream && (stream is not JsonValue sv || !sv.TryGetValue<bool>(out _))) return false;
    if(input["tools"] is JsonNode tools && (tools is not JsonArray array || array.Any(t=>t is not JsonObject obj || obj["type"]?.ToString()!="function"))) return false;
    if(path=="/v1/chat/completions") {
        if(input["n"] is JsonNode n && (n is not JsonValue nv || !nv.TryGetValue<int>(out var choices) || choices!=1)) return false;
        if(input["store"] is JsonNode store && (store is not JsonValue st || !st.TryGetValue<bool>(out var enabled) || enabled)) return false;
        if(input["previous_response_id"] is not null || input["conversation"] is not null || input["functions"] is not null || input["function_call"] is not null || input["modalities"] is not null || input["audio"] is not null) return false;
    }
    return true;
}
async Task SpeculateChat(HttpContext ctx,JsonObject input,byte[] localBody,string alias,RoutingProfile profile,InferencePriority priority,Guid id,RequestObservation? observed,CancellationToken ct,string? residentPool=null,ContextSelection? contextSelection=null,ResolvedLocalTarget? target=null,ResolvedDeliveryPolicy? deliveryPolicy=null) {
    // The logical request remains admitted until both transports have terminated.
    // Each adapter owns its observation and cannot write to the real HTTP response.
    var cfg=settings;
    var race=new SpeculativeHandover();
    var policy=cfg.HandoverPolicyFor(profile.Name);
    bool isVoiceProfile=ResolvedDeliveryPolicy.IsVoiceProfileName(profile.Name);
    bool queueFirst=(residentPool is not null || cfg.Profiles[profile.Name].QueueFirst || priority==InferencePriority.Instant && (cfg.PreemptBufferedForInstant || cfg.PreemptDeferredForInstant)) && scheduler.Snapshot().Active;
    bool cloudPermitted=!RuntimeSettings.IsPrivateProfile(profile.Name) && profile.AllowCloud && router.CloudEnabled;
    var affinity=observed?.LocalAffinity==true;
    var targetModel = target is not null && !target.IsPoolBacked ? target.CanonicalModel : router.TargetModelForProfile(profile.Name);
    if (string.IsNullOrEmpty(targetModel)) targetModel = router.LocalModel;
    var epoch=target?.ResidencyEpoch ?? router.ResidencyEpochFor(targetModel);
    var prepared=residentPool is null && observed?.PreparedFor(epoch)==true;
    bool preparedAfter=false, localWarmBeforeDispatch=false;
    string? cancellationReason=null;
    void CancelReason(string reason)=>Interlocked.CompareExchange(ref cancellationReason,reason,null);
    int deliveredToClient=0;
    var localCancellation=CancellationTokenSource.CreateLinkedTokenSource(app.Lifetime.ApplicationStopping);
    using var clientRegistration=ct.Register(()=>{ if(Volatile.Read(ref deliveredToClient)!=0) return; CancelReason("client_disconnected"); try { localCancellation.Cancel(); } catch(ObjectDisposedException) { } });
    using var cloudCancellation=CancellationTokenSource.CreateLinkedTokenSource(ct,app.Lifetime.ApplicationStopping);
    var localAttempt=new IsolatedChatAttempt(ctx,input,true,app.Services,deliveryPolicy);
    using var cloudAttempt=new IsolatedChatAttempt(ctx,input,true,app.Services,deliveryPolicy);
    var endpoint=ctx.Request.Path.Value!;
    var requiredContext=target?.EffectiveContext ?? contextSelection?.Effective;
    bool learnContext=target?.AuthoritativeContext ?? (contextSelection?.Authoritative==true);
    if(deliveryPolicy?.EnableReadOnlyNudge==true && endpoint=="/api/chat") {
        localAttempt.ReadOnlyNudgeAsync=async (nudgedInput,token)=>{
            var payload=(JsonObject)nudgedInput.DeepClone();
            payload["model"]=targetModel;
            payload["stream"]=false;
            if(requiredContext is int ctxVal && payload["options"] is null or JsonObject) {
                if(payload["options"] is null) payload["options"]=new JsonObject();
                if(payload["options"] is JsonObject opts) opts["num_ctx"]=ctxVal;
            }
            using var nudgeTimeout=CancellationTokenSource.CreateLinkedTokenSource(token);
            nudgeTimeout.CancelAfter(TimeSpan.FromSeconds(10));
            if(!await localGate.WaitAsync(TimeSpan.FromSeconds(3),nudgeTimeout.Token)) return null;
            try {
                using var req=new HttpRequestMessage(HttpMethod.Post,new Uri(upstream,"api/chat")){
                    Content=new ByteArrayContent(JsonSerializer.SerializeToUtf8Bytes(payload))
                };
                req.Content.Headers.ContentType=new System.Net.Http.Headers.MediaTypeHeaderValue("application/json");
                using var resp=await localClient.SendAsync(req,nudgeTimeout.Token);
                if(!resp.IsSuccessStatusCode) return null;
                var raw=await resp.Content.ReadAsByteArrayAsync(nudgeTimeout.Token);
                var parsed=NativeChatCandidate.Parse(raw,false);
                if(parsed is null) return null;
                if(input["stream"]?.GetValue<bool>()!=false) {
                    var frame=JsonNode.Parse(parsed.Body.Span)!.AsObject();
                    frame["done"]=true;
                    return new NativeChatCandidate(Encoding.UTF8.GetBytes(frame.ToJsonString()+"\n"),parsed.Assistant,true);
                }
                return parsed;
            } finally { localGate.Release(); }
        };
        if(cloudPermitted) {
            cloudAttempt.ReadOnlyNudgeAsync=async (nudgedInput,token)=>{
                var payload=(JsonObject)nudgedInput.DeepClone();
                payload["stream"]=false;
                var nudgeCtx=new DefaultHttpContext{RequestServices=app.Services};
                nudgeCtx.Request.Method="POST";
                nudgeCtx.Request.Path=endpoint;
                nudgeCtx.Request.ContentType="application/json";
                using var mem=new MemoryStream();
                nudgeCtx.Response.Body=mem;
                using var nudgeTimeout=CancellationTokenSource.CreateLinkedTokenSource(token);
                nudgeTimeout.CancelAfter(TimeSpan.FromSeconds(10));
                await router.CloudAsync(nudgeCtx,payload,alias,profile,id,"read_only_nudge",nudgeTimeout.Token,relaySpeculativeStream:false,deliveryPolicy:null);
                if(nudgeCtx.Response.StatusCode is <200 or >=300) return null;
                var parsed=NativeChatCandidate.Parse(mem.ToArray(),false);
                if(parsed is null) return null;
                if(input["stream"]?.GetValue<bool>()!=false) {
                    var frame=JsonNode.Parse(parsed.Body.Span)!.AsObject();
                    frame["done"]=true;
                    return new NativeChatCandidate(Encoding.UTF8.GetBytes(frame.ToJsonString()+"\n"),parsed.Assistant,true);
                }
                return parsed;
            };
        }
    }
    var resolvedTarget = target ?? new ResolvedLocalTarget(profile.Name, targetModel, router.DigestFor(targetModel), requiredContext, contextSelection?.Source ?? "unknown", store.Current.Revision, epoch, learnContext);
    var latencyKey=!isVoiceProfile && residentPool is null && endpoint=="/api/chat" && learnContext ? LocalLatencyTracker.For(targetModel,requiredContext,localBody.Length,input,observed?.IsContinuation==true,resolvedTarget.Digest??router.DigestFor(targetModel)??""):null;
    var voiceLatencyKey=isVoiceProfile && residentPool is null && endpoint=="/api/chat" ? VoiceOfferLatencyTracker.For(resolvedTarget.Profile,resolvedTarget.CanonicalModel,resolvedTarget.Digest,resolvedTarget.EffectiveContext,resolvedTarget.ResidencyEpoch,localBody.Length,input,observed?.IsContinuation==true):null;
    var adaptive=isVoiceProfile
        ? (cfg.VoiceAdaptiveFirstContentEnabled ? voiceLatency.Budget(voiceLatencyKey,policy.LocalFallbackMilliseconds,cfg.VoiceAdaptiveFirstContentMaxMilliseconds) : (policy.LocalFallbackMilliseconds,0))
        : (cfg.AdaptiveFirstContentEnabled ? localLatency.Budget(latencyKey,policy.LocalFallbackMilliseconds,cfg.AdaptiveFirstContentMaxMilliseconds) : (policy.LocalFallbackMilliseconds,0));
    // An actual continuation with a verified effective context gets an exclusive
    // head start even when the previous answer was cloud. No cache claim or
    // affinity is manufactured; ordinary new conversations still race.
    bool residentContinuation=residentPool is null && endpoint=="/api/chat" && learnContext && requiredContext is not null && observed?.IsContinuation==true && router.ReadyFor(targetModel, requiredContext);
    bool prefixHintEligible=residentPool is null && endpoint=="/api/chat" && learnContext && requiredContext is not null && observed?.CanTrackAffinity==true && input["format"] is null;
    bool voiceWarmHeadStart=isVoiceProfile && adaptive.Item1>0 && residentPool is null && router.ReadyFor(targetModel, requiredContext);
    bool voiceHasTools=input["tools"] is JsonArray { Count: > 0 };
    bool voiceToolContinuation=VoiceOfferLatencyTracker.IsToolFollowup(input);
    bool voiceProgressExtensionEligible=isVoiceProfile && cfg.VoiceActiveProgressMaxMilliseconds>0 && adaptive.Item1>0 && cfg.VoiceProgressExtensionScope switch {
        "local_affinity_tools" => affinity && (voiceHasTools || voiceToolContinuation),
        "local_affinity" => affinity,
        "all_warm" => affinity || prepared || residentContinuation || voiceWarmHeadStart,
        _ => false
    };
    int activeProgressMaxMs=voiceProgressExtensionEligible ? Math.Max(adaptive.Item1,cfg.VoiceActiveProgressMaxMilliseconds) : 0;
    policy=policy with {LocalFallbackMilliseconds=adaptive.Item1, HardFirstOfferDeadline=isVoiceProfile, ActiveProgressMaxMilliseconds=activeProgressMaxMs};
    bool voiceLocalWhenReady=isVoiceProfile && string.Equals(cfg.VoiceRoutingMode,"local_when_ready",StringComparison.Ordinal);
    bool localHeadStart=isVoiceProfile
        ? voiceWarmHeadStart || (policy.LocalFallbackMilliseconds>0 && (affinity || prepared || residentContinuation || queueFirst)) || residentPool is not null
        : affinity || prepared || residentContinuation || queueFirst || residentPool is not null;
    string handoverMode=voiceLocalWhenReady?"local_when_ready":affinity?"local_affinity":prepared?"prepared_local_first":residentContinuation?"resident_local_first":voiceWarmHeadStart?"voice_warm_head_start":"speculative";
    var commitment=new StreamCommitment();
    double? selectedAtSeconds=null;
    var raceStartedAt=System.Diagnostics.Stopwatch.GetTimestamp();
    Task<HandoverCandidate<IsolatedChatAttempt>?>? cloudReady=null;
    HandoverCandidate<IsolatedChatAttempt>? winner=null;
    bool accepted=false, backgroundWarmup=false, detached=false;
    string? fallbackTrigger=null;
    // Native Ollama supports streaming with tools and JSON. Keep the client's
    // contract unchanged: isolated adapter assembles a complete JSON response.
    if(endpoint=="/api/chat" && input["stream"]?.GetValue<bool>()==false ||
       endpoint=="/v1/chat/completions" && input["stream"]?.GetValue<bool>()!=true && HybridRouter.CanAggregateOpenAi(input)) {
        var streamed=JsonNode.Parse(localBody)!.AsObject(); streamed["stream"]=true;
        localBody=JsonSerializer.SerializeToUtf8Bytes(streamed);
    }
    async Task RunLocal(HttpContext isolated,CancellationToken token) {
        bool replayable=cfg.PreemptBufferedForInstant && priority!=InferencePriority.Instant && residentPool is null && CanPreemptBuffered(endpoint,input);
        var localMaxExecSeconds=cfg.LocalMaximumExecutionSecondsFor(profile.Name);
        var submitted=DateTimeOffset.UtcNow; var original=System.Diagnostics.Stopwatch.GetTimestamp(); int preemptions=0;
        using var overall=CancellationTokenSource.CreateLinkedTokenSource(token);
        if(replayable) overall.CancelAfter(TimeSpan.FromSeconds(localMaxExecSeconds));
        while(true) {
        bool retry=false;
        InferenceScheduler.Lease? lease=null; bool held=false, recover=false;
        string? selectedModel=null,selectedDigest=null;
        var start=System.Diagnostics.Stopwatch.GetTimestamp();
        localAttempt.QueueStart=start;
        localAttempt.QueueEnd=0;
        using var queueBudget=CancellationTokenSource.CreateLinkedTokenSource(overall.Token);
        try {
            if(preemptions==0 && policy.LocalQueueWaitMilliseconds==0 && !queueFirst && residentPool is null) {
                var pending=scheduler.AcquireAsync(endpoint,priority,queueBudget.Token,profile.Name,profile.AllowCloud,0,id,bufferedPreemptible:replayable,originalTimestamp:original,originalEnqueuedAt:submitted,retryPreempted:preemptions>0);
                if(!pending.IsCompleted) queueBudget.Cancel();
                lease=await pending;
                if(lease is null || !await localGate.WaitAsync(0,token)) return;
            } else {
                // Cloud dispatch deadline is not a local cancellation deadline. An internally
                // queued request stays eligible to win until arbitration cancels it.
                queueBudget.CancelAfter(residentPool is not null && !cloudPermitted ? TimeSpan.FromSeconds(Math.Max(1,profile.LocalWaitSeconds)) : queueFirst || residentPool is not null || preemptions>0 ? TimeSpan.FromSeconds(localMaxExecSeconds) : TimeSpan.FromMilliseconds(policy.LocalQueueWaitMilliseconds));
                lease=await scheduler.AcquireAsync(endpoint,priority,queueBudget.Token,profile.Name,profile.AllowCloud,(policy.LocalQueueWaitMilliseconds+999)/1000,id,bufferedPreemptible:replayable,originalTimestamp:original,originalEnqueuedAt:submitted,retryPreempted:preemptions>0);
                if(lease is null) return;
                await localGate.WaitAsync(queueBudget.Token);
            }
            held=true; localAttempt.QueueEnd=System.Diagnostics.Stopwatch.GetTimestamp(); localAttempt.Observation.QueueWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(start).TotalSeconds;
            // Calibrated pools may acquire an offline desktop; the ordinary
            // resident-only pilot never wakes just to discover loaded models.
            if(residentPool is not null && cfg.ExclusiveOllamaModelManagement && cfg.DesktopProtectionEnabled && cfg.LocalPoolColdLoadPlans.Length>0) {
                lease.SetStage("acquiring_pool_resources");
                if(!AllowWarmup() || !await EnsureAwake(token,lease) || !await WaitForGpuCapacity(token)) { fallbackTrigger="desktop_"+ProtectionStatus().State; return; }
            }
            if(ProtectionStatus().BlockLocal) { fallbackTrigger="desktop_"+ProtectionStatus().State; return; }
            byte[] selectedBody=localBody;
            if(residentPool is not null) {
                lease.SetStage("selecting_resident_model");
                ResidentModelManager.Selection? selection=null;
                using var selectionDeadline=CancellationTokenSource.CreateLinkedTokenSource(token);
                selectionDeadline.CancelAfter(TimeSpan.FromSeconds(cfg.ExclusiveOllamaModelManagement?cfg.WarmupTimeoutSeconds:10));
                try { selection=await residentModels.Select(JsonNode.Parse(localBody)!.AsObject(),residentPool,cfg,selectionDeadline.Token,priority==InferencePriority.Instant,()=>!ProtectionStatus().BlockLocal,gpuWork.Enter,voiceSessionActive:scheduler.Snapshot().VoiceSessionCount>0); }
                catch(Exception e) when(!token.IsCancellationRequested && (e is SettingsException or HttpRequestException or OperationCanceledException or JsonException or InvalidOperationException or IOException)) { }
                if(selection is null) { fallbackTrigger="resident_pool_unavailable"; isolated.Response.StatusCode=503; return; }
                if(ProtectionStatus().BlockLocal) { fallbackTrigger="desktop_"+ProtectionStatus().State; isolated.Response.StatusCode=503; return; }
                selectedModel=selection.Model; selectedDigest=selection.Digest; selectedBody=JsonSerializer.SerializeToUtf8Bytes(selection.Body);
            } else if(!router.ReadyFor(targetModel, requiredContext)) { recover=true; return; }
            lease.SetStage("forwarding");
            localAttempt.Observation.Profile=profile.Name;
            using var execution=CancellationTokenSource.CreateLinkedTokenSource(overall.Token,lease.PreemptionToken);
            if(replayable) localAttempt.BeforeEarlyOffer=lease.DisarmPreemption;
            execution.CancelAfter(TimeSpan.FromSeconds(localMaxExecSeconds));
            try {
                if(replayable) {
                    try { _=await models.Detail(selectedModel??targetModel,execution.Token); }
                    catch(SettingsException) { isolated.Response.StatusCode=503; fallbackTrigger="local_model_unverified"; return; }
                }
                localWarmBeforeDispatch=residentPool is null && router.ReadyFor(targetModel, requiredContext);
                localAttempt.MarkDispatchStarted();
                await ForwardLocal(isolated,selectedBody,execution.Token,selectedModel??targetModel,learnContext?requiredContext:null,priority==InferencePriority.Instant,deliveryPolicy:null);

                if(isolated.Response.StatusCode is 404 or 503) recover=true;
            } catch(Exception e) when(replayable && lease.PreemptionToken.IsCancellationRequested && !localAttempt.Early && (e is OperationCanceledException or HttpRequestException or IOException)) {
                await VerifyCancelledRunner();
                retry=!overall.IsCancellationRequested && !runnerCancellation.Pending && ++preemptions<=cfg.BufferedPreemptionRetryLimit;
                if(retry) localAttempt.ResetUnpublishedAttempt();
                else { isolated.Response.StatusCode=503; fallbackTrigger=runnerCancellation.Pending?"runner_cancellation_unverified":"preemption_retry_limit"; }
            } catch(HttpRequestException) when(!token.IsCancellationRequested) { isolated.Response.StatusCode=502; recover=true; }
              catch(SocketException) when(!token.IsCancellationRequested) { isolated.Response.StatusCode=502; recover=true; }
              catch(OperationCanceledException) when(!token.IsCancellationRequested) {
                isolated.Response.StatusCode=504;
                // A slow generation is not proof of offline status. Poll/recheck instead.
                recover=!await Probe(token);
              } catch(Exception e) when(e is IOException or JsonException or InvalidOperationException or FormatException) {
                if(token.IsCancellationRequested) token.ThrowIfCancellationRequested();
                isolated.Response.StatusCode=502;
                // Invalid/oversized response is not a valid candidate; if bytes were
                // already exposed, DeliverAsync rejects the incomplete winning stream.
                if(!await Probe(token)) recover=true;
              }
        } catch(OperationCanceledException) when(!token.IsCancellationRequested) { /* admission budget elapsed */ }
        finally {
            if(held) {
                if(selectedModel is not null && selectedDigest is not null) residentModels.MarkUse(selectedModel,selectedDigest,priority==InferencePriority.Instant,Math.Max(cfg.InstantModelResidencySeconds,scheduler.Snapshot().VoiceSessionCount>0?cfg.VoiceSessionMaxSeconds+cfg.VoiceConversationHoldSeconds:0));
                localGate.Release();
            }
            localAttempt.BeforeEarlyOffer=null; lease?.Dispose();
            if(residentPool is null && recover && router.RecoveryMatchesLatest(requiredContext, targetModel) && !token.IsCancellationRequested && !app.Lifetime.ApplicationStopping.IsCancellationRequested) { router.InvalidateReadiness(targetModel); _=router.StartWarmupForModel(targetModel,force:true,requiredContext:requiredContext,learnContext:learnContext,instant:priority==InferencePriority.Instant); }
        }
        if(!retry) return;
        }
    }
    var localReady=race.AttemptAsync(HandoverRoute.Local,t=>localAttempt.StartAsync(RunLocal,t),localCancellation.Token,a=>a.ReadyAt);
    async Task Drain(Task? task) {
        if(task is null) return;
        try { await task; } catch(OperationCanceledException) { } catch(QueueCancelledException) { }
        catch(Exception e) { log.LogWarning("Speculative transport cleanup: {Type}",e.GetType().Name); }
    }
    try {
        Task<HandoverCandidate<IsolatedChatAttempt>?> StartCloud()=>cloudReady=race.AttemptAsync(HandoverRoute.Cloud,t=>cloudAttempt.StartAsync((isolated,token)=>{ cloudAttempt.MarkDispatchStarted(); return router.CloudAsync(isolated,input,alias,profile,id,fallbackTrigger??(voiceLocalWhenReady?"local_when_ready_fallback":affinity?"local_affinity_timeout":residentContinuation||prepared?"local_preference_timeout":voiceWarmHeadStart?"voice_head_start_timeout":"speculative_handover"),token,relaySpeculativeStream:true,deliveryPolicy:deliveryPolicy); },t),cloudCancellation.Token,a=>a.ReadyAt);
        if(!cloudPermitted) winner=await localReady.WaitAsync(ct);
        else if(voiceLocalWhenReady || !cfg.SpeculativeHandoverEnabled) {
            winner=await localReady.WaitAsync(ct);
            if(winner is null) {
                fallbackTrigger??=localAttempt.Status==504?"local_execution_deadline":localAttempt.Status>=500?"local_error":localAttempt.Observation.Attempts==0?"local_admission_or_readiness":"local_candidate_unavailable";
                winner=await StartCloud().WaitAsync(ct);
            }
        }
        else winner=await race.SelectAsync(localReady,StartCloud,localHeadStart,policy,ct,()=>localAttempt.LastProgress,why=>fallbackTrigger??=localAttempt.Status==504?"local_execution_deadline":why=="local_candidate_unavailable" && localAttempt.Observation.Attempts==0?"local_admission_or_readiness":why,()=>localAttempt.DispatchStarted);
        var arbitrationWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(raceStartedAt).TotalSeconds;
        ct.ThrowIfCancellationRequested();
        if(winner is null) {
            if(observed is not null) {
                observed.DeliveryMode??=deliveryPolicy?.EffectiveDeliveryLabel;
                observed.ArbitrationWaitSeconds=arbitrationWaitSeconds;
                observed.TerminalStatus="failed";
                observed.CloudDispatchCount=cloudAttempt.Observation.CloudDispatchCount??0;
            }
            var status=!cloudPermitted?503:cloudAttempt.Status is >=400 and <=599?cloudAttempt.Status:502;
            await Error(ctx,status,"No valid speculative inference response; inspect request history and provider usage.");
            return;
        }
        commitment.TryOffer();
        selectedAtSeconds=observed?.Offset(System.Diagnostics.Stopwatch.GetTimestamp());
        string commitReason=winner.Route==HandoverRoute.Local
            ? (winner.Value.Early?"local_early_text":winner.Value.Answer?.Assistant["tool_calls"] is JsonArray {Count:>0}?"local_validated_tool_batch":"local_complete")
            : (winner.Value.Early?"cloud_early_text":winner.Value.Answer?.Assistant["tool_calls"] is JsonArray {Count:>0}?"cloud_validated_tool_batch":(fallbackTrigger??"cloud_complete"));
        if(!commitment.TryCommit(winner.Route,commitReason)) throw new InvalidOperationException("Duplicate stream commitment.");
        if(observed is not null) {
            observed.DeliveryMode=winner.Value.Observation.DeliveryMode??deliveryPolicy?.EffectiveDeliveryLabel;
            observed.CommitRoute=winner.Route==HandoverRoute.Local?"local":"cloud";
            observed.CommitReason=commitReason;
            observed.ArbitrationWaitSeconds=arbitrationWaitSeconds;
        }
        if(winner.Route==HandoverRoute.Local) { cloudAttempt.DiscardAsLoser(); cloudCancellation.Cancel(); }
        else {
            localAttempt.DiscardAsLoser();
            // Return the cloud answer immediately. An already-running local loser
            // may process the real prefix until first usable content (or completion
            // for buffered tools/JSON), but never writes to the selected response.
            lock(admission) {
                if(residentPool is null && cfg.HandoverLoserWarmupMilliseconds>0 && inferenceAdmitted==1 && !localReady.IsCompleted && losingLocalWarmup is null) {
                    losingLocalWarmup=new(localCancellation,CancelReason,observed?.PreparationConversation,requiredContext,priority,epoch); backgroundWarmup=true;
                    localCancellation.CancelAfter(TimeSpan.FromMilliseconds(cfg.HandoverLoserWarmupMilliseconds));
                }
            }
            if(!backgroundWarmup) { CancelReason("cloud_selected"); localCancellation.Cancel(); }
        }
        await winner.Value.DeliverAsync(ctx,ct,answer=>{
            // Commit the fully validated selected response before its terminal frame
            // is exposed. Subsequent requests must contain this exact accepted prefix.
            string winnerReason=winner.Route==HandoverRoute.Cloud && (fallbackTrigger?.StartsWith("desktop_",StringComparison.Ordinal)==true || fallbackTrigger=="resident_pool_unavailable")
                ? fallbackTrigger
                : voiceLocalWhenReady
                    ? (winner.Route==HandoverRoute.Local ? (affinity ? "local_affinity" : "local_when_ready") : (fallbackTrigger ?? "local_when_ready_fallback"))
                    : affinity
                        ? (winner.Route==HandoverRoute.Local ? "local_affinity" : "local_affinity_fallback")
                        : "speculative_handover";
            observed?.AdoptWinner(winner.Value.Observation,winnerReason,localAttempt.Observation.Attempts+cloudAttempt.Observation.Attempts);
            if(observed is not null) {
                observed.DeliveryMode=winner.Value.Observation.DeliveryMode??deliveryPolicy?.EffectiveDeliveryLabel;
                observed.FirstVisibleUpstreamTextSeconds??=winner.Value.FirstVisibleUpstreamTextSeconds;
                observed.FirstDownstreamTextSeconds??=winner.Value.FirstDownstreamTextSeconds;
                observed.FirstUsableToolOfferSeconds??=winner.Value.FirstUsableToolOfferSeconds;
                observed.BufferedDelaySeconds??=winner.Value.BufferedDelaySeconds;
                if(winner.Value.PreambleSuppressed) observed.PreambleSuppressed=true;
                if(winner.Value.UnexecutedPromiseDetected) observed.UnexecutedPromiseDetected=true;
                if(winner.Value.ReadOnlyNudgeAttempted) observed.ReadOnlyNudgeAttempted=true;
                if(winner.Value.ReadOnlyNudgeRecovered) observed.ReadOnlyNudgeRecovered=true;
                var localWon=winner.Route==HandoverRoute.Local;
                // Only a completed failed inference counts against affinity. A busy
                // slot, pending slow response or valid loser is not a failure.
                var failed=localReady.IsCompletedSuccessfully && localReady.Result is null && localAttempt.Observation.Attempts>0;
                bool localSucceeded=localWon || (localReady.IsCompletedSuccessfully && localReady.Result is not null && localAttempt.Answer is not null);
                var failures=localSucceeded?0:observed.LocalAffinityFailures+(failed?1:0);
                bool keep=localWon || (affinity && cfg.RetainAffinityOnCloudWin && (residentPool is not null || fallbackTrigger?.StartsWith("desktop_",StringComparison.Ordinal)==true || !router.ConfirmedUnavailableFor(targetModel)) && failures<cfg.LocalAffinityFailureTolerance);
                observed.AffinityAfter=keep; observed.AffinityFailuresAfter=failures;
                observed.AffinityDecision=localWon?(observed.CanTrackAffinity?"local_success":"untrackable_conversation"):!affinity?"not_pinned":keep && fallbackTrigger?.StartsWith("desktop_",StringComparison.Ordinal)==true?"retained_desktop_protected":keep && residentPool is not null?"retained_resident_pool":router.ConfirmedUnavailableFor(targetModel)?"model_unloaded":!cfg.RetainAffinityOnCloudWin?"retention_disabled":!keep?"failure_limit":failed?"transient_failure":"retained_after_cloud_win";
            }
            observed?.ObserveAnswer(answer.Assistant);
            if (observed?.Profile is "voice" or "voice-private" || observed?.SatelliteKey is not null)
                utteranceDeduplicator.RecordAssistantSpeech(observed?.ConversationId, answer.Assistant, observed?.Id, observed?.SatelliteKey);
            accepted=true;
        });
        // The entire selected response was written and flushed by DeliverAsync.
        // Do not let a normal client close between flush and CompleteAsync
        // cancel independently supervised preparation.
        Volatile.Write(ref deliveredToClient,1);
        await ctx.Response.CompleteAsync();
        observed?.MarkDelivered();
        commitment.MarkCompleted();
        if(observed is not null) {
            observed.FirstDownstreamTextSeconds??=winner.Value.FirstDownstreamTextSeconds;
            observed.BufferedDelaySeconds??=winner.Value.BufferedDelaySeconds;
            observed.TerminalStatus="completed";
        }
        // A complete valid local loser can prepare the accepted cloud prefix.
        // Require an unchanged resident identity/context epoch. This is a hint,
        // not proof that Ollama cached every token of the accepted next prompt.
        if(winner.Route==HandoverRoute.Cloud && residentPool is null && localAttempt.Outcome=="valid" && router.ResidencyEpochFor(targetModel)==epoch && router.ReadyFor(targetModel, requiredContext))
            preparedAfter=observed?.MarkPrepared(epoch)==true;
        // Transfer admission to independent supervised cleanup. Never keep the
        // HTTP request open to warm a discarded local candidate: that would also
        // block subsequent requests on the same persistent HTTP connection.
        if(backgroundWarmup && !localReady.IsCompleted && !localCancellation.IsCancellationRequested) lock(admission) {
            if(ReferenceEquals(losingLocalWarmup?.Cancellation,localCancellation)) { admitted++; inferenceAdmitted++; detached=true; }
        }
    } catch(Exception ex) when((ex is IOException or OperationCanceledException) && ctx.Response.HasStarted) {
        accepted=false;
        var postFail=ct.IsCancellationRequested?"client_disconnected":(winner?.Value.PostCommitFailureReason??"post_commit_stream_error");
        commitment.MarkAborted(postFail);
        if(observed is not null) { observed.TerminalStatus="aborted"; observed.PostCommitFailureReason=postFail; }
        ctx.Abort();
    } catch(IOException) when(!ct.IsCancellationRequested) {
        accepted=false;
        var postFail=winner?.Value.PostCommitFailureReason??"pre_commit_stream_error";
        if(commitment.IsCommitted) commitment.MarkAborted(postFail);
        if(observed is not null) { observed.TerminalStatus=commitment.IsCommitted?"aborted":"failed"; if(commitment.IsCommitted) observed.PostCommitFailureReason=postFail; }
        await Error(ctx,502,"Selected inference ended before a valid complete response.");
    } finally {
        cloudAttempt.DiscardAsLoser();
        cloudCancellation.Cancel();
        if(!detached) {
            lock(admission) { if(ReferenceEquals(losingLocalWarmup?.Cancellation,localCancellation)) { losingLocalWarmup=null; } }
            if(!localReady.IsCompleted) CancelReason(backgroundWarmup?"background_not_detached":"response_cleanup");
            localAttempt.DiscardAsLoser();
            localCancellation.Cancel();
            await Drain(localReady); await Drain(localAttempt.Completion);
        }
        await Drain(cloudReady); await Drain(cloudAttempt.Completion);
        if(!isVoiceProfile && cfg.AdaptiveFirstContentEnabled && accepted && !detached && localAttempt.Outcome=="valid")
            localLatency.Observe(latencyKey,localAttempt.FirstProgressSeconds,localAttempt.Observation.ReportedLoadSeconds);
        if(isVoiceProfile && cfg.VoiceAdaptiveFirstContentEnabled && accepted && !detached && localAttempt.Outcome=="valid")
            voiceLatency.Observe(voiceLatencyKey,localAttempt.FirstUsableOfferSeconds,localAttempt.Observation.ReportedLoadSeconds,localWarmBeforeDispatch);
        double? Elapsed(Task<HandoverCandidate<IsolatedChatAttempt>?>? task) => task is {IsCompletedSuccessfully:true} && task.Result is {} candidate ? System.Diagnostics.Stopwatch.GetElapsedTime(candidate.Started,candidate.Completed).TotalSeconds : null;
        string LocalOutcome() => winner?.Route==HandoverRoute.Cloud && localReady.IsCompletedSuccessfully && localReady.Result is {} discarded
            ? (discarded.Value.Early?"discarded_after_first_content":"discarded_valid") : localAttempt.Outcome;
        var metrics=new HandoverMetrics(handoverMode,Elapsed(localReady),Elapsed(cloudReady),policy.CloudPenaltyPercent,affinity,accepted && observed?.AffinityAfter==true && observed.CanTrackAffinity,localAttempt.Observation.Attempts>0,cloudAttempt.Observation.Attempts>0,cloudAttempt.Observation.EstimatedApiCostUsd,cloudAttempt.Outcome,backgroundWarmup,detached?"background_warming":LocalOutcome(),fallbackTrigger,observed?.AffinityDecision,observed?.AffinityFailuresAfter,localAttempt.FirstProgressSeconds,localAttempt.Observation.ReportedPromptEvalSeconds,localAttempt.Observation.ReportedEvalSeconds,localAttempt.Observation.OutputTokens,cloudAttempt.FirstProgressSeconds,
            localAttempt.Observation.QueueWaitSeconds,localAttempt.Observation.ReportedLoadSeconds,localAttempt.Observation.FirstByteSeconds,localAttempt.Observation.UpstreamStatus,
            cloudAttempt.Observation.FirstByteSeconds,cloudAttempt.Observation.OutputTokens,cloudAttempt.Observation.CloudFirstContentSeconds,cloudAttempt.Observation.CloudOutputWindowSeconds,cloudAttempt.Observation.CloudReasoningTokens,
            winner is null?null:winner.Value.Early?"first_usable_content":"complete_response",
            localAttempt.Observation.FailureDetail,localAttempt.Outcome=="cancelled"?cancellationReason:null,prepared,preparedAfter,localAttempt.Observation.PromptEvalCachedCount,localAttempt.Observation.InputTokens,policy.LocalFallbackMilliseconds,adaptive.Item2,
            localAttempt.Timeline(observed),cloudAttempt.Timeline(observed),selectedAtSeconds);
        observed?.AccountHandover(metrics,localAttempt.Observation,cloudAttempt.Observation);
        if(observed is not null) electricity.RebindTurnId(localAttempt.Observation.Id,observed.Id);
        if(detached) {
            // No real response or accepted conversation state is accessed by this
            // task. It owns the isolated transport, admission hold and cancellation.
            // Complete the audit row later, without recreating a deleted row.
            var persisted=observed?.HistoryPersisted??Task.CompletedTask;
            var historyId=observed?.Id;
            int cloudAttempts=cloudAttempt.Observation.Attempts;
            var task=Task.Run(async()=>{
                HandoverMetrics final=metrics; int attempts=cloudAttempts;
                try {
                    bool prefixPrepared=false;
                    // Once the cloud answer is committed, useful native text from
                    // the losing stream is only a provisional prompt-cache hint.
                    // Do not generate a long unused answer or run discarded tools.
                    // Structured/tool-only responses still require full validation.
                    if(prefixHintEligible && !localReady.IsCompleted) {
                        await Task.WhenAny(localReady,localAttempt.PrefixProgress);
                        if(localAttempt.PrefixProgress.IsCompletedSuccessfully && !localReady.IsCompleted &&
                           !localCancellation.IsCancellationRequested && router.ResidencyEpochFor(targetModel)==epoch && router.ReadyFor(targetModel, requiredContext)) {
                            prefixPrepared=true; CancelReason("prefix_prepared"); localCancellation.Cancel();
                        }
                    }
                    await Drain(localReady);
                    // For a buffered tool response, a valid candidate is fully finished.
                    // Early text candidates are deliberately cancelled as before.
                    if(!localAttempt.Completion.IsCompleted && !localCancellation.IsCancellationRequested) CancelReason("first_usable_content_prepared");
                    if(localCancellation.IsCancellationRequested && cancellationReason is null) CancelReason(app.Lifetime.ApplicationStopping.IsCancellationRequested?"gateway_stopping":"background_budget_expired");
                    localCancellation.Cancel();
                    await Drain(localAttempt.Completion);
                    if(accepted && (localAttempt.Outcome=="valid" || prefixPrepared && cancellationReason=="prefix_prepared") && router.ResidencyEpochFor(targetModel)==epoch && router.ReadyFor(targetModel, requiredContext)) preparedAfter=observed?.MarkPrepared(epoch)==true;
                    final=metrics with {LocalTimeline=localAttempt.Timeline(observed),LocalSeconds=Elapsed(localReady),LocalAttempted=localAttempt.Observation.Attempts>0,LocalOutcome=LocalOutcome(),LocalFirstProgressSeconds=localAttempt.FirstProgressSeconds,LocalPromptSeconds=localAttempt.Observation.ReportedPromptEvalSeconds,LocalGenerationSeconds=localAttempt.Observation.ReportedEvalSeconds,LocalOutputTokens=localAttempt.Observation.OutputTokens,LocalQueueSeconds=localAttempt.Observation.QueueWaitSeconds,LocalLoadSeconds=localAttempt.Observation.ReportedLoadSeconds,LocalFirstByteSeconds=localAttempt.Observation.FirstByteSeconds,LocalHttpStatus=localAttempt.Observation.UpstreamStatus,LocalFailureDetail=localAttempt.Observation.FailureDetail,LocalCancellationReason=localAttempt.Outcome=="cancelled"?cancellationReason:null,LocalPreparedAfter=preparedAfter,LocalCachedPromptTokens=localAttempt.Observation.PromptEvalCachedCount,LocalInputTokens=localAttempt.Observation.InputTokens};
                    if(!isVoiceProfile && cfg.AdaptiveFirstContentEnabled && localAttempt.Outcome=="valid") localLatency.Observe(latencyKey,localAttempt.FirstProgressSeconds,localAttempt.Observation.ReportedLoadSeconds);
                    if(isVoiceProfile && cfg.VoiceAdaptiveFirstContentEnabled && localAttempt.Outcome=="valid") voiceLatency.Observe(voiceLatencyKey,localAttempt.FirstUsableOfferSeconds,localAttempt.Observation.ReportedLoadSeconds,localWarmBeforeDispatch);
                    attempts+=localAttempt.Observation.Attempts;
                } finally {
                    lock(admission) {
                        if(ReferenceEquals(losingLocalWarmup?.Cancellation,localCancellation)) { losingLocalWarmup=null; }
                        if(residentPool is null && inferenceAdmitted==1 && cancellationReason is not ("new_inference" or "external_gpu_activity") && router.RecoveryMatchesLatest(requiredContext, targetModel) && !router.ReadyFor(targetModel, requiredContext) && !app.Lifetime.ApplicationStopping.IsCancellationRequested) _=router.StartWarmupForModel(targetModel,force:true,requiredContext:requiredContext,learnContext:learnContext,instant:priority==InferencePriority.Instant);
                        admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy());
                    }
                    localAttempt.Dispose(); localCancellation.Dispose();
                }
                if(cfg.HistoryEnabled && historyId is Guid rowId) {
                    await persisted;
                    history.UpdateHandover(rowId,final,attempts);
                }
            });
            lock(admission) { detachedWarmups.RemoveAll(t=>t.IsCompleted); detachedWarmups.Add(task); }
        } else {
            bool noNewWork; lock(admission) noNewWork=inferenceAdmitted==1;
            if(residentPool is null && winner?.Route==HandoverRoute.Cloud && cancellationReason is not ("new_inference" or "external_gpu_activity") && router.RecoveryMatchesLatest(requiredContext, targetModel) && !router.ReadyFor(targetModel, requiredContext) && !ct.IsCancellationRequested && noNewWork)
                _=router.StartWarmupForModel(targetModel,force:true,observer:observed,requiredContext:requiredContext,learnContext:learnContext,instant:priority==InferencePriority.Instant);
            localAttempt.Dispose(); localCancellation.Dispose();
        }
    }
}

// Do not replay a stateful, streaming or tool-executing request. Keep the
// eligible surface explicit; a user must opt in to preemption.
bool CanPreemptBuffered(string path,JsonObject input) {
    if(path is not ("/api/generate" or "/api/chat" or "/v1/chat/completions")) return false;
    if(input["model"] is not JsonValue mv || !mv.TryGetValue<string>(out var name) || string.IsNullOrEmpty(name) || (!name.StartsWith("gateway-",StringComparison.Ordinal) && !ModelLibrary.ValidModel(name))) return false;
    if(input["tools"] is not (null or JsonArray {Count:0})) return false;
    if(input["stream"] is JsonNode stream) {
        if(stream is not JsonValue sv || !sv.TryGetValue<bool>(out var value) || value) return false;
    } else if(path!="/v1/chat/completions") return false;
    return path=="/api/generate" || CanSpeculateChat(path,input);
}
// No response bytes or tool calls can escape an interrupted attempt. Cancellation
// is cooperative, not process killing. Only the complete winner reaches the client.
async Task RunPreemptibleGeneration(HttpContext ctx,byte[] body,JsonObject input,RoutingProfile? profile,InferencePriority priority,RequestObservation? observed,CancellationToken ct) {
    var cfg=settings; var id=observed?.Id??Guid.NewGuid();
    var original=System.Diagnostics.Stopwatch.GetTimestamp(); var submitted=DateTimeOffset.UtcNow;
    using var deadline=CancellationTokenSource.CreateLinkedTokenSource(ct);
    deadline.CancelAfter(TimeSpan.FromSeconds(cfg.LocalMaximumExecutionSecondsFor(profile?.Name)));
    int attempts=0, preemptions=0;
    try {
        while(true) {
            var lease=await scheduler.AcquireAsync(ctx.Request.Path.Value!,priority,deadline.Token,profile?.Name??"local",false,null,id,true,original,submitted,retryPreempted:preemptions>0);
            if(lease is null) { await Error(ctx,429,"Local inference queue is full."); return; }
            using(lease) {
                using var execution=CancellationTokenSource.CreateLinkedTokenSource(deadline.Token,lease.PreemptionToken);
                var token=execution.Token; bool held=false;
                using var buffer=new BoundedResponseBuffer(NativeChatCandidate.MaxBytes);
                var isolated=new DefaultHttpContext(); isolated.RequestServices=app.Services;
                isolated.Request.Method=ctx.Request.Method; isolated.Request.Path=ctx.Request.Path; isolated.Request.QueryString=ctx.Request.QueryString;
                isolated.Request.ContentType=ctx.Request.ContentType; isolated.RequestAborted=token;
                if(ctx.Request.Headers.TryGetValue("Accept",out var accept)) isolated.Request.Headers["Accept"]=accept;
                isolated.Response.Body=buffer;
                var attempt=new RequestObservation(isolated) {Profile=profile?.Name??"local",RequestedModel=observed?.RequestedModel,CloudAllowed=false};
                isolated.Items[typeof(RequestObservation)]=attempt;
                try {
                    await localGate.WaitAsync(token); held=true;
                    if(!AllowWarmup() || !await EnsureAwake(token,lease) || !await WaitForGpuCapacity(token)) {
                        await Error(ctx,503,"Local resources unavailable for buffered generation."); return;
                    }
                    // Verify that this retryable path targets an installed, non-remote Ollama model.
                    // /api/show may reject unknown/remote tags; never retry such work.
                    var actual=profile is null?input["model"]!.GetValue<string>():router.LocalModel;
                    try { _=await models.Detail(actual,token); }
                    catch(SettingsException) { await Error(ctx,503,"Buffered local model could not be verified."); return; }
                    lease.SetStage("forwarding");
                    await ForwardLocal(isolated,body,token,actual);
                    attempts+=attempt.Attempts;
                    deadline.Token.ThrowIfCancellationRequested();
                    // Full response now exists, so even if cancellation arrives after
                    // completion we may deliver it without restarting generation.
                    localGate.Release(); held=false; lease.Dispose();
                    JsonObject? answer=null;
                    if(isolated.Response.StatusCode is >=200 and <300) {
                        if(ctx.Request.Path=="/api/generate") {
                            try { var doc=JsonNode.Parse(buffer.ToArray()); if(doc?["done"]?.GetValue<bool>()==true && doc["response"] is JsonValue text && text.TryGetValue<string>(out _)) answer=new JsonObject{["content"]=text.DeepClone()}; }
                            catch(Exception e) when(e is JsonException or InvalidOperationException) { }
                        } else {
                            var candidate=ctx.Request.Path=="/api/chat"?NativeChatCandidate.Parse(buffer.ToArray(),false):OpenAiChatCandidate.Parse(buffer.ToArray(),false);
                            if(candidate is not null && candidate.ValidFor(input)) answer=candidate.Assistant;
                        }
                        if(answer is null) { await Error(ctx,502,"Invalid buffered local response."); return; }
                    }
                    if(observed is not null) {
                        observed.AdoptWinner(attempt,preemptions>0?"local_after_preemption":"local_buffered",attempts);
                        observed.QueueWaitSeconds=Math.Max(0,(attempt.StartedAt.GetValueOrDefault(submitted)-submitted).TotalSeconds);
                        if(answer is not null) observed.ObserveAnswer(answer);
                    }
                    ctx.Response.StatusCode=isolated.Response.StatusCode;
                    foreach(var header in isolated.Response.Headers) ctx.Response.Headers[header.Key]=header.Value;
                    ctx.Response.Headers["X-Gateway-Route"]="local"; ctx.Response.Headers["X-Gateway-Request-Id"]=id.ToString();
                    ctx.Response.Headers["X-Gateway-Preemptions"]=preemptions.ToString(System.Globalization.CultureInfo.InvariantCulture);
                    await ctx.Response.Body.WriteAsync(buffer.ToArray(),ct);
                    return;
                } catch(Exception e) when(!ctx.Response.HasStarted && lease.PreemptionToken.IsCancellationRequested && (e is OperationCanceledException or HttpRequestException or IOException)) {
                    await VerifyCancelledRunner();
                    deadline.Token.ThrowIfCancellationRequested();
                    attempts+=attempt.Attempts; preemptions++;
                    if(runnerCancellation.Pending) { await Error(ctx,503,"Local runner cancellation remains unverified."); return; }
                    if(preemptions>cfg.BufferedPreemptionRetryLimit) { await Error(ctx,409,"Local generation preempted; retry limit reached."); return; }
                    // Preserve submission age, privacy and input. Re-enter only once
                    // the old request and its local execution lease have been drained.
                } finally { if(held) localGate.Release(); }
            }
        }
    } catch(OperationCanceledException) when(!ct.IsCancellationRequested && deadline.IsCancellationRequested && !ctx.Response.HasStarted) { await Error(ctx,504,"Buffered local generation deadline exceeded."); }
}
async Task DispatchNativeLocal(HttpContext ctx,byte[]? body,RoutingProfile? profile,InferencePriority priority,RequestObservation? observation,string? selected,CancellationToken ct) {
    var queueStart=System.Diagnostics.Stopwatch.GetTimestamp();
    using var budget=CancellationTokenSource.CreateLinkedTokenSource(ct);
    bool immediate=profile is not null && !EndpointPolicy.AllowBoundedQueueWait(settings,profile,priority,scheduler.Snapshot().Active);
    if(profile is not null && !immediate) budget.CancelAfter(TimeSpan.FromMilliseconds(EndpointPolicy.QueueWaitMilliseconds(settings,profile)));
    InferenceScheduler.Lease? lease=null; bool held=false;
    try {
        var pending=scheduler.AcquireAsync(ctx.Request.Path.Value!,priority,budget.Token,profile?.Name??"local",false,profile?.LocalWaitSeconds,id:observation?.Id);
        if(immediate && !pending.IsCompleted) budget.Cancel();
        lease=await pending;
        if(observation is not null) observation.QueueWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(queueStart).TotalSeconds;
        if(lease is null) { await Error(ctx,profile is null?429:503,"Inference queue is full."); return; }
        if(!ConversationPrivacy.IsZeroLog(ctx.Request.Headers)) ctx.Response.Headers["X-Gateway-Request-Id"]=lease.Id.ToString();
        ctx.Response.Headers["X-Gateway-Route"]="local";
        if(immediate) held=await localGate.WaitAsync(0,budget.Token);
        else { await localGate.WaitAsync(budget.Token); held=true; }
        if(!held) { await Error(ctx,503,"Local execution is busy."); return; }
        var wakeStart=System.Diagnostics.Stopwatch.GetTimestamp();
        if(!AllowWarmup()) { await Error(ctx,503,"Desktop GPU protected."); return; }
        bool awake;
        try {
            // Zero wait means opportunistic dispatch without wake, including cold
            // native inference on an already reachable desktop.
            bool transitioning; lock(admission) transitioning=power.Pending;
            awake=profile is {LocalWaitSeconds:0}?!transitioning && await Probe(budget.Token):await EnsureAwake(budget.Token,lease);
        } finally { if(observation is not null) observation.UpstreamWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(wakeStart).TotalSeconds; }
        if(!awake) { await Error(ctx,503,"Ollama unavailable within the local wait budget."); return; }
        if(!await WaitForGpuCapacity(budget.Token)) { await Error(ctx,503,"Desktop GPU protected or capacity unknown."); return; }
        if(selected is not null) {
            try { _=await models.Detail(selected,budget.Token); }
            catch(SettingsException) { await Error(ctx,503,"Configured local model could not be verified."); return; }
        }
        // Recheck protection after metadata I/O; no generation warm-up or cloud
        // fallback is permitted on this native-only adapter.
        if(ProtectionStatus().BlockLocal) { await Error(ctx,503,"Desktop GPU protected."); return; }
        budget.Token.ThrowIfCancellationRequested();
        lease.SetStage("forwarding");
        await ForwardLocal(ctx,body,ct,selected);
    } catch(OperationCanceledException) when(budget.IsCancellationRequested && !ct.IsCancellationRequested && !ctx.Response.HasStarted) {
        if(lease is null && observation is not null) observation.QueueWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(queueStart).TotalSeconds;
        await Error(ctx,503,"Local wait budget exceeded.");
    } finally { if(held) localGate.Release(); lease?.Dispose(); }
}
async Task ForwardLocal(HttpContext ctx, byte[]? body, CancellationToken ct,string? selectedModel=null,int? confirmContext=null,bool instant=false,ResolvedDeliveryPolicy? deliveryPolicy=null) {
    ModelLibrary.Model? before=null;
    string? actualModel=selectedModel;
    if(actualModel is null && body is not null) {
        try { actualModel=JsonNode.Parse(body)?["model"]?.GetValue<string>(); }
        catch(Exception e) when(e is JsonException or InvalidOperationException) { }
    }
    if((settings.GamingModelEvictionEnabled || settings.LocalPoolIdleEvictionEnabled) && actualModel is not null) {
        before=await CaptureGamingColdLoad(actualModel,ct);
    }
    // Ownership inspection adds network I/O; check protection again before
    // publishing any bytes. No new GPU operation may begin during gaming.
    bool winUpdLocal; lock (admission) winUpdLocal = operations.WindowsUpdateActive;
    if(winUpdLocal) { await Error(ctx,503,"Gateway is draining or in maintenance mode."); return; }
    if(settings.GamingModelEvictionEnabled && ProtectionStatus().BlockLocal) { await Error(ctx,503,"Desktop GPU protected."); return; }
    using var trackedGpuWork=gpuWork.Enter();
    var started = System.Diagnostics.Stopwatch.GetTimestamp(); bool success = false;
    var observation=RequestObservation.Get(ctx);
    var dispatchModel = actualModel ?? (observation?.Profile=="local" ? observation.RequestedModel : router.LocalModel);
    observation?.Dispatch("local",null,dispatchModel,"local_dispatch");
    try {
        await Forward(ctx, body, ct, deliveryPolicy, started); success = ctx.Response.StatusCode is >= 200 and < 300 && observation?.TerminalStatus != "aborted";
        if(success && before is not null) {
            await ConfirmGamingColdLoad(before,ct);
            if(instant && settings.ExclusiveOllamaModelManagement && settings.DesktopProtectionEnabled && !string.IsNullOrEmpty(before.Digest))
                residentModels.MarkUse(ModelLibrary.Canonical(before.Id), before.Digest, true, settings.InstantModelResidencySeconds);
        }
        if(success && confirmContext is int n) {
            try { await router.ConfirmContext(dispatchModel,n,ct); }
            catch(Exception e) when(e is JsonException or InvalidOperationException or OperationCanceledException or HttpRequestException) { }
        }
    }
    finally {
        if(ct.IsCancellationRequested && !success) gpuWork.MarkCancelled();
        var elapsedSec = System.Diagnostics.Stopwatch.GetElapsedTime(started).TotalSeconds;
        string ownState; Guid? ownWake;
        lock(admission) { ownState = power.OwnershipState; ownWake = power.CurrentWakeId; }
        var localElec = electricity.RecordLocalTurn(observation?.Id ?? Guid.Empty, started, elapsedSec, settings, ownState, ownWake);
        if(observation is not null && localElec is not null) observation.LocalElectricityCost = localElec;
        observation?.FinishDispatch(success,observation.InputTokens,observation.OutputTokens,0m);
        var curElec = electricity.CurrentTelemetry;
        usage.Local(settings, success, elapsedSec, localElec?.ActiveKwh ?? 0, localElec?.ActiveCost ?? 0m, localElec?.Currency, curElec.BasePriceMonthly, curElec.HouseDailyEnergyKwh);
    }
}
async Task Forward(HttpContext ctx, byte[]? body, CancellationToken ct, ResolvedDeliveryPolicy? deliveryPolicy = null, long? dispatchStarted = null) {
    using var request = MakeRequest(ctx, body);
    using var response = await localClient.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, ct);
    ctx.Response.StatusCode = (int)response.StatusCode;
    var ignored = new HashSet<string>(hop, StringComparer.OrdinalIgnoreCase);
    if (response.Headers.TryGetValues("Connection", out var connection)) {
        foreach (var value in connection) foreach (var h in value.Split(',')) ignored.Add(h.Trim());
    }
    foreach (var header in response.Headers.Concat(response.Content.Headers)) {
        if (!ignored.Contains(header.Key)) ctx.Response.Headers[header.Key] = header.Value.ToArray();
    }
    ctx.Features.Get<IHttpResponseBodyFeature>()?.DisableBuffering();
    await ctx.Response.StartAsync(ct);
    await using var stream = await response.Content.ReadAsStreamAsync(ct);
    var buffer = new byte[16384];
    var observation=RequestObservation.Get(ctx);
    if(observation is not null) observation.UpstreamStatus=(int)response.StatusCode;
    using var sample=observation?.Route=="local" ? new MemoryStream() : null;
    bool overflow=false;
    int read;
    bool validatedVoiceStream=deliveryPolicy?.AllowEarlyVisibleTextWithTools==true && response.IsSuccessStatusCode &&
        string.Equals(response.Content.Headers.ContentType?.MediaType,"application/x-ndjson",StringComparison.OrdinalIgnoreCase);
    if(validatedVoiceStream) {
        var requestInput=body is null?null:JsonNode.Parse(body) as JsonObject;
        bool holdTextUntilTerminal=deliveryPolicy!.AdaptiveBuffering && requestInput is not null && VoiceNarrationClassifier.ShouldHoldTextUntilTerminal(requestInput);
        bool holdFalseCompletion=deliveryPolicy!.AdaptiveBuffering && requestInput is not null && VoiceNarrationClassifier.ShouldHoldFalseCompletionInAdaptive(requestInput);
        var scanner=new NativeChatStreamScanner(true, deliveryPolicy!.AdaptiveBuffering, holdTextUntilTerminal, holdFalseCompletion);
        int scanned=0, outboundRelayed=0;
        bool sentDownstream=false;
        long startedAt=dispatchStarted??System.Diagnostics.Stopwatch.GetTimestamp();
        if(observation is not null) {
            observation.DeliveryMode=deliveryPolicy!.EffectiveDeliveryLabel;
            observation.CommitRoute="local";
            observation.CommitReason="local_cold_direct";
            observation.ArbitrationWaitSeconds??=0;
            observation.CloudDispatchCount??=0;
        }
        try {
            while((read=await stream.ReadAsync(buffer.AsMemory(),ct))!=0) {
                if(sample is not null) {
                    if(sample.Length+read<=NativeChatCandidate.MaxBytes) sample.Write(buffer,0,read);
                    else throw new IOException("Local stream exceeds buffer limit.");
                }
                observation?.FirstByte();
                if(sample is null) continue;
                var raw=sample.GetBuffer(); var total=checked((int)sample.Length);
                while(scanned<total) {
                    var end=Array.IndexOf(raw,(byte)'\n',scanned,total-scanned);
                    if(end<0) break;
                    var line=raw.AsSpan(scanned,end-scanned); scanned=end+1;
                    var kind=scanner.FeedLine(line);
                    if(kind==CandidateEventKind.VisibleText && scanner.UsableVisibleText && observation is not null)
                        observation.FirstVisibleUpstreamTextSeconds??=System.Diagnostics.Stopwatch.GetElapsedTime(startedAt).TotalSeconds;
                }
                if(!scanner.Terminal) {
                    if(!scanner.Terminal) {
                        var chunk=scanner.TakeOutbound(ref outboundRelayed);
                        if(!chunk.IsEmpty) {
                            await ctx.Response.Body.WriteAsync(chunk,ct);
                            await ctx.Response.Body.FlushAsync(ct);
                            sentDownstream=true;
                            if(observation is not null && scanner.UsableVisibleText)
                                observation.FirstDownstreamTextSeconds??=System.Diagnostics.Stopwatch.GetElapsedTime(startedAt).TotalSeconds;
                        }
                    }
                }
            }
            var candidate=sample is null?null:NativeChatCandidate.Parse(sample.ToArray(),true);
            if(candidate is null || (requestInput is not null && !candidate.ValidFor(requestInput)))
                throw new IOException("Invalid voice local stream.");
            if(scanner.PreambleSuppressed && observation is not null) observation.PreambleSuppressed=true;
            bool nudgedRecovered=false;
            if(requestInput is not null && requestInput["tools"] is JsonArray {Count:>0} &&
               candidate.Assistant["tool_calls"] is not JsonArray {Count:>0} &&
               candidate.Assistant["content"] is JsonValue promVal && promVal.TryGetValue<string>(out var promText) &&
               VoiceNarrationClassifier.IsUnexecutedActionPromise(requestInput,promText)) {
                if(observation is not null) observation.UnexecutedPromiseDetected=true;
                if(!sentDownstream && deliveryPolicy.EnableReadOnlyNudge &&
                   VoiceNarrationClassifier.TryBuildActionNudge(requestInput,promText,out var nudgedReq) && nudgedReq is not null) {
                    if(observation is not null) observation.ReadOnlyNudgeAttempted=true;
                    nudgedReq["stream"]=false;
                    try {
                        using var nudgeTimeout=CancellationTokenSource.CreateLinkedTokenSource(ct);
                        nudgeTimeout.CancelAfter(TimeSpan.FromSeconds(10));
                        using var req=new HttpRequestMessage(HttpMethod.Post,new Uri(upstream,"api/chat")){
                            Content=new ByteArrayContent(JsonSerializer.SerializeToUtf8Bytes(nudgedReq))
                        };
                        req.Content.Headers.ContentType=new System.Net.Http.Headers.MediaTypeHeaderValue("application/json");
                        using var resp=await localClient.SendAsync(req,nudgeTimeout.Token);
                        if(resp.IsSuccessStatusCode) {
                            var rawNudge=await resp.Content.ReadAsByteArrayAsync(nudgeTimeout.Token);
                            var recovered=NativeChatCandidate.Parse(rawNudge,false);
                            if(recovered is not null && recovered.ValidFor(nudgedReq) &&
                               recovered.Assistant["tool_calls"] is JsonArray {Count:>0}) {
                                candidate=deliveryPolicy.StripToolCallPreamble ? recovered.WithoutToolCallPreamble() : recovered;
                                nudgedRecovered=true;
                                if(observation is not null) {
                                    observation.ReadOnlyNudgeRecovered=true;
                                    observation.PreambleSuppressed=true;
                                }
                            }
                        }
                    } catch(Exception) when(!ct.IsCancellationRequested) { }
                }
            }
            observation?.ObserveToolCalls("local", candidate.Assistant);
            if (observation?.Profile is "voice" or "voice-private" || observation?.SatelliteKey is not null)
                utteranceDeduplicator.RecordAssistantSpeech(observation?.ConversationId, candidate.Assistant, observation?.Id, observation?.SatelliteKey);
            if(nudgedRecovered) {
                var frame=JsonNode.Parse(candidate.Body.Span)!.AsObject();
                frame["done"]=true;
                var lineBytes=Encoding.UTF8.GetBytes(frame.ToJsonString()+"\n");
                await ctx.Response.Body.WriteAsync(lineBytes,ct);
                await ctx.Response.Body.FlushAsync(ct);
            } else {
                var tail=scanner.TakeOutbound(ref outboundRelayed);
                if(!tail.IsEmpty) {
                    await ctx.Response.Body.WriteAsync(tail,ct);
                    if(observation is not null && candidate.Assistant["content"] is JsonValue cv && cv.TryGetValue<string>(out var t) && !string.IsNullOrEmpty(t))
                        observation.FirstDownstreamTextSeconds??=System.Diagnostics.Stopwatch.GetElapsedTime(startedAt).TotalSeconds;
                }
                var held=scanner.HeldBytes();
                if(!held.IsEmpty) await ctx.Response.Body.WriteAsync(held,ct);
                await ctx.Response.Body.FlushAsync(ct);
            }
            if(observation is not null) {
                if(candidate.Assistant["content"] is JsonValue cv2 && cv2.TryGetValue<string>(out var t2) && !string.IsNullOrEmpty(t2))
                    observation.FirstVisibleUpstreamTextSeconds??=System.Diagnostics.Stopwatch.GetElapsedTime(startedAt).TotalSeconds;
                if(candidate.Assistant["tool_calls"] is JsonArray {Count:>0})
                    observation.FirstUsableToolOfferSeconds??=System.Diagnostics.Stopwatch.GetElapsedTime(startedAt).TotalSeconds;
                if(observation.FirstVisibleUpstreamTextSeconds is double up && observation.FirstDownstreamTextSeconds is double down)
                    observation.BufferedDelaySeconds=Math.Max(0,down-up);
                observation.TerminalStatus="completed";
            }
        } catch(Exception ex) when(ex is IOException or JsonException or InvalidOperationException or ArgumentException or OperationCanceledException) {
            if(observation is not null) {
                observation.TerminalStatus="aborted";
                observation.PostCommitFailureReason=ct.IsCancellationRequested?"client_disconnected":"tool_or_stream_validation_failed";
            }
            ctx.Abort(); return;
        }
    } else {
        void TryRecordLocalToolCalls(ReadOnlySpan<byte> frameBytes) {
            if(frameBytes.IsEmpty || observation is null) return;
            try {
                var parsed=JsonNode.Parse(frameBytes);
                if(parsed?["message"]?["tool_calls"] is JsonArray {Count:>0} chatCalls)
                    observation.ObserveStreamingToolCallChunk("local", chatCalls);
                else if(parsed?["choices"]?[0]?["message"]?["tool_calls"] is JsonArray {Count:>0} openAiCalls)
                    observation.ObserveStreamingToolCallChunk("local", openAiCalls);
            } catch(Exception ex) when(ex is JsonException or InvalidOperationException or ArgumentException) { }
        }
        var inspectMedia=response.Content.Headers.ContentType?.MediaType;
        bool inspectNdjson=sample is not null && response.IsSuccessStatusCode && observation?.HasToolRouteObserver==true
            && (ctx.Request.Path=="/api/chat" || ctx.Request.Path=="/v1/chat/completions")
            && string.Equals(inspectMedia,"application/x-ndjson",StringComparison.OrdinalIgnoreCase);
        bool inspectBuffered=!inspectNdjson && sample is not null && response.IsSuccessStatusCode && observation?.HasToolRouteObserver==true
            && (ctx.Request.Path=="/api/chat" || ctx.Request.Path=="/v1/chat/completions")
            && !string.Equals(inspectMedia,"text/event-stream",StringComparison.OrdinalIgnoreCase);
        int ndjsonScanned=0;
        while ((read = await stream.ReadAsync(buffer.AsMemory(), ct)) != 0) {
            if(sample is not null && !overflow) {
                if(sample.Length+read<=4*1024*1024) sample.Write(buffer,0,read);
                else {
                    if((inspectNdjson || inspectBuffered) && sample.Length>ndjsonScanned) {
                        var pendingLen=checked((int)sample.Length)-ndjsonScanned;
                        await ctx.Response.Body.WriteAsync(sample.GetBuffer().AsMemory(ndjsonScanned,pendingLen), ct);
                        ndjsonScanned=checked((int)sample.Length);
                    }
                    inspectNdjson=false; inspectBuffered=false;
                    overflow=true; sample.SetLength(0);
                }
            }
            observation?.FirstByte();
            if(inspectNdjson && sample is not null) {
                var raw=sample.GetBuffer(); var total=checked((int)sample.Length); var emitStart=ndjsonScanned;
                while(ndjsonScanned<total) {
                    var end=Array.IndexOf(raw,(byte)'\n',ndjsonScanned,total-ndjsonScanned);
                    if(end<0) break;
                    TryRecordLocalToolCalls(raw.AsSpan(ndjsonScanned,end-ndjsonScanned));
                    ndjsonScanned=end+1;
                }
                if(ndjsonScanned>emitStart) {
                    await ctx.Response.Body.WriteAsync(raw.AsMemory(emitStart,ndjsonScanned-emitStart), ct);
                    await ctx.Response.Body.FlushAsync(ct);
                }
            } else if(!inspectBuffered) {
                await ctx.Response.Body.WriteAsync(buffer.AsMemory(0, read), ct);
                await ctx.Response.Body.FlushAsync(ct);
            }
        }
        if(inspectNdjson && sample is not null && ndjsonScanned<sample.Length) {
            var remaining=checked((int)sample.Length)-ndjsonScanned;
            TryRecordLocalToolCalls(sample.GetBuffer().AsSpan(ndjsonScanned,remaining));
            await ctx.Response.Body.WriteAsync(sample.GetBuffer().AsMemory(ndjsonScanned,remaining), ct);
            await ctx.Response.Body.FlushAsync(ct);
        } else if(inspectBuffered && sample is not null && sample.Length>0) {
            var len=checked((int)sample.Length);
            TryRecordLocalToolCalls(sample.GetBuffer().AsSpan(0,len));
            await ctx.Response.Body.WriteAsync(sample.GetBuffer().AsMemory(0,len), ct);
            await ctx.Response.Body.FlushAsync(ct);
        }
    }
    if(sample is not null && !overflow && !response.IsSuccessStatusCode && observation is not null)
        observation.FailureDetail=UpstreamError.Classify((int)response.StatusCode,sample.ToArray());
    if(sample is not null && !overflow && response.IsSuccessStatusCode) {
        // Metadata only; keep no response text. Unknown counts stay null for oversized/unsupported streams.
        try {
            var text=Encoding.UTF8.GetString(sample.ToArray());
            (long? Input,long? Output) tokens=(null,null);
            var answer=new StringBuilder(); var toolCalls=new JsonArray(); bool supported=true, complete=false;
            void ReadCounts(JsonNode? node) {
                if(node?["load_duration"] is JsonValue duration && duration.TryGetValue<long>(out var nanos) && nanos>=0) observation!.ReportedLoadSeconds=nanos/1e9;
                if(node?["prompt_eval_duration"] is JsonValue pe && pe.TryGetValue<long>(out var pn) && pn>=0) observation!.ReportedPromptEvalSeconds=pn/1e9;
                if(node?["eval_duration"] is JsonValue ev && ev.TryGetValue<long>(out var en) && en>=0) observation!.ReportedEvalSeconds=en/1e9;
                if(ctx.Request.Path=="/api/chat") {
                    if(node?["message"] is JsonObject msg) {
                        if(msg["tool_calls"] is JsonArray calls && toolCalls.Count+calls.Count<=32) {
                            foreach(var call in calls) toolCalls.Add(call?.DeepClone());
                        } else if(msg["tool_calls"] is not null) supported=false;
                        if(msg["content"] is JsonValue val && val.TryGetValue<string>(out var content) && content is not null && answer.Length+content.Length<=256*1024) answer.Append(content);
                        else if(msg["content"] is not null) supported=false;
                    }
                    if(node?["done"]?.GetValue<bool>()==true) complete=true;
                    if(node?["error"] is not null) supported=false;
                }
                if(ctx.Request.Path=="/api/generate" && node?["response"] is JsonValue part && part.TryGetValue<string>(out var generated) && generated is not null && answer.Length+generated.Length<=256*1024) answer.Append(generated);
                if(ctx.Request.Path=="/api/generate" && node?["done"]?.GetValue<bool>()==true) complete=true;
                var found=UsageLedger.ReadUsage(node);
                if(found.Input is not null) { tokens=found; return; }
                if(node?["prompt_eval_cached_count"] is JsonValue cached && cached.TryGetValue<long>(out var cacheCount) && cacheCount is >=0 and <=1000000000) observation!.PromptEvalCachedCount=cacheCount;
                var i=node?["prompt_eval_count"]?.GetValue<long>(); var o=node?["eval_count"]?.GetValue<long>();
                if(i is >=0 and <=1000000000 && o is >=0 and <=1000000000) tokens=(i,o);
            }
            var media=response.Content.Headers.ContentType?.MediaType;
            if(media is "application/x-ndjson" or "text/event-stream") {
                using var reader=new StringReader(text);
                while(reader.ReadLine() is string line) {
                    if(media=="text/event-stream") { if(!line.StartsWith("data:",StringComparison.Ordinal)) continue; line=line[5..].Trim(); }
                    if(string.IsNullOrWhiteSpace(line) || line=="[DONE]") continue;
                    ReadCounts(JsonNode.Parse(line));
                }
            } else ReadCounts(JsonNode.Parse(text));
            observation!.LocalUsage(tokens.Input,tokens.Output);
            if(ctx.Request.Path=="/v1/chat/completions" && OpenAiChatCandidate.Parse(sample.ToArray(),media=="text/event-stream") is {} openAi) observation.ObserveAnswer(openAi.Assistant);
            if(supported && complete) observation.ObserveAnswer(new JsonObject { ["role"]="assistant",["content"]=answer.ToString(),["tool_calls"]=toolCalls });
        } catch(Exception ex) when(ex is JsonException or InvalidOperationException or FormatException or OverflowException) { }
    }
}
byte[] DecorateMetadata(byte[] bytes, string path, string? alias) {
    if (!router.Enabled) return bytes;
    try {
        var root = JsonNode.Parse(bytes) as JsonObject;
        if (root is null) return bytes;
        if (path == "/api/tags" && root["models"] is JsonArray models) {
            foreach (var (name, prof) in router.Profiles) {
                if (models.Any(m => m?["name"]?.GetValue<string>() == name)) continue;
                var targetModel = router.TargetModelForProfile(prof.Name);
                var real = models.FirstOrDefault(m => HybridRouter.MatchesModel(m?["name"]?.GetValue<string>(), targetModel) || HybridRouter.MatchesModel(m?["model"]?.GetValue<string>(), targetModel));
                var copy = real is JsonObject entry ? (JsonObject)entry.DeepClone() : new JsonObject { ["size"]=0,["digest"]="",["modified_at"]=DateTimeOffset.UnixEpoch.ToString("O"),["details"]=new JsonObject() }; copy["name"] = name; copy["model"] = name; models.Add(copy);
            }
        } else if (path == "/v1/models" && root["data"] is JsonArray data) {
            foreach (var (name, prof) in router.Profiles) {
                if (data.Any(m => m?["id"]?.GetValue<string>() == name)) continue;
                var targetModel = router.TargetModelForProfile(prof.Name);
                var real = data.FirstOrDefault(m => HybridRouter.MatchesModel(m?["id"]?.GetValue<string>(), targetModel));
                var copy = real is JsonObject entry ? (JsonObject)entry.DeepClone() : new JsonObject { ["object"]="model",["owned_by"]="local-first-ai-gateway",["created"]=0 }; copy["id"] = name; data.Add(copy);
            }
        } else if (path == "/api/show" && alias is not null) {
            if (root.ContainsKey("name")) root["name"] = alias;
            if (root.ContainsKey("model")) root["model"] = alias;
        } else return bytes;
        return JsonSerializer.SerializeToUtf8Bytes(root);
    } catch (Exception ex) when (ex is JsonException or InvalidOperationException) { return bytes; }
}
async Task<bool> AliasInventoryFallback(HttpContext ctx,string path,CancellationToken ct) {
    if(!router.Enabled || path is not ("/api/tags" or "/v1/models")) return false;
    ctx.Response.StatusCode=200; ctx.Response.ContentType="application/json"; ctx.Response.Headers["X-Gateway-Cache"]="VIRTUAL";
    var empty=Encoding.UTF8.GetBytes(path=="/api/tags" ? "{\"models\":[]}" : "{\"object\":\"list\",\"data\":[]}");
    await ctx.Response.Body.WriteAsync(DecorateMetadata(empty,path,null),ct); return true;
}
async Task Cached(HttpContext ctx, string file, string state, CancellationToken ct, string path, string? alias) {
    ctx.Response.ContentType = "application/json";
    ctx.Response.Headers["X-Gateway-Cache"] = state;
    await ctx.Response.Body.WriteAsync(DecorateMetadata(await File.ReadAllBytesAsync(file, ct), path, alias), ct);
}
static Task Error(HttpContext ctx, int status, string message) {
    if(RequestObservation.Get(ctx) is {} observed) observed.FailureDetail=message;
    ctx.Response.StatusCode = status;
    return ctx.Response.WriteAsJsonAsync(new { error = message }, ctx.RequestAborted);
}

static bool TryPriority(string value, out InferencePriority priority) {
    switch (value.Trim().ToLowerInvariant()) {
        case "background": priority = InferencePriority.Background; return true;
        case "normal": priority = InferencePriority.Normal; return true;
        case "interactive": priority = InferencePriority.Interactive; return true;
        case "instant": priority = InferencePriority.Instant; return true;
        default: priority = default; return false;
    }
}
