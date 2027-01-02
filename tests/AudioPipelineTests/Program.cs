using System.Buffers.Binary;
using System.Net;
using System.Net.Sockets;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Audio;
using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Statistics;
using Microsoft.Extensions.Logging.Abstractions;

static void Check(bool condition, string message)
{
    if (!condition) throw new Exception("AudioPipelineTests failed: " + message);
}

static byte[] MakeTonePcm(double durationMs, float amplitude, double freqHz)
{
    int samples = (int)(durationMs * AudioConstants.SampleRate / 1000.0);
    var pcm = new byte[samples * 2];
    for (int i = 0; i < samples; i++)
    {
        double t = (double)i / AudioConstants.SampleRate;
        short v = (short)Math.Round(Math.Clamp(amplitude * Math.Sin(2.0 * Math.PI * freqHz * t), -1.0, 1.0) * 32767.0);
        BinaryPrimitives.WriteInt16LittleEndian(pcm.AsSpan(i * 2, 2), v);
    }
    return pcm;
}

static byte[] MakeSilencePcm(double durationMs) =>
    new byte[(int)(durationMs * AudioConstants.SampleRate / 1000.0) * 2];

static byte[] Concat(params byte[][] chunks)
{
    int total = chunks.Sum(c => c.Length);
    var result = new byte[total];
    int offset = 0;
    foreach (var c in chunks)
    {
        Buffer.BlockCopy(c, 0, result, offset, c.Length);
        offset += c.Length;
    }
    return result;
}

static RuntimeSettings DefaultAudioSettings() => new()
{
    AudioPipelineEnabled = true,
    AudioSileroVadEnabled = true,
    AudioSmartTurnEnabled = true,
    AudioSpeakerGateEnabled = true,
    AudioGpuTseEnabled = false,
    AudioMaxListenSeconds = 15,
    AudioSileroThresholdPercent = 50,
    AudioSileroMinSilenceMs = 350,
    AudioSmartTurnThresholdPercent = 65,
    AudioSmartTurnMaxWaitMs = 3000,
    AudioSmartTurnTimeoutMs = 150,
    AudioSpeakerGateThresholdPercent = 55,
    AudioSpeakerGateAnchorMs = 800,
    AudioSpeakerGateMismatchMs = 600,
    AudioSpeakerGateTimeoutMs = 150,
    AudioGpuTseTimeoutMs = 150,
    AudioGpuTseMinFreeVramMiB = 1536,
    AudioUpstreamSttTimeoutSeconds = 10,
    AudioSpeakerAnchorMode = "onset_only",
    AudioUpstreamSttEndpoint = "tcp://127.0.0.1:10300"
};

var tempDir = Path.Combine(Path.GetTempPath(), "lfag-audio-tests-" + Guid.NewGuid().ToString("N"));
Directory.CreateDirectory(tempDir);

try
{
    using var dummyHttp = new HttpClient();
    var modelMgr = new AudioModelManager(Path.Combine(tempDir, "models"), dummyHttp, NullLogger.Instance);

    // -----------------------------------------------------------------------
    {
        var id = Guid.NewGuid();
        var preview = new LocalFirstAiGateway.AudioTse.WhisperPreview(id, "speaker", "en", "m",
            [.2f, .4f], "lights on", Environment.TickCount64);
        Check(preview.Covers(id, "speaker", "en", "m", [.2f,.4f,0f]), "Silent tail permitted");
        Check(!preview.Covers(id, "speaker", "en", "m", [.2f,.4f,.12f]), "Correction invalidates preview");
        Check(!preview.Covers(id, "speaker", "en", "m", [.1f,.4f]), "Changed prefix");
        Check(!preview.Covers(id, "other", "en", "m", [.2f,.4f]), "Different speaker");
        Check(!preview.Covers(Guid.NewGuid(), "speaker", "en", "m", [.2f,.4f]), "Different turn");
        var cache = new LocalFirstAiGateway.AudioTse.WhisperPreviewCache();
        cache.Store(preview);
        Check(cache.TryTake(Guid.NewGuid(), "speaker", out var bySession) && bySession?.Id == id,
            "Session fallback recovers completed preview when a newer preview id was cancelled");
        Check(!cache.TryTake(Guid.NewGuid(), "other", out _), "Session fallback never crosses sessions");
    }

    Check(new RuntimeSettings().AudioVoxLockChunkMs == 100, "Default batch");
    foreach (var ms in new[] {50, 100, 250})
    {
        var desktop = new FakeDesktopAudioClient();
        using var coord = new AudioPipelineCoordinator(modelMgr, new DelayableUpstreamStt("backup", 300),
            desktop, _ => new VoxLockEligibility(true, null, "http://localhost:11435", "tok", 6144),
            NullLogger.Instance, vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([.99f]));
        coord.ReportAgentTseStatus(new AgentAudioTseReport(true,11435,true,true,WhisperReady:true,
            WhisperGpuLoaded:true, WhisperPreview:true),"http://localhost:11435");
        var pcm = Concat(MakeTonePcm(1800,.4f,300),MakeSilencePcm(1200));
        var cfg = DefaultAudioSettings() with { AudioVoxLockChunkMs=ms, AudioGpuTseEnabled=true,
            AudioEarlySttEnabled=true, AudioEarlySttReuse=true };
        var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm),
            new AudioStreamRequest("en",16000,null,null,null,null), cfg, CancellationToken.None);
        Check(desktop.FirstBatch == ms*32, "Configured PCM batch");
        Check(desktop.Previews >= 2 && desktop.FinalReuse && res.Text == "desktop transcript",
              "Capture continues through previews until a single final result");
    }

    // In-flight pause preview that completes shortly after Smart Turn is awaited and reused instead of cancelled.
    {
        var desktop = new FakeDesktopAudioClient(previewDelayMs: 60);
        using var coord = new AudioPipelineCoordinator(modelMgr, new DelayableUpstreamStt("backup", 400),
            desktop, _ => new VoxLockEligibility(true, null, "http://localhost:11435", "tok", 6144),
            NullLogger.Instance, vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([.99f]));
        coord.ReportAgentTseStatus(new AgentAudioTseReport(true,11435,true,true,WhisperReady:true,
            WhisperGpuLoaded:true, WhisperPreview:true),"http://localhost:11435");
        var pcm = Concat(MakeTonePcm(1500,.4f,300),MakeSilencePcm(1200));
        var cfg = DefaultAudioSettings() with { AudioVoxLockChunkMs=100, AudioGpuTseEnabled=true,
            AudioEarlySttEnabled=true, AudioEarlySttReuse=true };
        var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm),
            new AudioStreamRequest("en",16000,null,null,null,null), cfg, CancellationToken.None);
        Check(desktop.Previews >= 1 && desktop.FinalReuse && desktop.LastFinalPreviewId == desktop.LastCompletedPreviewId,
            $"Expected final to reference completed pause preview (final={desktop.LastFinalPreviewId}, completed={desktop.LastCompletedPreviewId})");
    }

    // 1. Addendum 1 (a): Live chunk streaming with rolling tail flush on smart_turn.
    //    Clean single-speaker command with mid-sentence pause:
    //    - Wyoming session opens early on speech onset and receives live chunks while speaking.
    //    - Smart Turn holds through first pause (0.20 = Incomplete), then stops on end (0.92 = Complete).
    //    - On normal smart_turn stop, remaining 600ms rolling tail is flushed so all speech reaches Whisper!
    // -----------------------------------------------------------------------
    {
        var pcm = Concat(
            MakeTonePcm(900, 0.4f, 300),   // Part 1 of command
            MakeSilencePcm(500),           // Mid-sentence pause (>= 350ms)
            MakeTonePcm(800, 0.4f, 300),   // Part 2 of command
            MakeSilencePcm(450),           // Final silence (>= 350ms)
            MakeSilencePcm(2000));         // Trailing silence that must NEVER be consumed

        var stt = new FakeUpstreamStt("schalte bitte alle lichter im wohnzimmer aus");
        var smartTurn = new QueueSmartTurnEngine([0.20f, 0.92f]);
        var speaker = new FrequencySpeakerEngine();

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            stt,
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => smartTurn,
            speakerEngineFactory: () => speaker);

        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.living_room", "conv-1", "run-1", null),
            DefaultAudioSettings(),
            CancellationToken.None);

        Check(res.EndpointReason == EndpointReasons.SmartTurn, $"Expected smart_turn, got {res.EndpointReason}");
        Check(smartTurn.Calls == 2, $"Smart Turn should run twice (mid-pause hold + end stop), got {smartTurn.Calls}");
        Check(res.Pauses is { Holds: 1, Resumes: 1, Timeouts: 0 }, "A resumed pause must be distinguished from a recheck");
        Check(res.SmartTurnEvaluations == 2, $"Expected SmartTurnEvaluations=2, got {res.SmartTurnEvaluations}");
        Check(res.SmartTurnProbability is double stp && Math.Abs(stp - 0.92) < 0.001, $"Expected SmartTurnProbability≈0.92, got {res.SmartTurnProbability}");
        Check(res.Text == "schalte bitte alle lichter im wohnzimmer aus", "Transcript mismatch");
        Check(stt.SessionsStarted == 1, $"Expected exactly 1 live Wyoming session, got {stt.SessionsStarted}");
        Check(stt.ChunkSendCalls > 5, $"Expected live chunk streaming (>5 SendChunkAsync calls), got {stt.ChunkSendCalls}");
        Check(res.AudioBytesSentToStt == res.AudioBytesReceived, $"Normal smart_turn must flush entire rolling tail (sent={res.AudioBytesSentToStt}, received={res.AudioBytesReceived})");
        Check(res.AudioBytesReceived < pcm.Length - 20_000, "Stream should stop promptly without reading trailing 2s silence");
        Check(res.StagesExecuted.Contains("silero_vad") && res.StagesExecuted.Contains("smart_turn"), "Expected Stage 1 & Stage 2 executed");
    }

    // -----------------------------------------------------------------------
    // 2. Addendum 1 (b): Rolling tail discard on speaker_change (CPU-only Stage 3).
    //    Speaker A followed immediately by Speaker B / TV audio (ZERO silence gap):
    //    - Audio streams live behind a 600ms rolling tail buffer.
    //    - Stage 3 triggers speaker_change within mismatch_ms and DISCARDS the 600ms tail
    //      before sending audio-stop so interrupting Speaker B audio never reaches Whisper!
    // -----------------------------------------------------------------------
    {
        var speakerA = MakeTonePcm(1200, 0.45f, 300);  // Low frequency -> speaker A embedding [1, 0, 0, 0]
        var speakerB = MakeTonePcm(3000, 0.45f, 1800); // High frequency -> speaker B embedding [0, 1, 0, 0]
        var pcm = Concat(speakerA, speakerB);

        var stt = new FakeUpstreamStt("licht an");
        var smartTurn = new QueueSmartTurnEngine([0.95f]);
        var speaker = new FrequencySpeakerEngine();

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            stt,
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => smartTurn,
            speakerEngineFactory: () => speaker);

        var cfg = DefaultAudioSettings() with
        {
            AudioSpeakerGateAnchorMs = 800,
            AudioSpeakerGateMismatchMs = 600,
            AudioSpeakerGateThresholdPercent = 55
        };

        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.living_room", "conv-2", "run-2", null),
            cfg,
            CancellationToken.None);

        int expectedTailBytes = 600 * AudioConstants.BytesPerSecond / 1000;
        Check(res.EndpointReason == EndpointReasons.SpeakerChange, $"Expected speaker_change, got {res.EndpointReason}");
        Check(res.StagesExecuted.Contains("speaker_gate"), "Expected speaker_gate stage executed");
        Check(stt.SessionsStarted == 1 && stt.ChunkSendCalls >= 1, "Expected live streaming on single Wyoming session");
        Check(res.AudioBytesReceived - res.AudioBytesSentToStt >= expectedTailBytes - 2048,
            $"600ms rolling tail must be discarded on speaker_change (received={res.AudioBytesReceived}, sent={res.AudioBytesSentToStt}, expectedDiscard>={expectedTailBytes})");
        Check(res.AudioBytesReceived < pcm.Length, "Must cut off early instead of waiting for EOF");
        Check(stt.LastReceivedPcm.Length == res.AudioBytesSentToStt, "STT should receive only non-discarded live chunks");
    }

    // -----------------------------------------------------------------------
    // 3. Addendum 1 (c): Parallel VoxLock TSE feeding Silero VAD & Smart Turn +
    //    mid-utterance single VoxLock chunk timeout falling back to raw PCM on the SAME open Wyoming stream!
    // -----------------------------------------------------------------------
    {
        // 850ms target speaker onset + 500ms overlapping loud background (where VoxLock TSE outputs silence for chunks 3+,
        // proving Silero VAD sees the GPU-cleaned silence and stops cleanly even though raw audio stays loud!).
        // Chunk #2 intentionally times out -> raw PCM sent on SAME open Wyoming TCP stream without reconnecting!
        var onset = MakeTonePcm(850, 0.45f, 300);
        var loudOverlap1 = MakeTonePcm(250, 0.45f, 300); // TSE chunk 1: cleaned (marked 0x42, active speech)
        var loudOverlap2 = MakeTonePcm(250, 0.45f, 300); // TSE chunk 2: times out -> falls back to raw PCM on SAME Wyoming stream!
        var loudBg3 = MakeTonePcm(250, 0.45f, 1800);     // TSE chunk 3: GPU strips background -> returns silence to Silero!
        var loudBg4 = MakeTonePcm(250, 0.45f, 1800);     // TSE chunk 4: GPU strips background -> returns silence -> Silero reaches 350ms pause -> Smart Turn stops!
        var loudBgTail = MakeTonePcm(2000, 0.45f, 1800); // Would keep raw Silero open forever if not using GPU-cleaned audio!
        var pcm = Concat(onset, loudOverlap1, loudOverlap2, loudBg3, loudBg4, loudBgTail);

        var stt = new FakeUpstreamStt("mach das wohnzimmer licht an");
        var tse = new ScriptedDesktopAudioClient(chunkNum => chunkNum switch
        {
            1 => (MakeTonePcm(250, 0.45f, 300).Tap(b => b[0] = 0x42), null, 0),
            2 => (null, "timeout", 250), // Mid-utterance single-chunk timeout (> 60ms timeout)
            _ => (MakeSilencePcm(250), null, 0) // Background stripped -> target speaker is silent!
        });

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            stt,
            tse,
            _ => new VoxLockEligibility(true, null, "http://127.0.0.1:11435", "tok", 6144),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.93f]),
            speakerEngineFactory: () => new FrequencySpeakerEngine());

        var cfg = DefaultAudioSettings() with
        {
            AudioGpuTseEnabled = true,
            AudioVoxLockChunkMs = 250, AudioGpuTseTimeoutMs = 60,
            AudioSpeakerGateAnchorMs = 800,
            AudioSileroMinSilenceMs = 350
        };

        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.living_room", "conv-tse", "run-tse", null),
            cfg,
            CancellationToken.None);

        Check(stt.SessionsStarted == 1, $"Mid-utterance GPU timeout must keep SAME open Wyoming session (got {stt.SessionsStarted})");
        Check(res.GpuTseUsed, "VoxLock TSE must be marked used when cleaned chunks succeeded");
        Check(res.EndpointReason == EndpointReasons.SmartTurn,
            $"Silero + Smart Turn must run on GPU-cleaned audio and stop on stripped background (got {res.EndpointReason})");
        Check(res.AudioBytesReceived < pcm.Length - 20_000, "Must stop early on GPU-cleaned silence despite loud raw background tail");
        Check(stt.LastReceivedPcm.Contains((byte)0x42), "Cleaned VoxLock chunk must have been streamed to Wyoming STT");
        Check(tse.ChunkCalls >= 4, $"Expected at least 4 VoxLock TSE chunk calls (including timed-out chunk 2), got {tse.ChunkCalls}");
    }

    // -----------------------------------------------------------------------
    // 4. Stage timeout simulation (Smart Turn + Speaker Gate + full VoxLock TSE session timeout).
    // -----------------------------------------------------------------------
    {
        var pcm = Concat(MakeTonePcm(1000, 0.4f, 300), MakeSilencePcm(600));
        var stt = new FakeUpstreamStt("wie wird das wetter");
        var slowSmartTurn = new SlowSmartTurnEngine(delayMs: 500);

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            stt,
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => slowSmartTurn,
            speakerEngineFactory: () => new SlowSpeakerEngine(delayMs: 500));

        var cfg = DefaultAudioSettings() with
        {
            AudioSmartTurnTimeoutMs = 50,
            AudioSpeakerGateTimeoutMs = 50
        };

        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.study", null, null, null),
            cfg,
            CancellationToken.None);

        Check(res.EndpointReason == EndpointReasons.SileroSilence, $"Smart Turn timeout must fail open to silero_silence, got {res.EndpointReason}");
        Check(res.Pauses?.Timeouts == 1, "Local timeout not tracked");
        Check(res.Text == "wie wird das wetter", "Transcript must survive stage timeouts");
    }

    {
        var pcm = Concat(MakeTonePcm(1400, 0.4f, 300), MakeSilencePcm(500));
        var stt = new FakeUpstreamStt("mach das licht an");
        var slowTse = new FakeVoxLockClient(delayMs: 400);

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            stt,
            slowTse,
            _ => new VoxLockEligibility(true, null, "http://127.0.0.1:11435", "secret-token-12345678901234567890123456", 6000),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.9f]),
            speakerEngineFactory: () => new FrequencySpeakerEngine());

        var cfg = DefaultAudioSettings() with { AudioGpuTseEnabled = true, AudioGpuTseTimeoutMs = 50 };
        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, null, null, null, null),
            cfg,
            CancellationToken.None);

        Check(!res.GpuTseUsed, "Timed out VoxLock TSE session must not be marked used");
        Check(res.GpuTseSkipReason is "session_init_failed" or "timeout", $"Expected TSE fail-open reason, got {res.GpuTseSkipReason}");
        Check(res.Text == "mach das licht an", "Raw PCM fallback must still deliver transcript");
    }

    // -----------------------------------------------------------------------
    // 5. Individual stage switches toggled off -> verify complete bypass.
    // -----------------------------------------------------------------------
    {
        var pcm = Concat(MakeTonePcm(1200, 0.4f, 300), MakeTonePcm(1200, 0.4f, 1800), MakeSilencePcm(500));
        var stt = new FakeUpstreamStt("full passthrough");
        var smartTurn = new QueueSmartTurnEngine([0.95f]);
        var speaker = new FrequencySpeakerEngine();

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            stt,
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(true, null, "http://127.0.0.1:11435", "tok", 8192),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => smartTurn,
            speakerEngineFactory: () => speaker);

        var onlyVadCfg = DefaultAudioSettings() with
        {
            AudioSmartTurnEnabled = false,
            AudioSpeakerGateEnabled = false,
            AudioGpuTseEnabled = false
        };
        var r1 = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("en", 16000, null, null, null, null), onlyVadCfg, CancellationToken.None);
        Check(r1.EndpointReason == EndpointReasons.SileroSilence, $"Expected silero_silence, got {r1.EndpointReason}");
        Check(smartTurn.Calls == 0 && speaker.Calls == 0, "Disabled Stage 2 and Stage 3 must never be called");
        Check(!r1.GpuTseUsed && r1.GpuTseSkipReason == "disabled", "Disabled Stage 4 must report skipReason=disabled");

        var disabledCfg = DefaultAudioSettings() with { AudioPipelineEnabled = false };
        var r2 = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("en", 16000, null, null, null, null), disabledCfg, CancellationToken.None);
        Check(r2.EndpointReason == EndpointReasons.DisabledPassthrough, $"Expected disabled_passthrough, got {r2.EndpointReason}");
        Check(r2.AudioBytesSentToStt == pcm.Length, "Disabled pipeline should pass through all PCM bytes");
    }

    // -----------------------------------------------------------------------
    // 6. Stage 4 residency / VRAM / protection gating + unload notification.
    // -----------------------------------------------------------------------
    {
        var pcm = Concat(MakeTonePcm(1500, 0.4f, 300), MakeSilencePcm(450));
        foreach (var skipReason in new[] { "pc_asleep", "llm_not_resident", "llm_warming", "desktop_protected", "vram_insufficient" })
        {
            var tse = new FakeVoxLockClient();
            using var coord = new AudioPipelineCoordinator(
                modelMgr,
                new FakeUpstreamStt("ok"),
                tse,
                _ => new VoxLockEligibility(false, skipReason, null, null, skipReason == "vram_insufficient" ? 512 : null),
                NullLogger.Instance,
                vadEngineFactory: () => new EnergyVadEngine(),
                smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.9f]),
                speakerEngineFactory: () => new FrequencySpeakerEngine());

            var cfg = DefaultAudioSettings() with { AudioGpuTseEnabled = true };
            var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("en", 16000, null, null, null, null), cfg, CancellationToken.None);
            Check(!res.GpuTseUsed && res.GpuTseSkipReason == skipReason, $"Expected VoxLock TSE skipped with {skipReason}, got used={res.GpuTseUsed} reason={res.GpuTseSkipReason}");
            Check(tse.SessionCalls == 0 && tse.ChunkCalls == 0, $"Ineligible VoxLock TSE ({skipReason}) must never receive HTTP traffic");
        }

        var activeTse = new FakeVoxLockClient(markerByte: 0x42);
        using (var coord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("clean transcript"),
            activeTse,
            _ => new VoxLockEligibility(true, null, "http://127.0.0.1:11435", "tok", 6144),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.9f]),
            speakerEngineFactory: () => new FrequencySpeakerEngine()))
        {
            var cfg = DefaultAudioSettings() with { AudioGpuTseEnabled = true };
            await coord.NotifyModelLoadStartingAsync(cfg, "ollama_model_swap");
            Check(activeTse.UnloadCalls == 1, "Model swap notification must call /tse/unload");
        }
    }

    // -----------------------------------------------------------------------
    // 7. AudioModelManager SHA-256 verification (valid + tampered).
    // -----------------------------------------------------------------------
    {
        var mDir = Path.Combine(tempDir, "sha-models");
        Directory.CreateDirectory(mDir);
        var fakeModel = Path.Combine(mDir, "silero_vad.onnx");
        await File.WriteAllBytesAsync(fakeModel, new byte[] { 1, 2, 3, 4, 5, 6, 7, 8 });
        var goodHash = AudioModelManager.ComputeSha256(fakeModel);

        var specs = new[] { new AudioModelSpec(AudioModelManager.SileroVadKey, "silero_vad.onnx", "https://example.invalid/s.onnx", goodHash, 1024) };
        var mgr = new AudioModelManager(mDir, dummyHttp, NullLogger.Instance, customSpecs: specs);
        Check(mgr.TryGetVerifiedModelPath(AudioModelManager.SileroVadKey, out var resolved) && resolved == fakeModel, "Valid SHA-256 model should verify");

        await File.WriteAllBytesAsync(fakeModel, new byte[] { 9, 9, 9, 9 });
        mgr.RefreshStatusFromDisk();
        Check(!mgr.TryGetVerifiedModelPath(AudioModelManager.SileroVadKey, out _), "Tampered model must fail SHA-256 verification");
        Check(mgr.GetStatuses().Single().Error == "sha256_mismatch", "Expected sha256_mismatch error");
    }

    // -----------------------------------------------------------------------
    // 8. Live streaming WyomingSttClient against a real local mock Wyoming TCP server.
    // -----------------------------------------------------------------------
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        int port = ((IPEndPoint)listener.LocalEndpoint).Port;
        string? observedLang = null;
        int receivedAudioBytes = 0;
        int receivedChunkPackets = 0;

        var serverTask = Task.Run(async () =>
        {
            using var client = await listener.AcceptTcpClientAsync();
            await using var stream = client.GetStream();
            while (true)
            {
                var evt = await WyomingSttClient.ReadEventAsync(stream, CancellationToken.None);
                if (evt is null) break;
                if (evt.Type == "transcribe")
                    observedLang = evt.Data?["language"]?.GetValue<string>();
                else if (evt.Type == "audio-chunk")
                {
                    receivedChunkPackets++;
                    receivedAudioBytes += evt.Payload.Length;
                }
                else if (evt.Type == "audio-stop")
                {
                    await WyomingSttClient.WriteEventAsync(
                        stream,
                        "transcript",
                        new JsonObject { ["text"] = "schalte das licht im buero ein" },
                        ReadOnlyMemory<byte>.Empty,
                        CancellationToken.None);
                    await stream.FlushAsync();
                    break;
                }
            }
        });

        try
        {
            var wyoming = new WyomingSttClient();
            var part1 = MakeTonePcm(250, 0.3f, 440);
            var part2 = MakeTonePcm(250, 0.3f, 440);
            await using var session = await wyoming.StartSessionAsync("de", $"tcp://127.0.0.1:{port}", TimeSpan.FromSeconds(5), CancellationToken.None);
            await session.SendChunkAsync(part1, CancellationToken.None);
            await session.SendChunkAsync(part2, CancellationToken.None);
            var text = await session.FinishAsync(CancellationToken.None);
            await serverTask;
            Check(text == "schalte das licht im buero ein", $"Wyoming transcript mismatch: '{text}'");
            Check(observedLang == "de", $"Expected language 'de', got '{observedLang}'");
            Check(receivedAudioBytes == part1.Length + part2.Length && receivedChunkPackets >= 4,
                $"Expected live streamed chunks ({part1.Length + part2.Length} bytes, >=4 packets), got {receivedAudioBytes} bytes / {receivedChunkPackets} packets");
        }
        finally
        {
            listener.Stop();
        }
    }

    // -----------------------------------------------------------------------
    // 9. VoiceRunTelemetryStore audio metrics + RuntimeSettings validation.
    // -----------------------------------------------------------------------
    {
        var dbPath = Path.Combine(tempDir, "voice-runs.sqlite3");
        var clipsPath = Path.Combine(tempDir, "voice-audio-clips.sqlite3");
        var store = new VoiceRunTelemetryStore(dbPath, NullLogger.Instance);
        var clipStore = new VoiceAudioClipStore(clipsPath, NullLogger.Instance);

        var background = new VoiceAudioClipStore(Path.Combine(tempDir, "async.sqlite3"), NullLogger.Instance);
        var clipCfg = DefaultAudioSettings() with { AudioClipRetentionEnabled=true };
        var snapshot = new AudioTelemetryRecord(null,null,null,"synthetic",0,0,null,null,false,null,0,
            UnprocessedPcm:new byte[32000]);
        await using(var writer=new VoiceClipWriter(background,NullLogger.Instance,2,65536))
        {
            Check(!writer.TryQueue("off",snapshot,clipCfg with {AudioClipRetentionEnabled=false}), "Disabled retention");
            Check(!writer.TryQueue("full",snapshot with {UnprocessedPcm=new byte[66000]},clipCfg), "Queue byte limit");
            Check(writer.TryQueue("gone",snapshot,clipCfg), "Queue acceptance");
            writer.Delete("gone");
            Check(!writer.TryQueue("gone",snapshot,clipCfg), "Late event after delete");
            Check(writer.TryQueue("keep",snapshot,clipCfg), "Unrelated capture");
        }
        Check(background.TryGetAudioClip("gone","unprocessed",14,100)==null, "Deleted clip resurrected");
        Check(background.TryGetAudioClip("keep","unprocessed",14,100)!=null, "Shutdown did not drain queue");
        await using(var writer=new VoiceClipWriter(background,NullLogger.Instance))
        {
            var largeClip=snapshot with { UnprocessedPcm=new byte[1100000] };
            Check(!writer.TryQueue("large",largeClip,clipCfg with {AudioClipQueueMiB=1}), "Runtime memory limit ignored");
            Check(writer.TryQueue("large",largeClip,clipCfg with {AudioClipQueueMiB=2}), "Live queue change ignored");
            writer.Delete(null);
            Check(!writer.TryQueue("late",snapshot,clipCfg), "Full delete did not cancel pending capture");
        }

        // 9a. Correlation by voiceRunId and by (satellite, voiceSessionId), plus AttachPlayback audio fields & clips.
        var satHash = "abcdef1234567890abcdef1234567890";
        var key1 = store.RecordAudioTurn(satHash, "run-audio-1", EndpointReasons.SmartTurn, 1520.4, 368.0, 24.5, 19.2, true, null, 132.8, 14, 5000, "sess-1", true, true);
        Check(key1 == "run:run-audio-1", $"Expected run:run-audio-1, got {key1}");
        var rawSample = MakeTonePcm(200, 0.3f, 440);
        var procSample = MakeTonePcm(200, 0.2f, 880);
        clipStore.Save(key1!, rawSample, procSample, 14, 100, 32);

        var key2 = store.RecordAudioTurn(satHash, null, EndpointReasons.SileroSilence, 900.0, 220.0, null, null, false, "vram_insufficient", 95.0, 14, 5000, "sess-2", true, false);
        Check(key2 == $"sess:{satHash}:sess-2", $"Expected sess key correlation, got {key2}");
        clipStore.Save(key2!, rawSample, null, 14, 100, 32);

        var listed = store.List(10, 0, null, null, null, null, 14, 5000);
        var json = System.Text.Json.JsonSerializer.Serialize(listed);
        Check(json.Contains("smart_turn") && json.Contains("vram_insufficient") && json.Contains("1520.4"), "VoiceRunTelemetryStore must persist audio stage telemetry");

        var page = new[]
        {
            new HistoryRow(Guid.NewGuid(), DateTimeOffset.UtcNow, null, DateTimeOffset.UtcNow, "/api/chat", null, null, "voice", "voice", "interactive", true, "local", null, "qwen", "local", 0, 1, 1, 10, 10, 0, 1, 200, "completed", VoiceRunKey: key1, SatelliteKey: satHash),
            new HistoryRow(Guid.NewGuid(), DateTimeOffset.UtcNow, null, DateTimeOffset.UtcNow, "/api/chat", null, null, "voice", "voice", "interactive", true, "local", null, "qwen", "local", 0, 1, 1, 10, 10, 0, 1, 200, "completed", VoiceRunKey: key2, SatelliteKey: satHash)
        };
        store.AttachPlayback(page, 14, 5000, clipStore, 14, 100);
        Check(page[0].Playback?.AudioEndpointReason == EndpointReasons.SmartTurn, "AttachPlayback must include AudioEndpointReason");
        Check(page[0].Playback?.AudioGpuTseUsed == true, "AttachPlayback must include AudioGpuTseUsed");
        Check(page[0].Playback?.AudioHasUnprocessedClip == true && page[0].Playback?.AudioHasProcessedClip == true, "AttachPlayback must report both clips available for Stage 4 run");
        Check(page[1].Playback?.AudioGpuTseSkipReason == "vram_insufficient", "AttachPlayback must include AudioGpuTseSkipReason");
        Check(page[1].Playback?.AudioHasUnprocessedClip == true && page[1].Playback?.AudioHasProcessedClip == false, "AttachPlayback must report only unprocessed clip for CPU-only run");

        var loadedRaw = clipStore.TryGetAudioClip(key1!, "unprocessed", 14, 100);
        var loadedProc = clipStore.TryGetAudioClip(key1!, "processed", 14, 100);
        Check(loadedRaw is not null && loadedRaw.ContentType == "audio/flac" && FlacCodec.IsFlac(loadedRaw.Bytes), "Saved audio clips must be lossless FLAC");
        Check(loadedProc is not null && loadedProc.ContentType == "audio/flac" && FlacCodec.IsFlac(loadedProc.Bytes), "Saved Stage 4 audio clips must be lossless FLAC");
        Check(FlacCodec.DecodePcm16Mono(loadedRaw!.Bytes).SequenceEqual(rawSample), "Unprocessed FLAC clip must round-trip bit-exact");
        Check(FlacCodec.DecodePcm16Mono(loadedProc!.Bytes).SequenceEqual(procSample), "Processed FLAC clip must round-trip bit-exact");
        Check(loadedRaw.Bytes.Length < rawSample.Length, $"FLAC should compress tonal audio smaller than raw PCM ({loadedRaw.Bytes.Length} vs {rawSample.Length})");
        var wav = AudioDsp.WrapPcm16AsWav(rawSample);
        Check(wav.Length == 44 + rawSample.Length && wav[0] == (byte)'R' && wav[8] == (byte)'W' && wav[36] == (byte)'d', "WAV header wrapping invalid");

        // Verify single clip deletion before cap pruning test evicts older keys
        Check(clipStore.Delete(key1!) == 1 && clipStore.TryGetAudioClip(key1!, "unprocessed", 14, 100) is null, "Single clip deletion failed");

        // Verify configurable maxClipSeconds truncation (5s cap on 7s clip -> exact 5s decoded)
        var sevenSecPcm = MakeTonePcm(7000, 0.3f, 350);
        clipStore.Save("run:trunc-test", sevenSecPcm, null, 14, 100, maxClipSeconds: 5);
        var truncClip = clipStore.TryGetAudioClip("run:trunc-test", "unprocessed", 14, 100);
        Check(truncClip is not null && FlacCodec.DecodePcm16Mono(truncClip.Bytes).Length == 5 * AudioConstants.BytesPerSecond, "maxClipSeconds must truncate clips accurately");

        // Verify configurable maxClips pruning (save 12 clips with maxClips=10 -> retains 10)
        for (int i = 0; i < 12; i++)
            clipStore.Save($"run:cap-{i:D2}", rawSample, null, 14, maxClips: 10, maxClipSeconds: 32);
        var capMap = clipStore.HasClips(Enumerable.Range(0, 12).Select(i => $"run:cap-{i:D2}"), 14, 10);
        Check(capMap.Count == 10, $"Expected maxClips=10 to retain 10 clips, got {capMap.Count}");
        Check(clipStore.Delete(null) == 10 && clipStore.TryGetAudioClip("run:cap-11", "unprocessed", 14, 10) is null, "Full clip deletion failed");

        // Verify pure-C# FLAC codec across silence, speech-like, extreme alternating spikes, edge lengths, and corruption detection
        {
            var silence = MakeSilencePcm(1000);
            var silenceFlac = FlacCodec.EncodePcm16Mono(silence);
            Check(silenceFlac.Length < 256, $"Pure silence FLAC should use CONSTANT subframes (<256 bytes), got {silenceFlac.Length}");
            Check(FlacCodec.DecodePcm16Mono(silenceFlac).SequenceEqual(silence), "Silence FLAC round-trip failed");

            // Extreme alternating min/max short spikes (overflow + verbatim/5-bit Rice stress test)
            var spikes = new byte[4097 * 2];
            for (int i = 0; i < 4097; i++)
            {
                short v = (i % 2 == 0) ? short.MinValue : short.MaxValue;
                System.Buffers.Binary.BinaryPrimitives.WriteInt16LittleEndian(spikes.AsSpan(i * 2, 2), v);
            }
            var spikesFlac = FlacCodec.EncodePcm16Mono(spikes);
            Check(FlacCodec.DecodePcm16Mono(spikesFlac).SequenceEqual(spikes), "Extreme spike FLAC round-trip failed");

            // Speech-like composite signal across edge lengths
            var rng = new Random(42);
            foreach (int sampleCount in new[] { 1, 15, 16, 255, 256, 4095, 4096, 4097, 24000 })
            {
                var buf = new byte[sampleCount * 2];
                for (int i = 0; i < sampleCount; i++)
                {
                    double t = i / 16000.0;
                    double sig = 0.35 * Math.Sin(2 * Math.PI * 220 * t) + 0.2 * Math.Sin(2 * Math.PI * 660 * t) + 0.003 * (rng.NextDouble() * 2 - 1);
                    short s = (short)Math.Clamp(Math.Round(sig * 32767), short.MinValue, short.MaxValue);
                    System.Buffers.Binary.BinaryPrimitives.WriteInt16LittleEndian(buf.AsSpan(i * 2, 2), s);
                }
                var flac = FlacCodec.EncodePcm16Mono(buf);
                var decoded = FlacCodec.DecodePcm16Mono(flac);
                Check(decoded.SequenceEqual(buf), $"FLAC round-trip failed for sampleCount={sampleCount}");
                if (sampleCount >= 16000)
                    Check(flac.Length < buf.Length * 0.65, $"Expected strong FLAC compression on speech-like signal ({flac.Length} vs {buf.Length})");
            }

            // Tampered FLAC byte must fail CRC/MD5 verification
            var tampered = (byte[])silenceFlac.Clone();
            tampered[^1] ^= 0xFF;
            bool caughtCorrupt = false;
            try { _ = FlacCodec.DecodePcm16Mono(tampered); }
            catch (InvalidDataException) { caughtCorrupt = true; }
            Check(caughtCorrupt, "Tampered FLAC stream must fail CRC/MD5 verification");
        }

        // 9b. AudioPipelineCoordinator clip capture gated independently by AudioClipRetentionEnabled (not HistoryContentEnabled).
        {
            var pcmClip = Concat(MakeTonePcm(1500, 0.4f, 300), MakeSilencePcm(450));
            AudioTelemetryRecord? capturedOff = null;
            AudioTelemetryRecord? capturedOn = null;
            using (var coordOff = new AudioPipelineCoordinator(
                modelMgr,
                new FakeUpstreamStt("hello"),
                new FakeVoxLockClient(markerByte: 0x33),
                _ => new VoxLockEligibility(true, null, "http://127.0.0.1:11435", "tok", 6144),
                NullLogger.Instance,
                telemetrySink: r => capturedOff = r,
                vadEngineFactory: () => new EnergyVadEngine(),
                smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]),
                speakerEngineFactory: () => new FrequencySpeakerEngine()))
            {
                await coordOff.ProcessAudioStreamAsync(new MemoryStream(pcmClip), new AudioStreamRequest("en", 16000, satHash, null, "run-off", null, "s-off"), DefaultAudioSettings() with { AudioGpuTseEnabled = true, HistoryContentEnabled = true, AudioClipRetentionEnabled = false }, CancellationToken.None);
            }
            Check(capturedOff is not null && capturedOff.UnprocessedPcm is null && capturedOff.ProcessedPcm is null, "Audio clips must NOT be captured when AudioClipRetentionEnabled is false (even if HistoryContentEnabled is true)");

            using (var coordOn = new AudioPipelineCoordinator(
                modelMgr,
                new FakeUpstreamStt("hello"),
                new FakeVoxLockClient(markerByte: 0x33),
                _ => new VoxLockEligibility(true, null, "http://127.0.0.1:11435", "tok", 6144),
                NullLogger.Instance,
                telemetrySink: r => capturedOn = r,
                vadEngineFactory: () => new EnergyVadEngine(),
                smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]),
                speakerEngineFactory: () => new FrequencySpeakerEngine()))
            {
                await coordOn.ProcessAudioStreamAsync(new MemoryStream(pcmClip), new AudioStreamRequest("en", 16000, satHash, null, "run-on", null, "s-on"), DefaultAudioSettings() with { AudioGpuTseEnabled = true, HistoryContentEnabled = false, AudioClipRetentionEnabled = true }, CancellationToken.None);
            }
            Check(capturedOn is not null && capturedOn.UnprocessedPcm is { Length: > 0 } && capturedOn.ProcessedPcm is { Length: > 0 }, "Both unprocessed and Stage 4 processed clips must be captured when AudioClipRetentionEnabled is true");
            Check(capturedOn!.UnprocessedPcm!.Length == capturedOn.ProcessedPcm!.Length, "Unprocessed and Stage 4 processed clips should align in length");
            Check(!capturedOn.UnprocessedPcm.SequenceEqual(capturedOn.ProcessedPcm), "Processed clip must reflect Stage 4 mutation while unprocessed retains original PCM");
        }

        // 9c. LogRingBuffer accepts audio_tse source from Windows agent.
        {
            var ring = new LogRingBuffer(100);
            int accepted = ring.IngestAgentBatch(new AgentLogBatchRequest([
                new AgentLogEntryInput("audio_tse", DateTimeOffset.UtcNow, "info", null, "AudioTse model loaded via provider=DirectML")
            ]), out var err);
            Check(accepted == 1 && err is null, $"LogRingBuffer must accept audio_tse source (accepted={accepted}, err={err})");
            var q = ring.Query(sourcesCsv: "audio_tse");
            Check(q.Entries.Length == 1 && q.Entries[0].Source == "audio_tse", "LogRingBuffer must query audio_tse logs");
        }

        RuntimeSettings.Validate(DefaultAudioSettings());
        RuntimeSettings.Validate(DefaultAudioSettings() with { AudioUpstreamSttEndpoint = "" });
        foreach (var bad in new[]
        {
            DefaultAudioSettings() with { AudioMaxListenSeconds = 2 },
            DefaultAudioSettings() with { AudioSileroThresholdPercent = 99 },
            DefaultAudioSettings() with { AudioSmartTurnTimeoutMs = 10 },
            DefaultAudioSettings() with { AudioGpuTseMinFreeVramMiB = 128 },
            DefaultAudioSettings() with { AudioSpeakerAnchorMode = "invalid" },
            DefaultAudioSettings() with { AudioUpstreamSttEndpoint = "http://not-tcp:10300" },
            DefaultAudioSettings() with { AudioClipRetentionDays = 0 },
            DefaultAudioSettings() with { AudioClipMaxCount = 5 },
            DefaultAudioSettings() with { AudioClipMaxSeconds = 2 },
            DefaultAudioSettings() with { AudioClipMaxSeconds = 180 }
        })
        {
            bool threw = false;
            try { RuntimeSettings.Validate(bad); }
            catch (SettingsException) { threw = true; }
            Check(threw, "Invalid audio RuntimeSettings must fail validation");
        }
    }

    // 13. DownloadWindowsTseModelAsync updates cached AgentAudioTseReport ModelReady flag.
    {
        var fakeTse = new FakeVoxLockClient();
        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("ok"),
            fakeTse,
            _ => new VoxLockEligibility(false, "tse_model_missing", null, null, null),
            NullLogger.Instance);
        coord.ReportAgentTseStatus(new AgentAudioTseReport(true, 11435, ModelReady: false, SidecarRunning: false, FreeVramMiB: 8192), "http://10.0.0.5:11435");
        var before = coord.AgentTseState();
        Check(before.Online && before.Report is { ModelReady: false }, "Initial agent TSE report should have ModelReady=false");
        var dl = await coord.DownloadWindowsTseModelAsync(null, "tok", CancellationToken.None);
        Check(dl is { Ready: true, Verified: true } && fakeTse.DownloadCalls == 1, "DownloadWindowsTseModelAsync should invoke client and succeed");
        var after = coord.AgentTseState();
        Check(after.Report is { ModelReady: true, Provider: "DirectML" }, "Agent TSE report should flip to ModelReady=true after download");
    }

    // 14. Stage 4 VoxLock TSE holds managed GPU work lease (preventing false Desktop Protection triggers),
    //     passes agent bearer token on desktop_protected unload, and circuit-breaks after 2 consecutive timeouts.
    {
        int gpuLeasesEntered = 0;
        int gpuLeasesActive = 0;
        IDisposable EnterGpuLease()
        {
            gpuLeasesEntered++;
            gpuLeasesActive++;
            return new CallbackDisposable(() => gpuLeasesActive--);
        }

        var fakeTse = new FakeVoxLockClient(markerByte: 0x5A);
        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("hello"),
            fakeTse,
            _ => new VoxLockEligibility(true, null, "http://10.0.0.5:11435", "secret-agent-tok", 4096),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            enterGpuWork: EnterGpuLease,
            agentBearerTokenProvider: () => "secret-agent-tok");

        coord.ReportAgentTseStatus(new AgentAudioTseReport(true, 11435, ModelReady: true, SidecarRunning: true, FreeVramMiB: 4096), "http://10.0.0.5:11435");
        _ = await coord.DownloadWindowsTseModelAsync(null, "secret-agent-tok", CancellationToken.None);
        Check(gpuLeasesEntered == 1 && gpuLeasesActive == 0, "DownloadWindowsTseModelAsync must enter and release GPU work lease");

        var cfg = DefaultAudioSettings() with
        {
            AudioSpeakerGateEnabled = false,
            AudioSmartTurnEnabled = false,
            AudioGpuTseEnabled = true,
            AudioSpeakerGateAnchorMs = 200
        };
        var pcm = Concat(MakeTonePcm(1200, 0.45f, 350.0), MakeSilencePcm(700));
        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("en", 16000, null, "assist_satellite.office", null, "run-lease"),
            cfg,
            CancellationToken.None);
        Check(res.GpuTseUsed && gpuLeasesEntered > 1 && gpuLeasesActive == 0,
            $"Stage 4 turn must enter and release GPU work leases (entered={gpuLeasesEntered}, active={gpuLeasesActive})");

        // Unload during desktop_protected (when eligibility returns BearerToken=null) must still authenticate via agentBearerTokenProvider.
        var unloadTse = new FakeVoxLockClient();
        using var protCoord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("ok"),
            unloadTse,
            _ => new VoxLockEligibility(false, "desktop_protected", null, null, null),
            NullLogger.Instance,
            agentBearerTokenProvider: () => "fallback-agent-token");
        protCoord.ReportAgentTseStatus(new AgentAudioTseReport(true, 11435, ModelReady: true, SidecarRunning: true, FreeVramMiB: 4096), "http://10.0.0.5:11435");
        await protCoord.NotifyModelLoadStartingAsync(cfg, "desktop_protection_external_busy", CancellationToken.None);
        Check(unloadTse.UnloadCalls == 1 && unloadTse.LastUnloadBearerToken == "fallback-agent-token",
            $"Unload must pass fallback agent bearer token even when desktop_protected (got calls={unloadTse.UnloadCalls}, token={unloadTse.LastUnloadBearerToken})");
        Check(protCoord.AgentTseState().Report is { SidecarRunning: false },
            "Cached agent TSE report should clear SidecarRunning after unload");

        // Circuit breaker: 2 consecutive chunk timeouts disable Stage 4 for the rest of the turn instead of hammering the sidecar.
        var slowTse = new FakeVoxLockClient(delayMs: 200, chunkOnlyDelay: true);
        using var cbCoord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("fallback"),
            slowTse,
            _ => new VoxLockEligibility(true, null, "http://10.0.0.5:11435", "tok", 4096),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine());
        var cbCfg = cfg with { AudioGpuTseTimeoutMs = 40 };
        var longPcm = Concat(MakeTonePcm(2200, 0.45f, 350.0), MakeSilencePcm(700));
        var cbRes = await cbCoord.ProcessAudioStreamAsync(
            new MemoryStream(longPcm),
            new AudioStreamRequest("en", 16000, null, "assist_satellite.office", null, "run-cb"),
            cbCfg,
            CancellationToken.None);
        Check(!cbRes.GpuTseUsed && slowTse.ChunkCalls == 2,
            $"Stage 4 circuit breaker must stop calling /tse/chunk after 2 consecutive timeouts (got ChunkCalls={slowTse.ChunkCalls})");
    }

    // 15. SpeakerGateStage pause/noise resilience:
    //     - Inter-word pauses with background noise must NOT contaminate the 1s speaker window or inflate stepMs
    //       into a single-strike false speaker_change cutoff.
    //     - A single noisy mismatch check followed by recovery must NOT fire speaker_change.
    {
        var spEngine = new FrequencySpeakerEngine();
        var stage = new SpeakerGateStage(spEngine, thresholdPercent: 55, anchorMs: 800, mismatchMs: 600, timeoutMs: 150, anchorMode: "onset_only");
        stage.NoteSpeechStarted(0);
        var all = new List<float>();

        void Feed(double ms, float amp, double freqHz, bool inSpeech)
        {
            var chunk = AudioDsp.Pcm16ToFloat32Array(MakeTonePcm(ms, amp, freqHz));
            all.AddRange(chunk);
            stage.ObserveAudio(chunk, inSpeech);
        }

        // 900ms Speaker A (builds 800ms anchor)
        Feed(900, 0.45f, 300.0, inSpeech: true);
        var dAnchor = await stage.EvaluateAsync(all.ToArray(), currentlyInSpeech: true, CancellationToken.None);
        Check(dAnchor.Checked && !dAnchor.SpeakerChangeDetected && stage.HasAnchor, "Anchor should build on 900ms active speech");

        // 400ms inter-word pause containing high-frequency background noise (not VAD-active!)
        Feed(400, 0.10f, 2200.0, inSpeech: false);
        var dPause = await stage.EvaluateAsync(all.ToArray(), currentlyInSpeech: false, CancellationToken.None);
        Check(!dPause.SpeakerChangeDetected, "Pause must never trigger speaker_change");

        // Resume Speaker A for 600ms -> window must contain only active speech (Speaker A), NOT the 400ms noise pause!
        Feed(600, 0.45f, 300.0, inSpeech: true);
        var dResume = await stage.EvaluateAsync(all.ToArray(), currentlyInSpeech: true, CancellationToken.None);
        Check(dResume.Checked && !dResume.SpeakerChangeDetected,
            $"Resuming same speaker after noisy pause must NOT clip early (sim={dResume.Similarity})");

        // Single brief 600ms high-freq burst (1 mismatch check only) followed by Speaker A recovery must NOT fire speaker_change.
        Feed(600, 0.45f, 2200.0, inSpeech: true);
        var dBurst = await stage.EvaluateAsync(all.ToArray(), currentlyInSpeech: true, CancellationToken.None);
        Check(!dBurst.SpeakerChangeDetected, "Single mismatch check must NOT fire speaker_change when mismatchMs=600");

        Feed(800, 0.45f, 300.0, inSpeech: true);
        var dRecover = await stage.EvaluateAsync(all.ToArray(), currentlyInSpeech: true, CancellationToken.None);
        Check(!dRecover.SpeakerChangeDetected, "Speaker A recovery after single noisy window must reset mismatch");
    }

    // 16. Stage 4 anchor must be collected strictly from VAD-active speech frames (never pre-speech silence/noise).
    {
        byte[]? capturedAnchor = null;
        var anchorTse = new FakeVoxLockClient(markerByte: 0x33, onStartSession: a => capturedAnchor = a.ToArray());
        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("ok"),
            anchorTse,
            _ => new VoxLockEligibility(true, null, "http://10.0.0.5:11435", "tok", 4096),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine());

        var cfg = DefaultAudioSettings() with
        {
            AudioSpeakerGateEnabled = false,
            AudioSmartTurnEnabled = false,
            AudioGpuTseEnabled = true,
            AudioSpeakerGateAnchorMs = 400
        };
        // 1000ms of pre-speech quiet noise (below VAD threshold 0.05) followed by 1000ms of loud speech + 600ms silence.
        var pcm = Concat(MakeTonePcm(1000, 0.01f, 2000.0), MakeTonePcm(1000, 0.45f, 350.0), MakeSilencePcm(600));
        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, null, "assist_satellite.office", null, "run-anchor"),
            cfg,
            CancellationToken.None);
        Check(res.GpuTseUsed && capturedAnchor is not null && capturedAnchor.Length >= 400 * AudioConstants.BytesPerSecond / 1000,
            "Stage 4 should start session after collecting anchor_ms of active speech");
        float anchorRms = AudioDsp.ComputeRms(AudioDsp.Pcm16ToFloat32Array(capturedAnchor!));
        Check(anchorRms > 0.15f, $"Stage 4 anchor must contain active speech (RMS>0.15), not pre-speech silence (got RMS={anchorRms:F4})");
    }

    // 17. Desktop Smart Turn success + timeout fallback to Proxmox N100.
    {
        var pcm = Concat(MakeTonePcm(1000, 0.45f, 350.0), MakeSilencePcm(600));
        var n100SmartTurn = new QueueSmartTurnEngine([0.91f]);
        var desktopTse = new FakeDesktopAudioClient(smartTurnProb: 0.94f, smartTurnDelayMs: 10);

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("desktop smart turn ok"),
            desktopTse,
            _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => n100SmartTurn,
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        coord.ReportAgentTseStatus(
            new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: true, WhisperReady: false),
            "http://10.0.20.12:11435");

        var cfg = DefaultAudioSettings() with
        {
            AudioGpuTseEnabled = true,
            AudioSmartTurnEnabled = true,
            AudioSmartTurnDesktopEnabled = true,
            AudioDesktopSttEnabled = false,
            AudioSmartTurnTimeoutMs = 150
        };
        var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, "assist_satellite.living_room", null, "run-dst-1", null), cfg, CancellationToken.None);
        Check(res.EndpointReason == EndpointReasons.SmartTurn, $"Expected smart_turn, got {res.EndpointReason}");
        Check(res.SmartTurnBackend == "desktop_cpu", $"Expected SmartTurnBackend=desktop_cpu, got {res.SmartTurnBackend}");
        Check(desktopTse.SmartTurnCalls == 1 && n100SmartTurn.Calls == 0, $"Desktop Smart Turn should handle pause without calling N100 (desktop={desktopTse.SmartTurnCalls}, n100={n100SmartTurn.Calls})");
        Check(coord.Status(cfg).LastSmartTurnBackend == "desktop_cpu", "Status must expose LastSmartTurnBackend=desktop_cpu");

        // Now force Desktop Smart Turn timeout -> must seamlessly fall back to Proxmox N100 Smart Turn!
        var slowDesktop = new FakeDesktopAudioClient(smartTurnProb: 0.94f, smartTurnDelayMs: 300);
        var fallbackN100 = new QueueSmartTurnEngine([0.88f]);
        using var coordFb = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("n100 smart turn fallback"),
            slowDesktop,
            _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => fallbackN100,
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        coordFb.ReportAgentTseStatus(
            new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: true, WhisperReady: false),
            "http://10.0.20.12:11435");

        var resFb = await coordFb.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, null, null), cfg with { AudioSmartTurnTimeoutMs = 40 }, CancellationToken.None);
        Check(resFb.EndpointReason == EndpointReasons.SmartTurn, $"Fallback N100 Smart Turn should complete turn, got {resFb.EndpointReason}");
        Check(res.LastSpeechOffsetMs is >= 960 and <= 1056, $"Incorrect last voiced frame: {res.LastSpeechOffsetMs}");
        Check(resFb.Pauses?.DesktopMisses == 1 && resFb.SmartTurnMs >= 15, "Desktop miss time not tracked");
        using var slowBoth = new AudioPipelineCoordinator(modelMgr, new FakeUpstreamStt("backup"), slowDesktop,
            _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144), NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(), smartTurnEngineFactory: () => new SlowSmartTurnEngine(800));
        slowBoth.ReportAgentTseStatus(
            new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: true),
            "http://10.0.20.12:11435");
        var timeout = await slowBoth.ProcessAudioStreamAsync(new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, null, null, null, null), cfg with { AudioSmartTurnTimeoutMs = 200 }, default);
        Check(timeout.Pauses is { DesktopMisses: 1, Timeouts: 1 } && timeout.SmartTurnMs is >= 175 and < 350,
            $"Both attempts must share one deadline, got {timeout.SmartTurnMs}ms");
        Check(resFb.SmartTurnBackend == "proxmox_n100" && fallbackN100.Calls == 1,
            $"Timed out Desktop Smart Turn must fall back to proxmox_n100 (backend={resFb.SmartTurnBackend}, n100Calls={fallbackN100.Calls})");

        // Verify Smart Turn cold-start timeout boost applies for the first N turns and then reverts.
        var coldDesktop = new FakeDesktopAudioClient(smartTurnProb: 0.91f, smartTurnDelayMs: 95);
        using var coordCold = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("cold boost test"),
            coldDesktop,
            _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new SlowSmartTurnEngine(800),
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        coordCold.ReportAgentTseStatus(
            new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: true, WhisperReady: false),
            "http://10.0.20.12:11435");
        var coldCfg = cfg with { AudioSmartTurnTimeoutMs = 80, AudioSmartTurnColdBoostMs = 80, AudioSmartTurnColdBoostTurns = 2 };
        var cold1 = await coordCold.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, "cold-1", null), coldCfg, CancellationToken.None);
        var cold2 = await coordCold.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, "cold-2", null), coldCfg, CancellationToken.None);
        var cold3 = await coordCold.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, "cold-3", null), coldCfg, CancellationToken.None);
        Check(cold1.EndpointReason == EndpointReasons.SmartTurn && cold1.SmartTurnBackend == "desktop_cpu", $"Cold turn 1 should succeed with boost, got {cold1.EndpointReason}/{cold1.SmartTurnBackend}");
        Check(cold2.EndpointReason == EndpointReasons.SmartTurn && cold2.SmartTurnBackend == "desktop_cpu", $"Cold turn 2 should succeed with boost, got {cold2.EndpointReason}/{cold2.SmartTurnBackend}");
        Check(cold3.Pauses is { DesktopMisses: 1 }, $"Warm turn 3 should revert to base timeout and miss desktop, got {cold3.Pauses}");
    }

    // 18. Parallel desktop-preferred Whisper STT race:
    //     18a. Desktop GPU wins fast (cancels slower N100 without waiting!).
    //     18b. AudioDesktopSttGpuEnabled=false sends mode=cpu_only -> Desktop CPU wins.
    //     18c. N100 finishes first while Desktop is stalled -> N100 wins after the grace period.
    //     18d. Desktop errors immediately -> already-running N100 returns seamlessly with desktop_gpu_fallback_n100.
    {
        var pcm = Concat(MakeTonePcm(1200, 0.45f, 350.0), MakeSilencePcm(600));

        // 18a. Desktop GPU wins fast (~20ms) while N100 would take 2000ms.
        {
            int gpuLeaseCount = 0;
            var desktop = new FakeDesktopAudioClient(sttText: "schalte das licht an", sttBackend: "desktop_gpu", sttDelayMs: 20);
            var slowN100 = new DelayableUpstreamStt("slow n100 text", finishDelayMs: 2000);
            using var coord = new AudioPipelineCoordinator(
                modelMgr,
                slowN100,
                desktop,
                _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
                NullLogger.Instance,
                vadEngineFactory: () => new EnergyVadEngine(),
                smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]),
                enterGpuWork: () => { gpuLeaseCount++; return new CallbackDisposable(() => { }); });
            coord.ReportAgentTseStatus(
                new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: true, WhisperReady: true, WhisperModel: "large-v3-turbo-q5_0"),
                "http://10.0.20.12:11435");

            var cfg = DefaultAudioSettings() with
            {
                AudioGpuTseEnabled = true,
                AudioDesktopSttEnabled = true,
                AudioDesktopSttGpuEnabled = true,
                AudioDesktopSttTimeoutMs = 2000
            };
            var sw = System.Diagnostics.Stopwatch.StartNew();
            var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, null, null), cfg, CancellationToken.None);
            sw.Stop();
            Check(res.Text == "schalte das licht an" && res.SttBackend == "desktop_gpu", $"Expected Desktop GPU win, got text='{res.Text}' backend='{res.SttBackend}'");
            Check(desktop.LastSttMode == "gpu_then_cpu", $"Expected X-Stt-Mode=gpu_then_cpu, got {desktop.LastSttMode}");
            Check(sw.ElapsedMilliseconds < 1000, $"Desktop GPU win must NOT wait for 2000ms N100 leg (elapsed={sw.ElapsedMilliseconds}ms)");
            Check(gpuLeaseCount > 0, "Desktop GPU Whisper must hold gpuWork lease");
            foreach (bool stallOpen in new[] { true, false })
            {
                slowN100.OpenDelayMs = stallOpen ? 2000 : 0;
                slowN100.SendDelayMs = stallOpen ? 0 : 2000;
                using var limit = new CancellationTokenSource(1000);
                var fast = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm),
                    new AudioStreamRequest("de", 16000, null, null, null, null), cfg, limit.Token);
                Check(fast.SttBackend == "desktop_gpu", "Wyoming open/send stalled desktop");
            }
            Check(coord.Status(cfg).DesktopSttReady && coord.Status(cfg).LastSttBackend == "desktop_gpu", "Status snapshot must reflect DesktopSttReady & LastSttBackend");
        }

        // 18b. GPU switch OFF -> mode=cpu_only -> Desktop CPU wins.
        {
            var desktop = new FakeDesktopAudioClient(sttText: "wie spät ist es", sttBackend: "desktop_cpu", sttDelayMs: 80);
            var fastN100 = new DelayableUpstreamStt("World Sunday", finishDelayMs: 0);
            using var coord = new AudioPipelineCoordinator(
                modelMgr,
                fastN100,
                desktop,
                _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
                NullLogger.Instance,
                vadEngineFactory: () => new EnergyVadEngine(),
                smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]));
            coord.ReportAgentTseStatus(
                new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: true, WhisperReady: true, WhisperModel: "large-v3-turbo-q5_0"),
                "http://10.0.20.12:11435");

            var cfg = DefaultAudioSettings() with
            {
                AudioGpuTseEnabled = true,
                AudioDesktopSttEnabled = true,
                AudioDesktopSttGpuEnabled = false,
                AudioDesktopSttTimeoutMs = 2000
            };
            var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, null, null), cfg, CancellationToken.None);
            Check(res.Text == "wie spät ist es" && res.SttBackend == "desktop_cpu", $"Expected Desktop CPU win, got '{res.Text}' / '{res.SttBackend}'");
            Check(res.Selection is { DesktopReady: true, DesktopAttempted: true, DesktopElapsedMs: > 0,
                Reason: "desktop_within_grace", GraceMs: 500, WyomingElapsedMs: >= 0, BackupHeldMs: > 0 }, "Desktop CPU should supersede a faster N100 within grace");
            var first = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, null, null),
                cfg with { AudioDesktopSttGraceMs = 0 }, CancellationToken.None);
            Check(first.Text == "World Sunday" && first.Selection?.Reason == "n100_first", "Zero grace should restore first valid result");
            Check(desktop.LastSttMode == "cpu_only", $"Expected mode=cpu_only when GPU switch is off, got {desktop.LastSttMode}");
        }

        // 18c. N100 finishes first (~20ms) while Desktop stalls (3000ms) -> N100 wins after the grace period.
        {
            var stalledDesktop = new FakeDesktopAudioClient(sttText: "too late", sttBackend: "desktop_gpu", sttDelayMs: 3000);
            var fastN100 = new DelayableUpstreamStt("n100 fast win", finishDelayMs: 20);
            using var coord = new AudioPipelineCoordinator(
                modelMgr,
                fastN100,
                stalledDesktop,
                _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
                NullLogger.Instance,
                vadEngineFactory: () => new EnergyVadEngine(),
                smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]));
            coord.ReportAgentTseStatus(
                new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: false, WhisperReady: true, WhisperModel: "large-v3-turbo-q5_0"),
                "http://10.0.20.12:11435");

            var cfg = DefaultAudioSettings() with
            {
                AudioGpuTseEnabled = false,
                AudioDesktopSttEnabled = true,
                AudioDesktopSttGpuEnabled = true,
                AudioDesktopSttTimeoutMs = 4000
            };
            var sw = System.Diagnostics.Stopwatch.StartNew();
            var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, null, null), cfg, CancellationToken.None);
            sw.Stop();
            Check(res.Text == "n100 fast win" && res.SttBackend == "proxmox_n100", $"Expected N100 win after grace, got '{res.Text}' / '{res.SttBackend}'");
            Check(res.Selection is { Reason: "desktop_grace_expired", DesktopElapsedMs: >= 490 },
                "Grace expiry should report how long the desktop request ran");
            Check(sw.ElapsedMilliseconds < 1000, $"N100 win must NOT wait for 4000ms Desktop timeout (elapsed={sw.ElapsedMilliseconds}ms)");
        }

        // 18d. Desktop returns error immediately -> seamlessly returns already-running N100 result!
        {
            var failingDesktop = new FakeDesktopAudioClient(sttText: "", sttBackend: "desktop_error", sttDelayMs: 5, sttError: "http_503");
            var n100 = new DelayableUpstreamStt("n100 seamless fallback", finishDelayMs: 40) { OpenDelayMs = 20 };
            using var coord = new AudioPipelineCoordinator(
                modelMgr,
                n100,
                failingDesktop,
                _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
                NullLogger.Instance,
                vadEngineFactory: () => new EnergyVadEngine(),
                smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]));
            coord.ReportAgentTseStatus(
                new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: false, WhisperReady: true, WhisperModel: "large-v3-turbo-q5_0"),
                "http://10.0.20.12:11435");

            var cfg = DefaultAudioSettings() with
            {
                AudioGpuTseEnabled = true,
                AudioDesktopSttEnabled = true,
                AudioDesktopSttGpuEnabled = true,
                AudioDesktopSttTimeoutMs = 2000
            };
            var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, null, null), cfg, CancellationToken.None);
            Check(res.Selection is { Reason: "desktop_error", WyomingElapsedMs: >= 35, BackupHeldMs: null },
                "Desktop errors should be distinguishable from grace expiry");
            Check(n100.Received.Length == res.AudioBytesSentToStt &&
                n100.Received.ToArray().SequenceEqual(pcm.Take((int)res.AudioBytesSentToStt)),
                "Queued backup must receive all PCM in order after slow connect");
            Check(res.Text == "n100 seamless fallback" && res.SttBackend == "desktop_gpu_fallback_n100",
                $"Desktop failure must fall back seamlessly to parallel N100 (got text='{res.Text}', backend='{res.SttBackend}')");
        }
    }

    // An empty backup cannot win even after grace. Smart Turn readiness alone cannot enable Whisper.
    foreach (bool ready in new[] { true, false })
    {
        var pcm = Concat(MakeTonePcm(1200, 0.45f, 350.0), MakeSilencePcm(600));
        var desktop = new FakeDesktopAudioClient(sttText: "Wohnzimmer", sttBackend: "desktop_gpu", sttDelayMs: 60);
        using var coord = new AudioPipelineCoordinator(modelMgr,
            new DelayableUpstreamStt(ready ? " " : "backup", 0), desktop,
            _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
            NullLogger.Instance, vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]));
        coord.ReportAgentTseStatus(new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU",
            "10.0.20.12", SmartTurnReady: true, WhisperReady: ready), "http://10.0.20.12:11435");
        var cfg = DefaultAudioSettings() with { AudioDesktopSttEnabled = true, AudioDesktopSttGraceMs = 10 };
        var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, null, null), cfg, CancellationToken.None);
        if (ready)
            Check(res.Text == "Wohnzimmer" && res.Selection?.Reason == "n100_unavailable", "Ignore blank backup");
        else
            Check(res.Text == "backup" && res.Selection is { DesktopReady: false, DesktopAttempted: false, Reason: "whisper_not_ready" },
                "Report unavailable desktop Whisper separately from Smart Turn");
    }

    // 19. Skipping redundant N100 Stage 3 WeSpeaker while Stage 4 (VoxLock) is active + UnloadDesktopWhisperGpu preserves sidecar.
    {
        var pcm = Concat(MakeTonePcm(900, 0.45f, 300.0), MakeTonePcm(1500, 0.45f, 300.0), MakeSilencePcm(600));
        var speaker = new FrequencySpeakerEngine();
        var desktop = new FakeDesktopAudioClient(sttText: "ok", sttBackend: "desktop_gpu", sttDelayMs: 5);
        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("ok"),
            desktop,
            _ => new VoxLockEligibility(true, null, "http://10.0.20.12:11435", "tok", 6144),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]),
            speakerEngineFactory: () => speaker);
        coord.ReportAgentTseStatus(
            new AgentAudioTseReport(true, 11435, true, true, 6144, "VoxLock-CPU", "10.0.20.12", SmartTurnReady: true, WhisperReady: true, WhisperModel: "large-v3-turbo-q5_0", WhisperGpuLoaded: true),
            "http://10.0.20.12:11435");

        var cfg = DefaultAudioSettings() with
        {
            AudioGpuTseEnabled = true,
            AudioSpeakerGateEnabled = true,
            AudioSpeakerGateAnchorMs = 800
        };
        var res = await coord.ProcessAudioStreamAsync(new MemoryStream(pcm), new AudioStreamRequest("de", 16000, null, null, null, null), cfg, CancellationToken.None);
        Check(res.GpuTseUsed && desktop.ChunkCalls >= 5, "Stage 4 should process chunks");
        // During onset (<=800ms) WeSpeaker may run at most once for anchor; during all 5+ Stage 4 chunks it must NOT run!
        Check(speaker.Calls <= 1, $"Redundant N100 WeSpeaker must be skipped while Stage 4 is active (got speaker.Calls={speaker.Calls})");

        // UnloadDesktopWhisperGpuAsync calls /stt/unload-gpu and keeps SidecarRunning=true while clearing WhisperGpuLoaded!
        await coord.UnloadDesktopWhisperGpuAsync(cfg, "ollama_model_load");
        Check(desktop.UnloadGpuCalls == 1 && desktop.UnloadCalls == 0, "UnloadDesktopWhisperGpuAsync must call /stt/unload-gpu without /tse/unload");
        var reportAfter = coord.AgentTseState().Report;
        Check(reportAfter is { SidecarRunning: true, WhisperGpuLoaded: false }, "SidecarRunning must remain true after GPU-only Whisper unload");
    }

    // 20. RuntimeSettings validation for new Desktop STT settings + VoiceRunTelemetryStore backend persistence.
    {
        bool badModelThrew = false;
        try { RuntimeSettings.Validate(DefaultAudioSettings() with { AudioDesktopSttModel = "unknown-model" }); }
        catch (SettingsException) { badModelThrew = true; }
        Check(badModelThrew, "Unknown AudioDesktopSttModel must fail validation");

        bool badTimeoutThrew = false;
        try { RuntimeSettings.Validate(DefaultAudioSettings() with { AudioDesktopSttTimeoutMs = 100 }); }
        catch (SettingsException) { badTimeoutThrew = true; }
        Check(badTimeoutThrew, "AudioDesktopSttTimeoutMs < 500 must fail validation");

        var dbPath2 = Path.Combine(tempDir, "voice-runs-backends.sqlite3");
        var store2 = new VoiceRunTelemetryStore(dbPath2, NullLogger.Instance);
        var rk = store2.RecordAudioTurn("sat123456789012345678901234567890", "run-be-1", EndpointReasons.SmartTurn, 1200, 310, 28.5, null, true, null, 145.2, 14, 5000, "sess-be", false, false, "desktop_gpu", "desktop_cpu", 0.9446, 2, selection: new(true, true, 145, "desktop_first", 500));
        var page2 = new[] { new HistoryRow(Guid.NewGuid(), DateTimeOffset.UtcNow, null, DateTimeOffset.UtcNow, "/api/chat", null, null, "voice", "voice", "interactive", true, "local", null, "gemma4:12b", "local", 0, 1, 1, 10, 10, 0, 1, 200, "completed", VoiceRunKey: rk, SatelliteKey: "sat123456789012345678901234567890") };
        store2.AttachPlayback(page2, 14, 5000);
        Check(page2[0].Playback?.AudioSttSelection?.Reason == "desktop_first", "History must retain STT selection");
        Check(page2[0].Playback?.AudioSttBackend == "desktop_gpu" && page2[0].Playback?.AudioSmartTurnBackend == "desktop_cpu",
            "VoiceRunTelemetryStore must persist and attach AudioSttBackend and AudioSmartTurnBackend");
        Check(page2[0].Playback?.AudioSmartTurnProbability is double sp && Math.Abs(sp - 0.9446) < 0.0001 && page2[0].Playback?.AudioSmartTurnEvaluations == 2,
            $"VoiceRunTelemetryStore must persist and attach SmartTurnProbability and SmartTurnEvaluations (got prob={page2[0].Playback?.AudioSmartTurnProbability}, evals={page2[0].Playback?.AudioSmartTurnEvaluations})");
        Check(new RuntimeSettings().AudioSmartTurnMaxWaitMs == 3000, "Default AudioSmartTurnMaxWaitMs must be 3000 ms");
        Check(new RuntimeSettings().AudioSmartTurnTrailingSilenceMs == 200, "Default AudioSmartTurnTrailingSilenceMs must be 200 ms");
        Check(new RuntimeSettings().AudioSmartTurnRecheckIntervalMs == 300, "Default AudioSmartTurnRecheckIntervalMs must be 300 ms");
    }

    // 21. SmartTurnMaxWait distinction + SmartTurnProbability/Evaluations reporting when hold cap expires.
    {
        var pcm = Concat(MakeTonePcm(800, 0.4f, 300), MakeSilencePcm(1200));
        var stt = new FakeUpstreamStt("kannst du bitte");
        var smartTurn = new QueueSmartTurnEngine([0.15f]);

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            stt,
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => smartTurn,
            speakerEngineFactory: () => new FrequencySpeakerEngine());

        var cfg = DefaultAudioSettings() with
        {
            AudioSileroMinSilenceMs = 300,
            AudioSmartTurnMaxWaitMs = 400,
            AudioSmartTurnRecheckIntervalMs = 0
        };
        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.living_room", "conv-mw", "run-mw", null),
            cfg,
            CancellationToken.None);

        Check(res.EndpointReason == EndpointReasons.SmartTurnMaxWait,
            $"Expected smart_turn_max_wait when continuation hold expires, got {res.EndpointReason}");
        Check(res.SmartTurnEvaluations == 1, $"Expected SmartTurnEvaluations=1, got {res.SmartTurnEvaluations}");
        Check(res.SmartTurnProbability is double prob && Math.Abs(prob - 0.15) < 0.001,
            $"Expected SmartTurnProbability≈0.15, got {res.SmartTurnProbability}");
    }

    // 22. Exact 400-point mixed-radix FFT accuracy vs direct DFT + Whisper Slaney log-Mel properties.
    {
        var rng = new Random(42);
        var x = new double[400];
        for (int n = 0; n < 400; n++)
        {
            x[n] = 0.6 * Math.Sin(2 * Math.PI * 440.0 * n / 16000.0)
                 + 0.3 * Math.Cos(2 * Math.PI * 1720.0 * n / 16000.0)
                 + (rng.NextDouble() - 0.5) * 0.2;
        }
        var fastPower = new double[201];
        var stageRe = new double[400];
        var stageIm = new double[400];
        AudioDsp.ComputePowerSpectrum400(x, fastPower, stageRe, stageIm);

        double maxErr = 0;
        for (int k = 0; k < 201; k++)
        {
            double re = 0, im = 0;
            for (int n = 0; n < 400; n++)
            {
                double a = -2.0 * Math.PI * k * n / 400.0;
                re += x[n] * Math.Cos(a);
                im += x[n] * Math.Sin(a);
            }
            double expected = re * re + im * im;
            maxErr = Math.Max(maxErr, Math.Abs(fastPower[k] - expected));
        }
        Check(maxErr < 1e-10, $"400-point mixed-radix FFT diverged from direct DFT (maxErr={maxErr:E3})");

        // Verify 8s right-aligned audio produces exact [80, 800] finite normalized Whisper log-Mel.
        var win = new float[AudioConstants.SmartTurnMaxWindowSamples];
        for (int i = 0; i < 16000; i++)
            win[win.Length - 16000 + i] = 0.35f * MathF.Sin(2f * MathF.PI * 300f * i / 16000f);
        var mel = AudioDsp.ComputeLogMelSpectrogram(win, nFft: 400, hopLength: 160, nMels: 80, sampleRate: 16000, fixedFrames: 800, whisperNormalization: true);
        Check(mel.Length == 80 * 800, $"Expected 64000 Whisper mel elements, got {mel.Length}");
        Check(mel.All(float.IsFinite), "Whisper log-Mel output must be finite");
        // Trailing active frame (799) must have higher energy than leading silent frame (0).
        double silentMean = Enumerable.Range(0, 80).Average(m => mel[m * 800 + 0]);
        double tailMean = Enumerable.Range(0, 80).Average(m => mel[m * 800 + 799]);
        Check(tailMean > silentMean + 0.1, $"Trailing speech frame must exceed silent left-pad frame (silent={silentMean:F3}, tail={tailMean:F3})");
    }

    // 23. Initial trailing-silence trim (Pipecat ~200ms) + periodic re-evaluation during hold window.
    {
        var pcm = Concat(MakeTonePcm(800, 0.4f, 400), MakeSilencePcm(1500));
        var stt = new FakeUpstreamStt("und welche lichter sind jetzt gerade an");
        var smartTurn = new QueueSmartTurnEngine([0.04f, 0.85f]);

        using var coord = new AudioPipelineCoordinator(
            modelMgr,
            stt,
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => smartTurn,
            speakerEngineFactory: () => new FrequencySpeakerEngine());

        var cfg = DefaultAudioSettings() with
        {
            AudioSileroMinSilenceMs = 350,
            AudioSmartTurnMaxWaitMs = 3000,
            AudioSmartTurnTrailingSilenceMs = 200,
            AudioSmartTurnRecheckIntervalMs = 300
        };
        var res = await coord.ProcessAudioStreamAsync(
            new MemoryStream(pcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.living_room", "conv-recheck", "run-recheck", null),
            cfg,
            CancellationToken.None);

        Check(res.EndpointReason == EndpointReasons.SmartTurn,
            $"Expected smart_turn after recheck recovered from initial dip, got {res.EndpointReason}");
        Check(res.Pauses is { Holds: 1, Resumes: 0 }, "A recheck without speech is not a resumed pause");
        Check(res.SmartTurnEvaluations == 2,
            $"Expected 2 Smart Turn evaluations (initial + recheck), got {res.SmartTurnEvaluations}");
        Check(res.SmartTurnProbability is double p2 && Math.Abs(p2 - 0.85) < 0.001,
            $"Expected final SmartTurnProbability≈0.85, got {res.SmartTurnProbability}");
        Check(res.EndpointLatencyMs < 1100,
            $"Expected early endpoint well before 3000ms max-wait, got {res.EndpointLatencyMs}ms");
        Check(smartTurn.SeenLengths.Count == 2 && smartTurn.SeenLengths[0] < smartTurn.SeenLengths[1],
            $"Expected Call #1 trimmed shorter than live Call #2 (got [{string.Join(",", smartTurn.SeenLengths)}])");
        // Call #1 should have trimmed ~150 ms+ (speech 800 ms + 200 ms trailing = 1000 ms = 16000 samples,
        // well below 800 + 350 = 1150 ms = 18400 samples).
        Check(smartTurn.SeenLengths[0] is >= 15000 and <= 16640,
            $"Expected Call #1 audio trimmed to ~200 ms trailing silence (~16000 samples), got {smartTurn.SeenLengths[0]}");
    }

    // 24. Silero min_speech_ms + min_speech_rms_dbfs gate blocks brief clicks & quiet room-hum hallucinations.
    {
        Check(new RuntimeSettings().AudioSileroMinSpeechMs == 160, "Default AudioSileroMinSpeechMs must be 160 ms");
        Check(new RuntimeSettings().AudioSileroMinSpeechRmsDbfs == -42, "Default AudioSileroMinSpeechRmsDbfs must be -42 dBFS");

        // 24a: 96 ms click + 600 ms silence -> below 160 ms min speech -> NEVER latches speech or calls Whisper!
        var clickPcm = Concat(MakeTonePcm(96, 0.35f, 500), MakeSilencePcm(600));
        var sttClick = new FakeUpstreamStt("Vielen Dank.");
        using var coordClick = new AudioPipelineCoordinator(
            modelMgr,
            sttClick,
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.98f]),
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        var resClick = await coordClick.ProcessAudioStreamAsync(
            new MemoryStream(clickPcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.kitchen", "conv-click", "run-click", null),
            DefaultAudioSettings(),
            CancellationToken.None);
        Check(resClick.AudioBytesSentToStt == 0 && string.IsNullOrEmpty(resClick.Text),
            $"96ms click must be blocked by min_speech_ms=160 (got bytesOut={resClick.AudioBytesSentToStt}, text='{resClick.Text}')");

        // 24b: 500 ms very quiet room hum (-50 dBFS, amp=0.003) -> even if VAD prob=0.95, RMS < -42 dBFS blocks it!
        var humPcm = Concat(MakeTonePcm(500, 0.003f, 200), MakeSilencePcm(500));
        var sttHum = new FakeUpstreamStt("Ja.");
        using var coordHum = new AudioPipelineCoordinator(
            modelMgr,
            sttHum,
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new AlwaysSpeechVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.98f]),
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        var resHum = await coordHum.ProcessAudioStreamAsync(
            new MemoryStream(humPcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.kitchen", "conv-hum", "run-hum", null),
            DefaultAudioSettings(),
            CancellationToken.None);
        Check(resHum.AudioBytesSentToStt == 0 && string.IsNullOrEmpty(resHum.Text),
            $"-50 dBFS hum must be blocked by min_speech_rms_dbfs=-42 (got bytesOut={resHum.AudioBytesSentToStt}, text='{resHum.Text}')");
    }

    // 25. Silero onset dip tolerance, upstream_eof quiet-speech recovery, and early-blip Smart Turn guard.
    {
        // 25a: Single 32ms dip during onset (e.g. voiceless consonant) must NOT reset onset back to zero.
        var dipPcm = Concat(MakeTonePcm(96, 0.35f, 350), MakeSilencePcm(32), MakeTonePcm(256, 0.35f, 350), MakeSilencePcm(500));
        using var coordDip = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("mach den fernseher aus"),
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]),
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        var resDip = await coordDip.ProcessAudioStreamAsync(
            new MemoryStream(dipPcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.kitchen", "conv-dip", "run-dip", null),
            DefaultAudioSettings(),
            CancellationToken.None);
        Check(resDip.AudioBytesSentToStt > 0 && resDip.Text == "mach den fernseher aus",
            $"Single 32ms onset dip must still latch speech (got bytesOut={resDip.AudioBytesSentToStt}, text='{resDip.Text}')");

        // 25b: Far-field / AEC-attenuated 2.9s utterance (-45 dBFS, just below -42 dBFS strict gate) must recover on upstream_eof.
        var quietFarFieldPcm = Concat(MakeSilencePcm(1200), MakeTonePcm(1200, 0.008f, 300), MakeSilencePcm(500));
        using var coordRecover = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("mach den fernseher aus"),
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new AlwaysSpeechVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]),
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        var resRecover = await coordRecover.ProcessAudioStreamAsync(
            new MemoryStream(quietFarFieldPcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.kitchen", "conv-rec", "run-rec", null),
            DefaultAudioSettings(),
            CancellationToken.None);
        Check(resRecover.EndpointReason == EndpointReasons.UpstreamEof && resRecover.AudioBytesSentToStt > 0 && resRecover.Text == "mach den fernseher aus",
            $"Sustained -45 dBFS speech must recover on upstream_eof (got reason={resRecover.EndpointReason}, bytesOut={resRecover.AudioBytesSentToStt}, text='{resRecover.Text}')");

        // 25c: Early 160ms blip followed by 600ms pause and then real command must NOT cut off before the command.
        var earlyBlipPcm = Concat(
            MakeTonePcm(160, 0.35f, 350),   // Brief initial blip ("und")
            MakeSilencePcm(600),            // Pause > 350ms before user actually starts speaking
            MakeTonePcm(800, 0.35f, 350),   // Actual spoken command
            MakeSilencePcm(500));           // End of utterance
        var blipSmartTurn = new QueueSmartTurnEngine([0.98f]);
        using var coordBlip = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("mach den fernseher aus"),
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => blipSmartTurn,
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        var resBlip = await coordBlip.ProcessAudioStreamAsync(
            new MemoryStream(earlyBlipPcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.kitchen", "conv-blip", "run-blip", null),
            DefaultAudioSettings(),
            CancellationToken.None);
        Check(resBlip.EndpointReason == EndpointReasons.SmartTurn && resBlip.AudioBytesReceived >= 1500 * AudioConstants.BytesPerSecond / 1000,
            $"Early 160ms blip must not terminate turn before real speech arrives (received={resBlip.AudioBytesReceived}, reason={resBlip.EndpointReason})");

        // 25d: Legitimate ultra-short 192ms answer ("Ja") followed by silence still completes via Smart Turn once TotalAudioMs >= 1500ms.
        var shortYesPcm = Concat(MakeTonePcm(192, 0.35f, 350), MakeSilencePcm(1600));
        using var coordYes = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt("Ja"),
            new FakeVoxLockClient(),
            _ => new VoxLockEligibility(false, "disabled", null, null, null),
            NullLogger.Instance,
            vadEngineFactory: () => new EnergyVadEngine(),
            smartTurnEngineFactory: () => new QueueSmartTurnEngine([0.95f]),
            speakerEngineFactory: () => new FrequencySpeakerEngine());
        var resYes = await coordYes.ProcessAudioStreamAsync(
            new MemoryStream(shortYesPcm),
            new AudioStreamRequest("de", 16000, "assist_satellite.kitchen", "conv-yes", "run-yes", null),
            DefaultAudioSettings(),
            CancellationToken.None);
        Check(resYes.EndpointReason == EndpointReasons.SmartTurn && resYes.Text == "Ja",
            $"Short 'Ja' answer must still complete cleanly via Smart Turn (got reason={resYes.EndpointReason}, text='{resYes.Text}')");
    }

    // 25. Parakeet thread resolution (0 = all available cores) & external STT turn telemetry (Home Assistant Link).
    {
        Check(ParakeetTdtOnnxEngine.ResolveThreadCount(0) == Math.Clamp(Environment.ProcessorCount, 1, 64),
            "Parakeet thread count 0 must resolve to all available CPU cores");
        Check(ParakeetTdtOnnxEngine.ResolveThreadCount(null) == Math.Clamp(Environment.ProcessorCount, 1, 64),
            "Parakeet null thread count must resolve to all available CPU cores");
        Check(ParakeetTdtOnnxEngine.ResolveThreadCount(3) == 3,
            "Explicit positive Parakeet thread count must be respected");
        Check(ParakeetTdtOnnxEngine.ResolveThreadCount(999) == 64,
            "Excessive Parakeet thread count must clamp to 64");

        var defaultSettings = DefaultAudioSettings();
        Check(defaultSettings.AudioLocalParakeetThreads == 0, "AudioLocalParakeetThreads must default to 0 (all cores)");
        RuntimeSettings.Validate(defaultSettings with { AudioLocalParakeetThreads = 4 });
        bool rejectedNeg = false;
        try { RuntimeSettings.Validate(defaultSettings with { AudioLocalParakeetThreads = -1 }); }
        catch (SettingsException) { rejectedNeg = true; }
        Check(rejectedNeg, "Negative AudioLocalParakeetThreads must be rejected");

        AudioTelemetryRecord? capturedExternal = null;
        using var extCoord = new AudioPipelineCoordinator(
            modelMgr,
            new FakeUpstreamStt(""),
            new FakeDesktopAudioClient(),
            _ => new VoxLockEligibility(false, "pc_asleep", null, null, null),
            NullLogger.Instance,
            telemetrySink: t => capturedExternal = t);
        extCoord.RecordExternalSttTurn(
            sttBackend: "home_assistant_link",
            endpointReason: "ha_cloud_fallback",
            listenMs: 1200,
            upstreamSttMs: 310,
            gpuTseSkipReason: "pc_asleep",
            satelliteEntity: "sat-key-1",
            voiceRunId: "run-cloud-1",
            voiceSessionId: "sess-cloud-1");
        Check(capturedExternal is { SttBackend: "home_assistant_link", EndpointReason: "ha_cloud_fallback", GpuTseSkipReason: "pc_asleep", UpstreamSttMs: 310, ListenMs: 1200 },
            $"External STT telemetry must record home_assistant_link fallback (got {capturedExternal})");
        var extStatus = extCoord.Status(defaultSettings);
        Check(extStatus.LastSttBackend == "home_assistant_link" && extStatus.LastEndpointReason == "ha_cloud_fallback",
            $"Status snapshot must reflect external STT backend (got {extStatus.LastSttBackend} / {extStatus.LastEndpointReason})");
    }

    Console.WriteLine("All 4-stage audio pipeline + Addendum 1 live Wyoming streaming, rolling tail, parallel VoxLock TSE, Desktop Smart Turn, parallel Whisper race, SHA-256, telemetry, and settings tests passed.");
}
finally
{
    try { Directory.Delete(tempDir, true); } catch { }
}

static class ByteArrayExtensions
{
    public static byte[] Tap(this byte[] arr, Action<byte[]> fn) { fn(arr); return arr; }
}

sealed class EnergyVadEngine : IVadInferenceEngine
{
    public bool IsAvailable => true;
    public float EvaluateFrame(ReadOnlySpan<float> frame512) => AudioDsp.ComputeRms(frame512) > 0.05f ? 0.95f : 0.02f;
    public void Reset() { }
    public void Dispose() { }
}

sealed class AlwaysSpeechVadEngine : IVadInferenceEngine
{
    public bool IsAvailable => true;
    public float EvaluateFrame(ReadOnlySpan<float> frame512) => 0.95f;
    public void Reset() { }
    public void Dispose() { }
}

sealed class QueueSmartTurnEngine(float[] probs) : ISmartTurnInferenceEngine
{
    private int idx;
    public int Calls => idx;
    public List<int> SeenLengths { get; } = [];
    public bool IsAvailable => true;
    public Task<float> PredictEndOfTurnAsync(ReadOnlyMemory<float> trailingAudio16k, CancellationToken ct)
    {
        SeenLengths.Add(trailingAudio16k.Length);
        float p = probs[Math.Min(idx, probs.Length - 1)];
        idx++;
        return Task.FromResult(p);
    }
}

sealed class SlowSmartTurnEngine(int delayMs) : ISmartTurnInferenceEngine
{
    public bool IsAvailable => true;
    public async Task<float> PredictEndOfTurnAsync(ReadOnlyMemory<float> trailingAudio16k, CancellationToken ct)
    {
        await Task.Delay(delayMs, ct);
        return 0.1f;
    }
}

sealed class FrequencySpeakerEngine : ISpeakerEmbeddingEngine
{
    public int Calls { get; private set; }
    public bool IsAvailable => true;

    public Task<float[]?> ExtractEmbeddingAsync(ReadOnlyMemory<float> audio16k, CancellationToken ct)
    {
        Calls++;
        var span = audio16k.Span;
        int crossings = 0;
        for (int i = 1; i < span.Length; i++)
            if ((span[i - 1] < 0 && span[i] >= 0) || (span[i - 1] >= 0 && span[i] < 0)) crossings++;
        double estHz = crossings * AudioConstants.SampleRate / (2.0 * Math.Max(1, span.Length));
        float[] emb = estHz < 900.0 ? [1f, 0f, 0f, 0f] : [0f, 1f, 0f, 0f];
        return Task.FromResult<float[]?>(emb);
    }
}

sealed class SlowSpeakerEngine(int delayMs) : ISpeakerEmbeddingEngine
{
    public bool IsAvailable => true;
    public async Task<float[]?> ExtractEmbeddingAsync(ReadOnlyMemory<float> audio16k, CancellationToken ct)
    {
        await Task.Delay(delayMs, ct);
        return [1f, 0f, 0f, 0f];
    }
}

sealed class FakeUpstreamStt(string transcript) : IUpstreamSttClient
{
    public int SessionsStarted { get; private set; }
    public int ChunkSendCalls { get; private set; }
    public byte[] LastReceivedPcm { get; private set; } = [];

    public Task<IUpstreamSttSession> StartSessionAsync(string? language, string wyomingEndpoint, TimeSpan timeout, CancellationToken ct)
    {
        SessionsStarted++;
        return Task.FromResult<IUpstreamSttSession>(new FakeSession(this, transcript));
    }

    public async Task<string> TranscribeAsync(ReadOnlyMemory<byte> pcm16Mono16k, string? language, string wyomingEndpoint, TimeSpan timeout, CancellationToken ct)
    {
        await using var s = await StartSessionAsync(language, wyomingEndpoint, timeout, ct);
        await s.SendChunkAsync(pcm16Mono16k, ct);
        return await s.FinishAsync(ct);
    }

    private sealed class FakeSession(FakeUpstreamStt owner, string transcript) : IUpstreamSttSession
    {
        private readonly MemoryStream buffer = new();

        public Task SendChunkAsync(ReadOnlyMemory<byte> pcm16Mono16k, CancellationToken ct)
        {
            owner.ChunkSendCalls++;
            buffer.Write(pcm16Mono16k.Span);
            return Task.CompletedTask;
        }

        public Task<string> FinishAsync(CancellationToken ct)
        {
            owner.LastReceivedPcm = buffer.ToArray();
            return Task.FromResult(transcript);
        }

        public ValueTask DisposeAsync()
        {
            buffer.Dispose();
            return ValueTask.CompletedTask;
        }
    }
}

sealed class CallbackDisposable(Action onDispose) : IDisposable
{
    public void Dispose() => onDispose();
}

sealed class FakeVoxLockClient(int delayMs = 0, byte? markerByte = null, bool chunkOnlyDelay = false, Action<ReadOnlyMemory<byte>>? onStartSession = null) : IDesktopAudioClient
{
    public int SessionCalls { get; private set; }
    public int ChunkCalls { get; private set; }
    public int UnloadCalls { get; private set; }
    public string? LastUnloadBearerToken { get; private set; }
    public int DownloadCalls { get; private set; }

    public async Task<string?> StartSessionAsync(string endpointUrl, string? bearerToken, ReadOnlyMemory<byte> anchorPcm16, float[]? anchorEmbedding, int minFreeVramMiB, TimeSpan timeout, CancellationToken ct)
    {
        SessionCalls++;
        onStartSession?.Invoke(anchorPcm16);
        if (delayMs > 0 && !chunkOnlyDelay)
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(timeout);
            try { await Task.Delay(delayMs, cts.Token); }
            catch (OperationCanceledException) { return null; }
        }
        return "tse-sess-1";
    }

    public async Task<(byte[]? CleanedPcm16, string? FailReason)> ProcessChunkAsync(string endpointUrl, string? bearerToken, string sessionId, ReadOnlyMemory<byte> mixedPcm16, int minFreeVramMiB, TimeSpan timeout, CancellationToken ct)
    {
        ChunkCalls++;
        if (delayMs > 0)
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(timeout);
            try { await Task.Delay(delayMs, cts.Token); }
            catch (OperationCanceledException) { return (null, "timeout"); }
        }
        var outBuf = mixedPcm16.ToArray();
        if (markerByte is byte m && outBuf.Length > 0) outBuf[0] = m;
        return (outBuf, null);
    }

    public Task UnloadAsync(string endpointUrl, string? bearerToken, TimeSpan timeout, CancellationToken ct)
    {
        UnloadCalls++;
        LastUnloadBearerToken = bearerToken;
        return Task.CompletedTask;
    }

    public Task<TseModelDownloadResult?> DownloadModelAsync(string endpointUrl, string? bearerToken, TimeSpan timeout, CancellationToken ct)
    {
        DownloadCalls++;
        return Task.FromResult<TseModelDownloadResult?>(new TseModelDownloadResult(true, true, 63113499, "caf517", null, true, "DirectML"));
    }
}

sealed class ScriptedDesktopAudioClient(Func<int, (byte[]? Cleaned, string? FailReason, int DelayMs)> handler) : IDesktopAudioClient
{
    public int ChunkCalls { get; private set; }

    public Task<string?> StartSessionAsync(string endpointUrl, string? bearerToken, ReadOnlyMemory<byte> anchorPcm16, float[]? anchorEmbedding, int minFreeVramMiB, TimeSpan timeout, CancellationToken ct)
        => Task.FromResult<string?>("scripted-tse-sess");

    public async Task<(byte[]? CleanedPcm16, string? FailReason)> ProcessChunkAsync(string endpointUrl, string? bearerToken, string sessionId, ReadOnlyMemory<byte> mixedPcm16, int minFreeVramMiB, TimeSpan timeout, CancellationToken ct)
    {
        int n = ++ChunkCalls;
        var (cleaned, fail, delay) = handler(n);
        if (delay > 0)
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(timeout);
            try { await Task.Delay(delay, cts.Token); }
            catch (OperationCanceledException) { return (null, "timeout"); }
        }
        return (cleaned, fail);
    }

    public Task UnloadAsync(string endpointUrl, string? bearerToken, TimeSpan timeout, CancellationToken ct)
        => Task.CompletedTask;
}

sealed class DelayableUpstreamStt(string transcript, int finishDelayMs) : IUpstreamSttClient
{
    public int OpenDelayMs, SendDelayMs;
    public MemoryStream Received = new();
    public async Task<IUpstreamSttSession> StartSessionAsync(string? language, string wyomingEndpoint, TimeSpan timeout, CancellationToken ct)
    {
        if (OpenDelayMs > 0) await Task.Delay(OpenDelayMs, ct);
        return new DelaySession(transcript, finishDelayMs, SendDelayMs, Received);
    }

    public async Task<string> TranscribeAsync(ReadOnlyMemory<byte> pcm16Mono16k, string? language, string wyomingEndpoint, TimeSpan timeout, CancellationToken ct)
    {
        await using var s = await StartSessionAsync(language, wyomingEndpoint, timeout, ct);
        await s.SendChunkAsync(pcm16Mono16k, ct);
        return await s.FinishAsync(ct);
    }

    private sealed class DelaySession(string transcript, int finishDelayMs, int sendDelayMs, MemoryStream received) : IUpstreamSttSession
    {
        public async Task SendChunkAsync(ReadOnlyMemory<byte> pcm16Mono16k, CancellationToken ct)
        {
            if (sendDelayMs > 0) await Task.Delay(sendDelayMs, ct);
            received.Write(pcm16Mono16k.Span);
        }
        public async Task<string> FinishAsync(CancellationToken ct)
        {
            if (finishDelayMs > 0) await Task.Delay(finishDelayMs, ct);
            return transcript;
        }
        public ValueTask DisposeAsync() => ValueTask.CompletedTask;
    }
}

sealed class FakeDesktopAudioClient(
    float smartTurnProb = 0.9f,
    int smartTurnDelayMs = 0,
    string sttText = "desktop transcript",
    string sttBackend = "desktop_gpu",
    int sttDelayMs = 0,
    string? sttError = null,
    int previewDelayMs = 0) : IDesktopAudioClient
{
    public int FirstBatch, Previews;
    public bool FinalReuse;
    public Guid? LastCompletedPreviewId;
    public Guid? LastFinalPreviewId;
    public int ChunkCalls { get; private set; }
    public int SmartTurnCalls { get; private set; }
    public int SttFinishCalls { get; private set; }
    public int UnloadCalls { get; private set; }
    public int UnloadGpuCalls { get; private set; }
    public string? LastSttMode { get; private set; }

    public Task<string?> StartSessionAsync(string endpointUrl, string? bearerToken, ReadOnlyMemory<byte> anchorPcm16, float[]? anchorEmbedding, int minFreeVramMiB, TimeSpan timeout, CancellationToken ct)
        => Task.FromResult<string?>("desktop-sess-1");

    public Task<(byte[]? CleanedPcm16, string? FailReason)> ProcessChunkAsync(string endpointUrl, string? bearerToken, string sessionId, ReadOnlyMemory<byte> mixedPcm16, int minFreeVramMiB, TimeSpan timeout, CancellationToken ct)
    {
        if (ChunkCalls++ == 0) FirstBatch = mixedPcm16.Length;
        return Task.FromResult<(byte[]?, string?)>((mixedPcm16.ToArray(), null));
    }

    public async Task<DesktopSmartTurnResponse?> EvaluateDesktopSmartTurnAsync(string endpointUrl, string? bearerToken, string? sessionId, ReadOnlyMemory<byte> trailingPcm16, TimeSpan timeout, CancellationToken ct)
    {
        SmartTurnCalls++;
        if (smartTurnDelayMs > 0)
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(timeout);
            try { await Task.Delay(smartTurnDelayMs, cts.Token); }
            catch (OperationCanceledException) { return null; }
        }
        return new DesktopSmartTurnResponse(smartTurnProb, smartTurnDelayMs, "desktop_cpu");
    }

    public async Task<DesktopSttResult?> FinishDesktopSttAsync(string endpointUrl, string? bearerToken, string? sessionId, ReadOnlyMemory<byte> fallbackPcm16, string? language, string mode, string model, int minFreeVramMiB, TimeSpan timeout, CancellationToken ct, EarlyDecode? early = null)
    {
        if (early?.Preview == true)
        {
            Previews++;
            if (previewDelayMs > 0) await Task.Delay(previewDelayMs, ct);
            LastCompletedPreviewId = early.Id;
            return new DesktopSttResult("never deliver partial text", "desktop_gpu", Math.Max(1, previewDelayMs));
        }
        FinalReuse = early?.Reuse == true;
        LastFinalPreviewId = early?.Id;
        SttFinishCalls++;
        LastSttMode = mode;
        if (sttDelayMs > 0)
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(timeout);
            try { await Task.Delay(sttDelayMs, cts.Token); }
            catch (OperationCanceledException) { return new DesktopSttResult("", "desktop_timeout", sttDelayMs, "timeout"); }
        }
        return new DesktopSttResult(sttText, sttBackend, sttDelayMs, sttError);
    }

    public Task UnloadDesktopWhisperGpuAsync(string endpointUrl, string? bearerToken, TimeSpan timeout, CancellationToken ct)
    {
        UnloadGpuCalls++;
        return Task.CompletedTask;
    }

    public Task UnloadAsync(string endpointUrl, string? bearerToken, TimeSpan timeout, CancellationToken ct)
    {
        UnloadCalls++;
        return Task.CompletedTask;
    }
}
