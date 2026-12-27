using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Statistics;

// Daily aggregates only. No prompts, responses, tokens themselves, or user identifiers are persisted.
public sealed class UsageRow
{
    public string Day { get; set; } = "";
    public string Provider { get; set; } = "";
    public string Model { get; set; } = "";
    public long Attempts { get; set; }
    public long Successes { get; set; }
    public long Failures { get; set; }
    public long UnknownCost { get; set; }
    public long InputTokens { get; set; }
    public long OutputTokens { get; set; }
    public decimal KnownCostUsd { get; set; }
    public double SuccessfulSeconds { get; set; }
    public double LocalActiveKwh { get; set; }
    public double LocalWakeCooldownKwh { get; set; }
    public decimal LocalActiveCost { get; set; }
    public decimal LocalWakeCooldownCost { get; set; }
    public decimal LocalBasePriceShare { get; set; }
    public string? LocalCostCurrency { get; set; }
    public Dictionary<string,long> Reasons { get; set; } = new();
}
public sealed record UsageTicket(string Day, string Provider, string Model);
public sealed record UsageTotals(long Attempts, long Successes, long Failures, long UnknownCost,
    long InputTokens, long OutputTokens, decimal KnownCostUsd, double? AverageLatencySeconds, decimal? KnownCostEur=null,
    double LocalActiveKwh=0, double LocalWakeCooldownKwh=0, double LocalTotalKwh=0,
    decimal LocalActiveCost=0m, decimal LocalWakeCooldownCost=0m, decimal LocalBasePriceShare=0m,
    decimal LocalTotalCost=0m, string? LocalCostCurrency=null);

public sealed class UsageLedger
{
    private readonly object gate = new();
    private readonly string path;
    private readonly ILogger log;
    private readonly TimeProvider clock;
    private readonly Func<RuntimeSettings,decimal?> exchangeRate;
    private List<UsageRow> rows = [];
    private bool healthy = true;
    public UsageLedger(string path, ILogger log, TimeProvider? clock = null,Func<RuntimeSettings,decimal?>? exchangeRate=null)
    {
        this.path = path; this.log = log; this.clock = clock ?? TimeProvider.System;
        this.exchangeRate=exchangeRate??(cfg=>cfg.UsdToEurRateMicros>0?cfg.UsdToEurRateMicros/1000000m:null);
        try {
            if (File.Exists(path)) {
                var loaded = JsonSerializer.Deserialize<List<UsageRow>>(File.ReadAllText(path), SettingsStore.Json) ?? throw new JsonException();
                if (loaded.Any(r => r is null || r.Provider is null || r.Model is null || r.Reasons is null ||
                    !DateOnly.TryParseExact(r.Day,"yyyy-MM-dd",System.Globalization.CultureInfo.InvariantCulture,System.Globalization.DateTimeStyles.None,out _) ||
                    r.Attempts < 0 || r.Successes < 0 || r.Failures < 0 || r.UnknownCost < 0 || r.UnknownCost > r.Attempts ||
                    r.InputTokens < 0 || r.OutputTokens < 0 || r.KnownCostUsd < 0 || !double.IsFinite(r.SuccessfulSeconds) || r.SuccessfulSeconds < 0 ||
                    !double.IsFinite(r.LocalActiveKwh) || r.LocalActiveKwh < 0 || !double.IsFinite(r.LocalWakeCooldownKwh) || r.LocalWakeCooldownKwh < 0 ||
                    r.LocalActiveCost < 0 || r.LocalWakeCooldownCost < 0 || r.LocalBasePriceShare < 0))
                    throw new JsonException("Invalid usage aggregates.");
                rows = loaded;
            }
        } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException) {
            healthy = false; log.LogError("Usage ledger could not be loaded; budgeted cloud routing is blocked.");
        }
    }
    private string Today => clock.GetUtcNow().ToString("yyyy-MM-dd", System.Globalization.CultureInfo.InvariantCulture);
    private UsageRow Row(string day, string provider, string model)
    {
        var row = rows.Find(r => r.Day == day && r.Provider == provider && r.Model == model);
        if (row is not null) return row;
        row = new() { Day = day, Provider = provider, Model = model }; rows.Add(row); return row;
    }
    private void Save(int retentionDays)
    {
        if (!healthy) return; // Do not overwrite an unreadable ledger or pretend persistence succeeded.
        var cutoff = clock.GetUtcNow().AddDays(-retentionDays + 1).ToString("yyyy-MM-dd", System.Globalization.CultureInfo.InvariantCulture);
        rows.RemoveAll(r => string.CompareOrdinal(r.Day, cutoff) < 0);
        var directory = Path.GetDirectoryName(Path.GetFullPath(path))!;
        var temp = Path.Combine(directory, ".usage-" + Guid.NewGuid().ToString("N"));
        try {
            Directory.CreateDirectory(directory);
            var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write, Share = FileShare.None };
            if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
            using (var stream = new FileStream(temp, options)) { JsonSerializer.Serialize(stream, rows, SettingsStore.Json); stream.Flush(true); }
            File.Move(temp, path, true);
        } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) {
            healthy = false; log.LogError("Usage ledger write failed; budgeted cloud routing is blocked until recovery.");
        } finally { try { File.Delete(temp); } catch (IOException) { } catch (UnauthorizedAccessException) { } }
    }
    private static UsageTotals Total(IEnumerable<UsageRow> source)
    {
        var a = source.ToArray(); var successes = a.Sum(x => x.Successes);
        var activeKwh = a.Sum(x => x.LocalActiveKwh);
        var wakeKwh = a.Sum(x => x.LocalWakeCooldownKwh);
        var activeCost = a.Sum(x => x.LocalActiveCost);
        var wakeCost = a.Sum(x => x.LocalWakeCooldownCost);
        var baseShare = a.Sum(x => x.LocalBasePriceShare);
        var localCurrency = a.Select(x => x.LocalCostCurrency).LastOrDefault(c => !string.IsNullOrEmpty(c));
        return new(a.Sum(x => x.Attempts), successes, a.Sum(x => x.Failures), a.Sum(x => x.UnknownCost),
            a.Sum(x => x.InputTokens), a.Sum(x => x.OutputTokens), a.Sum(x => x.KnownCostUsd),
            successes == 0 ? null : Math.Round(a.Sum(x => x.SuccessfulSeconds) / successes, 3),
            LocalActiveKwh: activeKwh,
            LocalWakeCooldownKwh: wakeKwh,
            LocalTotalKwh: activeKwh + wakeKwh,
            LocalActiveCost: activeCost,
            LocalWakeCooldownCost: wakeCost,
            LocalBasePriceShare: baseShare,
            LocalTotalCost: activeCost + wakeCost + baseShare,
            LocalCostCurrency: localCurrency);
    }
    private IEnumerable<UsageRow> Cloud => rows.Where(r => r.Provider.Length > 0);
    private static bool Within(IEnumerable<UsageRow> scope, string prefix, int cents,decimal? rate)
    {
        if (cents == 0) return true;
        var t = Total(scope.Where(r => r.Day.StartsWith(prefix, StringComparison.Ordinal)));
        // Unknown includes in-flight dispatches and ambiguous failures. Fail closed at a budgeted scope.
        return rate is decimal r && r is >=0.01m and <=10m && t.UnknownCost == 0 && t.KnownCostUsd*r < cents / 100m;
    }
    public bool TryBegin(RuntimeSettings cfg, CloudProvider p, CloudModel m, string reason, out UsageTicket? ticket)
    {
        lock (gate) {
            ticket = null; var day = Today; var month = day[..7];
            decimal? rate=cfg.Currency=="USD"?1m:exchangeRate(cfg);
            bool budgeted = cfg.CloudDailyBudgetCents > 0 || cfg.CloudMonthlyBudgetCents > 0 || p.DailyBudgetCents > 0 || p.MonthlyBudgetCents > 0 || m.DailyBudgetCents > 0 || m.MonthlyBudgetCents > 0;
            if (budgeted && (!healthy || m.InputUsdPerMillion is null || m.OutputUsdPerMillion is null)) return false;
            var provider = Cloud.Where(r => r.Provider == p.Id); var model = provider.Where(r => r.Model == m.Id);
            if (!Within(Cloud, day, cfg.CloudDailyBudgetCents,rate) || !Within(Cloud, month, cfg.CloudMonthlyBudgetCents,rate) ||
                !Within(provider, day, p.DailyBudgetCents,rate) || !Within(provider, month, p.MonthlyBudgetCents,rate) ||
                !Within(model, day, m.DailyBudgetCents,rate) || !Within(model, month, m.MonthlyBudgetCents,rate)) return false;
            var row = Row(day, p.Id, m.Id); row.Attempts++; row.UnknownCost++;
            row.Reasons[reason] = row.Reasons.GetValueOrDefault(reason) + 1;
            Save(cfg.UsageRetentionDays);
            if (budgeted && !healthy) return false;
            ticket = new(day,p.Id,m.Id); return true;
        }
    }
    public void Finish(RuntimeSettings cfg, UsageTicket t, CloudModel m, bool success, bool rejected, long? input, long? output, double seconds)
    {
        lock (gate) {
            var row = Row(t.Day,t.Provider,t.Model);
            if (success) { row.Successes++; row.SuccessfulSeconds += seconds; } else row.Failures++;
            if (rejected) row.UnknownCost--;
            else if (input is >= 0 && output is >= 0) {
                row.InputTokens += input.Value; row.OutputTokens += output.Value;
                if (m.InputUsdPerMillion is decimal ip && m.OutputUsdPerMillion is decimal op) {
                    row.KnownCostUsd += (input.Value * ip + output.Value * op) / 1_000_000m;
                    row.UnknownCost--;
                }
            }
            Save(cfg.UsageRetentionDays);
        }
    }
    public void Local(RuntimeSettings cfg, bool success, double seconds, double activeKwh = 0, decimal activeCost = 0m, string? costCurrency = null, decimal? basePriceMonthly = null, double? houseDailyEnergyKwh = null)
    {
        lock (gate) {
            var row = Row(Today,"",""); row.Attempts++;
            if (success) { row.Successes++; row.SuccessfulSeconds += seconds; } else row.Failures++;
            if (double.IsFinite(activeKwh) && activeKwh > 0) row.LocalActiveKwh += activeKwh;
            if (activeCost > 0) row.LocalActiveCost += activeCost;
            if (!string.IsNullOrEmpty(costCurrency)) row.LocalCostCurrency = costCurrency;
            UpdateBaseShareLocked(row, basePriceMonthly, houseDailyEnergyKwh);
            Save(cfg.UsageRetentionDays);
        }
    }
    public void RecordLocalWakeOverhead(RuntimeSettings cfg, double wakeCooldownKwh, decimal wakeCooldownCost, string? costCurrency = null, decimal? basePriceMonthly = null, double? houseDailyEnergyKwh = null)
    {
        if ((!double.IsFinite(wakeCooldownKwh) || wakeCooldownKwh <= 0) && wakeCooldownCost <= 0) return;
        lock (gate) {
            var row = Row(Today,"","");
            if (double.IsFinite(wakeCooldownKwh) && wakeCooldownKwh > 0) row.LocalWakeCooldownKwh += wakeCooldownKwh;
            if (wakeCooldownCost > 0) row.LocalWakeCooldownCost += wakeCooldownCost;
            if (!string.IsNullOrEmpty(costCurrency)) row.LocalCostCurrency = costCurrency;
            UpdateBaseShareLocked(row, basePriceMonthly, houseDailyEnergyKwh);
            Save(cfg.UsageRetentionDays);
        }
    }
    public void UpdateDailyBasePriceShare(RuntimeSettings cfg, decimal? basePriceMonthly, double? houseDailyEnergyKwh, string? costCurrency = null)
    {
        lock (gate) {
            var row = rows.Find(r => r.Day == Today && r.Provider == "" && r.Model == "");
            if (row is null) return;
            var prev = row.LocalBasePriceShare;
            if (!string.IsNullOrEmpty(costCurrency) && string.IsNullOrEmpty(row.LocalCostCurrency)) row.LocalCostCurrency = costCurrency;
            UpdateBaseShareLocked(row, basePriceMonthly, houseDailyEnergyKwh);
            if (row.LocalBasePriceShare != prev) Save(cfg.UsageRetentionDays);
        }
    }
    private void UpdateBaseShareLocked(UsageRow row, decimal? basePriceMonthly, double? houseDailyEnergyKwh)
    {
        if (basePriceMonthly is not decimal monthly || monthly <= 0) return;
        if (houseDailyEnergyKwh is not double houseKwh || !double.IsFinite(houseKwh) || houseKwh <= 0) return;
        double localKwh = row.LocalActiveKwh + row.LocalWakeCooldownKwh;
        if (localKwh <= 0) { row.LocalBasePriceShare = 0m; return; }
        var now = clock.GetUtcNow();
        int daysInMonth = DateTime.DaysInMonth(now.Year, now.Month);
        decimal dailyBase = monthly / daysInMonth;
        decimal ratio = Math.Min(1m, (decimal)localKwh / (decimal)houseKwh);
        row.LocalBasePriceShare = dailyBase * ratio;
    }
    public double Latency(string provider, string model)
    {
        lock (gate) return healthy ? Total(Cloud.Where(r => r.Provider == provider && r.Model == model)).AverageLatencySeconds ?? double.MaxValue : double.MaxValue;
    }
    public object Snapshot(RuntimeSettings cfg)
    {
        lock (gate) {
            var day = Today; var month = day[..7];
            var eur=exchangeRate(cfg); decimal? rate=cfg.Currency=="USD"?1m:eur;
            UsageTotals Display(IEnumerable<UsageRow> input) { var t=Total(input); return t with {KnownCostEur=eur is decimal e?t.KnownCostUsd*e:null}; }
            object Period(string prefix) {
                var matching = rows.Where(r => r.Day.StartsWith(prefix,StringComparison.Ordinal)).ToArray();
                return new { local = Display(matching.Where(r => r.Provider.Length == 0)), cloud = Display(matching.Where(r => r.Provider.Length > 0)),
                    fallbackReasons = matching.SelectMany(r => r.Reasons).GroupBy(x => x.Key).ToDictionary(g => g.Key,g => g.Sum(x => x.Value)),
                    models = matching.Where(r => r.Provider.Length > 0).GroupBy(r => new { r.Provider,r.Model }).Select(g => new { g.Key.Provider,g.Key.Model,usage=Display(g) }).ToArray() };
            }
            return new { healthy, currency = "USD", displayCurrency=cfg.Currency,budgetCurrency=cfg.Currency, utcDate = day, utcMonth = month, today = Period(day), month = Period(month),
                dailyBudgetReached = !healthy && cfg.CloudDailyBudgetCents > 0 || !Within(Cloud,day,cfg.CloudDailyBudgetCents,rate),
                monthlyBudgetReached = !healthy && cfg.CloudMonthlyBudgetCents > 0 || !Within(Cloud,month,cfg.CloudMonthlyBudgetCents,rate) };
        }
    }
    public static (long? Input,long? Output) ReadUsage(JsonNode? response)
    {
        try {
            var usage = response?["usage"];
            var i = usage?["prompt_tokens"]?.GetValue<long>(); var o = usage?["completion_tokens"]?.GetValue<long>();
            return i is >= 0 and <= 1000000000 && o is >= 0 and <= 1000000000 ? (i,o) : (null,null);
        } catch (Exception ex) when (ex is InvalidOperationException or FormatException or OverflowException) { return (null,null); }
    }
}
