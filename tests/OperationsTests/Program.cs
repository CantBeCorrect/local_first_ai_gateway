using System.Net;
using System.Text.Json;
using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Pricing;
using LocalFirstAiGateway.Scheduling;
using LocalFirstAiGateway.Statistics;
using Microsoft.Extensions.Logging.Abstractions;

static void Check(bool value,string label) { if(!value) throw new Exception(label); }
var dir=Path.Combine(Path.GetTempPath(),"gateway-operations-"+Guid.NewGuid());
Directory.CreateDirectory(dir);
try {
    var clock=new FakeClock();
    var cfg=new RuntimeSettings { CloudDailyBudgetCents=100, PricingRefreshHours=1, PricingMaxAgeHours=2 };
    var p=new CloudProvider("p","https://api.openai.com/v1/chat/completions","secret",true,4,[]);
    var m=new CloudModel("m","example-model");
    var r=new CloudProvider("r","https://openrouter.ai/api/v1/chat/completions","secret2",true,4,[]);
    var rm=new CloudModel("rm","openai/example-model");
    cfg=cfg with {Providers=[p with {Models=[m]},r with {Models=[rm]}]};
    var handler=new MockCatalog(); using var http=new HttpClient(handler);
    var path=Path.Combine(dir,"pricing.json");
    var catalog=new PriceCatalog(path,http,NullLogger.Instance,clock);
    Check(catalog.Quote(cfg,p,m).Input is null,"No price before refresh");
    await catalog.RefreshAsync(cfg,false,CancellationToken.None);
    Check(handler.Requests==2,"Both public catalogues fetched");
    Check(catalog.Quote(cfg,p,m) is {Input:1m,Output:2m,Source:"litellm"},"Direct provider price per million");
    Check(catalog.Quote(cfg,r,rm) is {Input:3m,Output:4m,Source:"openrouter"},"OpenRouter rate differs from direct rate");
    Check(catalog.Quote(cfg,p with {Endpoint="https://api.openai.com.example.invalid/v1/chat/completions"},m).Input is null,"No hostname spoofing");
    Check(catalog.Quote(cfg,p,m with {Model="other-model"}).Input is null,"No fuzzy model matching");
    Check(catalog.Quote(cfg,p,m with {InputUsdPerMillion=0,OutputUsdPerMillion=8}) is {Input:0m,Output:8m,Source:"manual"},"Manual override wins including zero");
    Check(catalog.Quote(cfg,p,m with {InputUsdPerMillion=1}).Output is null,"Partial override stays unknown");
    Check(catalog.Quote(cfg with {AutomaticPricingEnabled=false},p,m).Input is null,"Disabled automatic prices");
    var restored=new PriceCatalog(path,http,NullLogger.Instance,clock);
    Check(restored.Quote(cfg,p,m).Input==1m,"Cached price survives restart");
    var ledger=new UsageLedger(Path.Combine(dir,"usage.json"),NullLogger.Instance,clock);
    var effective=restored.Effective(cfg,p,m);
    Check(ledger.TryBegin(cfg,p,effective,"cold",out var ticket),"Auto price permits budgeted request");
    clock.Advance(3601); handler.InputPrice="0.000005";
    await restored.RefreshAsync(cfg,false,CancellationToken.None);
    Check(restored.Quote(cfg,p,m).Input==5m,"Refresh updates effective rate");
    ledger.Finish(cfg,ticket!,effective,true,false,1000,1000,1);
    var stats=JsonSerializer.SerializeToElement(ledger.Snapshot(cfg),SettingsStore.Json);
    Check(stats.GetProperty("today").GetProperty("cloud").GetProperty("knownCostUsd").GetDecimal()==0.003m,"In-flight request uses original price snapshot");
    handler.Fail=true; clock.Advance(3601);
    await restored.RefreshAsync(cfg,true,CancellationToken.None);
    Check(restored.Quote(cfg,p,m).Input==5m,"Refresh failure retains recent cache");
    clock.Advance(3601);
    Check(restored.Quote(cfg,p,m) is {Input:null,Output:null,Stale:true},"Stale price is unknown");
    Check(!ledger.TryBegin(cfg,p,restored.Effective(cfg,p,m),"cold",out _),"Budget rejects stale price");

    var op=new Operations(clock);
    Check(op.ClaimCheck(cfg),"Initial automatic check");
    Check(!op.ClaimCheck(cfg),"Check interval throttled");
    clock.Advance(cfg.UpdateCheckIntervalSeconds);
    Check(op.ClaimCheck(cfg),"Check interval elapsed");
    Check(!op.ClaimCheck(cfg with {AutomaticUpdatesEnabled=false}),"Automatic checks disabled");
    op.RequestCheck(); Check(op.ClaimCheck(cfg with {AutomaticUpdatesEnabled=false}),"Manual check remains possible");
    Check(!op.ClaimCheck(cfg with {AutomaticUpdatesEnabled=false}),"Manual request consumed");
    op.StartMaintenance(30); Check(op.Blocked && op.GatewayBlocked,"Maintenance blocks admission");
    Check(op.BeginDeployment(30,true) is null,"Busy deployment rejected");
    clock.Advance(31); Check(!op.Blocked && !op.GatewayBlocked,"Maintenance expires");
    var lease=op.BeginDeployment(30,false); Check(lease.HasValue && op.Blocked && op.GatewayBlocked,"Deployment reservation blocks admission");
    Check(op.BeginDeployment(30,false) is null && !op.EndDeployment(Guid.NewGuid()),"Reservation exclusive and lease checked");
    op.StartMaintenance(30); Check(op.EndDeployment(lease!.Value) && op.Blocked,"Releasing deployment preserves maintenance");
    op.StopMaintenance(); Check(!op.Blocked,"Resume clears maintenance");
    Check(op.BeginDeployment(30,false).HasValue,"Second deployment"); clock.Advance(31); Check(!op.Blocked,"Deployment expires");

    var reservationPath=Path.Combine(dir,"windows-reservation");
    var windows=new Operations(clock,reservationPath);
    var windowsId=Guid.NewGuid();
    Check(Operations.ValidRelease("v1.2.0") && !Operations.ValidRelease("v01.2.0") && !Operations.ValidRelease("v1.2.0-rc1"),"Stable version validation");
    Check(!windows.BeginWindowsUpdate(windowsId,true),"Active inference denies Windows update");
    var linuxLease=windows.BeginDeployment(30,false);
    Check(linuxLease.HasValue && !windows.BeginWindowsUpdate(windowsId,false),"Linux deployment excludes Windows update");
    Check(windows.EndDeployment(linuxLease!.Value),"Release Linux deployment");
    Check(windows.BeginWindowsUpdate(windowsId,false) && windows.Blocked && !windows.GatewayBlocked,"Reserve Windows maintenance without blocking Linux gateway cloud fallback");
    Check(windows.BeginWindowsUpdate(windowsId,false),"Idempotent reservation after lost response");
    Check(!windows.BeginWindowsUpdate(Guid.NewGuid(),false) && windows.BeginDeployment(30,false) is null,"Reservation excludes other deployments");
    clock.Advance(7200);
    windows=new Operations(clock,reservationPath);
    Check(windows.WindowsUpdateActive && windows.Blocked && !windows.GatewayBlocked && windows.WindowsLease==windowsId,"Interrupted reservation survives time and restart");
    Check(!windows.EndWindowsUpdate(Guid.NewGuid()),"Wrong ID cannot release");
    Check(windows.EndWindowsUpdate(windowsId) && !windows.Blocked && !new Operations(clock,reservationPath).Blocked,"Verified release persists");
    File.WriteAllText(reservationPath,"corrupt");
    try { _=new Operations(clock,reservationPath); throw new Exception("Corrupt reservation must fail closed"); } catch(InvalidDataException) { }
    File.Delete(reservationPath);

    // Version-aware hinting, manual requests, bounded update-before-restore and audit persistence.
    var update=new Operations(clock,Path.Combine(dir,"hint-reservation"));
    var ucfg=cfg with {WindowsAutomaticUpdatesEnabled=true,WindowsUpdateCheckIntervalSeconds=900,WindowsUpdateBeforeRestore=true};
    Check(update.ShouldNotifyWindows(ucfg,"v1.3.1","v1.3.0"),"First mismatched heartbeat requests update");
    Check(!update.ShouldNotifyWindows(ucfg,"v1.3.1","v1.3.0"),"Hints throttled");
    update.ReportWindowsUpdate("v1.3.0","v1.3.1","downloading");
    Check(update.DelayForWindowsUpdate(ucfg,"v1.3.1"),"Opt-in bounded restoration delay");
    clock.Advance(301); update.ReportWindowsUpdate("v1.3.0","v1.3.1","downloading");
    Check(!update.DelayForWindowsUpdate(ucfg,"v1.3.1"),"Repeated reports cannot extend delay");
    update.ReportWindowsUpdate("v1.3.0","v1.3.1","signature_failed");
    var journal=new UpdateJournal(Path.Combine(dir,"hint-reservation.events.json"),clock);
    Check(journal.Snapshot().Any(x=>x.State=="signature_failed"),"Security event survives restart");
    update.RequestWindowsCheck();
    Check(!update.ShouldNotifyWindows(ucfg with {WindowsAutomaticUpdatesEnabled=false},"v1.3.1","v1.3.0"),"Disabled update cannot be forced by hint");
    Check(update.ShouldNotifyWindows(ucfg,"v1.3.1","v1.3.0"),"Manual check triggers once enabled");
    update.ReportWindowsUpdate("v1.3.1","v1.3.1","checking");
    clock.Advance(61);
    Check(!update.ShouldNotifyWindows(ucfg,"v1.3.1","v1.3.1"),"Equal versions honor interval");
    clock.Advance(840);
    Check(update.ShouldNotifyWindows(ucfg,"v1.3.1","v1.3.1"),"Configured interval elapses");

    var scheduler=new InferenceScheduler(4,TimeSpan.FromSeconds(30),clock);
    using var active=await scheduler.AcquireAsync("/api/chat",InferencePriority.Normal,CancellationToken.None);
    var firstId=Guid.NewGuid();var secondId=Guid.NewGuid();
    var first=scheduler.AcquireAsync("/api/chat",InferencePriority.Background,CancellationToken.None,"balanced",true,120,firstId);
    var second=scheduler.AcquireAsync("/api/chat",InferencePriority.Normal,CancellationToken.None,"private",false,120,secondId);
    Check(scheduler.Reprioritize(firstId,InferencePriority.Interactive),"Waiting reprioritization");
    var waiting=scheduler.Snapshot().Waiting;
    Check(waiting[0].Id==firstId && waiting[0].AllowCloud && !waiting[1].AllowCloud,"Priority changes order, not privacy");
    Check(!scheduler.Cancel(active!.Id),"Cannot cancel active request");
    Check(scheduler.Cancel(firstId),"Cancel waiting request");
    try { await first; throw new Exception("Expected cancellation"); } catch(QueueCancelledException) { }
    Check(scheduler.ClearWaiting()==1,"Clear only waiting requests");
    try { await second; throw new Exception("Expected cancellation"); } catch(QueueCancelledException) { }
    Check(scheduler.Snapshot().Active && scheduler.Snapshot().Queue==0,"Active request survives clear");

    // LogRingBuffer: per-source eviction, secret scrubbing, agent source validation, filtering, and duration parsing.
    var logBuf = new LocalFirstAiGateway.Statistics.LogRingBuffer(maxPerSource: 10);
    var tBase = new DateTimeOffset(2026, 12, 22, 10, 0, 0, TimeSpan.Zero);
    for (int i = 0; i < 15; i++)
        logBuf.Add("ollama_stdout", "info", null, $"ollama line {i}", tBase.AddSeconds(i));
    logBuf.Add("gateway", "warning", "LocalFirstAiGateway.Power", "Auth failed with Bearer supersecrettoken12345 and api_key=sk-12345", tBase.AddSeconds(20));
    var badBatch = new LocalFirstAiGateway.Statistics.AgentLogBatchRequest([
        new LocalFirstAiGateway.Statistics.AgentLogEntryInput("gateway", tBase, "info", null, "spoofed")
    ]);
    Check(logBuf.IngestAgentBatch(badBatch, out var batchErr) < 0 && batchErr is not null, "Agent cannot spoof gateway source");
    var goodBatch = new LocalFirstAiGateway.Statistics.AgentLogBatchRequest([
        new LocalFirstAiGateway.Statistics.AgentLogEntryInput("agent", tBase.AddSeconds(18), "info", null, "Agent started"),
        new LocalFirstAiGateway.Statistics.AgentLogEntryInput("ollama_stderr", tBase.AddSeconds(21), "error", null, "CUDA out of memory")
    ]);
    Check(logBuf.IngestAgentBatch(goodBatch, out batchErr) == 2 && batchErr is null, "Valid agent log batch should ingest");
    var allRes = logBuf.Query("all", null, null, null, null, null, 100);
    Check(allRes.Sources["ollama_stdout"].Count == 10 && allRes.Sources["gateway"].Count == 1, "Per-source eviction must isolate noisy sources");
    var gwOnly = logBuf.Query("gateway", "warning", null, null, "Bearer", null, 10);
    Check(gwOnly.Returned == 1 && !gwOnly.Entries[0].Message.Contains("supersecrettoken12345") && !gwOnly.Entries[0].Message.Contains("sk-12345") && gwOnly.Entries[0].Message.Contains("[redacted]"), "Secrets must be scrubbed");
    var ollamaAlias = logBuf.Query("ollama", "error", tBase.AddSeconds(15), null, "CUDA", null, 10);
    Check(ollamaAlias.Returned == 1 && ollamaAlias.Entries[0].Source == "ollama_stderr", "Ollama alias and error/time/substring filtering must work");
    Check(LocalFirstAiGateway.Statistics.LogRingBuffer.TryParseSince("30m", tBase, out var thirtyAgo) && thirtyAgo == tBase.AddMinutes(-30), "Relative duration parsing");
    Check(!LocalFirstAiGateway.Statistics.LogRingBuffer.TryParseSince("not-a-date", tBase, out _), "Invalid duration must fail");

    Console.WriteLine("Pricing, maintenance, scheduler, and log ring buffer operations regression tests passed.");
} finally { Directory.Delete(dir,true); }
sealed class FakeClock : TimeProvider {
    private long seconds;
    public override long TimestampFrequency=>1;
    public override long GetTimestamp()=>seconds;
    public override DateTimeOffset GetUtcNow()=>new DateTimeOffset(2026,12,1,0,0,0,TimeSpan.Zero).AddSeconds(seconds);
    public void Advance(int value)=>seconds+=value;
}
sealed class MockCatalog : HttpMessageHandler {
    public int Requests; public bool Fail; public string InputPrice="0.000001";
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage req,CancellationToken ct) {
        Requests++;
        if(req.Headers.Authorization is not null || req.Method!=HttpMethod.Get || req.Content is not null) throw new Exception("Catalogue request exposed private data");
        if(Fail) return Task.FromResult(new HttpResponseMessage(HttpStatusCode.ServiceUnavailable));
        var payload=req.RequestUri!.Host switch {
            "raw.githubusercontent.com"=>"{\"example-model\":{\"litellm_provider\":\"openai\",\"input_cost_per_token\":"+InputPrice+",\"output_cost_per_token\":0.000002}}",
            "openrouter.ai"=>"{\"data\":[{\"id\":\"openai/example-model\",\"pricing\":{\"prompt\":\"0.000003\",\"completion\":\"0.000004\"}}]}",
            _=>throw new Exception("Unexpected catalogue endpoint")
        };
        return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK){Content=new StringContent(payload)});
    }
}
