using System.Text.Json;
using LocalFirstAiGateway.Audio;
using Microsoft.Data.Sqlite;
using LocalFirstAiGateway.Routing;
using LocalFirstAiGateway.Scheduling;

namespace LocalFirstAiGateway.Statistics;

// Observed run signals only. A response or a return to idle does not prove audible speech.
public sealed record PlaybackDiagnostics(string Phase, string Quality, string? ArbitrationOutcome,
    string? Reason, string? ErrorStage, bool RespondingObserved, bool TtsObserved, bool FirstAudioObserved,
    bool PlaybackStartObserved, bool PlaybackFinishObserved, double? TtsToFirstAudioMs,
    double? FirstAudioToPlaybackStartMs, double? PlaybackDurationMs,
    double? SpeechDurationMs = null, double? SpeechEndToSttFinalMs = null,
    double? HaLocalIntentMs = null, double? HaIndexRebuildMs = null,
    double? HaContextBuildMs = null, double? HaToolSchemaMs = null,
    IReadOnlyDictionary<string, string>? StageAvailability = null,
    double? VadSilenceTargetMs = null, double? EndOfUtteranceDetectionMs = null,
    double? ListeningToSpeechStartMs = null, double? ListeningToSpeechEndMs = null,
    double? ListeningToProcessingMs = null, double? SttFinalToIntentStartMs = null,
    double? IntentFirstProgressMs = null, double? IntentDurationMs = null,
    double? ProcessingToRespondingMs = null, double? ListeningToRespondingMs = null,
    double? SpeechEndToRespondingMs = null, double? EndToEndSpeechEndToAudioMs = null,
    string? AudioEndpointReason = null, double? AudioListenMs = null,
    double? AudioEndpointLatencyMs = null, double? AudioSmartTurnMs = null,
    double? AudioSpeakerGateMs = null, bool? AudioGpuTseUsed = null,
    string? AudioGpuTseSkipReason = null, double? AudioUpstreamSttMs = null,
    bool? AudioHasUnprocessedClip = null, bool? AudioHasProcessedClip = null,
    string? AudioSttBackend = null, string? AudioSmartTurnBackend = null,
    double? AudioSmartTurnProbability = null, int? AudioSmartTurnEvaluations = null, PauseDiagnostics? Pauses = null, SttSelection? AudioSttSelection = null,
    double? LastSpeechToDeviceActionMs = null, double? LastSpeechToFirstAudioMs = null,
    double? LastSpeechToPlaybackStartMs = null,
    double? AudioPreviewStartOffsetMs = null, double? AudioPreviewElapsedMs = null, int? AudioPreviewAttempts = null, bool? AudioPreviewReused = null, string? AudioPreviewReason = null);

public sealed record VoiceRunEventInput(
    string Satellite,
    string Session,
    string Phase,
    int? EventVersion = null,
    string? RunId = null,
    long? Sequence = null,
    double? MonotonicTime = null,
    DateTimeOffset? ObservedUtc = null,
    string? Quality = null,
    string? Profile = null,
    string? ArbitrationOutcome = null,
    string? GroupKey = null,
    string? Reason = null,
    double? WakeDetectedMonotonic = null,
    double? VadSpeechStartMonotonic = null,
    double? VadSpeechEndMonotonic = null,
    double? SttFinalMonotonic = null,
    double? IntentStartMonotonic = null,
    double? IntentFirstProgressMonotonic = null,
    double? IntentEndMonotonic = null,
    double? TtsStartMonotonic = null,
    double? FirstAudioMonotonic = null,
    double? PlaybackStartMonotonic = null,
    double? PlaybackFinishMonotonic = null,
    string? PipelinePath = null,
    string? Language = null,
    string? GatewayRequestId = null,
    bool? IsWakeWordStartup = null,
    bool? IsAnnouncement = null,
    bool? ContinuousListening = null,
    string? ErrorStage = null,
    double? HaLocalIntentMs = null,
    double? HaIndexRebuildMs = null,
    double? HaContextBuildMs = null,
    double? HaToolSchemaMs = null,
    double? ListeningMonotonic = null,
    double? RespondingMonotonic = null,
    double? LastSpeechMonotonic = null,
    double? VadSilenceTargetMs = null,
    double? DeviceActionMonotonic = null);

public sealed record VoiceRunRecord
{
    public PerformanceStamp? Stamp { get; init; }
    public string RunKey { get; init; } = "";
    public string SatelliteKey { get; init; } = "";
    public string SessionId { get; init; } = "";
    public string? RunId { get; init; }
    public string? GroupKey { get; init; }
    public bool RespondingObserved { get; init; }
    public string Phase { get; init; } = "unknown";
    public string Quality { get; init; } = "unavailable";
    public string? Profile { get; init; }
    public string? ArbitrationOutcome { get; init; }
    public string? Reason { get; init; }
    public string? ErrorStage { get; init; }
    public string? PipelinePath { get; init; }
    public string? Language { get; init; }
    public DateTimeOffset CreatedAt { get; init; }
    public DateTimeOffset UpdatedAt { get; init; }
    public long? LastSequence { get; init; }
    public string CorrelationQuality { get; init; } = "unknown";
    public Guid? GatewayRequestId { get; init; }
    public string? Route { get; init; }
    public string? ActualModel { get; init; }
    public string? ModelDigest { get; init; }
    public int? EffectiveContext { get; init; }
    public string? ContextSource { get; init; }
    public bool? ColdLoad { get; init; }
    public bool? IsContinuation { get; init; }
    public bool? HasTools { get; init; }
    public int? ToolRoundCount { get; init; }
    public double? ToolDurationSeconds { get; init; }
    public string? PreparationOutcome { get; init; }
    // Raw HA monotonic marks (never mixed across processes/clocks).
    public double? HaBaseMonotonic { get; init; }
    public double? HaWakeMonotonic { get; init; }
    public double? HaListeningMonotonic { get; init; }
    public double? HaRespondingMonotonic { get; init; }
    public double? HaDeviceActionMonotonic { get; init; }
    public double? HaLastSpeechMonotonic { get; init; }
    public double? VadSilenceTargetMs { get; init; }
    public double? HaSpeechStartMonotonic { get; init; }
    public double? HaSpeechEndMonotonic { get; init; }
    public double? HaSttFinalMonotonic { get; init; }
    public double? HaIntentStartMonotonic { get; init; }
    public double? HaIntentFirstProgressMonotonic { get; init; }
    public double? HaIntentEndMonotonic { get; init; }
    public double? HaTtsStartMonotonic { get; init; }
    public double? HaFirstAudioMonotonic { get; init; }
    public double? HaPlaybackStartMonotonic { get; init; }
    public double? HaPlaybackFinishMonotonic { get; init; }
    // Computed HA monotonic stage deltas (ms). Null whenever either endpoint is missing.
    public double? WakeToListeningMs => DeltaMs(HaWakeMonotonic, HaListeningMonotonic);
    public double? ListeningToSpeechStartMs => DeltaMs(HaListeningMonotonic, HaSpeechStartMonotonic);
    public double? ListeningToSpeechEndMs => DeltaMs(HaListeningMonotonic, HaSpeechEndMonotonic);
    public double? ListeningToProcessingMs => DeltaMs(HaListeningMonotonic, HaIntentStartMonotonic);
    public double? ListeningToRespondingMs => DeltaMs(HaListeningMonotonic, HaRespondingMonotonic);
    public double? ProcessingToRespondingMs => DeltaMs(HaIntentStartMonotonic, HaRespondingMonotonic);
    public double? SpeechEndToRespondingMs => DeltaMs(HaSpeechEndMonotonic, HaRespondingMonotonic);
    // Only adapters that observe the last voiced frame can measure the detector's tail.
    private double? LastFrame => HaLastSpeechMonotonic < HaSpeechStartMonotonic || HaLastSpeechMonotonic < HaListeningMonotonic
        ? null : HaLastSpeechMonotonic;
    public double? EndOfUtteranceDetectionMs => DeltaMs(LastFrame, HaSpeechEndMonotonic);
    public double? LastSpeechToDeviceActionMs => DeltaMs(LastFrame, HaDeviceActionMonotonic);
    public double? LastSpeechToFirstAudioMs => DeltaMs(LastFrame, HaFirstAudioMonotonic);
    public double? LastSpeechToPlaybackStartMs => DeltaMs(LastFrame, HaPlaybackStartMonotonic);
    public double? SpeechDurationMs => DeltaMs(HaSpeechStartMonotonic, HaSpeechEndMonotonic);
    public double? SpeechEndToSttFinalMs => DeltaMs(HaSpeechEndMonotonic, HaSttFinalMonotonic);
    public double? SttFinalToFirstAudioMs => DeltaMs(HaSttFinalMonotonic, HaFirstAudioMonotonic);
    public double? SttFinalToPlaybackMs => DeltaMs(HaSttFinalMonotonic, HaPlaybackStartMonotonic);
    public double? SttFinalToIntentStartMs => DeltaMs(HaSttFinalMonotonic, HaIntentStartMonotonic);
    public double? IntentFirstProgressMs => DeltaMs(HaIntentStartMonotonic, HaIntentFirstProgressMonotonic);
    public double? IntentDurationMs => DeltaMs(HaIntentStartMonotonic, HaIntentEndMonotonic);
    public double? IntentEndToTtsStartMs => DeltaMs(HaIntentEndMonotonic, HaTtsStartMonotonic);
    public double? TtsToFirstAudioMs => DeltaMs(HaTtsStartMonotonic, HaFirstAudioMonotonic);
    public double? FirstAudioToPlaybackStartMs => DeltaMs(HaFirstAudioMonotonic, HaPlaybackStartMonotonic);
    public double? PlaybackDurationMs => DeltaMs(HaPlaybackStartMonotonic, HaPlaybackFinishMonotonic);
    public double? EndToEndSpeechEndToAudioMs => DeltaMs(HaSpeechEndMonotonic, HaFirstAudioMonotonic);
    // HA-side preparation timings (ms). Null when unavailable from HA APIs.
    public double? HaLocalIntentMs { get; init; }
    public double? HaIndexRebuildMs { get; init; }
    public double? HaContextBuildMs { get; init; }
    public double? HaToolSchemaMs { get; init; }
    // Gateway monotonic metrics (ms). Kept strictly separate from HA clock.
    public double? GatewayPreDispatchMs { get; init; }
    public double? GatewayQueueWaitMs { get; init; }
    public double? GatewayReadyWaitMs { get; init; }
    public double? GatewayLoadMs { get; init; }
    public double? GatewayPromptEvalMs { get; init; }
    public double? GatewayEvalMs { get; init; }
    public double? GatewayFirstByteMs { get; init; }
    public double? GatewayFirstContentMs { get; init; }
    public double? GatewayTotalMs { get; init; }
    public long? InputTokens { get; init; }
    public long? OutputTokens { get; init; }
    public long? PromptCachedTokens { get; init; }
    public decimal? EstimatedApiCostUsd { get; init; }
    public string? GatewayOutcome { get; init; }
    // Audio endpointing & speaker-isolation metrics (no audio or transcripts stored).
    public string? AudioEndpointReason { get; init; }
    public double? AudioListenMs { get; init; }
    public double? AudioEndpointLatencyMs { get; init; }
    public double? AudioSmartTurnMs { get; init; }
    public double? AudioSpeakerGateMs { get; init; }
    public bool? AudioGpuTseUsed { get; init; }
    public string? AudioGpuTseSkipReason { get; init; }
    public double? AudioUpstreamSttMs { get; init; }
    public bool? AudioHasUnprocessedClip { get; init; }
    public bool? AudioHasProcessedClip { get; init; }
    public SttSelection? AudioSttSelection { get; init; }
    public string? AudioSttBackend { get; init; }
    public string? AudioSmartTurnBackend { get; init; }
    public double? AudioSmartTurnProbability { get; init; }
    public int? AudioSmartTurnEvaluations { get; init; }
    public PauseDiagnostics? Pauses { get; init; }
    public double? AudioPreviewStartOffsetMs { get; init; }
    public double? AudioPreviewElapsedMs { get; init; }
    public int? AudioPreviewAttempts { get; init; }
    public bool? AudioPreviewReused { get; init; }
    public string? AudioPreviewReason { get; init; }

    private static double? DeltaMs(double? start, double? end)
    {
        if (start is not double s || end is not double e || !double.IsFinite(s) || !double.IsFinite(e)) return null;
        var delta = (e - s) * 1000d;
        return delta >= 0 && delta <= 600_000d ? Math.Round(delta, 3) : null;
    }
}

// Bounded, privacy-preserving voice run telemetry store. Never stores raw audio,
// transcripts, prompts, device secrets, or HA credentials.
// SQLite table schema (voice_runs):
//   run_key TEXT PRIMARY KEY, satellite TEXT NOT NULL, session_id TEXT NOT NULL,
//   run_id TEXT, updated_at INTEGER NOT NULL, phase TEXT NOT NULL,
//   route TEXT, model TEXT, outcome TEXT, payload TEXT NOT NULL
public sealed class VoiceRunTelemetryStore
{
    private readonly object gate = new();
    private readonly string path;
    private readonly ILogger log;
    private readonly TimeProvider clock;
    private readonly JsonSerializerOptions json = new(JsonSerializerDefaults.Web);
    private bool initialized;

    public VoiceRunTelemetryStore(string path, ILogger log, TimeProvider? clock = null)
    {
        this.path = path;
        this.log = log;
        this.clock = clock ?? TimeProvider.System;
    }

    public static string KeyFor(string satellite, string session, string? runId) =>
        !string.IsNullOrWhiteSpace(runId) ? $"run:{runId}" : $"sess:{satellite}:{session}";

    public static bool ValidMachineToken(string? value, int max = 64) =>
        value is { Length: > 0 } && value.Length <= max &&
        value.All(c => char.IsAsciiLetterOrDigit(c) || c is '_' or '-' or '.');

    public static bool ValidEvent(VoiceRunEventInput ev, out Guid? parsedRequestId, out string? error)
    {
        parsedRequestId = null;
        error = null;
        if (!VoiceSessions.ValidId(ev.Satellite) || !VoiceSessions.ValidId(ev.Session))
        { error = "Invalid satellite or session identifier."; return false; }
        if (ev.Phase is not ("wake_detected" or "listening" or "processing" or "responding" or "idle" or "idle_estimated" or "release" or "rejected" or "expired" or "cancelled" or "error"))
        { error = "Invalid voice run phase."; return false; }
        if (ev.EventVersion is not (null or 1))
        { error = "Unsupported voice event protocol version."; return false; }
        if (ev.RunId is not null && !VoiceSessions.ValidId(ev.RunId))
        { error = "Invalid runId."; return false; }
        if (ev.GroupKey is not null && !VoiceSessions.ValidId(ev.GroupKey))
        { error = "Invalid groupKey."; return false; }
        if (ev.Sequence is < 0)
        { error = "Sequence must be non-negative."; return false; }
        if (ev.Quality is not (null or "measured" or "estimated" or "unavailable"))
        { error = "Quality must be measured, estimated, or unavailable."; return false; }
        if (ev.ArbitrationOutcome is not (null or "accepted" or "rejected" or "expired" or "unknown" or "disabled" or "unsupported"))
        { error = "Invalid arbitrationOutcome."; return false; }
        if (ev.PipelinePath is not (null or "native_fast_path" or "llm" or "unknown"))
        { error = "Invalid pipelinePath."; return false; }
        if (ev.Profile is not null && !ValidMachineToken(ev.Profile, 64))
        { error = "Invalid profile."; return false; }
        if (ev.Reason is not null && !ValidMachineToken(ev.Reason, 64))
        { error = "Invalid reason."; return false; }
        if (ev.ErrorStage is not null && !ValidMachineToken(ev.ErrorStage, 64))
        { error = "Invalid errorStage."; return false; }
        if (ev.Language is not null && !ValidMachineToken(ev.Language, 16))
        { error = "Invalid language."; return false; }
        if (ev.GatewayRequestId is not null)
        {
            if (!Guid.TryParse(ev.GatewayRequestId, out var gid) || gid == Guid.Empty)
            { error = "Invalid gatewayRequestId."; return false; }
            parsedRequestId = gid;
        }
        static bool ValidMonotonic(double? v) => v is null || (double.IsFinite(v.Value) && v.Value >= 0);
        if (!ValidMonotonic(ev.MonotonicTime) || !ValidMonotonic(ev.WakeDetectedMonotonic) ||
            !ValidMonotonic(ev.ListeningMonotonic) || !ValidMonotonic(ev.RespondingMonotonic) ||
            !ValidMonotonic(ev.LastSpeechMonotonic) || !ValidMonotonic(ev.DeviceActionMonotonic) || !ValidMonotonic(ev.VadSilenceTargetMs) || ev.VadSilenceTargetMs > 60_000 ||
            !ValidMonotonic(ev.VadSpeechStartMonotonic) || !ValidMonotonic(ev.VadSpeechEndMonotonic) ||
            !ValidMonotonic(ev.SttFinalMonotonic) || !ValidMonotonic(ev.IntentStartMonotonic) ||
            !ValidMonotonic(ev.IntentFirstProgressMonotonic) || !ValidMonotonic(ev.IntentEndMonotonic) ||
            !ValidMonotonic(ev.TtsStartMonotonic) || !ValidMonotonic(ev.FirstAudioMonotonic) ||
            !ValidMonotonic(ev.PlaybackStartMonotonic) || !ValidMonotonic(ev.PlaybackFinishMonotonic) ||
            !ValidMonotonic(ev.HaLocalIntentMs) || !ValidMonotonic(ev.HaIndexRebuildMs) ||
            !ValidMonotonic(ev.HaContextBuildMs) || !ValidMonotonic(ev.HaToolSchemaMs))
        { error = "Monotonic timestamps must be finite and non-negative."; return false; }
        return true;
    }

    private SqliteConnection Open()
    {
        var dir = Path.GetDirectoryName(Path.GetFullPath(path));
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        var connection = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = path, Pooling = false, DefaultTimeout = 2 }.ToString());
        try
        {
            connection.Open();
            if (!initialized)
            {
                using var cmd = connection.CreateCommand();
                cmd.CommandText = "PRAGMA journal_mode=DELETE; CREATE TABLE IF NOT EXISTS voice_runs (run_key TEXT PRIMARY KEY, satellite TEXT NOT NULL, session_id TEXT NOT NULL, run_id TEXT, updated_at INTEGER NOT NULL, phase TEXT NOT NULL, route TEXT, model TEXT, outcome TEXT, payload TEXT NOT NULL); CREATE INDEX IF NOT EXISTS ix_voice_runs_updated ON voice_runs(updated_at DESC, run_key DESC); CREATE INDEX IF NOT EXISTS ix_voice_runs_session ON voice_runs(satellite, session_id, updated_at DESC);";
                cmd.ExecuteNonQuery();
                if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(path, UnixFileMode.UserRead | UnixFileMode.UserWrite);
                Series.Initialize(connection);
                initialized = true;
            }
            using var pragma = connection.CreateCommand();
            pragma.CommandText = "PRAGMA secure_delete=ON";
            pragma.ExecuteNonQuery();
            return connection;
        }
        catch { connection.Dispose(); throw; }
    }

    private static void Param(SqliteCommand cmd, string key, object? value) => cmd.Parameters.AddWithValue(key, value ?? DBNull.Value);
    private static bool StorageError(Exception e) => e is SqliteException or IOException or UnauthorizedAccessException or InvalidOperationException or TypeInitializationException or DllNotFoundException;

    public Func<PerformanceStamp>? Stamp { get; init; }
    public PerformanceSeries Series { get; init; } = new(true);

    public void CollectPerformance(PerformanceReport report, CancellationToken ct)
    {
        if (!File.Exists(path)) return;
        lock (gate) { if (!initialized) Open().Dispose(); }
        using var db = Open();
        Series.Collect(db, report, ct);
    }

    private void Prune(SqliteConnection connection, int days, int maxRows)
    {
        var now = clock.GetUtcNow();
        Series.Prune(connection, "run_key", now.AddDays(-days).ToUnixTimeMilliseconds(), maxRows, now);
    }

    private VoiceRunRecord? ReadRecord(SqliteConnection connection, string runKey)
    {
        using var cmd = connection.CreateCommand();
        cmd.CommandText = "SELECT payload FROM voice_runs WHERE run_key=$key";
        Param(cmd, "$key", runKey);
        if (cmd.ExecuteScalar() is not string payload) return null;
        return JsonSerializer.Deserialize<VoiceRunRecord>(payload, json);
    }

    private void Upsert(SqliteConnection connection, VoiceRunRecord record)
    {
        using var cmd = connection.CreateCommand();
        cmd.CommandText = "INSERT INTO voice_runs(run_key,satellite,session_id,run_id,updated_at,phase,route,model,outcome,payload) VALUES ($key,$sat,$sess,$run,$updated,$phase,$route,$model,$outcome,$payload) " +
            "ON CONFLICT(run_key) DO UPDATE SET updated_at=$updated,phase=$phase,route=$route,model=$model,outcome=$outcome,payload=$payload";
        Param(cmd, "$key", record.RunKey);
        Param(cmd, "$sat", record.SatelliteKey);
        Param(cmd, "$sess", record.SessionId);
        Param(cmd, "$run", record.RunId);
        Param(cmd, "$updated", record.UpdatedAt.ToUnixTimeMilliseconds());
        Param(cmd, "$phase", record.Phase);
        Param(cmd, "$route", record.Route);
        Param(cmd, "$model", record.ActualModel);
        Param(cmd, "$outcome", record.GatewayOutcome ?? record.ArbitrationOutcome);
        Param(cmd, "$payload", JsonSerializer.Serialize(record, json));
        cmd.ExecuteNonQuery();
    }

    public VoiceRunRecord? ObserveEvent(VoiceRunEventInput ev, Guid? explicitRequestId, string? preparationOutcome, int days, int maxRows)
    {
        var now = clock.GetUtcNow();
        var runKey = KeyFor(ev.Satellite, ev.Session, ev.RunId);
        lock (gate) try
        {
            using var connection = Open();
            var existing = ReadRecord(connection, runKey);
            if (existing is not null && ev.Sequence is long seq && existing.LastSequence is long prev && seq <= prev)
                return existing;

            double? PickMark(double? current, double? incoming, double? fallback = null)
            {
                var candidate = incoming ?? fallback;
                if (candidate is null) return current;
                if (existing?.HaBaseMonotonic is double baseTime && candidate.Value < baseTime - 0.001) return current;
                return candidate;
            }

            var wake = PickMark(existing?.HaWakeMonotonic, ev.WakeDetectedMonotonic, ev.Phase == "wake_detected" ? ev.MonotonicTime : null);
            // Phase heartbeats must never restart the listening or response clock.
            var listening = existing?.HaListeningMonotonic ?? PickMark(null, ev.ListeningMonotonic, ev.Phase == "listening" ? ev.MonotonicTime : null);
            var responding = existing?.HaRespondingMonotonic ?? PickMark(null, ev.RespondingMonotonic, ev.Phase == "responding" ? ev.MonotonicTime : null);
            var speechStart = PickMark(existing?.HaSpeechStartMonotonic, ev.VadSpeechStartMonotonic);
            var speechEnd = PickMark(existing?.HaSpeechEndMonotonic, ev.VadSpeechEndMonotonic);
            var sttFinal = PickMark(existing?.HaSttFinalMonotonic, ev.SttFinalMonotonic);
            var intentStart = PickMark(existing?.HaIntentStartMonotonic, ev.IntentStartMonotonic, ev.Phase == "processing" && existing?.HaIntentStartMonotonic is null ? ev.MonotonicTime : null);
            var intentFirstProgress = PickMark(existing?.HaIntentFirstProgressMonotonic, ev.IntentFirstProgressMonotonic);
            var intentEnd = PickMark(existing?.HaIntentEndMonotonic, ev.IntentEndMonotonic);
            // Streaming satellites can enter responding before the TTS stage.
            var ttsStart = PickMark(existing?.HaTtsStartMonotonic, ev.TtsStartMonotonic);
            var firstAudio = PickMark(existing?.HaFirstAudioMonotonic, ev.FirstAudioMonotonic);
            var playbackStart = PickMark(existing?.HaPlaybackStartMonotonic, ev.PlaybackStartMonotonic);
            var playbackFinish = PickMark(existing?.HaPlaybackFinishMonotonic, ev.PlaybackFinishMonotonic, ev.Phase == "idle" && existing?.HaPlaybackStartMonotonic is not null ? ev.MonotonicTime : null);
            double? baseMono = existing?.HaBaseMonotonic ?? new[] { wake, listening, speechStart, ev.MonotonicTime }.FirstOrDefault(v => v is double d && double.IsFinite(d));

            var quality = ev.Quality ?? existing?.Quality ?? (ev.Phase == "idle_estimated" ? "estimated" : ev.MonotonicTime is not null ? "measured" : "unavailable");
            var reqId = explicitRequestId ?? existing?.GatewayRequestId;
            var corrQuality = explicitRequestId.HasValue ? "explicit" : existing?.CorrelationQuality ?? "unknown";
            var record = (existing ?? new VoiceRunRecord
            {
                RunKey = runKey,
                SatelliteKey = ev.Satellite,
                SessionId = ev.Session,
                RunId = ev.RunId,
                CreatedAt = now, Stamp = Stamp?.Invoke()
            }) with
            {
                GroupKey = ev.GroupKey ?? existing?.GroupKey,
                Phase = ev.Phase,
                RespondingObserved = responding.HasValue || ev.Phase == "responding" || existing?.RespondingObserved == true,
                Quality = quality,
                Profile = ev.Profile ?? existing?.Profile,
                ArbitrationOutcome = ev.ArbitrationOutcome ?? existing?.ArbitrationOutcome,
                Reason = ev.Reason ?? existing?.Reason,
                ErrorStage = ev.ErrorStage ?? existing?.ErrorStage,
                PipelinePath = ev.PipelinePath ?? existing?.PipelinePath,
                Language = ev.Language ?? existing?.Language,
                UpdatedAt = now,
                LastSequence = ev.Sequence ?? existing?.LastSequence,
                CorrelationQuality = corrQuality,
                GatewayRequestId = reqId,
                PreparationOutcome = preparationOutcome is not null && preparationOutcome != "none" ? preparationOutcome : existing?.PreparationOutcome,
                HaBaseMonotonic = baseMono,
                HaWakeMonotonic = wake,
                HaListeningMonotonic = listening,
                HaRespondingMonotonic = responding,
                HaDeviceActionMonotonic = existing?.HaDeviceActionMonotonic ?? PickMark(null, ev.DeviceActionMonotonic),
                HaLastSpeechMonotonic = PickMark(existing?.HaLastSpeechMonotonic, ev.LastSpeechMonotonic),
                VadSilenceTargetMs = ev.VadSilenceTargetMs ?? existing?.VadSilenceTargetMs,
                HaSpeechStartMonotonic = speechStart,
                HaSpeechEndMonotonic = speechEnd,
                HaSttFinalMonotonic = sttFinal,
                HaIntentStartMonotonic = intentStart,
                HaIntentFirstProgressMonotonic = intentFirstProgress,
                HaIntentEndMonotonic = intentEnd,
                HaTtsStartMonotonic = ttsStart,
                HaFirstAudioMonotonic = firstAudio,
                HaPlaybackStartMonotonic = playbackStart,
                HaPlaybackFinishMonotonic = playbackFinish,
                HaLocalIntentMs = ev.HaLocalIntentMs ?? existing?.HaLocalIntentMs,
                HaIndexRebuildMs = ev.HaIndexRebuildMs ?? existing?.HaIndexRebuildMs,
                HaContextBuildMs = ev.HaContextBuildMs ?? existing?.HaContextBuildMs,
                HaToolSchemaMs = ev.HaToolSchemaMs ?? existing?.HaToolSchemaMs
            };
            Upsert(connection, record);
            Prune(connection, days, maxRows);
            return record;
        }
        catch (Exception e) when (StorageError(e) || e is JsonException)
        {
            log.LogWarning("Voice run telemetry write failed ({Type})", e.GetType().Name);
            return null;
        }
    }

    public string? RecordAudioTurn(
        string? satellite,
        string? voiceRunId,
        string? endpointReason,
        double listenMs,
        double endpointLatencyMs,
        double? smartTurnMs,
        double? speakerGateMs,
        bool gpuTseUsed,
        string? gpuTseSkipReason,
        double upstreamSttMs,
        int days,
        int maxRows,
        string? voiceSessionId = null,
        bool? hasUnprocessedClip = null,
        bool? hasProcessedClip = null,
        string? sttBackend = null,
        string? smartTurnBackend = null,
        double? smartTurnProbability = null,
        int? smartTurnEvaluations = null, PauseDiagnostics? pauses = null, SttSelection? selection = null, AudioPreviewDiagnostics? preview = null)
    {
        var now = clock.GetUtcNow();
        lock (gate) try
        {
            using var connection = Open();
            string? targetKey = null;
            if (!string.IsNullOrWhiteSpace(voiceRunId) && VoiceSessions.ValidId(voiceRunId))
            {
                targetKey = $"run:{voiceRunId}";
            }
            else if (!string.IsNullOrWhiteSpace(satellite) && VoiceSessions.ValidId(satellite) &&
                     !string.IsNullOrWhiteSpace(voiceSessionId) && VoiceSessions.ValidId(voiceSessionId))
            {
                targetKey = KeyFor(satellite, voiceSessionId, null);
            }
            else if (!string.IsNullOrWhiteSpace(satellite))
            {
                using var findCmd = connection.CreateCommand();
                findCmd.CommandText = "SELECT run_key FROM voice_runs WHERE satellite=$sat AND updated_at >= $cutoff ORDER BY updated_at DESC LIMIT 1";
                Param(findCmd, "$sat", satellite);
                Param(findCmd, "$cutoff", now.AddSeconds(-30).ToUnixTimeMilliseconds());
                targetKey = findCmd.ExecuteScalar() as string;
            }

            if (targetKey is null)
            {
                var sat = !string.IsNullOrWhiteSpace(satellite) && VoiceSessions.ValidId(satellite) ? satellite : "smart_stt";
                var sid = "audio-" + Guid.NewGuid().ToString("N")[..12];
                targetKey = $"audio:{sat}:{sid}";
            }

            var existing = ReadRecord(connection, targetKey);
            var record = (existing ?? new VoiceRunRecord
            {
                RunKey = targetKey,
                SatelliteKey = !string.IsNullOrWhiteSpace(satellite) ? satellite : "smart_stt",
                SessionId = !string.IsNullOrWhiteSpace(voiceSessionId) ? voiceSessionId : targetKey,
                RunId = !string.IsNullOrWhiteSpace(voiceRunId) ? voiceRunId : null,
                Phase = "processing",
                Quality = "measured",
                CreatedAt = now, Stamp = Stamp?.Invoke()
            }) with
            {
                UpdatedAt = now,
                AudioEndpointReason = endpointReason,
                AudioListenMs = Math.Round(listenMs, 2),
                AudioEndpointLatencyMs = Math.Round(endpointLatencyMs, 2),
                AudioSmartTurnMs = smartTurnMs.HasValue ? Math.Round(smartTurnMs.Value, 2) : null,
                AudioSpeakerGateMs = speakerGateMs.HasValue ? Math.Round(speakerGateMs.Value, 2) : null,
                AudioGpuTseUsed = gpuTseUsed,
                AudioGpuTseSkipReason = gpuTseSkipReason,
                AudioUpstreamSttMs = Math.Round(upstreamSttMs, 2),
                AudioHasUnprocessedClip = hasUnprocessedClip ?? existing?.AudioHasUnprocessedClip,
                AudioHasProcessedClip = hasProcessedClip ?? existing?.AudioHasProcessedClip,
                AudioSttSelection = selection ?? existing?.AudioSttSelection,
                AudioSttBackend = sttBackend ?? existing?.AudioSttBackend,
                AudioSmartTurnBackend = smartTurnBackend ?? existing?.AudioSmartTurnBackend,
                AudioSmartTurnProbability = smartTurnProbability.HasValue && double.IsFinite(smartTurnProbability.Value)
                    ? Math.Round(smartTurnProbability.Value, 4)
                    : existing?.AudioSmartTurnProbability,
                AudioSmartTurnEvaluations = smartTurnEvaluations ?? existing?.AudioSmartTurnEvaluations,
                Pauses = pauses ?? existing?.Pauses,
                AudioPreviewStartOffsetMs = preview?.StartOffsetMs is double ps && double.IsFinite(ps) && ps >= 0 ? Math.Round(ps, 2) : existing?.AudioPreviewStartOffsetMs,
                AudioPreviewElapsedMs = preview?.ElapsedMs is double pe && double.IsFinite(pe) && pe >= 0 ? Math.Round(pe, 2) : existing?.AudioPreviewElapsedMs,
                AudioPreviewAttempts = preview is { Attempts: > 0 } ? preview.Attempts : existing?.AudioPreviewAttempts,
                AudioPreviewReused = preview is not null ? preview.Reused : existing?.AudioPreviewReused,
                AudioPreviewReason = preview?.Reason ?? existing?.AudioPreviewReason
            };
            Upsert(connection, record);
            Prune(connection, days, maxRows);
            return targetKey;
        }
        catch (Exception e) when (StorageError(e) || e is JsonException)
        {
            log.LogWarning("Voice run audio telemetry write failed ({Type})", e.GetType().Name);
            return null;
        }
    }

    public string? FindLatestRunKeyForSession(string satellite, string session)
    {
        lock (gate) try
        {
            if (!File.Exists(path)) return null;
            using var connection = Open();
            using var cmd = connection.CreateCommand();
            cmd.CommandText = "SELECT run_key FROM voice_runs WHERE satellite=$sat AND session_id=$sess ORDER BY updated_at DESC LIMIT 1";
            Param(cmd, "$sat", satellite);
            Param(cmd, "$sess", session);
            return cmd.ExecuteScalar() as string;
        }
        catch (Exception e) when (StorageError(e)) { return null; }
    }

    public void CorrelateGatewayRequest(HistoryRow row, string? runKey, string correlationQuality, bool isContinuation, bool hasTools, int days, int maxRows)
    {
        if (string.IsNullOrWhiteSpace(runKey)) return;
        lock (gate) try
        {
            if (!File.Exists(path)) return;
            using var connection = Open();
            var existing = ReadRecord(connection, runKey);
            if (existing is null) return;
            // Never overwrite an explicitly correlated request with an inferred match,
            // and never merge a second distinct gateway request into an already-bound run.
            if (existing.GatewayRequestId is Guid bound && bound != row.Id) return;
            double? Ms(double? sec) => sec is double s && double.IsFinite(s) && s >= 0 ? Math.Round(s * 1000d, 3) : null;
            double? firstContentSec = row.FirstDownstreamTextSeconds
                ?? row.FirstVisibleUpstreamTextSeconds
                ?? (row.Route == "cloud" ? row.CloudFirstContentSeconds : row.Handover?.LocalFirstProgressSeconds);
            var updated = existing with
            {
                UpdatedAt = clock.GetUtcNow(),
                CorrelationQuality = existing.CorrelationQuality == "explicit" ? "explicit" : correlationQuality,
                GatewayRequestId = row.Id,
                PipelinePath = existing.PipelinePath ?? "llm",
                Route = row.Route,
                Profile = row.Profile,
                ActualModel = row.ActualModel,
                ModelDigest = row.ModelDigest,
                EffectiveContext = row.EffectiveContext,
                ContextSource = row.ContextSource,
                ColdLoad = row.ReportedLoadSeconds is double load ? load > 0.5 : null,
                IsContinuation = isContinuation,
                HasTools = row.WithTools ?? hasTools,
                ToolRoundCount = row.ToolRounds,
                GatewayPreDispatchMs = Ms(row.PreDispatchSeconds),
                GatewayQueueWaitMs = Ms(row.QueueWaitSeconds),
                GatewayReadyWaitMs = Ms(row.LocalReadyWaitSeconds),
                GatewayLoadMs = Ms(row.ReportedLoadSeconds),
                GatewayPromptEvalMs = Ms(row.ReportedPromptEvalSeconds),
                GatewayEvalMs = Ms(row.ReportedEvalSeconds),
                GatewayFirstByteMs = Ms(row.FirstByteSeconds),
                GatewayFirstContentMs = Ms(firstContentSec),
                GatewayTotalMs = Ms(row.TotalSeconds),
                InputTokens = row.InputTokens,
                OutputTokens = row.OutputTokens,
                PromptCachedTokens = row.PromptEvalCachedCount,
                EstimatedApiCostUsd = row.EstimatedApiCostUsd,
                GatewayOutcome = row.Outcome
            };
            Upsert(connection, updated);
            Prune(connection, days, maxRows);
        }
        catch (Exception e) when (StorageError(e) || e is JsonException)
        {
            log.LogWarning("Voice run gateway correlation failed ({Type})", e.GetType().Name);
        }
    }

    // Playback often finishes after the request is stored. Read only the runs on this page.
    public void AttachPlayback(HistoryRow[] page, int days, int maxRows, VoiceAudioClipStore? clipStore = null, int clipDays = VoiceAudioClipStore.DefaultRetentionDays, int clipMaxRows = VoiceAudioClipStore.DefaultMaxClips)
    {
        if (!page.Any(row => row.VoiceRunKey != null) || !File.Exists(path)) return;
        var clipAvailability = clipStore?.HasClips(page.Select(r => r.VoiceRunKey).Where(k => k != null)!, clipDays, clipMaxRows);
        lock (gate) try
        {
            using var connection = Open();
            Prune(connection, days, maxRows);
            foreach (var group in page.Select((row, i) => (row, i)).GroupBy(item => item.row.VoiceRunKey))
            {
                if (group.Key is null || ReadRecord(connection, group.Key) is not {} run) continue;
                var availability = new Dictionary<string, string>(StringComparer.Ordinal)
                {
                    ["listening"] = run.ListeningToProcessingMs.HasValue ? "measured" : "unavailable",
                    ["endOfUtteranceDetection"] = run.EndOfUtteranceDetectionMs.HasValue ? "measured" : "unavailable",
                    ["sttFinalization"] = run.SpeechEndToSttFinalMs.HasValue ? "measured" : "unavailable",
                    ["speechRecognition"] = run.SpeechDurationMs.HasValue || run.SpeechEndToSttFinalMs.HasValue ? "measured" : "unavailable",
                    ["haLocalIntent"] = run.HaLocalIntentMs.HasValue ? "measured" : "unavailable",
                    ["entityIndexRebuild"] = run.HaIndexRebuildMs.HasValue ? "measured" : "unavailable",
                    ["initialContextBuild"] = run.HaContextBuildMs.HasValue ? "measured" : "unavailable",
                    ["toolSchemaPrep"] = run.HaToolSchemaMs.HasValue ? "measured" : "unavailable",
                    ["ttsStreaming"] = run.HaTtsStartMonotonic.HasValue ? "measured" : "unavailable",
                    ["phononFirstAudio"] = run.HaFirstAudioMonotonic.HasValue ? "measured" : "unavailable",
                    ["satellitePlayback"] = run.HaPlaybackStartMonotonic.HasValue ? "measured" : "unavailable",
                };
                bool? hasUnprocessedClip = clipAvailability is not null
                    ? (clipAvailability.TryGetValue(group.Key, out var flags) && flags.HasUnprocessed)
                    : run.AudioHasUnprocessedClip;
                bool? hasProcessedClip = clipAvailability is not null
                    ? (clipAvailability.TryGetValue(group.Key, out var flags2) && flags2.HasProcessed)
                    : run.AudioHasProcessedClip;
                var playback = new PlaybackDiagnostics(run.Phase, run.Quality, run.ArbitrationOutcome,
                    run.Reason, run.ErrorStage, run.RespondingObserved, run.HaTtsStartMonotonic.HasValue, run.HaFirstAudioMonotonic.HasValue,
                    run.HaPlaybackStartMonotonic.HasValue, run.HaPlaybackFinishMonotonic.HasValue,
                    run.TtsToFirstAudioMs, run.FirstAudioToPlaybackStartMs, run.PlaybackDurationMs,
                    run.SpeechDurationMs, run.SpeechEndToSttFinalMs,
                    run.HaLocalIntentMs, run.HaIndexRebuildMs, run.HaContextBuildMs, run.HaToolSchemaMs,
                    availability, run.VadSilenceTargetMs, run.EndOfUtteranceDetectionMs,
                    run.ListeningToSpeechStartMs, run.ListeningToSpeechEndMs, run.ListeningToProcessingMs,
                    run.SttFinalToIntentStartMs, run.IntentFirstProgressMs, run.IntentDurationMs,
                    run.ProcessingToRespondingMs, run.ListeningToRespondingMs, run.SpeechEndToRespondingMs,
                    run.EndToEndSpeechEndToAudioMs,
                    run.AudioEndpointReason, run.AudioListenMs, run.AudioEndpointLatencyMs,
                    run.AudioSmartTurnMs, run.AudioSpeakerGateMs, run.AudioGpuTseUsed,
                    run.AudioGpuTseSkipReason, run.AudioUpstreamSttMs,
                    hasUnprocessedClip, hasProcessedClip,
                    run.AudioSttBackend, run.AudioSmartTurnBackend,
                    run.AudioSmartTurnProbability, run.AudioSmartTurnEvaluations, run.Pauses, run.AudioSttSelection,
                    run.LastSpeechToDeviceActionMs, run.LastSpeechToFirstAudioMs, run.LastSpeechToPlaybackStartMs,
                    run.AudioPreviewStartOffsetMs, run.AudioPreviewElapsedMs, run.AudioPreviewAttempts,
                    run.AudioPreviewReused, run.AudioPreviewReason);
                foreach (var (row, i) in group)
                {
                    if (row.SatelliteKey != null && row.SatelliteKey != run.SatelliteKey) continue;
                    page[i] = row with { SatelliteKey = run.SatelliteKey, Playback = playback };
                }
            }
        }
        catch (Exception e) when (StorageError(e) || e is JsonException)
        {
            log.LogWarning("Playback lookup failed ({Type})", e.GetType().Name);
        }
    }

    public object List(int limit, int offset, string? route, string? outcome, string? profile, string? model, int days, int maxRows,
        VoiceAudioClipStore? clips = null, int clipDays = VoiceAudioClipStore.DefaultRetentionDays,
        int clipMaxRows = VoiceAudioClipStore.DefaultMaxClips)
    {
        lock (gate) try
        {
            using var connection = Open();
            Prune(connection, days, maxRows);
            using var cmd = connection.CreateCommand();
            cmd.CommandText = "SELECT payload FROM voice_runs WHERE ($route IS NULL OR route=$route) AND ($outcome IS NULL OR outcome=$outcome) AND ($model IS NULL OR model=$model) ORDER BY updated_at DESC, run_key DESC LIMIT 2000";
            Param(cmd, "$route", route);
            Param(cmd, "$outcome", outcome);
            Param(cmd, "$model", model);
            using var reader = cmd.ExecuteReader();
            var all = new List<VoiceRunRecord>();
            while (reader.Read())
            {
                var r = JsonSerializer.Deserialize<VoiceRunRecord>(reader.GetString(0), json);
                if (r is not null && (profile is null || string.Equals(r.Profile, profile, StringComparison.Ordinal))) all.Add(r);
            }
            var page = all.Skip(offset).Take(limit).ToArray();
            if (clips is not null)
            {
                var ready = clips.HasClips(page.Select(item => item.RunKey), clipDays, clipMaxRows);
                for (int i = 0; i < page.Length; i++)
                {
                    var flags = ready.GetValueOrDefault(page[i].RunKey);
                    page[i] = page[i] with { AudioHasUnprocessedClip = flags.HasUnprocessed, AudioHasProcessedClip = flags.HasProcessed };
                }
            }
            int? nextOffset = offset + limit < all.Count ? offset + limit : null;
            return new { runs = page, nextOffset, summary = Summarize(all) };
        }
        catch (Exception e) when (StorageError(e) || e is JsonException)
        {
            return new { runs = Array.Empty<VoiceRunRecord>(), nextOffset = (int?)null, summary = Summarize([]) };
        }
    }

    public object Summary(int days, int maxRows)
    {
        lock (gate) try
        {
            if (!File.Exists(path)) return Summarize([]);
            using var connection = Open();
            Prune(connection, days, maxRows);
            using var cmd = connection.CreateCommand();
            cmd.CommandText = "SELECT payload FROM voice_runs ORDER BY updated_at DESC LIMIT 2000";
            using var reader = cmd.ExecuteReader();
            var all = new List<VoiceRunRecord>();
            while (reader.Read())
            {
                var r = JsonSerializer.Deserialize<VoiceRunRecord>(reader.GetString(0), json);
                if (r is not null) all.Add(r);
            }
            return Summarize(all);
        }
        catch (Exception e) when (StorageError(e) || e is JsonException)
        {
            return Summarize([]);
        }
    }

    private static object Percentiles(IEnumerable<double?> values)
    {
        var sorted = values.OfType<double>().Where(v => double.IsFinite(v) && v >= 0).Order().ToArray();
        if (sorted.Length == 0) return new { count = 0, p50 = (double?)null, p90 = (double?)null, p95 = (double?)null };
        double At(double q) => sorted[Math.Clamp((int)Math.Ceiling(sorted.Length * q) - 1, 0, sorted.Length - 1)];
        return new { count = sorted.Length, p50 = At(0.50), p90 = At(0.90), p95 = At(0.95) };
    }

    private static object Summarize(IReadOnlyList<VoiceRunRecord> runs)
    {
        decimal cost = runs.Sum(r => r.EstimatedApiCostUsd ?? 0m);
        return new
        {
            totalRuns = runs.Count,
            warmRuns = runs.Count(r => r.ColdLoad == false),
            coldRuns = runs.Count(r => r.ColdLoad == true),
            unknownWarmthRuns = runs.Count(r => r.ColdLoad is null),
            localRuns = runs.Count(r => r.Route == "local"),
            cloudRuns = runs.Count(r => r.Route == "cloud"),
            nativeFastPathRuns = runs.Count(r => r.PipelinePath == "native_fast_path"),
            suppressedOrRejectedRuns = runs.Count(r => r.ArbitrationOutcome is "rejected" or "expired" || r.Phase is "rejected" or "expired"),
            failedRuns = runs.Count(r => r.ErrorStage is not null || r.GatewayOutcome is "failed" or "disconnected" || r.Phase == "error"),
            totalEstimatedCostUsd = cost,
            percentiles = new
            {
                listeningToProcessingMs = Percentiles(runs.Select(r => r.ListeningToProcessingMs)),
                listeningToSpeechEndMs = Percentiles(runs.Select(r => r.ListeningToSpeechEndMs)),
                endOfUtteranceDetectionMs = Percentiles(runs.Select(r => r.EndOfUtteranceDetectionMs)),
                speechEndToSttFinalMs = Percentiles(runs.Select(r => r.SpeechEndToSttFinalMs)),
                processingToRespondingMs = Percentiles(runs.Select(r => r.ProcessingToRespondingMs)),
                speechEndToRespondingMs = Percentiles(runs.Select(r => r.SpeechEndToRespondingMs)),
                listeningToRespondingMs = Percentiles(runs.Select(r => r.ListeningToRespondingMs)),
                sttFinalToFirstAudioMs = Percentiles(runs.Select(r => r.SttFinalToFirstAudioMs)),
                sttFinalToPlaybackMs = Percentiles(runs.Select(r => r.SttFinalToPlaybackMs)),
                lastSpeechToDeviceActionMs = Percentiles(runs.Select(r => r.LastSpeechToDeviceActionMs)),
                lastSpeechToFirstAudioMs = Percentiles(runs.Select(r => r.LastSpeechToFirstAudioMs)),
                lastSpeechToPlaybackStartMs = Percentiles(runs.Select(r => r.LastSpeechToPlaybackStartMs)),
                endToEndSpeechEndToAudioMs = Percentiles(runs.Select(r => r.EndToEndSpeechEndToAudioMs)),
                gatewayTotalMs = Percentiles(runs.Select(r => r.GatewayTotalMs)),
                gatewayFirstByteMs = Percentiles(runs.Select(r => r.GatewayFirstByteMs)),
                gatewayFirstContentMs = Percentiles(runs.Select(r => r.GatewayFirstContentMs)),
                gatewayLoadMs = Percentiles(runs.Select(r => r.GatewayLoadMs)),
                audioListenMs = Percentiles(runs.Select(r => r.AudioListenMs)),
                audioEndpointLatencyMs = Percentiles(runs.Select(r => r.AudioEndpointLatencyMs)),
                audioSmartTurnMs = Percentiles(runs.Select(r => r.AudioSmartTurnMs)),
                audioSpeakerGateMs = Percentiles(runs.Select(r => r.AudioSpeakerGateMs)),
                audioUpstreamSttMs = Percentiles(runs.Select(r => r.AudioUpstreamSttMs))
            },
            missingStageCounts = new
            {
                deviceAction = runs.Count(r => r.HaDeviceActionMonotonic is null),
                lastSpeech = runs.Count(r => r.HaLastSpeechMonotonic is null),
                sttFinal = runs.Count(r => r.HaSttFinalMonotonic is null),
                vadSpeechEnd = runs.Count(r => r.HaSpeechEndMonotonic is null),
                firstAudio = runs.Count(r => r.HaFirstAudioMonotonic is null),
                playbackStart = runs.Count(r => r.HaPlaybackStartMonotonic is null),
                gatewayCorrelation = runs.Count(r => r.GatewayRequestId is null && r.PipelinePath != "native_fast_path")
            }
        };
    }

    public int Delete(string? runKey)
    {
        lock (gate) try
        {
            if (!File.Exists(path)) return 0;
            using var connection = Open();
            using var cmd = connection.CreateCommand();
            if (runKey is null) Series.Clear(connection);
            cmd.CommandText = runKey is null ? "DELETE FROM voice_runs" : "DELETE FROM voice_runs WHERE run_key=$key";
            if (runKey is not null) Param(cmd, "$key", runKey);
            return cmd.ExecuteNonQuery();
        }
        catch (Exception e) when (StorageError(e)) { return 0; }
    }

    public void Sweep(int days, int maxRows)
    {
        lock (gate) try
        {
            if (File.Exists(path))
            {
                using var connection = Open();
                Prune(connection, days, maxRows);
            }
        }
        catch (Exception e) when (StorageError(e)) { log.LogWarning("Voice run telemetry retention failed ({Type})", e.GetType().Name); }
    }
}
