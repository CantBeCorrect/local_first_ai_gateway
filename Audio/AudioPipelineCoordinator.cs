using System.Diagnostics;
using LocalFirstAiGateway.Scheduling;
using LocalFirstAiGateway.Management;
using Microsoft.ML.OnnxRuntime;

namespace LocalFirstAiGateway.Audio;

public sealed record AgentAudioTseReport(
    bool Available,
    int Port,
    bool ModelReady,
    bool SidecarRunning,
    long? FreeVramMiB = null,
    string? Provider = null,
    string? ListenAddress = null,
    bool SmartTurnReady = false,
    bool WhisperReady = false,
    string? WhisperModel = null,
    bool WhisperGpuLoaded = false, bool WhisperPreview = false, bool GpuArbitration = false);

/// <summary>
/// Orchestrates the 4-stage fail-open voice audio endpointing, speaker-isolation, and STT pipeline:
///   - Stage 1 (Silero VAD): Proxmox N100 CPU (&lt;1 ms).
///   - Stage 2 (Smart Turn v3.2): Desktop CPU ONNX when awake &amp; enabled (~25-40 ms), falling back to Proxmox N100.
///   - Stage 3 (WeSpeaker Speaker Gate): Proxmox CPU when Stage 4 VoxLock is inactive or hard-fails
///     (skipped while Stage 4 VoxLock is actively isolating the target speaker to avoid ~1.3 s N100 CPU contention).
///   - Stage 4 (VoxLock 16 kHz TSE): Desktop CPU INT8 (configurable batches, 0 MiB VRAM), buffering cleaned PCM.
///   - Whisper STT: When Desktop Whisper is enabled and ready, streams live to both Desktop and Proxmox N100,
///     then runs a desktop-preferred parallel race at end-of-speech (Desktop Vulkan GPU -&gt; Desktop CPU
///     vs. Proxmox N100 Wyoming Whisper).
/// </summary>
public sealed class AudioPipelineCoordinator : IDisposable
{
    private readonly VoicePrefill? prefill;
    private readonly AudioModelManager modelManager;
    private readonly IUpstreamSttClient sttClient;
    private readonly IDesktopAudioClient tseClient;
    private readonly Func<RuntimeSettings, VoxLockEligibility> tseEligibilityProvider;
    private readonly Action<AudioTelemetryRecord>? telemetrySink;
    private readonly Func<IDisposable>? enterGpuWork;
    private readonly Func<string?>? agentBearerTokenProvider;
    private readonly ILogger log;
    private readonly TimeProvider clock;

    private readonly Func<IVadInferenceEngine> vadEngineFactory;
    private readonly Func<ISmartTurnInferenceEngine> smartTurnEngineFactory;
    private readonly Func<ISpeakerEmbeddingEngine> speakerEngineFactory;

    private readonly object sessionGate = new();
    private InferenceSession? cachedSileroSession;
    private OnnxSmartTurnEngine? cachedSmartTurnEngine;
    private OnnxSpeakerEmbeddingEngine? cachedSpeakerEngine;
    private ParakeetTdtOnnxEngine? cachedParakeetEngine;
    private CanaryOnnxEngine? cachedCanaryEngine;

    private readonly object statusGate = new();
    private string? lastEndpointReason;
    private double? lastEndpointLatencyMs;
    private string? lastSttBackend;
    private string? lastSmartTurnBackend;
    private DateTimeOffset? lastTurnUtc;
    private AgentAudioTseReport? lastAgentTseReport;
    private long? lastAgentTseStamp;
    private string? lastAgentTseEndpoint;
    private int desktopSmartTurnWarmTurns;
    private int localSmartTurnWarmTurns;
    private bool lastDesktopSmartTurnOnline;

    public AudioModelManager Models => modelManager;

    public AudioPipelineCoordinator(
        AudioModelManager modelManager,
        IUpstreamSttClient sttClient,
        IDesktopAudioClient tseClient,
        Func<RuntimeSettings, VoxLockEligibility> tseEligibilityProvider,
        ILogger log,
        Action<AudioTelemetryRecord>? telemetrySink = null,
        Func<IVadInferenceEngine>? vadEngineFactory = null,
        Func<ISmartTurnInferenceEngine>? smartTurnEngineFactory = null,
        Func<ISpeakerEmbeddingEngine>? speakerEngineFactory = null,
        TimeProvider? clock = null,
        Func<IDisposable>? enterGpuWork = null,
        Func<string?>? agentBearerTokenProvider = null, VoicePrefill? prefill = null)
    {
        this.prefill=prefill;
        this.modelManager = modelManager;
        this.sttClient = sttClient;
        this.tseClient = tseClient;
        this.tseEligibilityProvider = tseEligibilityProvider;
        this.telemetrySink = telemetrySink;
        this.enterGpuWork = enterGpuWork;
        this.agentBearerTokenProvider = agentBearerTokenProvider;
        this.log = log;
        this.clock = clock ?? TimeProvider.System;
        this.vadEngineFactory = vadEngineFactory ?? CreateDefaultVadEngine;
        this.smartTurnEngineFactory = smartTurnEngineFactory ?? GetDefaultSmartTurnEngine;
        this.speakerEngineFactory = speakerEngineFactory ?? GetDefaultSpeakerEngine;
    }

    public void ReportAgentTseStatus(AgentAudioTseReport report, string endpointUrl)
    {
        lock (statusGate)
        {
            bool nowOnline = report.Available && report.SmartTurnReady;
            bool wasStale = lastAgentTseStamp is not long prevStamp || clock.GetElapsedTime(prevStamp) > TimeSpan.FromSeconds(30);
            if (nowOnline && (!lastDesktopSmartTurnOnline || wasStale))
                desktopSmartTurnWarmTurns = 0;
            lastDesktopSmartTurnOnline = nowOnline;
            lastAgentTseReport = report;
            lastAgentTseStamp = clock.GetTimestamp();
            lastAgentTseEndpoint = endpointUrl;
        }
    }

    public (bool Online, string? EndpointUrl, AgentAudioTseReport? Report) AgentTseState()
    {
        lock (statusGate)
        {
            if (lastAgentTseReport is null || lastAgentTseStamp is not long stamp)
                return (false, null, null);
            bool fresh = clock.GetElapsedTime(stamp) <= TimeSpan.FromSeconds(30);
            return (fresh && lastAgentTseReport.Available, fresh ? lastAgentTseEndpoint : null, lastAgentTseReport);
        }
    }

    public AudioStatusSnapshot Status(RuntimeSettings cfg)
    {
        var eligibility = tseEligibilityProvider(cfg);
        var (agentOnline, _, agentReport) = AgentTseState();
        var models = modelManager.GetStatuses();
        int readyCount = models.Count(m => m.State == "ready" && m.Verified);
        lock (statusGate)
        {
            return new AudioStatusSnapshot(
                PipelineEnabled: cfg.AudioPipelineEnabled,
                GpuTseActive: cfg.AudioPipelineEnabled && eligibility.Eligible,
                GpuTseSkipReason: cfg.AudioPipelineEnabled ? eligibility.SkipReason : "pipeline_disabled",
                LastEndpointReason: lastEndpointReason,
                LastEndpointLatencyMs: lastEndpointLatencyMs,
                LastTurnUtc: lastTurnUtc,
                ModelsReady: readyCount,
                ModelsTotal: models.Length,
                Models: models,
                DesktopSttReady: agentOnline && agentReport is { WhisperReady: true },
                LastSttBackend: lastSttBackend,
                LastSmartTurnBackend: lastSmartTurnBackend,
                DesktopSmartTurnReady: agentOnline && agentReport is { SmartTurnReady: true },
                DesktopSttModel: agentOnline ? agentReport?.WhisperModel : null,
                DesktopSttGpuLoaded: agentOnline && agentReport is { WhisperGpuLoaded: true });
        }
    }

    /// <summary>
    /// Stop the shared Windows audio sidecar for desktop protection or legacy agents.
    /// Current agents can release Whisper separately when loading an Ollama model.
    /// </summary>
    public async Task NotifyModelLoadStartingAsync(RuntimeSettings cfg, string reason, CancellationToken ct = default)
    {
        var (_, agentEndpoint, report) = AgentTseState();
        var eligibility = tseEligibilityProvider(cfg);
        var endpoint = agentEndpoint ?? eligibility.EndpointUrl;
        if (string.IsNullOrWhiteSpace(endpoint)) return;
        if (report is { SidecarRunning: false } && !eligibility.Eligible) return;

        var token = eligibility.BearerToken ?? agentBearerTokenProvider?.Invoke();
        log.LogInformation("Requesting Windows audio sidecar unload ({Reason})", reason);
        await tseClient.UnloadAsync(endpoint, token, TimeSpan.FromMilliseconds(200), ct);
        if (report is { SidecarRunning: true } && agentEndpoint is not null)
            ReportAgentTseStatus(report with { SidecarRunning = false, WhisperGpuLoaded = false }, agentEndpoint);
    }

    /// <summary>
    /// Releases ONLY Desktop Whisper's Vulkan GPU context on Windows without killing AudioTse.exe,
    /// leaving CPU-based VoxLock TSE and Smart Turn warm while freeing 100% of Whisper VRAM.
    /// </summary>
    public async Task<bool> PreloadDesktopWhisperGpuAsync(RuntimeSettings cfg, string reason, CancellationToken ct = default)
    {
        if (!cfg.AudioPipelineEnabled || !cfg.AudioDesktopSttEnabled || !cfg.AudioDesktopSttGpuEnabled)
            return false;
        if (string.Equals(cfg.AudioDesktopSttModel, ParakeetTdtOnnxEngine.ModelKey, StringComparison.OrdinalIgnoreCase) ||
            string.Equals(cfg.AudioDesktopSttModel, CanaryOnnxEngine.ModelKey, StringComparison.OrdinalIgnoreCase))
            return false;
        var (online, agentEndpoint, report) = AgentTseState();
        if (!online || string.IsNullOrWhiteSpace(agentEndpoint) || report is not { WhisperReady: true })
            return false;
        if (report.WhisperGpuLoaded) return true;

        var eligibility = tseEligibilityProvider(cfg with { AudioGpuTseEnabled = true });
        if (eligibility.SkipReason is "pipeline_disabled" or "pc_asleep" or "desktop_protected")
            return false;

        var token = eligibility.BearerToken ?? agentBearerTokenProvider?.Invoke();
        log.LogInformation("Requesting Windows Desktop Whisper GPU preload ({Reason}, model={Model})", reason, cfg.AudioDesktopSttModel);
        using var lease = enterGpuWork?.Invoke();
        bool loaded = await tseClient.PreloadDesktopWhisperGpuAsync(
            agentEndpoint,
            token,
            cfg.AudioDesktopSttModel,
            cfg.AudioDesktopSttMinFreeVramMiB,
            TimeSpan.FromSeconds(5),
            ct);
        if (loaded)
            ReportAgentTseStatus(report with { WhisperGpuLoaded = true, SidecarRunning = true }, agentEndpoint);
        return loaded;
    }

    public async Task UnloadDesktopWhisperGpuAsync(RuntimeSettings cfg, string reason, CancellationToken ct = default)
    {
        var (online, agentEndpoint, report) = AgentTseState();
        var eligibility = tseEligibilityProvider(cfg with { AudioGpuTseEnabled = true });
        var endpoint = (online ? agentEndpoint : null) ?? eligibility.EndpointUrl;
        if (string.IsNullOrWhiteSpace(endpoint)) return;
        if (report is { SidecarRunning: false } && !eligibility.Eligible) return;

        var token = eligibility.BearerToken ?? agentBearerTokenProvider?.Invoke();
        log.LogInformation("Requesting Windows Desktop Whisper GPU unload ({Reason})", reason);
        await tseClient.UnloadDesktopWhisperGpuAsync(endpoint, token, TimeSpan.FromMilliseconds(500), ct);
        if (report is { WhisperGpuLoaded: true } && agentEndpoint is not null)
            ReportAgentTseStatus(report with { WhisperGpuLoaded = false }, agentEndpoint);
    }

    public async Task<TseModelDownloadResult?> DownloadWindowsTseModelAsync(
        string? explicitEndpoint,
        string? bearerToken,
        CancellationToken ct = default,
        string? whisperModel = null)
    {
        var (online, agentEndpoint, report) = AgentTseState();
        var endpoint = !string.IsNullOrWhiteSpace(explicitEndpoint) ? explicitEndpoint : (online ? agentEndpoint : null);
        if (string.IsNullOrWhiteSpace(endpoint))
            return new TseModelDownloadResult(false, false, 0, null, "pc_asleep_or_tse_offline");

        log.LogInformation("Requesting Windows audio models download/verification at {Endpoint} (whisperModel={WhisperModel})", endpoint, whisperModel ?? "default");
        TseModelDownloadResult? result;
        using (enterGpuWork?.Invoke())
        {
            result = await tseClient.DownloadModelAsync(endpoint, bearerToken, whisperModel, TimeSpan.FromMinutes(10), ct);
        }
        if (result is not null && report is not null && agentEndpoint is not null)
        {
            ReportAgentTseStatus(
                report with
                {
                    ModelReady = (result.Ready && result.Verified) || report.ModelReady,
                    SidecarRunning = result.ModelLoaded || report.SidecarRunning,
                    Provider = result.Provider ?? report.Provider,
                    SmartTurnReady = result.SmartTurnReady || report.SmartTurnReady,
                    WhisperReady = result.WhisperReady || report.WhisperReady,
                    WhisperModel = result.WhisperModel ?? report.WhisperModel
                },
                agentEndpoint);
        }
        return result;
    }

    public async Task<AudioPipelineResult> ProcessAudioStreamAsync(
        Stream pcmStream,
        AudioStreamRequest request,
        RuntimeSettings cfg,
        CancellationToken ct)
    {
        var turnStarted = Stopwatch.GetTimestamp();
        var upstreamEndpoint = !string.IsNullOrWhiteSpace(cfg.AudioUpstreamSttEndpoint)
            ? cfg.AudioUpstreamSttEndpoint
            : request.UpstreamSttEndpointOverride;

        if (string.IsNullOrWhiteSpace(upstreamEndpoint))
            throw new InvalidOperationException("No upstream Wyoming STT endpoint configured or supplied.");

        int maxBytes = cfg.AudioMaxListenSeconds * AudioConstants.BytesPerSecond;
        var sttTimeout = TimeSpan.FromSeconds(cfg.AudioUpstreamSttTimeoutSeconds);
        using var listenCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        listenCts.CancelAfter(TimeSpan.FromSeconds(cfg.AudioMaxListenSeconds));

        // Master switch off: live passthrough streaming up to max_listen_seconds.
        if (!cfg.AudioPipelineEnabled)
        {
            var snapshot = AgentTseState();
            long bytesReceived = 0;
            using var passthroughRetained = cfg.AudioClipRetentionEnabled ? new MemoryStream() : null;
            await using var passSession = await sttClient.StartSessionAsync(request.Language, upstreamEndpoint, sttTimeout, ct);
            var buf = new byte[4096];
            while (bytesReceived < maxBytes)
            {
                int toRead = (int)Math.Min(buf.Length, maxBytes - bytesReceived);
                int n;
                try { n = await pcmStream.ReadAsync(buf.AsMemory(0, toRead), listenCts.Token); }
                catch (OperationCanceledException) when (!ct.IsCancellationRequested) { break; }
                if (n == 0) break;
                int aligned = n - (n % 2);
                if (aligned == 0) continue;
                bytesReceived += aligned;
                passthroughRetained?.Write(buf, 0, aligned);
                await passSession.SendChunkAsync(buf.AsMemory(0, aligned), ct);
            }
            double listenMs = Math.Round(Stopwatch.GetElapsedTime(turnStarted).TotalMilliseconds, 2);
            var finishStart = Stopwatch.GetTimestamp();
            var text = await passSession.FinishAsync(ct);
            double sttMs = Math.Round(Stopwatch.GetElapsedTime(finishStart).TotalMilliseconds, 2);
            var res = new AudioPipelineResult(
                text,
                EndpointReasons.DisabledPassthrough,
                listenMs,
                0,
                null,
                null,
                false,
                "pipeline_disabled",
                sttMs,
                bytesReceived,
                bytesReceived,
                [],
                SttBackend: "proxmox_n100",
                SmartTurnBackend: "disabled",
                Selection: new(snapshot.Online && snapshot.Report is { WhisperReady: true },
                    false, null, "pipeline_disabled", cfg.AudioDesktopSttGraceMs));
            RecordTurnOutcome(request, res, passthroughRetained is { Length: > 0 } ? passthroughRetained.ToArray() : null, null);
            return res;
        }

        // Instantiate per-turn stages.
        var stagesExecuted = new List<string>(5);
        using var vadEngine = cfg.AudioSileroVadEnabled ? vadEngineFactory() : null;
        var vadStage = vadEngine is not null
            ? new SileroVadStage(
                vadEngine,
                cfg.AudioSileroThresholdPercent,
                cfg.AudioSileroMinSilenceMs,
                cfg.AudioSileroMinSpeechMs,
                cfg.AudioSileroMinSpeechRmsDbfs)
            : null;
        if (vadStage is { IsAvailable: true }) stagesExecuted.Add("silero_vad");

        var enrolledPrints = cfg.AudioSpeakerGateEnabled && cfg.AudioSpeakerAnchorMode != "onset_only"
            ? modelManager.LoadEnrolledVoiceprints()
            : [];
        var speakerStage = cfg.AudioSpeakerGateEnabled
            ? new SpeakerGateStage(
                speakerEngineFactory(),
                cfg.AudioSpeakerGateThresholdPercent,
                cfg.AudioSpeakerGateAnchorMs,
                cfg.AudioSpeakerGateMismatchMs,
                cfg.AudioSpeakerGateTimeoutMs,
                cfg.AudioSpeakerAnchorMode,
                enrolledPrints)
            : null;

        // Evaluate Stage 4 Windows TSE eligibility and Desktop Smart Turn / Whisper STT availability once at turn start (zero wake delay).
        var tseEligibility = cfg.AudioGpuTseEnabled
            ? tseEligibilityProvider(cfg)
            : new VoxLockEligibility(false, "disabled", null, null, null);
        bool tseEligibleForTurn = tseEligibility.Eligible && !string.IsNullOrWhiteSpace(tseEligibility.EndpointUrl);
        string? tseSkipReason = tseEligibleForTurn ? null : (tseEligibility.SkipReason ?? "disabled");

        var desktopAuxEligibility = cfg.AudioGpuTseEnabled
            ? tseEligibility
            : tseEligibilityProvider(cfg with { AudioGpuTseEnabled = true });
        var (agentOnline, agentEndpoint, agentReport) = AgentTseState();
        bool desktopAuxAllowed = desktopAuxEligibility.SkipReason is not ("pipeline_disabled" or "pc_asleep" or "desktop_protected");
        string? desktopEndpoint = !string.IsNullOrWhiteSpace(desktopAuxEligibility.EndpointUrl)
            ? desktopAuxEligibility.EndpointUrl
            : (agentOnline ? agentEndpoint : null);
        string? desktopToken = desktopAuxEligibility.BearerToken ?? agentBearerTokenProvider?.Invoke();
        bool desktopSmartTurnEligible = cfg.AudioSmartTurnEnabled
            && cfg.AudioSmartTurnDesktopEnabled
            && desktopAuxAllowed
            && !string.IsNullOrWhiteSpace(desktopEndpoint)
            && agentOnline
            && agentReport is { SmartTurnReady: true };
        int effectiveSmartTurnTimeoutMs;
        lock (statusGate)
        {
            int warmTurns = desktopSmartTurnEligible ? desktopSmartTurnWarmTurns : localSmartTurnWarmTurns;
            bool applyColdBoost = cfg.AudioSmartTurnColdBoostMs > 0 && warmTurns < cfg.AudioSmartTurnColdBoostTurns;
            effectiveSmartTurnTimeoutMs = cfg.AudioSmartTurnTimeoutMs + (applyColdBoost ? cfg.AudioSmartTurnColdBoostMs : 0);
        }
        var smartTurnStage = cfg.AudioSmartTurnEnabled
            ? new SmartTurnStage(smartTurnEngineFactory(), cfg.AudioSmartTurnThresholdPercent, effectiveSmartTurnTimeoutMs)
            : null;
        bool desktopReady = agentOnline && agentReport is { WhisperReady: true };
        string? desktopSkip = !cfg.AudioDesktopSttEnabled ? "desktop_disabled"
            : !desktopAuxAllowed ? desktopAuxEligibility.SkipReason
            : !agentOnline ? "agent_offline"
            : string.IsNullOrWhiteSpace(desktopEndpoint) ? "missing_endpoint"
            : !desktopReady ? "whisper_not_ready" : null;
        bool desktopSttEligible = desktopSkip is null;
        bool desktopUsesOnnxCpu = string.Equals(cfg.AudioDesktopSttModel, ParakeetTdtOnnxEngine.ModelKey, StringComparison.OrdinalIgnoreCase)
            || string.Equals(cfg.AudioDesktopSttModel, CanaryOnnxEngine.ModelKey, StringComparison.OrdinalIgnoreCase);
        string pkPrepPath = "", pkEncPath = "", pkDecPath = "", pkVocabPath = "";
        bool localParakeetActive = string.Equals(cfg.AudioLocalSttEngine, "parakeet_tdt_v3", StringComparison.OrdinalIgnoreCase)
            && modelManager.TryGetVerifiedParakeetPaths(out pkPrepPath, out pkEncPath, out pkDecPath, out pkVocabPath);
        string cnPrepPath = "", cnEncPath = "", cnDecPath = "", cnVocabPath = "";
        bool localCanaryActive = !localParakeetActive
            && string.Equals(cfg.AudioLocalSttEngine, "canary_1b_v2", StringComparison.OrdinalIgnoreCase)
            && modelManager.TryGetVerifiedCanaryPaths(out cnPrepPath, out cnEncPath, out cnDecPath, out cnVocabPath);
        bool localOnnxSttActive = localParakeetActive || localCanaryActive;

        string? tseSessionId = null;
        bool tseUsed = false;
        bool tseCleanBufferIntact = false;
        int consecutiveTseTimeouts = 0;
        var tseTimeout = TimeSpan.FromMilliseconds(cfg.AudioGpuTseTimeoutMs);
        int minAnchorBytes = cfg.AudioSpeakerGateAnchorMs * AudioConstants.BytesPerSecond / 1000;

        // Rolling tail buffer size for CPU-only Stage 3 speaker-change trimming.
        int cpuTailBudgetBytes = speakerStage is { IsAvailable: true }
            ? (cfg.AudioSpeakerGateMismatchMs * AudioConstants.BytesPerSecond / 1000) & ~1
            : 0;

        IUpstreamSttSession? sttSession = null;
        var rollingTail = new List<byte>(Math.Max(4096, cpuTailBudgetBytes + 4096));
        int preSpeechCapBytes = (Math.Max(cfg.AudioSileroMinSpeechMs + 128, 320) * AudioConstants.BytesPerSecond / 1000) & ~1;
        var preSpeechRing = new List<byte>(preSpeechCapBytes + 4096);
        bool preSpeechFlushed = false;
        bool captureAudio = cfg.AudioClipRetentionEnabled;
        var unprocessedRollingTail = captureAudio ? new List<byte>(Math.Max(4096, cpuTailBudgetBytes + 4096)) : null;
        using var retainedUnprocessed = captureAudio ? new MemoryStream() : null;
        using var retainedProcessed = captureAudio ? new MemoryStream() : null;
        // Accumulates the exact PCM sent to STT whenever Desktop STT or local ONNX STT is active.
        using var desktopSttAccumulator = (desktopSttEligible || localOnnxSttActive) ? new MemoryStream() : null;
        long bytesReceivedTotal = 0;
        long bytesSentToStt = 0;

        // Separate float histories:
        // - rawFloats feeds Stage 3 Speaker Gate (only invoked when Stage 4 is inactive or hard-fails)
        // - vadFloats feeds Stage 1 Silero VAD & Stage 2 Smart Turn (cleaned audio when Stage 4 active, else raw)
        var rawPcmForAnchor = new MemoryStream();
        var rawFloats = new List<float>(AudioConstants.SampleRate * 4);
        var vadFloats = new List<float>(AudioConstants.SampleRate * 4);
        int batchBytes = cfg.AudioVoxLockChunkMs * AudioConstants.BytesPerSecond / 1000;
        var voxLockPendingRaw = new List<byte>(batchBytes);

        var readBuffer = new byte[AudioConstants.SileroFrameBytes * 2]; // 64 ms read granularity
        string endpointReason = EndpointReasons.UpstreamEof;
        double? smartTurnTotalMs = null;
        double? lastSmartTurnProbability = null;
        int smartTurnEvaluations = 0;
        int holds = 0, resumes = 0, timeouts = 0, desktopMisses = 0;
        bool smartTurnInvoked = false;
        string? smartTurnBackend = cfg.AudioSmartTurnEnabled ? null : "disabled";
        bool speakerGateInvoked = false;
        bool smartTurnWaitingForContinuation = false;
        double lastSmartTurnEvalSilenceMs = 0;
        double smartTurnHoldLimitMs = cfg.AudioSileroMinSilenceMs + cfg.AudioSmartTurnMaxWaitMs;
        double lastSpeechAudioMs = 0;
        double totalVadAudioMs = 0;
        bool discardTailOnFinish = false;

        // A preview never closes a VoxLock session or competes in the STT race.
        // ONNX CPU engines (Canary/Parakeet) use 0 MiB VRAM and support pause-triggered preview reuse too.
        bool canPreview = cfg.AudioEarlySttEnabled && desktopSttEligible
            && agentReport is { WhisperPreview: true, SidecarRunning: true }
            && (desktopUsesOnnxCpu || (cfg.AudioDesktopSttGpuEnabled && agentReport.WhisperGpuLoaded));
        using var previewStop = CancellationTokenSource.CreateLinkedTokenSource(ct);
        CancellationTokenSource? inFlightPreviewCts = null;
        Task? previewJob = null;
        Task<bool>? prefillDrain = null;
        Guid? completedCandidate = null;
        double completedPreviewAt = -1000;
        double inFlightPreviewAt = -1000;
        bool inFlightIsPause = false;
        double previewAt = -1000;
        double pauseAt = -1;
        double? firstPreviewStartOffsetMs = null;
        double? lastPreviewElapsedMs = null;
        int previewAttempts = 0;

        async Task PreviewAsync(Guid id, string? session, byte[] snapshot, double capturedAudioMs, CancellationToken previewCt, Task? superseded = null)
        {
            if (superseded is not null)
            {
                try { await superseded; }
                catch { }
                if (previewCt.IsCancellationRequested) return;
            }
            bool acquiredPrefillGate = false;
            if (!desktopUsesOnnxCpu && prefill != null)
            {
                if (!prefill.TryBeginWhisperPreview()) return;
                acquiredPrefillGate = true;
            }
            var previewStarted = Stopwatch.GetTimestamp();
            previewAttempts++;
            firstPreviewStartOffsetMs ??= Math.Round(Stopwatch.GetElapsedTime(turnStarted, previewStarted).TotalMilliseconds, 2);
            try
            {
                using var lease = desktopUsesOnnxCpu ? null : enterGpuWork?.Invoke();
                var res = await tseClient.FinishDesktopSttAsync(desktopEndpoint!, desktopToken, session, snapshot,
                    request.Language, desktopUsesOnnxCpu ? "cpu" : "gpu_then_cpu", cfg.AudioDesktopSttModel, cfg.AudioDesktopSttMinFreeVramMiB,
                    TimeSpan.FromMilliseconds(cfg.AudioDesktopSttTimeoutMs), previewCt, new(id, true));
                if (res is { Error: null })
                {
                    lastPreviewElapsedMs = Math.Round(res.ElapsedMs > 0 ? res.ElapsedMs : Stopwatch.GetElapsedTime(previewStarted).TotalMilliseconds, 2);
                    completedCandidate = id;
                    completedPreviewAt = capturedAudioMs;
                }
            }
            catch (Exception ex) { log.LogDebug("Preview skipped ({Type})", ex.GetType().Name); }
            finally { if (acquiredPrefillGate) prefill?.EndWhisper(); }
        }

        void ConsiderPreview(VadUpdate vad)
        {
            if (!canPreview || !vad.HasDetectedSpeech) return;
            if (vad.SpeechResumed || vad.LastSpeechAudioMs > completedPreviewAt) completedCandidate = null;
            bool pause = !vad.InSpeech && vad.SilenceDurationMs >= 96 && pauseAt != vad.LastSpeechAudioMs;
            Task? superseded = null;
            if (previewJob is { IsCompleted: false })
            {
                // Only pause previews can pass quiet-tail validation at end-of-turn; preempt a stale
                // mid-speech preview so pause capture starts promptly instead of racing Smart Turn.
                if (!pause || inFlightIsPause) return;
                superseded = previewJob;
                inFlightPreviewCts?.Cancel();
            }
            else if (!pause && (desktopUsesOnnxCpu || !vad.InSpeech || vad.TotalAudioMs < 1000 || vad.TotalAudioMs - previewAt < 500))
            {
                return;
            }

            var session = tseCleanBufferIntact ? tseSessionId : null;
            if (session is null && desktopSttAccumulator!.Length < AudioConstants.BytesPerSecond / 4) return;
            previewAt = vad.TotalAudioMs;
            var id = Guid.NewGuid();
            if (pause) pauseAt = vad.LastSpeechAudioMs;
            inFlightPreviewAt = vad.TotalAudioMs;
            inFlightIsPause = pause;
            var prevCts = inFlightPreviewCts;
            inFlightPreviewCts = CancellationTokenSource.CreateLinkedTokenSource(previewStop.Token);
            if (superseded is null) prevCts?.Dispose();
            else _ = superseded.ContinueWith(_ => prevCts?.Dispose(), CancellationToken.None, TaskContinuationOptions.ExecuteSynchronously, TaskScheduler.Default);
            previewJob = PreviewAsync(id, session, session is null ? desktopSttAccumulator!.ToArray() : [], vad.TotalAudioMs, inFlightPreviewCts.Token, superseded);
        }

        async Task EnsureSttOpenAsync()
        {
            if (localOnnxSttActive && !desktopSttEligible) return;
            sttSession ??= desktopSttEligible
                ? new QueuedSttSession(sttClient, request.Language, upstreamEndpoint, sttTimeout, log, ct)
                : await sttClient.StartSessionAsync(request.Language, upstreamEndpoint, sttTimeout, ct);
        }

        async Task SendChunkToSttAsync(ReadOnlyMemory<byte> chunk)
        {
            desktopSttAccumulator?.Write(chunk.Span);
            bytesSentToStt += chunk.Length;
            if (sttSession is not null) await sttSession.SendChunkAsync(chunk, ct);
        }

        async Task EnqueueForSttAsync(ReadOnlyMemory<byte> sttChunk, ReadOnlyMemory<byte> rawChunk, int tailBudgetBytes)
        {
            if (sttChunk.IsEmpty) return;
            await EnsureSttOpenAsync();
            if (tailBudgetBytes <= 0)
            {
                // Flush any leftover onset/CPU tail first to keep audio strictly contiguous.
                if (rollingTail.Count > 0)
                {
                    var flushBuf = rollingTail.ToArray();
                    rollingTail.Clear();
                    retainedProcessed?.Write(flushBuf, 0, flushBuf.Length);
                    await SendChunkToSttAsync(flushBuf);
                }
                if (unprocessedRollingTail is { Count: > 0 })
                {
                    var rawFlush = unprocessedRollingTail.ToArray();
                    unprocessedRollingTail.Clear();
                    retainedUnprocessed?.Write(rawFlush, 0, rawFlush.Length);
                }
                retainedProcessed?.Write(sttChunk.Span);
                retainedUnprocessed?.Write(rawChunk.Span);
                await SendChunkToSttAsync(sttChunk);
                return;
            }

            // Append to rolling tail and immediately stream everything older than tailBudgetBytes live!
            rollingTail.AddRange(sttChunk.Span);
            unprocessedRollingTail?.AddRange(rawChunk.Span);
            int excess = rollingTail.Count - tailBudgetBytes;
            excess -= excess % 2;
            if (excess > 0)
            {
                var toSend = rollingTail.GetRange(0, excess).ToArray();
                rollingTail.RemoveRange(0, excess);
                retainedProcessed?.Write(toSend, 0, toSend.Length);
                if (unprocessedRollingTail is not null)
                {
                    int rawExcess = Math.Min(excess, unprocessedRollingTail.Count);
                    if (rawExcess > 0)
                    {
                        var rawSend = unprocessedRollingTail.GetRange(0, rawExcess).ToArray();
                        unprocessedRollingTail.RemoveRange(0, rawExcess);
                        retainedUnprocessed?.Write(rawSend, 0, rawSend.Length);
                    }
                }
                await SendChunkToSttAsync(toSend);
            }
        }

        async Task<(bool StopNow, bool InSpeech)> EvaluateVadAndSmartTurnAsync(float[] chunkFloats)
        {
            foreach (var f in chunkFloats) vadFloats.Add(f);
            totalVadAudioMs = vadFloats.Count * 1000.0 / AudioConstants.SampleRate;

            if (vadStage is not { IsAvailable: true })
            {
                lastSpeechAudioMs = totalVadAudioMs;
                speakerStage?.NoteSpeechStarted(0);
                return (false, true);
            }

            var vadUpdate = vadStage.ProcessFloatSamples(chunkFloats);
            if (vadUpdate.HasDetectedSpeech)
            {
                lastSpeechAudioMs = vadUpdate.LastSpeechAudioMs;
                speakerStage?.NoteSpeechStarted(Math.Max(0, rawFloats.Count - chunkFloats.Length));
            }
            async Task<SmartTurnResult?> RunSmartTurnCheckAsync(int trimTrailingSamples)
            {
                var checkStart = Stopwatch.GetTimestamp();
                var budget = TimeSpan.FromMilliseconds(effectiveSmartTurnTimeoutMs);
                SmartTurnResult? stResult = null;
                float threshold = Math.Clamp(cfg.AudioSmartTurnThresholdPercent, 20, 95) / 100f;

                // Try Desktop CPU Smart Turn first when awake and enabled (~25-40 ms warm, slightly longer right after wake).
                // Give Desktop 80% of the shared budget (e.g. 120 ms warm / 168 ms cold-boosted) instead of halving it to 75 ms,
                // while still leaving headroom in the shared deadline for N100 fallback if Desktop misses.
                if (desktopSmartTurnEligible)
                {
                    var desktopBudget = smartTurnStage is { IsAvailable: true }
                        ? TimeSpan.FromMilliseconds(Math.Max(1, effectiveSmartTurnTimeoutMs * 0.8))
                        : budget;
                    bool useDesktopSession = tseSessionId is not null && tseCleanBufferIntact;
                    ReadOnlyMemory<byte> trailingPcm = useDesktopSession
                        ? ReadOnlyMemory<byte>.Empty
                        : BuildTrailingPcm16(vadFloats, AudioConstants.SmartTurnMaxWindowSamples, trimTrailingSamples);
                    var desktopResp = await tseClient.EvaluateDesktopSmartTurnAsync(
                        desktopEndpoint!,
                        desktopToken,
                        useDesktopSession ? tseSessionId : null,
                        trailingPcm,
                        useDesktopSession ? trimTrailingSamples : 0,
                        desktopBudget,
                        ct);
                    if (desktopResp is not null && float.IsFinite(desktopResp.Probability) && desktopResp.Probability is >= 0f and <= 1f)
                    {
                        double elapsedMs = Math.Round(Stopwatch.GetElapsedTime(checkStart).TotalMilliseconds, 2);
                        var outcome = desktopResp.Probability >= threshold ? SmartTurnOutcome.Complete : SmartTurnOutcome.Incomplete;
                        stResult = new SmartTurnResult(outcome, desktopResp.Probability, elapsedMs);
                        smartTurnBackend = string.IsNullOrWhiteSpace(desktopResp.Backend) ? "desktop_cpu" : desktopResp.Backend;
                    }
                    else desktopMisses++;
                }

                // Implicit fallback to Proxmox N100 Smart Turn if Desktop was disabled, offline, errored, or timed out.
                if (stResult is null && smartTurnStage is { IsAvailable: true })
                {
                    var audioForSt = BuildTrailingFloats(vadFloats, AudioConstants.SmartTurnMaxWindowSamples, trimTrailingSamples);
                    var remaining = budget - Stopwatch.GetElapsedTime(checkStart);
                    stResult = remaining > TimeSpan.Zero
                        ? await smartTurnStage.EvaluatePauseAsync(audioForSt, ct, remaining)
                        : new SmartTurnResult(SmartTurnOutcome.TimedOut, 0, 0);
                    smartTurnBackend = "proxmox_n100";
                }

                smartTurnTotalMs = Math.Round((smartTurnTotalMs ?? 0) + Stopwatch.GetElapsedTime(checkStart).TotalMilliseconds, 2);
                if (stResult is { } evaluated)
                {
                    if (evaluated.Outcome == SmartTurnOutcome.TimedOut) timeouts++;
                    if (!smartTurnInvoked)
                    {
                        smartTurnInvoked = true;
                        stagesExecuted.Add("smart_turn");
                        lock (statusGate)
                        {
                            if (desktopSmartTurnEligible)
                            {
                                if (desktopSmartTurnWarmTurns < int.MaxValue) desktopSmartTurnWarmTurns++;
                            }
                            else
                            {
                                if (localSmartTurnWarmTurns < int.MaxValue) localSmartTurnWarmTurns++;
                            }
                        }
                    }

                    if (evaluated.Outcome is SmartTurnOutcome.Complete or SmartTurnOutcome.Incomplete &&
                        float.IsFinite(evaluated.Probability))
                    {
                        lastSmartTurnProbability = Math.Round(evaluated.Probability, 4);
                        smartTurnEvaluations++;
                    }
                }

                return stResult;
            }

            if (vadUpdate.SpeechResumed)
            {
                if (smartTurnWaitingForContinuation) resumes++;
                smartTurnWaitingForContinuation = false;
                lastSmartTurnEvalSilenceMs = 0;
            }

            ConsiderPreview(vadUpdate);
            if (vadUpdate.HasDetectedSpeech)
            {
                bool smartTurnAvailable = cfg.AudioSmartTurnEnabled && (desktopSmartTurnEligible || smartTurnStage is { IsAvailable: true });
                int recheckIntervalMs = Math.Clamp(cfg.AudioSmartTurnRecheckIntervalMs, 0, 2000);
                // Prevent a bare-minimum early noise/word-fragment blip (e.g. 160ms in the first ~1.5s)
                // from ending the turn via Smart Turn before the user actually starts speaking.
                bool earlyShortBurst = recheckIntervalMs > 0
                    && vadUpdate.SpeechDurationMs < 288
                    && vadUpdate.TotalAudioMs < 1500;
                if (vadUpdate.PauseThresholdReached)
                {
                    if (smartTurnAvailable)
                    {
                        if (earlyShortBurst)
                        {
                            smartTurnWaitingForContinuation = true;
                            lastSmartTurnEvalSilenceMs = -recheckIntervalMs;
                            return (false, vadUpdate.InSpeech);
                        }

                        if (desktopSttEligible && cfg.AudioDesktopSttGpuEnabled && cfg.VoicePrefillEnabled)
                            prefillDrain ??= prefill?.BeginDrain();

                        // Trim excess trailing silence on the initial check to align with Smart Turn v3.2's
                        // ~200 ms post-speech calibration (removing extra silence from min_silence_ms + chunking).
                        double excessSilenceMs = Math.Max(0, vadUpdate.SilenceDurationMs - Math.Clamp(cfg.AudioSmartTurnTrailingSilenceMs, 0, 1000));
                        int trimSamples = (int)Math.Round(excessSilenceMs * AudioConstants.SampleRate / 1000.0);
                        lastSmartTurnEvalSilenceMs = vadUpdate.SilenceDurationMs;
                        var stResult = await RunSmartTurnCheckAsync(trimSamples);
                        if (stResult is { } evaluated)
                        {
                            if (evaluated.Outcome == SmartTurnOutcome.Complete)
                            {
                                endpointReason = EndpointReasons.SmartTurn;
                                return (true, vadUpdate.InSpeech);
                            }
                            if (evaluated.Outcome is SmartTurnOutcome.TimedOut or SmartTurnOutcome.Unavailable)
                            {
                                endpointReason = EndpointReasons.SileroSilence;
                                return (true, vadUpdate.InSpeech);
                            }
                            holds++;
                            smartTurnWaitingForContinuation = true;
                        }
                        else
                        {
                            endpointReason = EndpointReasons.SileroSilence;
                            return (true, vadUpdate.InSpeech);
                        }
                    }
                    else
                    {
                        endpointReason = EndpointReasons.SileroSilence;
                        return (true, vadUpdate.InSpeech);
                    }
                }
                else if (smartTurnWaitingForContinuation && !vadUpdate.InSpeech)
                {
                    if (vadUpdate.SilenceDurationMs >= smartTurnHoldLimitMs)
                    {
                        endpointReason = EndpointReasons.SmartTurnMaxWait;
                        return (true, vadUpdate.InSpeech);
                    }

                    if (!earlyShortBurst
                        && recheckIntervalMs > 0
                        && smartTurnAvailable
                        && (vadUpdate.SilenceDurationMs - lastSmartTurnEvalSilenceMs) >= recheckIntervalMs)
                    {
                        // Re-evaluate on the live growing silence buffer so a single-point probability dip
                        // on Call #1 recovers quickly instead of holding until smart_turn_max_wait_ms.
                        lastSmartTurnEvalSilenceMs = vadUpdate.SilenceDurationMs;
                        var stResult = await RunSmartTurnCheckAsync(trimTrailingSamples: 0);
                        if (stResult is { Outcome: SmartTurnOutcome.Complete })
                        {
                            endpointReason = EndpointReasons.SmartTurn;
                            return (true, vadUpdate.InSpeech);
                        }
                    }
                }
            }

            return (false, vadUpdate.InSpeech);
        }

        async Task<bool> ProcessTseBatchAsync(byte[] rawBatch)
        {
            var rawBatchFloats = AudioDsp.Pcm16ToFloat32Array(rawBatch);
            foreach (var f in rawBatchFloats) rawFloats.Add(f);

            // While Stage 4 (VoxLock) is actively isolating the target speaker on Desktop, skip redundant
            // Proxmox N100 Stage 3 WeSpeaker ONNX inference (~1.3 s N100 CPU contention saved per turn).
            // Only invoke Stage 3 if Stage 4 hard-fails!
            using var desktopWorkLease = enterGpuWork?.Invoke();
            var (cleanedBytes, failReason) = await tseClient.ProcessChunkAsync(
                tseEligibility.EndpointUrl!,
                tseEligibility.BearerToken,
                tseSessionId!,
                rawBatch,
                cfg.AudioGpuTseMinFreeVramMiB,
                tseTimeout,
                ct);

            if (cleanedBytes is not null)
            {
                tseUsed = true;
                consecutiveTseTimeouts = 0;
                // Feed cleaned PCM into Stage 1 (Silero VAD) & Stage 2 (Smart Turn)
                // so overlapping background/TV speech cannot keep Silero open!
                var cleanedFloats = AudioDsp.Pcm16ToFloat32Array(cleanedBytes);
                await EnqueueForSttAsync(cleanedBytes, rawBatch, tailBudgetBytes: 0);
                var (stopNow, vadInSpeech) = await EvaluateVadAndSmartTurnAsync(cleanedFloats);
                // Tag Stage 3's standby speech buffer with ACTUAL VAD speech activity (never silence!).
                speakerStage?.ObserveAudio(rawBatchFloats, inSpeech: vadInSpeech);
                return stopNow;
            }

            // Chunk timed out or became unavailable -> fall back to raw PCM on the SAME open Wyoming stream!
            tseCleanBufferIntact = false;
            tseSkipReason = failReason ?? "timeout";
            bool isTimeout = failReason is "timeout" or "http_504";
            consecutiveTseTimeouts = isTimeout ? consecutiveTseTimeouts + 1 : 0;
            bool hardFailure = failReason is "vram_insufficient" or "desktop_protected" or "tse_unavailable" or "tse_model_missing"
                || consecutiveTseTimeouts >= 2;
            if (hardFailure)
            {
                tseEligibleForTurn = false;
                tseSessionId = null;
            }

            // Send raw PCM on the same open Wyoming TCP stream without reconnecting.
            await EnqueueForSttAsync(rawBatch, rawBatch, tailBudgetBytes: hardFailure ? cpuTailBudgetBytes : 0);
            var (stopAfterRaw, rawInSpeech) = await EvaluateVadAndSmartTurnAsync(rawBatchFloats);
            speakerStage?.ObserveAudio(rawBatchFloats, inSpeech: rawInSpeech);

            if (hardFailure && !stopAfterRaw && rawInSpeech && speakerStage is { IsAvailable: true })
            {
                // Stage 4 hard-failed: engage Stage 3 WeSpeaker safety net on active speech only.
                var safetyDecision = await speakerStage.EvaluateAsync(rawFloats.ToArray(), currentlyInSpeech: true, ct);
                if (safetyDecision.Checked && !speakerGateInvoked)
                {
                    speakerGateInvoked = true;
                    stagesExecuted.Add("speaker_gate");
                }
                if (safetyDecision.SpeakerChangeDetected)
                {
                    endpointReason = EndpointReasons.SpeakerChange;
                    discardTailOnFinish = true;
                    return true;
                }
            }

            return stopAfterRaw;
        }

        try
        {
            while (bytesReceivedTotal < maxBytes)
            {
                int remaining = maxBytes - (int)bytesReceivedTotal;
                int toRead = Math.Min(readBuffer.Length, remaining);
                int read;
                try
                {
                    read = await pcmStream.ReadAsync(readBuffer.AsMemory(0, toRead), listenCts.Token);
                }
                catch (OperationCanceledException) when (!ct.IsCancellationRequested)
                {
                    endpointReason = EndpointReasons.MaxListenTimeout;
                    break;
                }

                if (read == 0)
                {
                    endpointReason = EndpointReasons.UpstreamEof;
                    break;
                }

                int alignedBytes = read - (read % 2);
                if (alignedBytes == 0) continue;

                bytesReceivedTotal += alignedBytes;
                var chunkBytes = readBuffer.AsSpan(0, alignedBytes).ToArray();

                // If Stage 4 TSE session is already active, process configured batches!
                if (tseEligibleForTurn && tseSessionId is not null)
                {
                    voxLockPendingRaw.AddRange(chunkBytes);
                    bool shouldStop = false;
                    while (voxLockPendingRaw.Count >= batchBytes)
                    {
                        var batch = voxLockPendingRaw.GetRange(0, batchBytes).ToArray();
                        voxLockPendingRaw.RemoveRange(0, batchBytes);
                        if (await ProcessTseBatchAsync(batch))
                        {
                            shouldStop = true;
                            break;
                        }
                    }
                    if (shouldStop) break;
                    continue;
                }

                // CPU path (and initial onset window before Stage 4 anchor is established):
                var chunkFloats = AudioDsp.Pcm16ToFloat32Array(chunkBytes);
                foreach (var f in chunkFloats) rawFloats.Add(f);

                var (stopVad, inSpeech) = await EvaluateVadAndSmartTurnAsync(chunkFloats);
                speakerStage?.ObserveAudio(chunkFloats, inSpeech);

                // Collect Stage 4 enrollment anchor strictly from VAD-active speech frames so pre-speech
                // silence or background TV/music never poisons the target speaker voiceprint!
                bool speechStarted = vadStage is not { IsAvailable: true } || vadStage.HasDetectedSpeech;
                if (inSpeech || vadStage is not { IsAvailable: true })
                    rawPcmForAnchor.Write(chunkBytes, 0, chunkBytes.Length);

                // Stream live to Wyoming STT as soon as speech starts (or immediately if VAD unavailable).
                // Keep a tiny bounded pre-speech ring so min_speech_ms confirmation never clips the first syllable,
                // while short background clicks (< min_speech_ms) are discarded without ever reaching Whisper!
                if (!speechStarted)
                {
                    preSpeechRing.AddRange(chunkBytes);
                    if (preSpeechRing.Count > preSpeechCapBytes)
                    {
                        int drop = (preSpeechRing.Count - preSpeechCapBytes) & ~1;
                        if (drop > 0) preSpeechRing.RemoveRange(0, drop);
                    }
                }
                else
                {
                    if (!preSpeechFlushed && preSpeechRing.Count > 0)
                    {
                        preSpeechFlushed = true;
                        var leadBytes = preSpeechRing.ToArray();
                        preSpeechRing.Clear();
                        await EnqueueForSttAsync(leadBytes, leadBytes, tailBudgetBytes: cpuTailBudgetBytes);
                    }
                    preSpeechFlushed = true;
                    // Stream behind rolling mismatch_ms tail if Stage 3 is active (and Stage 4 not yet active).
                    await EnqueueForSttAsync(chunkBytes, chunkBytes, tailBudgetBytes: cpuTailBudgetBytes);
                }

                // Stage 3 Speaker-Gated VAD on ongoing speech (Proxmox CPU) when Stage 4 is not active.
                if (!stopVad && speakerStage is { IsAvailable: true } && inSpeech)
                {
                    var spDecision = await speakerStage.EvaluateAsync(rawFloats.ToArray(), inSpeech, ct);
                    if (spDecision.Checked && !speakerGateInvoked)
                    {
                        speakerGateInvoked = true;
                        stagesExecuted.Add("speaker_gate");
                    }
                    if (spDecision.SpeakerChangeDetected)
                    {
                        endpointReason = EndpointReasons.SpeakerChange;
                        discardTailOnFinish = true;
                        break;
                    }
                }

                if (stopVad) break;

                // Once we have anchor_ms of audio and Stage 4 TSE is eligible, initialize the Stage 4 session!
                if (tseEligibleForTurn && tseSessionId is null && speechStarted && rawPcmForAnchor.Length >= minAnchorBytes)
                {
                    var anchorSlice = rawPcmForAnchor.GetBuffer().AsMemory(0, (int)rawPcmForAnchor.Length);
                    using (enterGpuWork?.Invoke())
                    {
                        var sessionInitTimeout = TimeSpan.FromMilliseconds(Math.Max(cfg.AudioGpuTseTimeoutMs * 2, 500));
                        tseSessionId = await tseClient.StartSessionAsync(
                            tseEligibility.EndpointUrl!,
                            tseEligibility.BearerToken,
                            anchorSlice,
                            speakerStage?.AnchorEmbedding,
                            cfg.AudioGpuTseMinFreeVramMiB,
                            sessionInitTimeout,
                            ct);
                    }
                    if (tseSessionId is null)
                    {
                        tseEligibleForTurn = false;
                        tseSkipReason = "session_init_failed";
                    }
                    else
                    {
                        tseCleanBufferIntact = true;
                        var (_, cachedEndpoint, cachedReport) = AgentTseState();
                        if (cachedReport is { SidecarRunning: false } && cachedEndpoint is not null)
                            ReportAgentTseStatus(cachedReport with { SidecarRunning = true }, cachedEndpoint);
                        // Flush onset rolling tail now that Stage 4 TSE is taking over cleanly.
                        if (rollingTail.Count > 0)
                        {
                            await EnsureSttOpenAsync();
                            var onsetFlush = rollingTail.ToArray();
                            rollingTail.Clear();
                            retainedProcessed?.Write(onsetFlush, 0, onsetFlush.Length);
                            await SendChunkToSttAsync(onsetFlush);
                        }
                        if (unprocessedRollingTail is { Count: > 0 })
                        {
                            var rawOnsetFlush = unprocessedRollingTail.ToArray();
                            unprocessedRollingTail.Clear();
                            retainedUnprocessed?.Write(rawOnsetFlush, 0, rawOnsetFlush.Length);
                        }
                    }
                }
            }

            if (bytesReceivedTotal >= maxBytes && endpointReason == EndpointReasons.UpstreamEof)
                endpointReason = EndpointReasons.MaxListenTimeout;

            // Flush any partial trailing Stage 4 batch on normal end-of-turn.
            if (!discardTailOnFinish && voxLockPendingRaw.Count > 0)
            {
                var tailBatch = voxLockPendingRaw.ToArray();
                voxLockPendingRaw.Clear();
                if (tseEligibleForTurn && tseSessionId is not null)
                    _ = await ProcessTseBatchAsync(tailBatch);
                else if (sttSession is not null || desktopSttEligible)
                    await EnqueueForSttAsync(tailBatch, tailBatch, tailBudgetBytes: 0);
            }

            // Rolling tail handling on finish:
            //  - Normal end-of-turn -> flush remaining tail to STT.
            //  - speaker_change (Stage 3 cutoff) -> DISCARD rolling tail so interrupting speech never reaches Whisper!
            if (discardTailOnFinish)
            {
                rollingTail.Clear();
                unprocessedRollingTail?.Clear();
            }
            else if (rollingTail.Count > 0 && (sttSession is not null || desktopSttEligible))
            {
                var finalTail = rollingTail.ToArray();
                rollingTail.Clear();
                retainedProcessed?.Write(finalTail, 0, finalTail.Length);
                if (unprocessedRollingTail is { Count: > 0 })
                {
                    var rawFinalTail = unprocessedRollingTail.ToArray();
                    unprocessedRollingTail.Clear();
                    retainedUnprocessed?.Write(rawFinalTail, 0, rawFinalTail.Length);
                }
                await SendChunkToSttAsync(finalTail);
            }

            if (tseUsed) stagesExecuted.Add("voxlock_tse");

            // Fallback recovery on upstream_eof: if HA's own VAD closed a >=1.5s stream and Silero saw
            // sustained speech-like activity just below the strict onset gate (e.g. far-field or AEC-dipped
            // follow-up turns), transcribe the retained speech segment instead of silently returning "".
            double minRelaxedSpeechMs = Math.Max(320.0, cfg.AudioSileroMinSpeechMs * 2.0);
            if (endpointReason == EndpointReasons.UpstreamEof
                && bytesSentToStt == 0
                && !discardTailOnFinish
                && vadStage is { IsAvailable: true, HasDetectedSpeech: false }
                && rawFloats.Count >= AudioConstants.SampleRate * 3 / 2
                && vadStage.RelaxedSpeechMs >= minRelaxedSpeechMs)
            {
                int leadSamples = (int)(320.0 * AudioConstants.SampleRate / 1000.0);
                int startSample = vadStage.FirstRelaxedSpeechAudioMs > 0
                    ? Math.Max(0, (int)(vadStage.FirstRelaxedSpeechAudioMs * AudioConstants.SampleRate / 1000.0) - leadSamples)
                    : 0;
                int count = rawFloats.Count - startSample;
                if (count >= AudioConstants.SileroFrameSamples)
                {
                    var slice = new float[count];
                    rawFloats.CopyTo(startSample, slice, 0, count);
                    var recoveredPcm = AudioDsp.Float32ToPcm16Array(slice);
                    await EnsureSttOpenAsync();
                    retainedUnprocessed?.Write(recoveredPcm, 0, recoveredPcm.Length);
                    retainedProcessed?.Write(recoveredPcm, 0, recoveredPcm.Length);
                    await SendChunkToSttAsync(recoveredPcm);
                    lastSpeechAudioMs = vadStage.LastRelaxedSpeechAudioMs;
                    log.LogInformation(
                        "Audio STT recovered subthreshold speech on upstream_eof: bytes={Bytes} relaxedSpeechMs={RelaxedMs} peakProb={PeakProb:F3}",
                        recoveredPcm.Length,
                        Math.Round(vadStage.RelaxedSpeechMs, 1),
                        vadStage.PeakProbability);
                }
            }

            double listenElapsedMs = Math.Round(Stopwatch.GetElapsedTime(turnStarted).TotalMilliseconds, 2);
            double endpointLatencyMs = lastSpeechAudioMs > 0
                ? Math.Round(Math.Max(0, totalVadAudioMs - lastSpeechAudioMs), 2)
                : 0;

            var sttFinishStarted = Stopwatch.GetTimestamp();
            string transcript;
            string sttBackend;
            SttSelection selection;
            bool previewReused = false;
            string? previewReason = null;

            if (desktopSttEligible && (bytesSentToStt > 0 || (tseSessionId is not null && tseCleanBufferIntact)))
            {
                bool previewEligibleEndpoint = !discardTailOnFinish && endpointReason is
                    (EndpointReasons.SmartTurn or EndpointReasons.SileroSilence or EndpointReasons.SmartTurnMaxWait);
                async Task<EarlyDecode?> ResolveEarlyDecodeAsync(CancellationToken raceCt)
                {
                    if (!previewEligibleEndpoint) return null;
                    // If a pause preview covering the final speech is already in flight,
                    // wait briefly instead of cancelling it mid-decode and re-decoding from scratch.
                    if (previewJob is { IsCompleted: false } pending && inFlightPreviewAt >= lastSpeechAudioMs)
                    {
                        int waitMs = desktopUsesOnnxCpu ? Math.Min(cfg.AudioDesktopSttTimeoutMs, 650) : 200;
                        try { await Task.WhenAny(pending, Task.Delay(waitMs, raceCt)); }
                        catch (OperationCanceledException) { }
                    }
                    return completedCandidate is Guid id && completedPreviewAt >= lastSpeechAudioMs
                        ? new EarlyDecode(id, false, cfg.AudioEarlySttReuse)
                        : null;
                }

                (transcript, sttBackend, selection, previewReused, previewReason) = await RaceDesktopAndN100SttAsync(
                    desktopEndpoint!,
                    desktopToken,
                    useSessionBuffer: tseSessionId is not null && tseCleanBufferIntact && !discardTailOnFinish,
                    sessionId: tseSessionId,
                    fallbackPcm: desktopSttAccumulator is { Length: > 0 } ? desktopSttAccumulator.ToArray() : [],
                    resolveEarly: ResolveEarlyDecodeAsync,
                    sttSession: sttSession,
                    prefillDrain: prefillDrain,
                    language: request.Language,
                    cfg: cfg,
                    ct: ct);
                if (sttBackend is "desktop_gpu" or "desktop_cpu" or "desktop_parakeet_cpu" or "desktop_canary_cpu")
                    stagesExecuted.Add(sttBackend);
            }
            else if (localParakeetActive && desktopSttAccumulator is { Length: >= 2 })
            {
                var pcmBytes = desktopSttAccumulator.ToArray();
                var pcmFloat = new float[pcmBytes.Length / 2];
                AudioDsp.Pcm16ToFloat32(pcmBytes, pcmFloat);
                var pkRes = await GetOrCreateParakeetEngine(cfg.AudioLocalParakeetThreads).TranscribeAsync(
                    pcmFloat, pkPrepPath, pkEncPath, pkDecPath, pkVocabPath, ct);
                transcript = pkRes?.Text ?? "";
                sttBackend = "proxmox_parakeet_cpu";
                stagesExecuted.Add(sttBackend);
                selection = new(desktopReady, false, null, desktopSkip ?? "local_parakeet", cfg.AudioDesktopSttGraceMs);
            }
            else if (localCanaryActive && desktopSttAccumulator is { Length: >= 2 })
            {
                var pcmBytes = desktopSttAccumulator.ToArray();
                var pcmFloat = new float[pcmBytes.Length / 2];
                AudioDsp.Pcm16ToFloat32(pcmBytes, pcmFloat);
                var cRes = await GetOrCreateCanaryEngine().TranscribeAsync(
                    pcmFloat, request.Language, cnPrepPath, cnEncPath, cnDecPath, cnVocabPath, ct);
                transcript = cRes?.Text ?? "";
                sttBackend = "proxmox_canary_cpu";
                stagesExecuted.Add(sttBackend);
                selection = new(desktopReady, false, null, desktopSkip ?? "local_canary", cfg.AudioDesktopSttGraceMs);
            }
            else
            {
                transcript = sttSession is not null
                    ? await sttSession.FinishAsync(ct)
                    : "";
                sttBackend = "proxmox_n100";
                selection = new(desktopReady, false, null, desktopSkip ?? "no_audio", cfg.AudioDesktopSttGraceMs);
            }

            double upstreamSttMs = Math.Round(Stopwatch.GetElapsedTime(sttFinishStarted).TotalMilliseconds, 2);
            AudioPreviewDiagnostics? previewDiag = previewAttempts > 0 || previewReused || previewReason is not null
                ? new(firstPreviewStartOffsetMs, lastPreviewElapsedMs, previewAttempts, previewReused, previewReason)
                : null;

            double? speakerGateMs = speakerGateInvoked && speakerStage is not null
                ? speakerStage.TotalInferenceMs
                : null;

            var result = new AudioPipelineResult(
                Text: transcript,
                EndpointReason: endpointReason,
                ListenMs: listenElapsedMs,
                EndpointLatencyMs: endpointLatencyMs,
                SmartTurnMs: smartTurnTotalMs,
                SpeakerGateMs: speakerGateMs,
                GpuTseUsed: tseUsed,
                GpuTseSkipReason: tseUsed ? null : tseSkipReason,
                UpstreamSttMs: upstreamSttMs,
                AudioBytesReceived: bytesReceivedTotal,
                AudioBytesSentToStt: bytesSentToStt,
                StagesExecuted: stagesExecuted.ToArray(),
                SttBackend: sttBackend,
                Selection: selection,
                SmartTurnBackend: smartTurnBackend,
                SmartTurnProbability: lastSmartTurnProbability,
                SmartTurnEvaluations: smartTurnEvaluations > 0 ? smartTurnEvaluations : null,
                LastSpeechOffsetMs: vadStage is { IsAvailable: true, HasDetectedSpeech: true }
                    && !discardTailOnFinish ? lastSpeechAudioMs : null,
                Pauses: smartTurnInvoked || desktopMisses > 0 ? new(holds, resumes, timeouts, desktopMisses) : null,
                Preview: previewDiag);

            byte[]? unprocessedClip = captureAudio && retainedUnprocessed is { Length: > 0 } ? retainedUnprocessed.ToArray() : null;
            byte[]? processedClip = captureAudio && tseUsed && retainedProcessed is { Length: > 0 } ? retainedProcessed.ToArray() : null;
            RecordTurnOutcome(request, result, unprocessedClip, processedClip);
            return result;
        }
        finally
        {
            previewStop.Cancel();
            inFlightPreviewCts?.Dispose();
            if (sttSession is not null)
                await sttSession.DisposeAsync();
        }
    }

    private async Task<(string Text, string Backend, SttSelection Selection, bool PreviewReused, string? PreviewReason)> RaceDesktopAndN100SttAsync(
        string desktopEndpoint,
        string? desktopToken,
        bool useSessionBuffer,
        string? sessionId,
        byte[] fallbackPcm,
        Func<CancellationToken, Task<EarlyDecode?>> resolveEarly,
        IUpstreamSttSession? sttSession,
        Task<bool>? prefillDrain,
        string? language,
        RuntimeSettings cfg,
        CancellationToken ct)
    {
        using var raceCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        bool isOnnxCpuModel = string.Equals(cfg.AudioDesktopSttModel, ParakeetTdtOnnxEngine.ModelKey, StringComparison.OrdinalIgnoreCase)
            || string.Equals(cfg.AudioDesktopSttModel, CanaryOnnxEngine.ModelKey, StringComparison.OrdinalIgnoreCase);
        string mode = !isOnnxCpuModel && cfg.AudioDesktopSttGpuEnabled ? "gpu_then_cpu" : "cpu_only";
        var desktopTimeout = TimeSpan.FromMilliseconds(cfg.AudioDesktopSttTimeoutMs);

        async Task<DesktopSttResult?> RunDesktopAsync()
        {
            IDisposable? gpuLease = !isOnnxCpuModel && cfg.AudioDesktopSttGpuEnabled ? enterGpuWork?.Invoke() : null;
            try
            {
                if(!isOnnxCpuModel && prefill!=null && !await prefill.YieldToWhisper(cfg.VoicePrefillYieldMs,raceCts.Token,prefillDrain))
                    mode="cpu_only";
                var early = await resolveEarly(raceCts.Token);
                return await tseClient.FinishDesktopSttAsync(
                    desktopEndpoint,
                    desktopToken,
                    useSessionBuffer ? sessionId : null,
                    useSessionBuffer ? ReadOnlyMemory<byte>.Empty : fallbackPcm,
                    language,
                    mode,
                    cfg.AudioDesktopSttModel,
                    cfg.AudioDesktopSttMinFreeVramMiB,
                    desktopTimeout,
                    raceCts.Token, early);
            }
            catch (OperationCanceledException) when (!ct.IsCancellationRequested)
            {
                return null;
            }
            catch (Exception) when (!ct.IsCancellationRequested)
            {
                return null;
            }
            finally
            {
                prefill?.EndWhisper();
                gpuLease?.Dispose();
            }
        }

        async Task<string?> RunN100Async()
        {
            if (sttSession is null) return null;
            try
            {
                return await sttSession.FinishAsync(raceCts.Token);
            }
            catch (OperationCanceledException) when (!ct.IsCancellationRequested)
            {
                return null;
            }
            catch (Exception ex) when (!ct.IsCancellationRequested)
            {
                log.LogWarning("Proxmox N100 STT race leg failed ({Type})", ex.GetType().Name);
                return null;
            }
        }

        int graceMs = cfg.AudioDesktopSttGraceMs;
        var started = Stopwatch.GetTimestamp();
        var desktopTask = RunDesktopAsync();
        var n100Task = RunN100Async();
        var first = await Task.WhenAny(desktopTask, n100Task);
        string? n100Text = null;
        double? wyomingMs = null;
        double? heldSinceMs = null;
        SttSelection Selection(double elapsed, string reason) => new(true, true, elapsed, reason, graceMs,
            wyomingMs, heldSinceMs is double start ? Math.Round(Math.Max(0, elapsed - start), 2) : null);
        bool waitingForDesktop = false;
        if (first == n100Task)
        {
            n100Text = await n100Task;
            if (n100Text != null) wyomingMs = Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2);
            if (!string.IsNullOrWhiteSpace(n100Text))
            {
                // Hold a usable backup only. An empty N100 result must never cut desktop short.
                waitingForDesktop = true;
                heldSinceMs = wyomingMs;
                if (graceMs == 0 || await Task.WhenAny(desktopTask, Task.Delay(graceMs, ct)) != desktopTask)
                {
                    raceCts.Cancel();
                    ObserveBackgroundTask(desktopTask);
                    ct.ThrowIfCancellationRequested();
                    var elapsed = Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2);
                    return (n100Text.Trim(), "proxmox_n100", Selection(elapsed, graceMs == 0 ? "n100_first" : "desktop_grace_expired"), false, null);
                }
            }
        }

        var desktop = await desktopTask;
        var desktopMs = Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2);
        ct.ThrowIfCancellationRequested();
        if (desktop is not null && !string.IsNullOrWhiteSpace(desktop.Text))
        {
            raceCts.Cancel();
            ObserveBackgroundTask(n100Task);
            string backend = string.IsNullOrWhiteSpace(desktop.Backend)
                ? (cfg.AudioDesktopSttGpuEnabled ? "desktop_gpu" : "desktop_cpu")
                : desktop.Backend;
            string reason = desktop.Reused ? "desktop_preview_reused"
                : waitingForDesktop ? "desktop_within_grace"
                : first == desktopTask ? "desktop_first" : "n100_unavailable";
            return (desktop.Text.Trim(), backend, Selection(desktopMs, reason), desktop.Reused, desktop.PreviewReason);
        }

        n100Text ??= await n100Task;
        if (n100Text != null) wyomingMs ??= Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2);
        string failure = desktop?.Error == "timeout" ? "desktop_timeout"
            : desktop is null || desktop.Error is not null ? "desktop_error" : "desktop_empty";
        string fallback = cfg.AudioDesktopSttGpuEnabled ? "desktop_gpu_fallback_n100" : "desktop_cpu_fallback_n100";
        return (n100Text?.Trim() ?? "", string.IsNullOrWhiteSpace(n100Text) ? "proxmox_n100" : fallback,
            Selection(desktopMs, failure), false, desktop?.PreviewReason);
    }

    private static void ObserveBackgroundTask(Task task)
    {
        if (task.IsCompleted)
        {
            _ = task.Exception;
            return;
        }
        _ = task.ContinueWith(static t => { _ = t.Exception; }, TaskContinuationOptions.OnlyOnFaulted);
    }

    private static float[] BuildTrailingFloats(List<float> floats, int maxSamples, int trimTrailingSamples = 0)
    {
        int count = floats.Count;
        if (count == 0) return [];
        int trim = Math.Clamp(trimTrailingSamples, 0, Math.Max(0, count - AudioConstants.SileroFrameSamples));
        int effectiveCount = count - trim;
        int take = Math.Min(effectiveCount, maxSamples);
        var slice = new float[take];
        floats.CopyTo(effectiveCount - take, slice, 0, take);
        return slice;
    }

    private static byte[] BuildTrailingPcm16(List<float> floats, int maxSamples, int trimTrailingSamples = 0)
    {
        var slice = BuildTrailingFloats(floats, maxSamples, trimTrailingSamples);
        return slice.Length == 0 ? [] : AudioDsp.Float32ToPcm16Array(slice);
    }

    private void RecordTurnOutcome(AudioStreamRequest request, AudioPipelineResult result, byte[]? unprocessedPcm = null, byte[]? processedPcm = null)
    {
        lock (statusGate)
        {
            lastEndpointReason = result.EndpointReason;
            lastEndpointLatencyMs = result.EndpointLatencyMs;
            lastSttBackend = result.SttBackend ?? lastSttBackend;
            if (result.SmartTurnBackend is not null)
                lastSmartTurnBackend = result.SmartTurnBackend;
            lastTurnUtc = clock.GetUtcNow();
        }

        log.LogInformation(
            "Audio STT turn completed: reason={Reason} listenMs={ListenMs} endpointLatencyMs={EndpointLatencyMs} smartTurnMs={SmartTurnMs} smartTurnBackend={SmartTurnBackend} smartTurnProb={SmartTurnProb} smartTurnCalls={SmartTurnCalls} speakerGateMs={SpeakerGateMs} voxLock={VoxLock} tseSkip={TseSkip} sttMs={SttMs} sttBackend={SttBackend} bytesIn={BytesIn} bytesOut={BytesOut}",
            result.EndpointReason,
            result.ListenMs,
            result.EndpointLatencyMs,
            result.SmartTurnMs,
            result.SmartTurnBackend ?? "none",
            result.SmartTurnProbability,
            result.SmartTurnEvaluations,
            result.SpeakerGateMs,
            result.GpuTseUsed,
            result.GpuTseSkipReason ?? "none",
            result.UpstreamSttMs,
            result.SttBackend ?? "proxmox_n100",
            result.AudioBytesReceived,
            result.AudioBytesSentToStt);

        telemetrySink?.Invoke(new AudioTelemetryRecord(
            request.SatelliteEntity,
            request.ConversationId,
            request.VoiceRunId,
            result.EndpointReason,
            result.ListenMs,
            result.EndpointLatencyMs,
            result.SmartTurnMs,
            result.SpeakerGateMs,
            result.GpuTseUsed,
            result.GpuTseSkipReason,
            result.UpstreamSttMs,
            request.VoiceSessionId,
            unprocessedPcm,
            processedPcm,
            result.SttBackend,
            result.SmartTurnBackend,
            result.SmartTurnProbability,
            result.SmartTurnEvaluations, request.CaptureGeneration, result.Pauses, result.Selection, result.Preview));
    }

    private IVadInferenceEngine CreateDefaultVadEngine()
    {
        lock (sessionGate)
        {
            if (cachedSileroSession is null && modelManager.TryGetVerifiedModelPath(AudioModelManager.SileroVadKey, out var path))
                cachedSileroSession = OnnxSileroVadEngine.TryLoadSession(path, log);
            return new OnnxSileroVadEngine(cachedSileroSession, ownsSession: false);
        }
    }

    private ISmartTurnInferenceEngine GetDefaultSmartTurnEngine()
    {
        lock (sessionGate)
        {
            if (cachedSmartTurnEngine is null && modelManager.TryGetVerifiedModelPath(AudioModelManager.SmartTurnKey, out var path))
                cachedSmartTurnEngine = new OnnxSmartTurnEngine(OnnxSmartTurnEngine.TryLoadSession(path, log));
            return cachedSmartTurnEngine ?? new OnnxSmartTurnEngine(null);
        }
    }

    private ISpeakerEmbeddingEngine GetDefaultSpeakerEngine()
    {
        lock (sessionGate)
        {
            if (cachedSpeakerEngine is null && modelManager.TryGetVerifiedModelPath(AudioModelManager.WeSpeakerKey, out var path))
                cachedSpeakerEngine = new OnnxSpeakerEmbeddingEngine(OnnxSpeakerEmbeddingEngine.TryLoadSession(path, log));
            return cachedSpeakerEngine ?? new OnnxSpeakerEmbeddingEngine(null);
        }
    }

    public async Task PreloadLocalSttAsync(RuntimeSettings cfg, CancellationToken ct = default)
    {
        if (!cfg.AudioPipelineEnabled) return;
        if (string.Equals(cfg.AudioLocalSttEngine, "parakeet_tdt_v3", StringComparison.OrdinalIgnoreCase)
            && modelManager.TryGetVerifiedParakeetPaths(out var prep, out var enc, out var dec, out var vocab))
        {
            var engine = GetOrCreateParakeetEngine(cfg.AudioLocalParakeetThreads);
            bool ok = await engine.PreloadAsync(prep, enc, dec, vocab, ct);
            if (ok)
                log.LogInformation("Preloaded local Parakeet STT engine (threads={Threads})", engine.IntraOpThreads);
        }
    }

    public void RecordExternalSttTurn(
        string sttBackend,
        string endpointReason,
        double listenMs,
        double upstreamSttMs,
        string? gpuTseSkipReason,
        string? satelliteEntity,
        string? voiceRunId,
        string? voiceSessionId)
    {
        var nowUtc = clock.GetUtcNow();
        lock (statusGate)
        {
            lastEndpointReason = endpointReason;
            lastEndpointLatencyMs = 0;
            lastTurnUtc = nowUtc;
            lastSttBackend = sttBackend;
        }

        log.LogInformation(
            "Audio STT turn completed (external): reason={Reason} listenMs={ListenMs} tseSkip={TseSkip} sttMs={SttMs} sttBackend={SttBackend}",
            endpointReason, Math.Round(listenMs, 2), gpuTseSkipReason ?? "none", Math.Round(upstreamSttMs, 2), sttBackend);

        telemetrySink?.Invoke(new AudioTelemetryRecord(
            SatelliteEntity: satelliteEntity,
            ConversationId: null,
            VoiceRunId: voiceRunId,
            EndpointReason: endpointReason,
            ListenMs: Math.Max(0, listenMs),
            EndpointLatencyMs: 0,
            SmartTurnMs: null,
            SpeakerGateMs: null,
            GpuTseUsed: false,
            GpuTseSkipReason: gpuTseSkipReason,
            UpstreamSttMs: Math.Max(0, upstreamSttMs),
            VoiceSessionId: voiceSessionId,
            UnprocessedPcm: null,
            ProcessedPcm: null,
            SttBackend: sttBackend,
            SmartTurnBackend: null,
            SmartTurnProbability: null,
            SmartTurnEvaluations: null));
    }

    private ParakeetTdtOnnxEngine GetOrCreateParakeetEngine(int configuredThreads = 0)
    {
        int targetThreads = ParakeetTdtOnnxEngine.ResolveThreadCount(configuredThreads);
        lock (sessionGate)
        {
            if (cachedParakeetEngine is not null && cachedParakeetEngine.IntraOpThreads != targetThreads)
            {
                cachedParakeetEngine.Dispose();
                cachedParakeetEngine = null;
            }
            cachedParakeetEngine ??= new ParakeetTdtOnnxEngine(targetThreads);
            return cachedParakeetEngine;
        }
    }

    private CanaryOnnxEngine GetOrCreateCanaryEngine()
    {
        lock (sessionGate)
        {
            cachedCanaryEngine ??= new CanaryOnnxEngine();
            return cachedCanaryEngine;
        }
    }

    public void Dispose()
    {
        lock (sessionGate)
        {
            cachedSileroSession?.Dispose();
            cachedSileroSession = null;
            cachedSmartTurnEngine?.Dispose();
            cachedSmartTurnEngine = null;
            cachedSpeakerEngine?.Dispose();
            cachedSpeakerEngine = null;
            cachedParakeetEngine?.Dispose();
            cachedParakeetEngine = null;
            cachedCanaryEngine?.Dispose();
            cachedCanaryEngine = null;
        }
    }
}
