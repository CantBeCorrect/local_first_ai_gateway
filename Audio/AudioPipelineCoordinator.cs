using System.Diagnostics;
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
    string? ListenAddress = null);

/// <summary>
/// Orchestrates the 4-stage fail-open voice audio endpointing & speaker-isolation pipeline (Addendum 1):
///   - Opens the Wyoming TCP STT session on speech onset and streams audio-chunk frames live while speaking.
///   - When Windows GPU TSE (Stage 4) is eligible: runs GPU TSE in parallel with Stage 3 raw safety-net checks
///     on ~250 ms chunks, feeds GPU-cleaned audio into Stage 1 (Silero VAD) & Stage 2 (Smart Turn), and streams
///     cleaned chunks immediately to Wyoming STT. If a single GPU chunk times out, sends raw PCM on the same
///     open Wyoming TCP stream without reconnecting.
///   - When CPU-only with Stage 3 active: streams live to Wyoming STT behind a rolling tail buffer equal to
///     audio_speaker_gate_mismatch_ms — flushing the tail on normal end-of-turn and discarding it on speaker_change.
/// </summary>
public sealed class AudioPipelineCoordinator : IDisposable
{
    private readonly AudioModelManager modelManager;
    private readonly IUpstreamSttClient sttClient;
    private readonly IGpuTseClient tseClient;
    private readonly Func<RuntimeSettings, AudioGpuTseEligibility> tseEligibilityProvider;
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

    private readonly object statusGate = new();
    private string? lastEndpointReason;
    private double? lastEndpointLatencyMs;
    private DateTimeOffset? lastTurnUtc;
    private AgentAudioTseReport? lastAgentTseReport;
    private long? lastAgentTseStamp;
    private string? lastAgentTseEndpoint;

    public AudioModelManager Models => modelManager;

    public AudioPipelineCoordinator(
        AudioModelManager modelManager,
        IUpstreamSttClient sttClient,
        IGpuTseClient tseClient,
        Func<RuntimeSettings, AudioGpuTseEligibility> tseEligibilityProvider,
        ILogger log,
        Action<AudioTelemetryRecord>? telemetrySink = null,
        Func<IVadInferenceEngine>? vadEngineFactory = null,
        Func<ISmartTurnInferenceEngine>? smartTurnEngineFactory = null,
        Func<ISpeakerEmbeddingEngine>? speakerEngineFactory = null,
        TimeProvider? clock = null,
        Func<IDisposable>? enterGpuWork = null,
        Func<string?>? agentBearerTokenProvider = null)
    {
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
                Models: models);
        }
    }

    /// <summary>
    /// Best-effort unload of the Windows GPU TSE sidecar before Ollama loads/swaps a model
    /// or when desktop protection triggers, ensuring 100% of VRAM is released.
    /// </summary>
    public async Task NotifyModelLoadStartingAsync(RuntimeSettings cfg, string reason, CancellationToken ct = default)
    {
        var (_, agentEndpoint, report) = AgentTseState();
        var eligibility = tseEligibilityProvider(cfg);
        var endpoint = agentEndpoint ?? eligibility.EndpointUrl;
        if (string.IsNullOrWhiteSpace(endpoint)) return;
        if (report is { SidecarRunning: false } && !eligibility.Eligible) return;

        var token = eligibility.BearerToken ?? agentBearerTokenProvider?.Invoke();
        log.LogInformation("Requesting Windows GPU TSE unload ({Reason})", reason);
        await tseClient.UnloadAsync(endpoint, token, TimeSpan.FromMilliseconds(200), ct);
        if (report is { SidecarRunning: true } && agentEndpoint is not null)
            ReportAgentTseStatus(report with { SidecarRunning = false }, agentEndpoint);
    }

    public async Task<TseModelDownloadResult?> DownloadWindowsTseModelAsync(
        string? explicitEndpoint,
        string? bearerToken,
        CancellationToken ct = default)
    {
        var (online, agentEndpoint, report) = AgentTseState();
        var endpoint = !string.IsNullOrWhiteSpace(explicitEndpoint) ? explicitEndpoint : (online ? agentEndpoint : null);
        if (string.IsNullOrWhiteSpace(endpoint))
            return new TseModelDownloadResult(false, false, 0, null, "pc_asleep_or_tse_offline");

        log.LogInformation("Requesting Windows GPU TSE model download/verification at {Endpoint}", endpoint);
        TseModelDownloadResult? result;
        using (enterGpuWork?.Invoke())
        {
            result = await tseClient.DownloadModelAsync(endpoint, bearerToken, TimeSpan.FromMinutes(3), ct);
        }
        if (result is { Ready: true, Verified: true } && report is not null && agentEndpoint is not null)
        {
            ReportAgentTseStatus(
                report with { ModelReady = true, SidecarRunning = result.ModelLoaded || report.SidecarRunning, Provider = result.Provider ?? report.Provider },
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
                []);
            RecordTurnOutcome(request, res, passthroughRetained is { Length: > 0 } ? passthroughRetained.ToArray() : null, null);
            return res;
        }

        // Instantiate per-turn stages.
        var stagesExecuted = new List<string>(4);
        using var vadEngine = cfg.AudioSileroVadEnabled ? vadEngineFactory() : null;
        var vadStage = vadEngine is not null
            ? new SileroVadStage(vadEngine, cfg.AudioSileroThresholdPercent, cfg.AudioSileroMinSilenceMs)
            : null;
        if (vadStage is { IsAvailable: true }) stagesExecuted.Add("silero_vad");

        var smartTurnStage = cfg.AudioSmartTurnEnabled
            ? new SmartTurnStage(smartTurnEngineFactory(), cfg.AudioSmartTurnThresholdPercent, cfg.AudioSmartTurnTimeoutMs)
            : null;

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

        // Evaluate Stage 4 Windows GPU TSE eligibility once at turn start (zero wake delay).
        var tseEligibility = cfg.AudioGpuTseEnabled
            ? tseEligibilityProvider(cfg)
            : new AudioGpuTseEligibility(false, "disabled", null, null, null);
        bool tseEligibleForTurn = tseEligibility.Eligible && !string.IsNullOrWhiteSpace(tseEligibility.EndpointUrl);
        string? tseSkipReason = tseEligibleForTurn ? null : (tseEligibility.SkipReason ?? "disabled");
        string? tseSessionId = null;
        bool tseUsed = false;
        int consecutiveTseTimeouts = 0;
        var tseTimeout = TimeSpan.FromMilliseconds(cfg.AudioGpuTseTimeoutMs);
        int minAnchorBytes = cfg.AudioSpeakerGateAnchorMs * AudioConstants.BytesPerSecond / 1000;

        // Rolling tail buffer size for CPU-only Stage 3 speaker-change trimming.
        int cpuTailBudgetBytes = speakerStage is { IsAvailable: true }
            ? (cfg.AudioSpeakerGateMismatchMs * AudioConstants.BytesPerSecond / 1000) & ~1
            : 0;

        IUpstreamSttSession? sttSession = null;
        var rollingTail = new List<byte>(Math.Max(4096, cpuTailBudgetBytes + 4096));
        bool captureAudio = cfg.AudioClipRetentionEnabled;
        var unprocessedRollingTail = captureAudio ? new List<byte>(Math.Max(4096, cpuTailBudgetBytes + 4096)) : null;
        using var retainedUnprocessed = captureAudio ? new MemoryStream() : null;
        using var retainedProcessed = captureAudio ? new MemoryStream() : null;
        long bytesReceivedTotal = 0;
        long bytesSentToStt = 0;

        // Separate float histories:
        // - rawFloats feeds Stage 3 Speaker Gate (always monitors raw stream, even as GPU safety net)
        // - vadFloats feeds Stage 1 Silero VAD & Stage 2 Smart Turn (cleaned audio when GPU TSE active, else raw)
        var rawPcmForAnchor = new MemoryStream();
        var rawFloats = new List<float>(AudioConstants.SampleRate * 4);
        var vadFloats = new List<float>(AudioConstants.SampleRate * 4);
        var gpuPendingRaw = new List<byte>(AudioConstants.TseChunkBytes);

        var readBuffer = new byte[AudioConstants.SileroFrameBytes * 2]; // 64 ms read granularity
        string endpointReason = EndpointReasons.UpstreamEof;
        double? smartTurnTotalMs = null;
        bool smartTurnInvoked = false;
        bool speakerGateInvoked = false;
        bool smartTurnWaitingForContinuation = false;
        double smartTurnHoldLimitMs = cfg.AudioSileroMinSilenceMs + cfg.AudioSmartTurnMaxWaitMs;
        double lastSpeechAudioMs = 0;
        double totalVadAudioMs = 0;
        bool discardTailOnFinish = false;

        async Task EnsureSttOpenAsync()
        {
            if (sttSession is null)
                sttSession = await sttClient.StartSessionAsync(request.Language, upstreamEndpoint, sttTimeout, ct);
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
                    await sttSession!.SendChunkAsync(flushBuf, ct);
                    bytesSentToStt += flushBuf.Length;
                }
                if (unprocessedRollingTail is { Count: > 0 })
                {
                    var rawFlush = unprocessedRollingTail.ToArray();
                    unprocessedRollingTail.Clear();
                    retainedUnprocessed?.Write(rawFlush, 0, rawFlush.Length);
                }
                retainedProcessed?.Write(sttChunk.Span);
                retainedUnprocessed?.Write(rawChunk.Span);
                await sttSession!.SendChunkAsync(sttChunk, ct);
                bytesSentToStt += sttChunk.Length;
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
                await sttSession!.SendChunkAsync(toSend, ct);
                bytesSentToStt += toSend.Length;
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
            if (vadUpdate.SpeechResumed)
                smartTurnWaitingForContinuation = false;

            if (vadUpdate.HasDetectedSpeech)
            {
                if (vadUpdate.PauseThresholdReached)
                {
                    if (smartTurnStage is { IsAvailable: true })
                    {
                        var stResult = await smartTurnStage.EvaluatePauseAsync(vadFloats.ToArray(), ct);
                        smartTurnTotalMs = Math.Round((smartTurnTotalMs ?? 0) + stResult.ElapsedMs, 2);
                        if (!smartTurnInvoked)
                        {
                            smartTurnInvoked = true;
                            stagesExecuted.Add("smart_turn");
                        }

                        if (stResult.Outcome == SmartTurnOutcome.Complete)
                        {
                            endpointReason = EndpointReasons.SmartTurn;
                            return (true, vadUpdate.InSpeech);
                        }
                        if (stResult.Outcome is SmartTurnOutcome.TimedOut or SmartTurnOutcome.Unavailable)
                        {
                            endpointReason = EndpointReasons.SileroSilence;
                            return (true, vadUpdate.InSpeech);
                        }
                        smartTurnWaitingForContinuation = true;
                    }
                    else
                    {
                        endpointReason = EndpointReasons.SileroSilence;
                        return (true, vadUpdate.InSpeech);
                    }
                }
                else if (smartTurnWaitingForContinuation && !vadUpdate.InSpeech && vadUpdate.SilenceDurationMs >= smartTurnHoldLimitMs)
                {
                    endpointReason = EndpointReasons.SmartTurn;
                    return (true, vadUpdate.InSpeech);
                }
            }

            return (false, vadUpdate.InSpeech);
        }

        async Task<bool> ProcessTseBatchAsync(byte[] rawBatch)
        {
            var rawBatchFloats = AudioDsp.Pcm16ToFloat32Array(rawBatch);
            foreach (var f in rawBatchFloats) rawFloats.Add(f);
            speakerStage?.ObserveAudio(rawBatchFloats, inSpeech: true);

            // Parallel execution: Stage 4 GPU TSE chunk cleaning + Stage 3 raw safety-net check!
            // Hold a managed GPU work lease while Stage 4 executes on Windows DirectML so Desktop Protection
            // recognizes our own managed GPU utilization rather than treating it as an unmanaged local client.
            using var tseGpuLease = enterGpuWork?.Invoke();
            var tseTask = tseClient.ProcessChunkAsync(
                tseEligibility.EndpointUrl!,
                tseEligibility.BearerToken,
                tseSessionId!,
                rawBatch,
                cfg.AudioGpuTseMinFreeVramMiB,
                tseTimeout,
                ct);

            Task<SpeakerGateDecision>? safetyNetTask = speakerStage is { IsAvailable: true }
                ? speakerStage.EvaluateAsync(rawFloats.ToArray(), currentlyInSpeech: true, ct)
                : null;

            if (safetyNetTask is not null)
                await Task.WhenAll(tseTask, safetyNetTask);
            else
                await tseTask;

            var (cleanedBytes, failReason) = await tseTask;
            SpeakerGateDecision? safetyDecision = safetyNetTask is not null ? await safetyNetTask : null;
            if (safetyDecision is { Checked: true } && !speakerGateInvoked)
            {
                speakerGateInvoked = true;
                stagesExecuted.Add("speaker_gate");
            }

            if (cleanedBytes is not null)
            {
                tseUsed = true;
                consecutiveTseTimeouts = 0;
                // Feed GPU-cleaned PCM into Stage 1 (Silero VAD) & Stage 2 (Smart Turn)
                // so overlapping background/TV speech cannot keep Silero open!
                var cleanedFloats = AudioDsp.Pcm16ToFloat32Array(cleanedBytes);
                await EnqueueForSttAsync(cleanedBytes, rawBatch, tailBudgetBytes: 0);
                var (stopNow, _) = await EvaluateVadAndSmartTurnAsync(cleanedFloats);
                return stopNow;
            }

            // GPU chunk timed out or became unavailable -> fall back to raw PCM on the SAME open Wyoming stream!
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

            // Check Stage 3 safety-net decision on the raw stream ONLY when Stage 4 has hard-failed;
            // a single transient chunk timeout while Stage 4 is active must not let raw background noise
            // trigger a premature speaker_change cutoff.
            if (hardFailure && safetyDecision is { SpeakerChangeDetected: true })
            {
                endpointReason = EndpointReasons.SpeakerChange;
                discardTailOnFinish = true;
                return true;
            }

            // Send raw PCM on the same open Wyoming TCP stream without reconnecting.
            await EnqueueForSttAsync(rawBatch, rawBatch, tailBudgetBytes: hardFailure ? cpuTailBudgetBytes : 0);
            var (stopAfterRaw, _) = await EvaluateVadAndSmartTurnAsync(rawBatchFloats);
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

                // If Stage 4 GPU TSE session is already active, pipeline ~250 ms chunks in parallel!
                if (tseEligibleForTurn && tseSessionId is not null)
                {
                    gpuPendingRaw.AddRange(chunkBytes);
                    bool shouldStop = false;
                    while (gpuPendingRaw.Count >= AudioConstants.TseChunkBytes)
                    {
                        var batch = gpuPendingRaw.GetRange(0, AudioConstants.TseChunkBytes).ToArray();
                        gpuPendingRaw.RemoveRange(0, AudioConstants.TseChunkBytes);
                        if (await ProcessTseBatchAsync(batch))
                        {
                            shouldStop = true;
                            break;
                        }
                    }
                    if (shouldStop) break;
                    continue;
                }

                // CPU path (and initial onset window before GPU TSE anchor is established):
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
                if (speechStarted)
                {
                    // Stream behind rolling mismatch_ms tail if Stage 3 is active (and GPU TSE not yet active).
                    await EnqueueForSttAsync(chunkBytes, chunkBytes, tailBudgetBytes: cpuTailBudgetBytes);
                }

                // Stage 3 Speaker-Gated VAD on ongoing speech (Proxmox CPU).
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

                // Once we have anchor_ms of audio and GPU TSE is eligible, initialize the Stage 4 session!
                if (tseEligibleForTurn && tseSessionId is null && speechStarted && rawPcmForAnchor.Length >= minAnchorBytes)
                {
                    var anchorSlice = rawPcmForAnchor.GetBuffer().AsMemory(0, minAnchorBytes);
                    using (enterGpuWork?.Invoke())
                    {
                        var sessionInitTimeout = TimeSpan.FromMilliseconds(Math.Max(cfg.AudioGpuTseTimeoutMs, 300));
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
                        var (_, cachedEndpoint, cachedReport) = AgentTseState();
                        if (cachedReport is { SidecarRunning: false } && cachedEndpoint is not null)
                            ReportAgentTseStatus(cachedReport with { SidecarRunning = true }, cachedEndpoint);
                        // Flush onset rolling tail now that GPU TSE is taking over cleanly.
                        if (rollingTail.Count > 0)
                        {
                            await EnsureSttOpenAsync();
                            var onsetFlush = rollingTail.ToArray();
                            rollingTail.Clear();
                            retainedProcessed?.Write(onsetFlush, 0, onsetFlush.Length);
                            await sttSession!.SendChunkAsync(onsetFlush, ct);
                            bytesSentToStt += onsetFlush.Length;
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

            // Flush any partial trailing GPU batch (< 250 ms) on normal end-of-turn.
            if (!discardTailOnFinish && gpuPendingRaw.Count > 0)
            {
                var tailBatch = gpuPendingRaw.ToArray();
                gpuPendingRaw.Clear();
                if (tseEligibleForTurn && tseSessionId is not null)
                    _ = await ProcessTseBatchAsync(tailBatch);
                else if (sttSession is not null)
                    await EnqueueForSttAsync(tailBatch, tailBatch, tailBudgetBytes: 0);
            }

            // Rolling tail handling on finish:
            //  - Normal end-of-turn -> flush remaining tail to Wyoming STT.
            //  - speaker_change (Stage 3 cutoff) -> DISCARD rolling tail so interrupting speech never reaches Whisper!
            if (discardTailOnFinish)
            {
                rollingTail.Clear();
                unprocessedRollingTail?.Clear();
            }
            else if (rollingTail.Count > 0 && sttSession is not null)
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
                await sttSession.SendChunkAsync(finalTail, ct);
                bytesSentToStt += finalTail.Length;
            }

            if (tseUsed) stagesExecuted.Add("gpu_tse");

            double listenElapsedMs = Math.Round(Stopwatch.GetElapsedTime(turnStarted).TotalMilliseconds, 2);
            double endpointLatencyMs = lastSpeechAudioMs > 0
                ? Math.Round(Math.Max(0, totalVadAudioMs - lastSpeechAudioMs), 2)
                : 0;

            var sttFinishStarted = Stopwatch.GetTimestamp();
            string transcript = sttSession is not null
                ? await sttSession.FinishAsync(ct)
                : "";
            double upstreamSttMs = Math.Round(Stopwatch.GetElapsedTime(sttFinishStarted).TotalMilliseconds, 2);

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
                StagesExecuted: stagesExecuted.ToArray());

            byte[]? unprocessedClip = captureAudio && retainedUnprocessed is { Length: > 0 } ? retainedUnprocessed.ToArray() : null;
            byte[]? processedClip = captureAudio && tseUsed && retainedProcessed is { Length: > 0 } ? retainedProcessed.ToArray() : null;
            RecordTurnOutcome(request, result, unprocessedClip, processedClip);
            return result;
        }
        finally
        {
            if (sttSession is not null)
                await sttSession.DisposeAsync();
        }
    }

    private void RecordTurnOutcome(AudioStreamRequest request, AudioPipelineResult result, byte[]? unprocessedPcm = null, byte[]? processedPcm = null)
    {
        lock (statusGate)
        {
            lastEndpointReason = result.EndpointReason;
            lastEndpointLatencyMs = result.EndpointLatencyMs;
            lastTurnUtc = clock.GetUtcNow();
        }

        log.LogInformation(
            "Audio STT turn completed: reason={Reason} listenMs={ListenMs} endpointLatencyMs={EndpointLatencyMs} smartTurnMs={SmartTurnMs} speakerGateMs={SpeakerGateMs} gpuTse={GpuTse} tseSkip={TseSkip} sttMs={SttMs} bytesIn={BytesIn} bytesOut={BytesOut}",
            result.EndpointReason,
            result.ListenMs,
            result.EndpointLatencyMs,
            result.SmartTurnMs,
            result.SpeakerGateMs,
            result.GpuTseUsed,
            result.GpuTseSkipReason ?? "none",
            result.UpstreamSttMs,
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
            processedPcm));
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
        }
    }
}
