using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Pricing;
using LocalFirstAiGateway.Statistics;
using Microsoft.Extensions.Logging.Abstractions;

static void Check(bool value,string label) { if(!value) throw new Exception(label); }
var dir=Path.Combine(Path.GetTempPath(),"gateway-usage-"+Guid.NewGuid());Directory.CreateDirectory(dir);
try {
    var path=Path.Combine(dir,"usage.json");var clock=new FakeClock();
    var cfg=new RuntimeSettings { CloudDailyBudgetCents=1 };
    var p=new CloudProvider("p","https://example.invalid/v1/chat/completions","test",true,4,[]);
    var m=new CloudModel("m","mock",InputUsdPerMillion:1,OutputUsdPerMillion:2);
    var ledger=new UsageLedger(path,NullLogger.Instance,clock);
    Check(!ledger.TryBegin(cfg,p,m with { InputUsdPerMillion=null },"cold",out _),"Unpriced model blocked under budget");
    Check(ledger.TryBegin(cfg,p,m,"cold",out var first),"Priced model admitted");
    Check(!ledger.TryBegin(cfg,p,m,"cold",out _),"In-flight unknown serializes global budget scope");
    ledger.Finish(cfg,first!,m,true,false,4000,3000,2);
    Check(!ledger.TryBegin(cfg,p,m,"cold",out _),"Daily limit reached");
    var restored=new UsageLedger(path,NullLogger.Instance,clock);
    Check(!restored.TryBegin(cfg,p,m,"cold",out _),"Budget survives restart");
    JsonNode snap=JsonSerializer.SerializeToNode(restored.Snapshot(cfg),SettingsStore.Json)!;
    Check(snap["today"]!["cloud"]!["knownCostUsd"]!.GetValue<decimal>()==0.01m,"Exact decimal cost");
    Check(snap["today"]!["cloud"]!["successes"]!.GetValue<int>()==1,"Success count");
    clock.Advance(1);
    Check(restored.TryBegin(cfg,p,m,"cold",out var reject),"New UTC day resets budget");
    restored.Finish(cfg,reject!,m,false,true,null,null,0.1);
    Check(restored.TryBegin(cfg,p,m,"cold",out var failed),"Explicit 429 does not exhaust budget");
    restored.Finish(cfg,failed!,m,false,false,null,null,0.1);
    Check(!restored.TryBegin(cfg,p,m,"cold",out _),"Ambiguous failure blocks budgeted scope");
    var unbudgeted=cfg with {CloudDailyBudgetCents=0};
    Check(restored.TryBegin(unbudgeted,p,m,"cold",out var unknown),"Unlimited routing remains available");
    restored.Finish(unbudgeted,unknown!,m,true,false,null,null,1);
    Check(restored.Latency("p","m")<double.MaxValue,"Latency persisted");
    var scoped=unbudgeted with {CloudMonthlyBudgetCents=1};
    Check(!restored.TryBegin(scoped,p,m,"cold",out _),"Monthly budget across days");
    Check(!restored.TryBegin(unbudgeted,p with {DailyBudgetCents=100},m,"cold",out _),"Provider budget unknown blocks");
    Check(!restored.TryBegin(unbudgeted,p,m with {DailyBudgetCents=100},"cold",out _),"Model budget unknown blocks");
    restored.Local(cfg,true,0.2);
    var (i,o)=UsageLedger.ReadUsage(JsonNode.Parse("{\"usage\":{\"prompt_tokens\":4,\"completion_tokens\":2}}"));
    Check(i==4 && o==2,"Usage response extraction");
    Check(UsageLedger.ReadUsage(JsonNode.Parse("{}")).Input is null,"Missing usage unknown");
    // Crash during cloud dispatch leaves a persistent unresolved charge, rather than zero.
    clock.Advance(1);
    Check(restored.TryBegin(cfg,p,m,"cold",out _),"Start interrupted request");
    Check(!new UsageLedger(path,NullLogger.Instance,clock).TryBegin(cfg,p,m,"cold",out _),"Crash-safe admission");
    File.WriteAllText(path,"invalid");
    Check(!new UsageLedger(path,NullLogger.Instance,clock).TryBegin(cfg,p,m,"cold",out _),"Corrupt ledger fails closed for budgeted traffic");
    using var xml=new MemoryStream(System.Text.Encoding.UTF8.GetBytes("<Envelope><Cube time=\"2026-12-01\"><Cube currency=\"USD\" rate=\"1.25\"/></Cube></Envelope>"));
    Check(ExchangeRates.Parse(xml,new DateTimeOffset(2026,12,1,12,0,0,TimeSpan.Zero)).UsdToEur==0.8m,"ECB quote inverted to USD/EUR");
    var usd=new RuntimeSettings { CloudDailyBudgetCents=100, CloudMonthlyBudgetCents=500, Providers=[p with {DailyBudgetCents=50,Models=[m with {MonthlyBudgetCents=25}]}] };
    var eur=CurrencyBudget.Migrate(usd,usd with {Currency="EUR"},0.8m);
    Check(eur.CloudDailyBudgetCents==80 && eur.CloudMonthlyBudgetCents==400 && eur.Providers[0].DailyBudgetCents==40 && eur.Providers[0].Models[0].MonthlyBudgetCents==20,"Convert all budget scopes");
    try { CurrencyBudget.Migrate(usd,usd with {Currency="EUR"},null); throw new Exception("Missing FX accepted"); } catch(SettingsException) { }
    try { CurrencyBudget.Migrate(usd,usd with {Currency="EUR",CloudDailyBudgetCents=12},0.8m); throw new Exception("Simultaneous budget edit accepted"); } catch(SettingsException) { }
    var euroLedger=new UsageLedger(Path.Combine(dir,"eur.json"),NullLogger.Instance,clock);
    var euroCfg=new RuntimeSettings {Currency="EUR",CloudDailyBudgetCents=1,UsdToEurRateMicros=800000};
    Check(!euroLedger.TryBegin(euroCfg with {UsdToEurRateMicros=0},p,m,"test",out _),"Missing rate blocks budgeted EUR");
    Check(euroLedger.TryBegin(euroCfg,p,m,"test",out var euroTicket),"Fresh manual rate admits EUR budget");
    euroLedger.Finish(euroCfg,euroTicket!,m,true,false,12500,0,1);
    Check(!euroLedger.TryBegin(euroCfg,p,m,"test",out _),"Converted EUR budget reached");
    var euroSnap=JsonSerializer.SerializeToNode(euroLedger.Snapshot(euroCfg),SettingsStore.Json)!;
    Check(euroSnap["today"]!["cloud"]!["knownCostUsd"]!.GetValue<decimal>()==0.0125m && euroSnap["today"]!["cloud"]!["knownCostEur"]!.GetValue<decimal>()==0.01m,"USD records preserved and EUR displayed");

    // Local electricity tracking: marginal GPU (already running) vs owned wake amortization + daily base-price share.
    var elecTracker = new ElectricityTracker(clock);
    var elecCfg = new RuntimeSettings { Currency = "EUR", ElectricityPsuEfficiencyPercent = 80 };
    elecTracker.UpdateTelemetry(new ElectricityTelemetry(
        PricePerKwh: 0.40m,
        BasePriceMonthly: 31.00m,
        DesktopPowerWatts: 180.0,
        DesktopEnergyKwh: 100.000,
        HouseDailyEnergyKwh: 10.0,
        Currency: "EUR",
        Configured: true));
    // Establish 20 W idle GPU baseline, then 220 W during inference -> 200 W marginal GPU / 0.80 PSU = 250 W wall.
    // Over 3600 s = 0.25 kWh -> €0.10.
    elecTracker.ObserveGpuPower(20_000, localWorkActive: false);
    long turnStart = clock.GetTimestamp();
    elecTracker.ObserveGpuPower(220_000, localWorkActive: true);
    var marginal = elecTracker.RecordLocalTurn(Guid.NewGuid(), turnStart, 3600.0, elecCfg, "unclaimed", null);
    Check(marginal is not null && marginal.AttributionMode == "marginal_gpu" && !marginal.PendingAmortization, "Marginal GPU mode when desktop already running");
    Check(Math.Abs(marginal!.ActiveKwh - 0.25) < 0.0001 && Math.Abs(marginal.TotalCost - 0.10m) < 0.0001m, "Marginal GPU energy and cost match PSU-adjusted delta");

    // Owned wake session: 2 turns, total desktop energy delta = 0.010 kWh, active turns = 0.001 kWh each -> 0.008 kWh wake/cooldown -> 0.004 kWh per turn.
    var wakeId = Guid.NewGuid();
    Check(elecTracker.SyncWakeOwnership("pending", wakeId, elecCfg) is null, "Start owned wake session");
    var t1 = Guid.NewGuid();
    var t2 = Guid.NewGuid();
    // Desktop power 180 W * 20 s / 3_600_000 = 0.001 kWh per turn.
    var turn1 = elecTracker.RecordLocalTurn(t1, clock.GetTimestamp(), 20.0, elecCfg, "claimed", wakeId);
    var turn2 = elecTracker.RecordLocalTurn(t2, clock.GetTimestamp(), 20.0, elecCfg, "claimed", wakeId);
    Check(turn1 is not null && turn1.AttributionMode == "owned_wake" && turn1.PendingAmortization, "Owned wake turn starts pending amortization");
    elecTracker.UpdateTelemetry(new ElectricityTelemetry(
        PricePerKwh: 0.40m,
        BasePriceMonthly: 31.00m,
        DesktopPowerWatts: 80.0,
        DesktopEnergyKwh: 100.010,
        HouseDailyEnergyKwh: 10.0,
        Currency: "EUR",
        Configured: true));
    var amortized = elecTracker.SyncWakeOwnership("revoked", null, elecCfg);
    Check(amortized is not null && amortized.TurnUpdates.Count == 2, "Closing owned wake amortizes across both turns");
    Check(Math.Abs(amortized!.WakeCooldownKwh - 0.008) < 0.0001, "Wake + cooldown overhead kWh computed from energy delta");
    Check(!amortized.TurnUpdates[t1].PendingAmortization && Math.Abs(amortized.TurnUpdates[t1].WakeCooldownKwh - 0.004) < 0.0001 && Math.Abs(amortized.TurnUpdates[t1].TotalKwh - 0.005) < 0.0001, "Per-turn amortized wake + cooldown matches");

    // UsageLedger daily base-price share: December has 31 days -> €31 / 31 = €1.00/day.
    // Total local kWh = 0.25 + 0.002 + 0.008 = 0.26 kWh out of 10.0 kWh house daily -> 2.6% of €1.00 = €0.026.
    var elecLedger = new UsageLedger(Path.Combine(dir, "elec.json"), NullLogger.Instance, clock);
    elecLedger.Local(elecCfg, true, 1.0, marginal.ActiveKwh, marginal.ActiveCost, "EUR", 31.00m, 10.0);
    elecLedger.Local(elecCfg, true, 20.0, turn1!.ActiveKwh, turn1.ActiveCost, "EUR", 31.00m, 10.0);
    elecLedger.Local(elecCfg, true, 20.0, turn2!.ActiveKwh, turn2.ActiveCost, "EUR", 31.00m, 10.0);
    elecLedger.RecordLocalWakeOverhead(elecCfg, amortized.WakeCooldownKwh, amortized.WakeCooldownCost, "EUR", 31.00m, 10.0);
    var elecSnap = JsonSerializer.SerializeToNode(elecLedger.Snapshot(elecCfg), SettingsStore.Json)!;
    var localToday = elecSnap["today"]!["local"]!;
    Check(Math.Abs(localToday["localTotalKwh"]!.GetValue<double>() - 0.26) < 0.0001, "Daily local total kWh combines active and wake/cooldown");
    Check(Math.Abs(localToday["localBasePriceShare"]!.GetValue<decimal>() - 0.026m) < 0.0001m, "Daily base-price share proportional to house daily kWh");
    Check(Math.Abs(localToday["localTotalCost"]!.GetValue<decimal>() - (0.10m + 0.004m + 0.026m)) < 0.0002m, "Daily local total cost sums active, wake/cooldown, and base share");

    Console.WriteLine("Usage and budget regression tests passed.");
} finally { Directory.Delete(dir,true); }
sealed class FakeClock : TimeProvider {
    private DateTimeOffset now=new(2026,12,1,0,0,0,TimeSpan.Zero);
    public override DateTimeOffset GetUtcNow()=>now;
    public void Advance(int days)=>now=now.AddDays(days);
}
