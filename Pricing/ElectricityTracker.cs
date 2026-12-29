using System.Diagnostics;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Pricing;

public sealed record ElectricityTelemetry(
    decimal? PricePerKwh = null,
    decimal? BasePriceMonthly = null,
    double? DesktopPowerWatts = null,
    double? DesktopEnergyKwh = null,
    double? HouseDailyEnergyKwh = null,
    string? Currency = null,
    bool Configured = false);

public sealed record LocalElectricityCost(
    double ActiveKwh,
    double WakeCooldownKwh,
    double TotalKwh,
    decimal ActiveCost,
    decimal WakeCooldownCost,
    decimal TotalCost,
    string Currency,
    string AttributionMode,
    bool PendingAmortization = false);

public sealed record WakeAmortizationResult(
    Guid WakeId,
    IReadOnlyDictionary<Guid, LocalElectricityCost> TurnUpdates,
    double WakeCooldownKwh,
    decimal WakeCooldownCost,
    string Currency,
    bool PriceKnown);

/// <summary>
/// Tracks local inference electricity usage and cost using two modes:
/// 1. Desktop already running (unclaimed/revoked): marginal GPU power above idle baseline, PSU-adjusted.
/// 2. Gateway-owned wake (pending/claimed): complete desktop wall energy from HA energy/power sensors,
///    amortizing wake and cooldown overhead across turns served during that wake session.
/// </summary>
public sealed class ElectricityTracker(TimeProvider? clock = null)
{
    private readonly TimeProvider time = clock ?? TimeProvider.System;
    private readonly object gate = new();

    private readonly record struct PowerSample(long Timestamp, double Watts);
    private sealed class TrackedTurn
    {
        public Guid Id { get; set; }
        public double ActiveKwh { get; set; }
        public decimal PricePerKwh { get; init; }
        public string Currency { get; init; } = "USD";
    }
    private sealed class WakeSession
    {
        public Guid WakeId { get; init; }
        public double? StartDesktopEnergyKwh { get; set; }
        public double? LatestDesktopEnergyKwh { get; set; }
        public double? LastDesktopPowerWatts { get; set; }
        public long? LastPowerTimestamp { get; set; }
        public double IntegratedPowerKwh { get; set; }
        public List<TrackedTurn> Turns { get; } = [];
    }

    private readonly List<PowerSample> gpuSamples = [];
    private double? idleGpuWatts;
    private double? latestGpuWatts;
    private long? latestGpuAt;

    private ElectricityTelemetry telemetry = new();
    private DateTimeOffset? telemetryUpdatedAt;
    private WakeSession? activeWake;

    public void UpdateTelemetry(ElectricityTelemetry next)
    {
        lock (gate)
        {
            var now = time.GetTimestamp();
            if (activeWake is not null)
            {
                IntegrateWakePowerLocked(activeWake, now);
                if (next.DesktopEnergyKwh is double energy && double.IsFinite(energy) && energy >= 0)
                {
                    activeWake.StartDesktopEnergyKwh ??= energy;
                    activeWake.LatestDesktopEnergyKwh = energy;
                }
                if (next.DesktopPowerWatts is double watts && double.IsFinite(watts) && watts >= 0)
                {
                    activeWake.LastDesktopPowerWatts = watts;
                    activeWake.LastPowerTimestamp = now;
                }
            }
            telemetry = new ElectricityTelemetry(
                PricePerKwh: ValidDecimal(next.PricePerKwh, 0m, 100m),
                BasePriceMonthly: ValidDecimal(next.BasePriceMonthly, 0m, 100000m),
                DesktopPowerWatts: ValidDouble(next.DesktopPowerWatts, 0, 50000),
                DesktopEnergyKwh: ValidDouble(next.DesktopEnergyKwh, 0, 1_000_000_000),
                HouseDailyEnergyKwh: ValidDouble(next.HouseDailyEnergyKwh, 0, 100_000),
                Currency: NormalizeCurrency(next.Currency),
                Configured: next.Configured || ValidDecimal(next.PricePerKwh, 0m, 100m) is not null);
            telemetryUpdatedAt = time.GetUtcNow();
        }
    }

    public ElectricityTelemetry CurrentTelemetry
    {
        get { lock (gate) return telemetry; }
    }

    public void ObserveGpuPower(int? milliwatts, bool localWorkActive)
    {
        if (milliwatts is not int mw || mw < 0 || mw > 2_000_000) return;
        double watts = mw / 1000.0;
        lock (gate)
        {
            var now = time.GetTimestamp();
            latestGpuWatts = watts;
            latestGpuAt = now;
            gpuSamples.Add(new PowerSample(now, watts));
            // Retain 5 minutes of samples.
            while (gpuSamples.Count > 2 && time.GetElapsedTime(gpuSamples[0].Timestamp, now).TotalSeconds > 300)
                gpuSamples.RemoveAt(0);
            if (!localWorkActive)
            {
                idleGpuWatts = idleGpuWatts is double baseline
                    ? baseline * 0.85 + watts * 0.15
                    : watts;
            }
        }
    }

    /// <summary>
    /// Synchronizes wake-session tracking with PowerCoordinator ownership.
    /// Returns a WakeAmortizationResult when an owned wake session closes.
    /// </summary>
    public WakeAmortizationResult? SyncWakeOwnership(string ownershipState, Guid? wakeId, RuntimeSettings cfg)
    {
        lock (gate)
        {
            if (ownershipState is "pending" or "claimed" && wakeId is Guid id && id != Guid.Empty)
            {
                if (activeWake is not null && activeWake.WakeId == id)
                    return null;

                WakeAmortizationResult? closed = activeWake is not null
                    ? CloseWakeSessionLocked(activeWake, cfg)
                    : null;

                var now = time.GetTimestamp();
                activeWake = new WakeSession
                {
                    WakeId = id,
                    StartDesktopEnergyKwh = telemetry.DesktopEnergyKwh,
                    LatestDesktopEnergyKwh = telemetry.DesktopEnergyKwh,
                    LastDesktopPowerWatts = telemetry.DesktopPowerWatts,
                    LastPowerTimestamp = telemetry.DesktopPowerWatts is not null ? now : null
                };
                return closed;
            }
            else if (activeWake is not null)
            {
                var closed = CloseWakeSessionLocked(activeWake, cfg);
                activeWake = null;
                return closed;
            }
            return null;
        }
    }

    /// <summary>
    /// Updates a tracked wake-session turn ID when SpeculativeHandover adopts an isolated
    /// local observation under the parent request's persisted HistoryRow ID.
    /// </summary>
    public void RebindTurnId(Guid oldId, Guid newId)
    {
        if (oldId == newId) return;
        lock (gate)
        {
            if (activeWake is null) return;
            foreach (var turn in activeWake.Turns)
            {
                if (turn.Id == oldId) turn.Id = newId;
            }
        }
    }

    /// <summary>
    /// Computes and records electricity cost for a completed local inference turn.
    /// Returns null when electricity pricing is not configured or power data is unavailable.
    /// </summary>
    public LocalElectricityCost? RecordLocalTurn(
        Guid requestId,
        long startedTimestamp,
        double durationSeconds,
        RuntimeSettings cfg,
        string ownershipState,
        Guid? wakeId)
    {
        if (!double.IsFinite(durationSeconds) || durationSeconds <= 0) return null;
        lock (gate)
        {
            if (telemetry.PricePerKwh is not decimal pricePerKwh) return null;
            var currency = telemetry.Currency ?? cfg.Currency;
            var now = time.GetTimestamp();
            double psuEff = Math.Clamp(cfg.ElectricityPsuEfficiencyPercent, 50, 100) / 100.0;

            bool owned = ownershipState is "pending" or "claimed" && wakeId is Guid id && id != Guid.Empty;
            if (owned)
            {
                if (activeWake is null || activeWake.WakeId != wakeId!.Value)
                {
                    activeWake = new WakeSession
                    {
                        WakeId = wakeId!.Value,
                        StartDesktopEnergyKwh = telemetry.DesktopEnergyKwh,
                        LatestDesktopEnergyKwh = telemetry.DesktopEnergyKwh,
                        LastDesktopPowerWatts = telemetry.DesktopPowerWatts,
                        LastPowerTimestamp = telemetry.DesktopPowerWatts is not null ? now : null
                    };
                }
                IntegrateWakePowerLocked(activeWake, now);
                double activeKwh = EstimateOwnedActiveKwhLocked(startedTimestamp, now, durationSeconds, psuEff);
                var tracked = new TrackedTurn
                {
                    Id = requestId,
                    ActiveKwh = activeKwh,
                    PricePerKwh = pricePerKwh,
                    Currency = currency
                };
                activeWake.Turns.Add(tracked);
                decimal activeCost = (decimal)activeKwh * pricePerKwh;
                return new LocalElectricityCost(
                    ActiveKwh: activeKwh,
                    WakeCooldownKwh: 0,
                    TotalKwh: activeKwh,
                    ActiveCost: activeCost,
                    WakeCooldownCost: 0m,
                    TotalCost: activeCost,
                    Currency: currency,
                    AttributionMode: "owned_wake",
                    PendingAmortization: true);
            }

            // Desktop already running: marginal GPU power above idle baseline, adjusted for PSU efficiency.
            double? avgGpuW = AverageGpuWattsLocked(startedTimestamp, now);
            if (avgGpuW is null) return null;
            double baselineW = idleGpuWatts ?? 0;
            double marginalGpuW = Math.Max(0, avgGpuW.Value - baselineW);
            double marginalWallW = marginalGpuW / psuEff;
            double kwh = marginalWallW * durationSeconds / 3_600_000.0;
            decimal cost = (decimal)kwh * pricePerKwh;
            return new LocalElectricityCost(
                ActiveKwh: kwh,
                WakeCooldownKwh: 0,
                TotalKwh: kwh,
                ActiveCost: cost,
                WakeCooldownCost: 0m,
                TotalCost: cost,
                Currency: currency,
                AttributionMode: "marginal_gpu",
                PendingAmortization: false);
        }
    }

    public object Status(RuntimeSettings cfg)
    {
        lock (gate)
        {
            return new
            {
                configured = telemetry.Configured,
                pricePerKwh = telemetry.PricePerKwh,
                basePriceMonthly = telemetry.BasePriceMonthly,
                desktopPowerWatts = telemetry.DesktopPowerWatts,
                desktopEnergyKwh = telemetry.DesktopEnergyKwh,
                houseDailyEnergyKwh = telemetry.HouseDailyEnergyKwh,
                currency = telemetry.Currency ?? cfg.Currency,
                psuEfficiencyPercent = cfg.ElectricityPsuEfficiencyPercent,
                gpuPowerWatts = latestGpuWatts is double w && latestGpuAt is long t && time.GetElapsedTime(t).TotalSeconds <= 15 ? Math.Round(w, 2) : (double?)null,
                idleGpuBaselineWatts = idleGpuWatts is double b ? Math.Round(b, 2) : (double?)null,
                activeWakeSession = activeWake is not null,
                activeWakeTurns = activeWake?.Turns.Count ?? 0,
                updatedAt = telemetryUpdatedAt
            };
        }
    }

    private void IntegrateWakePowerLocked(WakeSession session, long now)
    {
        if (session.LastDesktopPowerWatts is double watts && session.LastPowerTimestamp is long prev)
        {
            double elapsedSeconds = time.GetElapsedTime(prev, now).TotalSeconds;
            if (elapsedSeconds > 0 && elapsedSeconds <= 3600)
            {
                session.IntegratedPowerKwh += watts * elapsedSeconds / 3_600_000.0;
            }
        }
        session.LastPowerTimestamp = now;
    }

    private double EstimateOwnedActiveKwhLocked(long startedTimestamp, long now, double durationSeconds, double psuEff)
    {
        // Prefer desktop wall power during the turn; fall back to total GPU power / PSU efficiency.
        if (telemetry.DesktopPowerWatts is double wallW && wallW > 0)
            return wallW * durationSeconds / 3_600_000.0;
        double? avgGpuW = AverageGpuWattsLocked(startedTimestamp, now);
        if (avgGpuW is double gpuW && gpuW > 0)
            return (gpuW / psuEff) * durationSeconds / 3_600_000.0;
        return 0;
    }

    private double? AverageGpuWattsLocked(long startedTimestamp, long now)
    {
        double sum = 0;
        int count = 0;
        foreach (var s in gpuSamples)
        {
            if (s.Timestamp >= startedTimestamp && s.Timestamp <= now)
            {
                sum += s.Watts;
                count++;
            }
        }
        if (count > 0) return sum / count;
        if (latestGpuWatts is double latest && latestGpuAt is long t && time.GetElapsedTime(t, now).TotalSeconds <= 15)
            return latest;
        return null;
    }

    private WakeAmortizationResult CloseWakeSessionLocked(WakeSession session, RuntimeSettings cfg)
    {
        var now = time.GetTimestamp();
        IntegrateWakePowerLocked(session, now);
        var currency = telemetry.Currency ?? cfg.Currency;
        var price = telemetry.PricePerKwh;

        double sessionTotalKwh = 0;
        if (session.StartDesktopEnergyKwh is double start &&
            session.LatestDesktopEnergyKwh is double end &&
            end >= start &&
            end - start <= 50.0)
        {
            sessionTotalKwh = end - start;
        }
        else if (session.IntegratedPowerKwh > 0)
        {
            sessionTotalKwh = session.IntegratedPowerKwh;
        }

        double sumActiveKwh = session.Turns.Sum(t => t.ActiveKwh);
        double wakeCooldownKwh = Math.Max(0, sessionTotalKwh - sumActiveKwh);
        var updates = new Dictionary<Guid, LocalElectricityCost>();

        if (session.Turns.Count > 0)
        {
            double perTurnOverheadKwh = wakeCooldownKwh / session.Turns.Count;
            foreach (var turn in session.Turns)
            {
                decimal rate = price ?? turn.PricePerKwh;
                string turnCurrency = turn.Currency;
                double activeKwh = turn.ActiveKwh;
                double totalKwh = activeKwh + perTurnOverheadKwh;
                decimal activeCost = (decimal)activeKwh * rate;
                decimal overheadCost = (decimal)perTurnOverheadKwh * rate;
                if (turn.Id != Guid.Empty)
                {
                    updates[turn.Id] = new LocalElectricityCost(
                        ActiveKwh: activeKwh,
                        WakeCooldownKwh: perTurnOverheadKwh,
                        TotalKwh: totalKwh,
                        ActiveCost: activeCost,
                        WakeCooldownCost: overheadCost,
                        TotalCost: activeCost + overheadCost,
                        Currency: turnCurrency,
                        AttributionMode: "owned_wake",
                        PendingAmortization: false);
                }
            }
        }

        decimal overheadTotalCost = price is decimal p ? (decimal)wakeCooldownKwh * p : 0m;
        return new WakeAmortizationResult(
            WakeId: session.WakeId,
            TurnUpdates: updates,
            WakeCooldownKwh: wakeCooldownKwh,
            WakeCooldownCost: overheadTotalCost,
            Currency: currency,
            PriceKnown: price is not null);
    }

    private static decimal? ValidDecimal(decimal? value, decimal min, decimal max) =>
        value is decimal v && v >= min && v <= max ? v : null;

    private static double? ValidDouble(double? value, double min, double max) =>
        value is double v && double.IsFinite(v) && v >= min && v <= max ? v : null;

    private static string? NormalizeCurrency(string? value)
    {
        if (string.IsNullOrWhiteSpace(value)) return null;
        var s = value.Trim().ToUpperInvariant();
        return s is "EUR" or "USD" or "GBP" or "CHF" or "CAD" or "AUD" ? s : null;
    }
}
