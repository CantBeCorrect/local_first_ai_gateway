using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Scheduling;

public sealed record VoicePreparationDecision(string Outcome, bool ShouldStart, bool AllowWake);

// Coordinates bounded, coalesced, low-priority proactive voice model preparation.
// Never wakes on "off" or "awake_only"; never preempts real inference; cancels
// unused queued work after TTL.
public sealed class VoicePreparationCoordinator(TimeProvider? clock = null)
{
    private readonly TimeProvider time = clock ?? TimeProvider.System;
    private readonly object gate = new();
    private readonly HashSet<string> triggeredSessions = new(StringComparer.Ordinal);
    private CancellationTokenSource? activeCts;
    private DateTimeOffset? lastAttemptAt;
    private string lastOutcome = "idle";
    private string? lastReason;
    private string? lastTargetModel;
    private string? lastMode;
    private DateTimeOffset? lastAttemptUtc;
    private long startedCount;
    private long coalescedCount;
    private long cancelledCount;
    private long blockedCount;

    public VoicePreparationDecision Evaluate(
        RuntimeSettings cfg,
        string satellite,
        string session,
        string phase,
        bool isNonCaptureEvent,
        bool desktopProtected,
        bool powerPending,
        bool maintenanceBlocked,
        bool alreadyReady,
        bool alreadyWarmingSameTarget,
        bool busyWithRealInference)
    {
        var sessionKey = $"{satellite}:{session}";
        var now = time.GetUtcNow();
        lock (gate)
        {
            lastMode = cfg.VoicePreparationMode;
            if (cfg.VoicePreparationMode == "off")
            {
                lastOutcome = "skipped_off";
                lastReason = "preparation_disabled";
                return new("skipped_off", false, false);
            }
            if (isNonCaptureEvent)
            {
                lastOutcome = "skipped_non_capture";
                lastReason = "non_capture_event";
                return new("skipped_non_capture", false, false);
            }
            if (phase is not ("listening" or "wake_detected"))
                return new("none", false, false);

            if (!triggeredSessions.Add(sessionKey))
            {
                coalescedCount++;
                lastOutcome = "coalesced_session";
                lastReason = "session_already_prepared";
                return new("coalesced_session", false, false);
            }
            if (triggeredSessions.Count > 256)
            {
                triggeredSessions.Clear();
                triggeredSessions.Add(sessionKey);
            }
            if (alreadyReady)
            {
                coalescedCount++;
                lastOutcome = "already_ready";
                lastReason = "target_already_resident";
                return new("already_ready", false, false);
            }
            if (alreadyWarmingSameTarget)
            {
                coalescedCount++;
                lastOutcome = "coalesced_inflight";
                lastReason = "compatible_warmup_in_progress";
                return new("coalesced_inflight", false, false);
            }
            if (maintenanceBlocked || powerPending)
            {
                blockedCount++;
                lastOutcome = "blocked_maintenance_or_power";
                lastReason = maintenanceBlocked ? "maintenance_active" : "power_transition";
                return new("blocked_maintenance_or_power", false, false);
            }
            if (desktopProtected)
            {
                blockedCount++;
                lastOutcome = "blocked_protection";
                lastReason = "desktop_protected";
                return new("blocked_protection", false, false);
            }
            if (busyWithRealInference)
            {
                lastOutcome = "skipped_busy";
                lastReason = "real_inference_active";
                return new("skipped_busy", false, false);
            }
            if (lastAttemptAt is DateTimeOffset prev && now - prev < TimeSpan.FromSeconds(cfg.VoicePreparationCooldownSeconds))
            {
                coalescedCount++;
                lastOutcome = "coalesced_cooldown";
                lastReason = "cooldown_active";
                return new("coalesced_cooldown", false, false);
            }

            lastAttemptAt = now;
            lastAttemptUtc = now;
            startedCount++;
            if (cfg.VoicePreparationMode == "awake_only")
            {
                lastOutcome = "started_awake_only";
                lastReason = "awake_check_and_prepare";
                return new("started_awake_only", true, false);
            }
            lastOutcome = "started_wake_and_prepare";
            lastReason = cfg.WakeEnabled ? "wake_and_prepare" : "wake_disabled_prepare_only";
            return new("started_wake_and_prepare", true, cfg.WakeEnabled);
        }
    }

    public CancellationToken BeginAttempt(string targetModel)
    {
        lock (gate)
        {
            activeCts?.Cancel();
            activeCts?.Dispose();
            activeCts = new CancellationTokenSource();
            lastTargetModel = targetModel;
            return activeCts.Token;
        }
    }

    public void CompleteAttempt(bool succeeded, string? stage)
    {
        lock (gate)
        {
            if (!succeeded)
            {
                if (stage == "desktop_asleep_skipped")
                {
                    lastOutcome = "skipped_asleep";
                    lastReason = stage;
                }
                else if (stage is not null && (stage.Contains("blocked", StringComparison.Ordinal) || stage.Contains("protected", StringComparison.Ordinal)))
                {
                    blockedCount++;
                    lastOutcome = "blocked_residency";
                    lastReason = stage;
                }
                else if (activeCts?.IsCancellationRequested == true)
                {
                    cancelledCount++;
                    lastOutcome = "cancelled_ttl_or_release";
                    lastReason = stage ?? "cancelled";
                }
                else
                {
                    lastOutcome = "failed";
                    lastReason = stage ?? "warmup_failed";
                }
            }
            else
            {
                lastOutcome = "ready";
                lastReason = "prepared";
            }
            activeCts?.Dispose();
            activeCts = null;
        }
    }

    public bool CancelPending(string reason)
    {
        lock (gate)
        {
            if (activeCts is null || activeCts.IsCancellationRequested) return false;
            cancelledCount++;
            lastOutcome = "cancelled";
            lastReason = reason;
            activeCts.Cancel();
            return true;
        }
    }

    public void ResetCooldown()
    {
        lock (gate)
        {
            triggeredSessions.Clear();
            lastAttemptAt = null;
        }
    }

    public object Status(RuntimeSettings cfg, string? targetModel)
    {
        lock (gate)
        {
            return new
            {
                mode = cfg.VoicePreparationMode,
                profile = cfg.VoicePreparationProfile,
                targetModel = targetModel ?? lastTargetModel,
                active = activeCts is { IsCancellationRequested: false },
                lastOutcome,
                lastReason,
                lastAttemptUtc,
                startedCount,
                coalescedCount,
                cancelledCount,
                blockedCount
            };
        }
    }
}
