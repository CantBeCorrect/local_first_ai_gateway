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
    Console.WriteLine("Usage and budget regression tests passed.");
} finally { Directory.Delete(dir,true); }
sealed class FakeClock : TimeProvider {
    private DateTimeOffset now=new(2026,12,1,0,0,0,TimeSpan.Zero);
    public override DateTimeOffset GetUtcNow()=>now;
    public void Advance(int days)=>now=now.AddDays(days);
}
