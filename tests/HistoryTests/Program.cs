using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Statistics;
using LocalFirstAiGateway.Routing;
using Microsoft.Extensions.Logging.Abstractions;

var folder=Path.Combine(Path.GetTempPath(),Guid.NewGuid().ToString());
Directory.CreateDirectory(folder);
try {
    var path=Path.Combine(folder,"history.sqlite3");
    var store=new RequestHistory(path,NullLogger.Instance);
    HistoryRow Row(Guid id,DateTimeOffset time,string conversation) => new(id,time,time,time,"/api/chat",conversation,"synthetic", "gateway-instant:latest","instant","interactive",true,"cloud","mock","mock-model","local_busy",0.1,0.2,0.3,100,10,0.001m,1,200,"completed");
    int archiveDays = 90;
    var perfStore = new RequestHistory(Path.Combine(folder,"perf.sqlite3"),NullLogger.Instance) {
        Series = new(false, () => archiveDays)
    };
    var baselineStamp = new PerformanceStamp("v1.14.0",9,"v1.14.0",null,"standard");
    var previous = Row(Guid.NewGuid(), DateTimeOffset.UtcNow.AddDays(-31),"should-not-leak") with {
        PromptText="private marker", Stamp=baselineStamp, Profile="voice", CloudDispatchCount=1 };
    perfStore.Record(previous,30,100);
    perfStore.Record(previous with {Id=Guid.NewGuid(),CompletedAt=DateTimeOffset.UtcNow,
        Stamp=baselineStamp with {Release="v1.14.1"}, TotalSeconds=1.234},30,100);
    JsonElement Report(PerformanceFilter filter)
    {
        var report=new PerformanceReport(filter);
        perfStore.CollectPerformance(report, CancellationToken.None);
        return JsonSerializer.SerializeToElement(report.Result(),new JsonSerializerOptions(JsonSerializerDefaults.Web));
    }
    var comparison=Report(new());
    if(comparison.ToString().Contains("private marker") || comparison.ToString().Contains("should-not-leak")
        || comparison.GetProperty("before").GetProperty("counts").GetProperty("requests").GetInt32()!=1
        || comparison.GetProperty("after").GetProperty("times").GetProperty("total").GetProperty("p95").GetInt32()!=1230)
        throw new Exception("Performance aggregation or release attribution failed");
    if (Report(new(Days:7)).GetProperty("before").ValueKind!=JsonValueKind.Null
        || Report(new(Filters:new() {["profile"]="private"})).GetProperty("after").ValueKind!=JsonValueKind.Null)
        throw new Exception("Performance filtering failed");
    archiveDays = 30;
    if (Report(new(Days:90)).GetProperty("before").ValueKind != JsonValueKind.Null)
        throw new Exception("Shorter archive retention must apply before cleanup, even with a longer report window");
    archiveDays = 90;
    if (Report(new()).GetProperty("before").ValueKind == JsonValueKind.Null)
        throw new Exception("Reading a report must not delete daily summaries");
    var offer = new AttemptTimeline(0, .01, .8, null, .82, null, null, null);
    var offerTiming = new HandoverMetrics("speculative", .8, .03, 0, false, false, true, true, 0m, "valid",
        LocalOutcome:"discarded_valid", FallbackTrigger:"first_content_timeout", LocalTimeline:offer,
        CloudTimeline:offer with { Dispatch=.75 }, FirstContentBudgetMilliseconds:750);
    foreach (var lag in new[]{.05, .25})
        perfStore.Record(previous with {Id=Guid.NewGuid(),CompletedAt=DateTimeOffset.UtcNow, Stamp=baselineStamp with {Revision=10},
            Handover=offerTiming with {LocalTimeline=offer with {Offer=.75+lag}}},30,100);
    var report16 = Report(new(GroupBy:"revision"));
    var counters = report16.GetProperty("after").GetProperty("counts");
    if (report16.GetProperty("current").GetString()!="10" || counters.GetProperty("nearMiss").GetInt32()!=1
        || counters.GetProperty("waitExpired").GetInt32()!=2) throw new Exception("Routing comparison lost dispatch timing");
    var correction=previous with {Id=Guid.NewGuid(),CompletedAt=DateTimeOffset.UtcNow,SatelliteKey=new string('a',64),
        Feedback=new("wrong_satellite",new string('b',64))};
    perfStore.Record(correction,30,100);
    if(Report(new(Current:"v1.14.0")).GetProperty("corrections").GetArrayLength()!=1)
        throw new Exception("Missing satellite correction");
    perfStore.Record(correction with {Id=Guid.NewGuid(),CompletedAt=DateTimeOffset.UtcNow.AddDays(-40)},30,100);
    perfStore.Delete(correction.Id);
    if(Report(new(Current:"v1.14.0")).ToString().Contains(new string('b',64)))
        throw new Exception("Archived feedback retained an intended target");
    archiveDays = 0;
    perfStore.Sweep(30,100);
    archiveDays = 90;
    if(Report(new(Current:"v1.14.0")).GetProperty("after").GetProperty("counts").GetProperty("requests").GetInt32()!=2 ||
       Report(new(Current:"v1.14.1")).GetProperty("after").ValueKind==JsonValueKind.Null)
        throw new Exception("Archive cleanup must preserve current raw history");
    perfStore.Delete(null);
    if(Report(new()).GetProperty("after").ValueKind!=JsonValueKind.Null) throw new Exception("Performance clear failed");
    var first=Guid.NewGuid(); var second=Guid.NewGuid(); var expired=Guid.NewGuid();
    store.Record(Row(first,DateTimeOffset.UtcNow.AddSeconds(-5),"a"),30,100);
    store.Record(Row(second,DateTimeOffset.UtcNow,"b"),30,100);
    store.Record(Row(expired,DateTimeOffset.UtcNow.AddDays(-31),"a"),30,100);
    // Open a separate store instance to verify persistence; page size and exact conversation filter.
    var reopened=new RequestHistory(path,NullLogger.Instance);
    JsonElement List(int limit=50,int offset=0,string? conversation=null) => JsonSerializer.SerializeToElement(reopened.List(limit,offset,conversation,null,null,null,30,100),new JsonSerializerOptions(JsonSerializerDefaults.Web));
    var page=List(1); if(page.GetProperty("nextOffset").GetInt32()!=1 || page.GetProperty("requests")[0].GetProperty("id").GetGuid()!=second) throw new Exception("Page order/persistence failed");
    var a=List(conversation:"a").GetProperty("requests"); if(a.GetArrayLength()!=1 || a[0].GetProperty("id").GetGuid()!=first) throw new Exception("Conversation filter or expiry failed");
    if(reopened.Delete(first)!=1 || List(conversation:"a").GetProperty("requests").GetArrayLength()!=0) throw new Exception("Single delete failed");
    if(reopened.Delete(null)!=1 || List().GetProperty("requests").GetArrayLength()!=0) throw new Exception("Clear failed");
    for(int i=0;i<101;i++) reopened.Record(Row(Guid.NewGuid(),DateTimeOffset.UtcNow.AddMilliseconds(i),"cap"),30,100);
    if(List(200).GetProperty("requests").GetArrayLength()!=100) throw new Exception("Row limit failed");
    var secretId=Guid.NewGuid();
    reopened.Record(Row(secretId,DateTimeOffset.UtcNow.AddSeconds(1),"secret") with {HasContent=true,PromptText="private marker",ResponseText="private response"},30,100);
    var metadata=List(conversation:"secret").GetProperty("requests")[0];
    if(!metadata.GetProperty("hasContent").GetBoolean() || metadata.GetProperty("promptText").ValueKind!=JsonValueKind.Null || metadata.GetProperty("responseText").ValueKind!=JsonValueKind.Null) throw new Exception("History list leaked retained text");
    var storedText=JsonSerializer.SerializeToElement(reopened.Content(secretId,30,100));
    if(storedText.GetProperty("promptText").GetString()!="private marker" || storedText.GetProperty("responseText").GetString()!="private response") throw new Exception("Content retrieval failed");
    var raceMetrics=new HandoverMetrics("speculative",0.2,0.1,10,false,false,true,true,0.001m,"valid",true,"discarded_valid");
    reopened.UpdateHandover(secretId,raceMetrics,2);
    var updated=List(conversation:"secret").GetProperty("requests")[0];
    if(updated.GetProperty("handover").GetProperty("localOutcome").GetString()!="discarded_valid" || updated.GetProperty("attempts").GetInt32()!=2) throw new Exception("Background handover metadata not updated");
    reopened.Delete(secretId); reopened.UpdateHandover(secretId,raceMetrics,2); if(reopened.Content(secretId,30,100) is not null) throw new Exception("Deleted text still accessible");
    var perfId=Guid.NewGuid();
    reopened.Record(Row(perfId,DateTimeOffset.UtcNow,"performance") with {Route="local",InputTokens=100,PromptEvalCachedCount=80,ReportedPromptEvalSeconds=0.2,ReportedEvalSeconds=0.5},30,100);
    var perfRow=List(conversation:"performance").GetProperty("requests")[0];
    if(perfRow.GetProperty("promptEvalCachedCount").GetInt64()!=80 || perfRow.GetProperty("promptCacheHitPercent").GetDouble()!=80 || perfRow.GetProperty("uncachedPromptTokensPerSecond").GetDouble()!=100) throw new Exception("Prompt cache history calculation failed");
    var cacheUnknown=Row(Guid.NewGuid(),DateTimeOffset.UtcNow,"unknown") with {Route="local",PromptEvalCachedCount=150};
    if(cacheUnknown.PromptCacheHitPercent is not null) throw new Exception("Impossible cache percentage fabricated");
    var latency=new LocalLatencyTracker(); var key=LocalLatencyTracker.For("local",16384,5000,new JsonObject(),true)!;
    latency.Observe(key,4,0); latency.Observe(key,5,0); latency.Observe(key,7,5);
    if(latency.Budget(key,3000,10000).Milliseconds!=3000) throw new Exception("Cold samples or insufficient samples altered timeout");
    latency.Observe(key,6,0);
    if(latency.Budget(key,3000,7000)!=(7000,3) || latency.Budget(key with {Context=4096},3000,7000).Milliseconds!=3000 || latency.Budget(key,0,7000).Milliseconds!=0) throw new Exception("Adaptive budget bounds or partition failed");
    latency.Clear(); if(latency.Budget(key,3000,10000).Samples!=0) throw new Exception("Latency reset failed");
    var voice=JsonNode.Parse("""{"messages":[{"role":"system","content":"Use tools."},{"role":"user","content":"Question"}],"tools":[{"type":"function"}]}""")!.AsObject();
    if(!VoiceResponsePolicy.Apply(voice,30) || !voice["messages"]![0]!["content"]!.ToString().Contains("30 words") || !voice["messages"]![0]!["content"]!.ToString().Contains("without Markdown") || voice["tools"]!.AsArray().Count!=1) throw new Exception("Voice guidance failed");
    voice["format"]="json"; if(VoiceResponsePolicy.Apply(voice,30)) throw new Exception("Structured request altered by voice guidance");
    Console.WriteLine("History persistence, retention, filtering, deletion and capacity passed.");
    var tracker=new ConversationTracker();
    JsonObject Chat(params (string Role,string Text)[] messages) => new() { ["messages"]=new JsonArray(messages.Select(m=>(JsonNode)new JsonObject { ["role"]=m.Role,["content"]=m.Text }).ToArray()) };
    var one=tracker.Begin(Chat(("system","time 1"),("user","unique question")),"scope")!;
    tracker.Finish(one,"first answer");
    var continuation=Chat(("system","time 2"),("user","unique question"),("assistant","first answer"),("user","follow-up"));
    if(tracker.Begin(continuation,"different-scope")!.Id==one.Id) throw new Exception("Cross-source grouping");
    if(tracker.Begin(Chat(("user","unique question"),("assistant","wrong answer"),("user","follow-up")),"scope")!.Id==one.Id) throw new Exception("Unmatched answer grouped");
    var two=tracker.Begin(continuation,"scope")!;
    if(two.Id!=one.Id) throw new Exception("Conversation continuation not grouped");
    if(tracker.Begin(continuation,"scope")!.Id==one.Id) throw new Exception("Replayed continuation grouped");
    var dup=Chat(("user","duplicate"));
    var a1=tracker.Begin(dup,"scope")!; var a2=tracker.Begin(dup,"scope")!;
    tracker.Finish(a1,"same answer"); tracker.Finish(a2,"same answer");
    var ambiguous=tracker.Begin(Chat(("user","duplicate"),("assistant","same answer"),("user","next")),"scope")!;
    if(ambiguous.Id==a1.Id || ambiguous.Id==a2.Id) throw new Exception("Ambiguous history grouped");
    if(tracker.Begin(Chat(("user","q"),("assistant","a"),("tool","result")),"scope") is not null) throw new Exception("Unsupported role grouped");
    var toolStart=tracker.Begin(Chat(("user","tool question")),"scope")!;
    var toolAnswer=JsonNode.Parse("""{"role":"assistant","content":"","tool_calls":[{"function":{"name":"read_test","arguments":{"b":2,"a":1}}}]}""")!.AsObject();
    tracker.Finish(toolStart,toolAnswer);
    var toolNext=JsonNode.Parse("""{"messages":[{"role":"user","content":"tool question"},{"role":"assistant","tool_calls":[{"id":"changed","function":{"name":"read_test","arguments":{"a":1,"b":2}}}]},{"role":"tool","content":"synthetic result"}]}""")!.AsObject();
    var context=new Microsoft.AspNetCore.Http.DefaultHttpContext();
    context.Request.Path="/api/chat";
    var observation=new RequestObservation(context,true);
    observation.ObserveAnswer(toolAnswer);
    var toolOnly=observation.Complete(200,false,false);
    if(!toolOnly.HasContent || toolOnly.ResponseText is not null || toolOnly.ToolCalls?.Single().Name!="read_test")
        throw new Exception("Tool-only response was not retained");
    reopened.Record(toolOnly,30,100);
    var toolContent=JsonSerializer.SerializeToElement(reopened.Content(toolOnly.Id,30,100),new JsonSerializerOptions(JsonSerializerDefaults.Web));
    if(toolContent.GetProperty("toolCalls")[0].GetProperty("arguments").GetString()!="{\"b\":2,\"a\":1}")
        throw new Exception("Tool arguments did not round-trip");
    var continuationObservation=new RequestObservation(context,true);
    continuationObservation.ObserveInput(toolNext);
    var toolResult=continuationObservation.Complete(200,false,false);
    if(!toolResult.HasContent || toolResult.PromptText is not null || toolResult.ToolResults?.Single() is not {Name:"read_test",Content:"synthetic result"})
        throw new Exception("Current tool result was not retained");
    var disabledObservation=new RequestObservation(context);
    disabledObservation.ObserveInput(toolNext);
    disabledObservation.ObserveAnswer(toolAnswer);
    if(disabledObservation.Complete(200,false,false) is not {HasContent:false, ToolRounds:1})
        throw new Exception("Tool capture bypassed opt-in");
    var toolMatch=tracker.Begin(toolNext,"scope");
    if(toolMatch?.Id!=toolStart.Id) throw new Exception("Canonical tool continuation not grouped");
    var manualClock=new TestClock(); var expiring=new ConversationTracker(manualClock);
    var expiringFirst=expiring.Begin(Chat(("user","q")),"scope")!; expiring.Finish(expiringFirst,"a");
    manualClock.Now=manualClock.Now.AddMinutes(31);
    if(expiring.Begin(Chat(("user","q"),("assistant","a"),("user","follow")),"scope")!.Id==expiringFirst.Id) throw new Exception("Expired conversation retained");
    var hintTracker=new ConversationTracker(); var epoch=Guid.NewGuid();
    var hint=hintTracker.Begin(Chat(("user","cacheable")),"scope")!;
    if(hintTracker.MarkPrepared(hint,epoch)) throw new Exception("Uncommitted prefix accepted preparation");
    hintTracker.Finish(hint,"accepted cloud response");
    if(!hintTracker.MarkPrepared(hint,epoch)) throw new Exception("Valid local preparation not recorded");
    var wrong=hintTracker.Begin(Chat(("user","cacheable"),("assistant","discarded local response"),("user","follow")),"scope")!;
    if(wrong.Id==hint.Id || wrong.PreparedEpoch is not null) throw new Exception("Discarded response became authoritative");
    var prepared=hintTracker.Begin(Chat(("user","cacheable"),("assistant","accepted cloud response"),("user","follow")),"scope")!;
    if(prepared.Id!=hint.Id || prepared.LocalAffinity || prepared.PreparedEpoch!=epoch) throw new Exception("Provisional preparation not propagated independently");
    if(hintTracker.MarkPrepared(hint,Guid.NewGuid())) throw new Exception("Consumed prefix resurrected");
    var contextPath=Path.Combine(folder,"runner-context.json");
    var preference=new RunnerContext(contextPath,NullLogger.Instance);
    preference.Confirm("fake:latest",16384,4096);
    if(File.Exists(contextPath)) throw new Exception("Unverified context learned");
    preference.Confirm("fake:latest",16384,16384);
    if(new RunnerContext(contextPath,NullLogger.Instance).Learned("fake:latest")!=16384 || preference.Learned("different:latest") is not null) throw new Exception("Context persistence/model isolation failed");
    var contextInput=new System.Text.Json.Nodes.JsonObject();
    var learnedSelection=ContextSelection.Resolve(contextInput,0,16384,4096);
    if(learnedSelection.Requested is not null || learnedSelection.Effective!=16384 || learnedSelection.Source!="learned" || !learnedSelection.Authoritative) throw new Exception("Learned context lost to incidental resident default");
    var incidental=ContextSelection.Resolve(contextInput,0,null,4096);
    if(incidental.Authoritative || incidental.Source!="resident" || incidental.Effective!=4096) throw new Exception("Incidental context treated as explicit");
    var configured=ContextSelection.Resolve(contextInput,8192,16384,4096);
    if(configured.Effective!=8192 || configured.Requested is not null || configured.Source!="configured") throw new Exception("Configured context precedence");
    contextInput["options"]=new System.Text.Json.Nodes.JsonObject { ["num_ctx"]=32768 };
    var explicitSelection=ContextSelection.Resolve(contextInput,8192,16384,4096);
    if(explicitSelection.Requested!=32768 || explicitSelection.Effective!=32768 || explicitSelection.Source!="explicit") throw new Exception("Explicit client context precedence");
    // Reproduce the JSON representation sent by Home Assistant, not just a
    // programmatically constructed JsonValue<int>.
    foreach(var raw in new[]{"16384", "16384.0", "1.6384e4", "163840e-1"}) {
        var parsed=JsonNode.Parse("{\"options\":{\"num_ctx\":"+raw+"}}")!.AsObject();
        var actual=ContextSelection.Resolve(parsed,8192,4096,4096);
        if(actual.Requested!=16384 || actual.Effective!=16384 || actual.Source!="explicit") throw new Exception("Whole numeric context rejected: "+raw);
    }
    foreach(var raw in new[]{"-1", "0", "2097153", "16384.5", "16384.000000000000000000000001", "1e9999", "true", "null", "\"16384\"", "{}", "[]"}) {
        var parsed=JsonNode.Parse("{\"options\":{\"num_ctx\":"+raw+"}}")!.AsObject();
        if(ContextSelection.Resolve(parsed,8192,16384,4096).Source!="invalid") throw new Exception("Invalid explicit context silently defaulted: "+raw);
    }
    if(RunnerContext.Requested(new JsonObject{["options"]=new JsonObject{["num_ctx"]=16384.0}})!=16384) throw new Exception("Typed floating point context rejected");
    if(RunnerContext.Loaded(JsonNode.Parse("{\"context_length\":16384.0}"))!=16384) throw new Exception("Whole numeric resident context rejected");
    using(var cancellation=new CancellationTokenSource()) {
        var reason=""; var residentEpoch=Guid.NewGuid();
        var preparation=new BackgroundPreparation(cancellation,r=>reason=r,"conversation",16384,LocalFirstAiGateway.Scheduling.InferencePriority.Instant,residentEpoch);
        var p=LocalFirstAiGateway.Scheduling.InferencePriority.Instant;
        if(!preparation.CanShare("/api/chat","conversation",16384,p,true,residentEpoch)) throw new Exception("Compatible continuation interrupted");
        if(preparation.CanShare("/api/chat","other",16384,p,true,residentEpoch) || preparation.CanShare("/api/chat","conversation",4096,p,true,residentEpoch) || preparation.CanShare("/api/chat","conversation",16384,p,false,residentEpoch) || preparation.CanShare("/api/chat","conversation",16384,p,true,Guid.NewGuid()) || preparation.CanShare("/api/embed","conversation",16384,p,true,residentEpoch)) throw new Exception("Incompatible work improperly shared");
        var lower=preparation with {Priority=LocalFirstAiGateway.Scheduling.InferencePriority.Interactive};
        if(lower.CanShare("/api/chat","conversation",16384,p,true,residentEpoch)) throw new Exception("Higher priority request cannot interrupt background prep");
        preparation.Cancel("external_gpu_activity");
        if(!cancellation.IsCancellationRequested || reason!="external_gpu_activity" || preparation.CanShare("/api/chat","conversation",16384,p,true,residentEpoch)) throw new Exception("Cancelled preparation survived");
    }
    if(RunnerContext.Compatible(true,4096,16384) || RunnerContext.Compatible(true,null,16384) || !RunnerContext.Compatible(true,16384,16384)) throw new Exception("Runner compatibility failed");
    var error=UpstreamError.Classify(400,System.Text.Encoding.UTF8.GetBytes("{\"error\":\"prompt is longer than the context length; SECRET\"}"));
    if(!error.Contains("context overflow") || error.Contains("SECRET")) throw new Exception("Unsafe or missing error classification");
    var warmup=new WarmupTrace();
    var initial=warmup.Snapshot(); if(initial.Finished || initial.LoadSeconds is not null) throw new Exception("Unfinished timing not unknown");
    warmup.Stage("waking_desktop"); warmup.Stage("loading_model"); warmup.Stage("ready");
    var final=warmup.Snapshot(); if(final.Id!=initial.Id || !final.Finished || final.LoadSeconds is null || final.GateWaitSeconds is null || final.UpstreamWaitSeconds is null || final.ElapsedSeconds<0) throw new Exception("Warmup trace incomplete");
    // Backward-compatible SQLite migration from v1.5.5 schema + new streaming/commit fields.
    var legacyDb=Path.Combine(folder,"legacy-history.sqlite3");
    using(var conn=new Microsoft.Data.Sqlite.SqliteConnection(new Microsoft.Data.Sqlite.SqliteConnectionStringBuilder{DataSource=legacyDb,Pooling=false}.ToString())) {
        conn.Open();
        using var cmd=conn.CreateCommand();
        cmd.CommandText="CREATE TABLE request_history (id TEXT PRIMARY KEY, completed INTEGER NOT NULL, conversation TEXT, source TEXT, route TEXT, outcome TEXT NOT NULL, payload TEXT NOT NULL);";
        cmd.ExecuteNonQuery();
        var oldId=Guid.NewGuid();
        var oldPayload=JsonSerializer.Serialize(new { id=oldId, submittedAt=DateTimeOffset.UtcNow, completedAt=DateTimeOffset.UtcNow, endpoint="/api/chat", profile="instant", cloudAllowed=true, preDispatchSeconds=0.1, executionSeconds=0.2, totalSeconds=0.3, attempts=1, httpStatus=200, outcome="completed" });
        using var ins=conn.CreateCommand();
        ins.CommandText="INSERT INTO request_history(id,completed,conversation,source,route,outcome,payload) VALUES ($id,$c,'old','ha','local','completed',$p);";
        ins.Parameters.AddWithValue("$id",oldId.ToString()); ins.Parameters.AddWithValue("$c",DateTimeOffset.UtcNow.AddMinutes(-1).ToUnixTimeMilliseconds()); ins.Parameters.AddWithValue("$p",oldPayload);
        ins.ExecuteNonQuery();
    }
    var migratedStore=new RequestHistory(legacyDb,NullLogger.Instance);
    var oldRows=JsonSerializer.SerializeToElement(migratedStore.List(10,0,null,null,null,null,30,100),new JsonSerializerOptions(JsonSerializerDefaults.Web)).GetProperty("requests");
    if(oldRows.GetArrayLength()!=1 || oldRows[0].GetProperty("deliveryMode").ValueKind!=JsonValueKind.Null || oldRows[0].GetProperty("commitRoute").ValueKind!=JsonValueKind.Null)
        throw new Exception("Historical row migration did not preserve null streaming fields");
    var streamId=Guid.NewGuid();
    migratedStore.Record(Row(streamId,DateTimeOffset.UtcNow,"voice-conv") with {
        Profile="voice", RequestedModel="gateway-voice:latest", DeliveryMode="early_text_with_tools",
        CommitRoute="local", CommitReason="local_early_text", FirstVisibleUpstreamTextSeconds=0.12,
        FirstDownstreamTextSeconds=0.13, FirstUsableToolOfferSeconds=0.45, ArbitrationWaitSeconds=0.12,
        BufferedDelaySeconds=0.01, TerminalStatus="completed", PostCommitFailureReason=null, CloudDispatchCount=0
    },30,100);
    var streamRows=JsonSerializer.SerializeToElement(migratedStore.List(10,0,"voice-conv",null,null,null,30,100),new JsonSerializerOptions(JsonSerializerDefaults.Web)).GetProperty("requests");
    if(streamRows.GetArrayLength()!=1 || streamRows[0].GetProperty("deliveryMode").GetString()!="early_text_with_tools" ||
       streamRows[0].GetProperty("commitRoute").GetString()!="local" || streamRows[0].GetProperty("cloudDispatchCount").GetInt32()!=0 ||
       streamRows[0].GetProperty("terminalStatus").GetString()!="completed")
        throw new Exception("Voice streaming history fields not persisted");

    // Delivery policy scoping & IsolatedChatAttempt loser discard deadlock safety.
    var voiceCfg=new LocalFirstAiGateway.Management.RuntimeSettings();
    var toolInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"turn on light"}],"tools":[{"type":"function","function":{"name":"turn_on","parameters":{"type":"object","required":["entity_id"],"additionalProperties":false,"properties":{"entity_id":{"type":"string"}}}}}]}""")!.AsObject();
    var voicePolicy=ResolvedDeliveryPolicy.Resolve(voiceCfg,"/api/chat","voice",toolInput);
    if(!voicePolicy.AllowEarlyVisibleTextWithTools || !voicePolicy.AdaptiveBuffering || !voicePolicy.EnableReadOnlyNudge || voicePolicy.FirstContentBudgetMilliseconds!=750 || voicePolicy.WireMode!="adaptive")
        throw new Exception("Voice default adaptive delivery policy failed");
    var earlyPolicy=ResolvedDeliveryPolicy.Resolve(voiceCfg with {VoiceDeliveryMode="early_text_with_tools"},"/api/chat","voice",toolInput);
    if(!earlyPolicy.AllowEarlyVisibleTextWithTools || earlyPolicy.AdaptiveBuffering || earlyPolicy.WireMode!="early_text_with_tools")
        throw new Exception("Voice early_text_with_tools delivery policy failed");

    // Adaptive scanner suppresses pre-tool narration and allows direct answers to stream early.
    var adaptiveScanner=new NativeChatStreamScanner(allowTools:true, adaptiveBuffering:true);
    var narration1=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Ich suche jetzt die passenden Sensoren und Lichter."}}""");
    var narrationTool=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"","tool_calls":[{"function":{"name":"find_entities","arguments":{"query":"Hue Go"}}}]}}""");
    var narrationDone=Encoding.UTF8.GetBytes("""{"model":"m","done":true,"done_reason":"tool_calls","message":{"role":"assistant","content":""}}""");
    if(adaptiveScanner.FeedLine(narration1) is not null || adaptiveScanner.OutboundLength!=0)
        throw new Exception("Adaptive scanner unexpectedly streamed pre-tool narration");
    adaptiveScanner.FeedLine(narrationTool);
    adaptiveScanner.FeedLine(narrationDone);
    if(!adaptiveScanner.PreambleSuppressed || adaptiveScanner.OutboundLength!=0)
        throw new Exception("Adaptive scanner failed to suppress pre-tool narration before tool calls");

    var directScanner=new NativeChatStreamScanner(allowTools:true, adaptiveBuffering:true);
    var direct1=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Die Temperatur im Home Office beträgt 21 Grad."}}""");
    if(directScanner.FeedLine(direct1)!=CandidateEventKind.VisibleText || directScanner.OutboundLength==0)
        throw new Exception("Adaptive scanner failed to stream direct answer early");

    // Bounded read-only nudge strips all mutating tools so duplicate writes are impossible.
    var mixedToolsInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Mach Hue Go an"}],"tools":[{"type":"function","function":{"name":"find_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(!VoiceNarrationClassifier.TryBuildReadOnlyNudge(mixedToolsInput,"Ich suche die passenden Lichter für deinen Wunsch.",out var nudgedPayload) || nudgedPayload is null)
        throw new Exception("Expected read-only nudge to build for unexecuted search promise");
    var nudgeToolNames=nudgedPayload["tools"]!.AsArray().Select(t=>t?["function"]?["name"]?.GetValue<string>()).ToArray();
    if(nudgeToolNames.Length!=1 || nudgeToolNames[0]!="find_entities")
        throw new Exception("Read-only nudge must strip write/control tools");

    // Long (>140-char) future-tense & formal-German discovery narration stays held and triggers read-only nudge.
    var longNarrationScanner=new NativeChatStreamScanner(allowTools:true, adaptiveBuffering:true);
    var longPart1=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Ich werde ein Fenster finden, das sich im selben Raum befindet wie UGO (Hue Go), um sicherzustellen, dass ich die richtige Steuerung verwende. "}}""");
    var longPart2=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Lassen Sie mich prüfen, in welchem Bereich sich \"Hue Go\" befindet und dann einen passenden Fenstersensor suchen."}}""");
    if(longNarrationScanner.FeedLine(longPart1) is not null || longNarrationScanner.OutboundLength!=0)
        throw new Exception("Adaptive scanner flushed >140-char future discovery promise early");
    if(longNarrationScanner.FeedLine(longPart2) is not null || longNarrationScanner.OutboundLength!=0)
        throw new Exception("Adaptive scanner flushed formal German discovery narration early");
    if(!VoiceNarrationClassifier.TryBuildReadOnlyNudge(mixedToolsInput,longNarrationScanner.AccumulatedVisibleText,out var nudgedLong) || nudgedLong is null)
        throw new Exception("Expected read-only nudge for long future/formal discovery narration");

    // Pre-tool narration with "Ich finde zunächst..." or raw HA entity IDs / state='off' stays held.
    var techNarrationScanner=new NativeChatStreamScanner(allowTools:true, adaptiveBuffering:true);
    var tech1=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Ich finde zunächst den Switch oder Sensor für das Home Office-Fenster, um festzustellen, wann es zugeht. Danach kann ich YouGo auf Blau mit 80 % einstellen."}}""");
    if(techNarrationScanner.FeedLine(tech1) is not null || techNarrationScanner.OutboundLength!=0)
        throw new Exception("Adaptive scanner failed to hold 'Ich finde zunächst...' pre-tool narration");
    var rawEntityScanner=new NativeChatStreamScanner(allowTools:true, adaptiveBuffering:true);
    var rawEntity=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Gut, das Fenster ist binary_sensor.window_home_office_contact. Wenn es zugeht (state='off'), werde ich YouGo auf Blau einstellen."}}""");
    if(rawEntityScanner.FeedLine(rawEntity) is not null || rawEntityScanner.OutboundLength!=0)
        throw new Exception("Adaptive scanner failed to hold raw entity_id/state narration");

    // Safe post-discovery control nudge: allowed strictly after usable entity discovery with zero writes in current turn.
    var postDiscoveryInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Turn on the Hue Go"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"find_entities","arguments":{"query":"Hue Go"}}}]},{"role":"tool","tool_name":"find_entities","content":"{\"data\":{\"ok\":true,\"entities\":[{\"entity_id\":\"light.hue_go\",\"name\":\"Hue Go\"}]},\"error\":false}"}],"tools":[{"type":"function","function":{"name":"find_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(!VoiceNarrationClassifier.HasPostDiscoveryZeroWriteContext(postDiscoveryInput))
        throw new Exception("Expected post-discovery zero-write context after usable find_entities result");
    if(!VoiceNarrationClassifier.TryBuildActionNudge(postDiscoveryInput,"I'll turn on the Hue Go light now.",out var controlNudgeEn) || controlNudgeEn is null)
        throw new Exception("Expected post-discovery control nudge for English control narration");
    var controlToolNames=controlNudgeEn["tools"]!.AsArray().Select(t=>t?["function"]?["name"]?.GetValue<string>()).ToArray();
    if(controlToolNames.Length!=1 || controlToolNames[0]!="control")
        throw new Exception("Post-discovery control nudge must focus tools strictly on control");
    if(!VoiceNarrationClassifier.TryBuildActionNudge(postDiscoveryInput,"Ich schalte jetzt das Hue Go Licht ein.",out var controlNudgeDe) || controlNudgeDe is null)
        throw new Exception("Expected post-discovery control nudge for German control narration");
    if(!VoiceNarrationClassifier.TryBuildActionNudge(postDiscoveryInput,"Done, the Hue Go light is turned on.",out var falseConfirmNudge) || falseConfirmNudge is null)
        throw new Exception("Expected post-discovery control nudge for false completion when zero writes ran");
    if(VoiceNarrationClassifier.TryBuildActionNudge(postDiscoveryInput,"Which Hue Go light did you mean?",out _))
        throw new Exception("Clarification question must not trigger control nudge");
    if(VoiceNarrationClassifier.TryBuildActionNudge(postDiscoveryInput,"I couldn't find that device.",out _))
        throw new Exception("Not-found reply must not trigger control nudge");
    if(VoiceNarrationClassifier.TryBuildPostDiscoveryControlNudge(mixedToolsInput,"I'll turn on the Hue Go light now.",out _))
        throw new Exception("Turn without prior discovery must not trigger post-discovery control nudge");
    var postControlInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Turn on the Hue Go"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"find_entities","arguments":{"query":"Hue Go"}}}]},{"role":"tool","tool_name":"find_entities","content":"{\"ok\":true,\"entities\":[{\"entity_id\":\"light.hue_go\"}]}"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"control","arguments":{"entity_id":"light.hue_go","action":"turn_on"}}}]},{"role":"tool","tool_name":"control","content":"{\"ok\":true,\"status\":\"completed\"}"}],"tools":[{"type":"function","function":{"name":"find_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(VoiceNarrationClassifier.HasPostDiscoveryZeroWriteContext(postControlInput) ||
       VoiceNarrationClassifier.TryBuildActionNudge(postControlInput,"Done, the Hue Go light is turned on.",out _))
        throw new Exception("Post-control turn must NEVER trigger control nudge (zero duplicate-write invariant)");
    var emptyDiscoveryInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Turn on Foo"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"find_entities","arguments":{"query":"Foo"}}}]},{"role":"tool","tool_name":"find_entities","content":"{\"data\":{\"ok\":true,\"entities\":[]},\"error\":false}"}],"tools":[{"type":"function","function":{"name":"find_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(VoiceNarrationClassifier.HasPostDiscoveryZeroWriteContext(emptyDiscoveryInput))
        throw new Exception("Empty find_entities result must not enable post-discovery control nudge");
    var priorTurnControlInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Turn off TV"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"control","arguments":{"entity_id":"media_player.tv","action":"turn_off"}}}]},{"role":"tool","tool_name":"control","content":"{\"ok\":true}"},{"role":"assistant","content":"Done."},{"role":"user","content":"Turn on Hue Go"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"find_entities","arguments":{"query":"Hue Go"}}}]},{"role":"tool","tool_name":"find_entities","content":"{\"ok\":true,\"entities\":[{\"entity_id\":\"light.hue_go\"}]}"}],"tools":[{"type":"function","function":{"name":"find_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(!VoiceNarrationClassifier.HasPostDiscoveryZeroWriteContext(priorTurnControlInput))
        throw new Exception("Control call in an earlier user turn must not block control nudge on a new discovery turn");

    // Safe post-failed-control correction nudge: fires when ALL control calls failed with correct_parameters
    // and model gives up with a false confirmation (including inverted German clause '..., schalte ich ...').
    var failedControlInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Beim übernächsten Mal, wenn ich das Fenster öffne, mach das Licht an"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"control","arguments":{"action":"turn_on","area":"Kitchen"}}}]},{"role":"tool","tool_name":"control","content":"{\"data\":{\"ok\":false,\"error\":\"invalid_arguments\",\"next_action\":\"correct_parameters\",\"field\":\"condition.occurrence\",\"hint\":\"Use occurrence=2.\"},\"error\":false}"}],"tools":[{"type":"function","function":{"name":"find_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    var falseScheduledReply="Alles klar, beim übernächsten Mal, wenn du das Fenster im Home Office öffnest, schalte ich das Licht in der Küche an und den Fernseher aus.";
    if(!VoiceNarrationClassifier.IsUnexecutedActionPromise(failedControlInput,falseScheduledReply))
        throw new Exception("Expected inverted German false confirmation after failed control to be detected");
    if(!VoiceNarrationClassifier.TryBuildActionNudge(failedControlInput,falseScheduledReply,out var failedNudge) || failedNudge is null)
        throw new Exception("Expected failed-control correction nudge to build");
    var failedNudgeMsg=failedNudge["messages"]!.AsArray().Last()!["content"]!.GetValue<string>();
    if(!failedNudgeMsg.Contains("occurrence=2") || !failedNudgeMsg.Contains("NOTHING was executed"))
        throw new Exception($"Failed-control correction nudge missing hint or warning: {failedNudgeMsg}");
    if(VoiceNarrationClassifier.TryBuildActionNudge(failedControlInput,"Das konnte ich leider nicht einrichten.",out _))
        throw new Exception("Honest failure admission after failed control must not trigger nudge");
    var doNotRetryControlInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Turn on light"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"control","arguments":{}}}]},{"role":"tool","tool_name":"control","content":"{\"data\":{\"ok\":false,\"error\":\"operation_uncertain\",\"next_action\":\"do_not_retry\"},\"error\":false}"}],"tools":[{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(VoiceNarrationClassifier.HasFailedControlZeroSuccessContext(doNotRetryControlInput,out _))
        throw new Exception("do_not_retry / uncertain control result must NEVER trigger correction nudge");

    // Parallel failed control calls without tool_name on role=tool messages (Ollama native format) must still be tracked!
    var parallelFailedControlInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Schalte drei Lichter bei Balkontür"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"control","arguments":{}}},{"function":{"name":"control","arguments":{}}},{"function":{"name":"control","arguments":{}}}]},{"role":"tool","content":"{\"data\":{\"ok\":false,\"error\":\"invalid_arguments\",\"next_action\":\"correct_parameters\",\"field\":\"condition\",\"hint\":\"Unsupported argument(s): type.\"},\"error\":true}"},{"role":"tool","content":"{\"data\":{\"ok\":false,\"error\":\"invalid_arguments\",\"next_action\":\"correct_parameters\",\"field\":\"condition\",\"hint\":\"Unsupported argument(s): type.\"},\"error\":true}"},{"role":"tool","content":"{\"data\":{\"ok\":false,\"error\":\"invalid_arguments\",\"next_action\":\"correct_parameters\",\"field\":\"condition\",\"hint\":\"Unsupported argument(s): type.\"},\"error\":true}"}],"tools":[{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(!VoiceNarrationClassifier.HasFailedControlZeroSuccessContext(parallelFailedControlInput,out _) ||
       !VoiceNarrationClassifier.ShouldHoldTextUntilTerminal(parallelFailedControlInput) ||
       !VoiceNarrationClassifier.TryBuildActionNudge(parallelFailedControlInput,"Alles klar, ich habe das eingerichtet.",out _))
        throw new Exception("Parallel failed control calls without tool_name must trigger hold + correction nudge");
    var parallelPartialControlInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Schalte zwei Lichter"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"control","arguments":{}}},{"function":{"name":"control","arguments":{}}}]},{"role":"tool","content":"{\"data\":{\"ok\":true,\"status\":\"scheduled\"},\"error\":false}"},{"role":"tool","content":"{\"data\":{\"ok\":false,\"error\":\"invalid_arguments\",\"next_action\":\"correct_parameters\",\"field\":\"condition\"},\"error\":true}"}],"tools":[{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(VoiceNarrationClassifier.HasFailedControlZeroSuccessContext(parallelPartialControlInput,out _))
        throw new Exception("Parallel control calls where one succeeded must NEVER trigger correction nudge");

    // Safe zero-tool false-confirmation nudge: fires when model skips ALL tools on Round 1 and claims it scheduled/corrected actions.
    var zeroToolInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Das nächste Mal, wenn ich die Balkontür öffne, mach das Licht im Wohnzimmer an."}],"tools":[{"type":"function","function":{"name":"find_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control","parameters":{"type":"object"}}}]}""")!.AsObject();
    var zeroToolHallucination1="Ich habe das für dich eingerichtet. Das Licht im Wohnzimmer wird das nächste Mal eingeschaltet.";
    var zeroToolHallucination2="Alles klar, ich habe das korrigiert. Beim dritten Mal werde ich nun alle Lichter ausschalten.";
    if(!VoiceNarrationClassifier.IsUnexecutedActionPromise(zeroToolInput,zeroToolHallucination1) ||
       !VoiceNarrationClassifier.IsUnexecutedActionPromise(zeroToolInput,zeroToolHallucination2))
        throw new Exception("Expected zero-tool false confirmation to be detected");
    if(!VoiceNarrationClassifier.TryBuildActionNudge(zeroToolInput,zeroToolHallucination1,out var zeroNudge) || zeroNudge is null)
        throw new Exception("Expected zero-tool false-confirmation nudge to build");
    if(zeroNudge["tools"]!.AsArray().Count!=2)
        throw new Exception("Zero-tool nudge should preserve both discovery and control tools");
    if(VoiceNarrationClassifier.TryBuildActionNudge(zeroToolInput,"Welche Lampe meinst du genau?",out _))
        throw new Exception("Clarification question on Round 1 must not trigger zero-tool nudge");
    var pastStateMetaReply="Ich habe das Tool get_history verwendet, um die Gesamtdauer abzufragen, in der der Fernseher heute im Zustand eingeschaltet war. Die Abfrage hat jedoch keine Daten geliefert, weshalb ich die Information nicht nennen konnte.";
    if(VoiceNarrationClassifier.IsUnexecutedActionPromise(zeroToolInput,pastStateMetaReply) ||
       VoiceNarrationClassifier.TryBuildActionNudge(zeroToolInput,pastStateMetaReply,out _))
        throw new Exception("Past-state meta-answer mentioning 'eingeschaltet war' in a subordinate clause must not trigger false-completion nudge");

    // Apology lead-in ("Es tut mir leid, ...") followed by an unexecuted check/retry promise must
    // be held in adaptive streaming so the first sentence is not flushed early and nudge can recover.
    var tvRetryApology="Es tut mir leid, dass der Fernseher nicht eingeschaltet wurde.";
    if(!VoiceNarrationClassifier.IsAmbiguousLeadIn(tvRetryApology))
        throw new Exception("'Es tut mir leid' must be treated as an ambiguous lead-in in adaptive mode");
    var tvRetryScanner=new NativeChatStreamScanner(allowTools:true,adaptiveBuffering:true,holdTextUntilTerminal:false,holdFalseCompletion:true);
    var firstSentenceEv=tvRetryScanner.FeedLine(Encoding.UTF8.GetBytes("""{"model":"gemma4:12b","message":{"role":"assistant","content":"Es tut mir leid, dass der Fernseher nicht eingeschaltet wurde."},"done":false}"""));
    if(firstSentenceEv is not null || tvRetryScanner.UsableVisibleText)
        throw new Exception("Adaptive scanner must hold short 'Es tut mir leid' sentence instead of flushing early");
    var promiseEv=tvRetryScanner.FeedLine(Encoding.UTF8.GetBytes("""{"model":"gemma4:12b","message":{"role":"assistant","content":" Ich schaue mir das sofort an. Moment mal, ich prüfe den aktuellen Status des Geräts und versuche es erneut."},"done":false}"""));
    if(promiseEv is not null || tvRetryScanner.UsableVisibleText)
        throw new Exception("Adaptive scanner must continue holding once narration/promise tokens arrive");
    if(!VoiceNarrationClassifier.IsUnexecutedActionPromise(zeroToolInput,tvRetryScanner.AccumulatedVisibleText))
        throw new Exception("TV apology + check/retry promise must be detected as unexecuted action promise");

    // V1 tool schemas (search_entities + control_entities) receive tool-name-accurate nudges.
    var v1ToolsInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Mach Hue Go an"}],"tools":[{"type":"function","function":{"name":"search_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control_entities","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(!VoiceNarrationClassifier.TryBuildReadOnlyNudge(v1ToolsInput,"Ich suche die passenden Lichter für deinen Wunsch.",out var v1ReadOnlyNudge) || v1ReadOnlyNudge is null)
        throw new Exception("Expected v1 read-only nudge to build");
    var v1ReadOnlyMsg=v1ReadOnlyNudge["messages"]!.AsArray().Last()!["content"]!.GetValue<string>();
    if(!v1ReadOnlyMsg.Contains("search_entities") || v1ReadOnlyMsg.Contains("find_entities"))
        throw new Exception($"V1 read-only nudge must reference search_entities, not find_entities: {v1ReadOnlyMsg}");
    var v1PostDiscoveryInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Turn on Hue Go"},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"search_entities","arguments":{"query":"Hue Go"}}}]},{"role":"tool","tool_name":"search_entities","content":"{\"ok\":true,\"matches\":[{\"entity_id\":\"light.hue_go\",\"name\":\"Hue Go\"}]}"}],"tools":[{"type":"function","function":{"name":"search_entities","parameters":{"type":"object"}}},{"type":"function","function":{"name":"control_entities","parameters":{"type":"object"}}}]}""")!.AsObject();
    if(!VoiceNarrationClassifier.TryBuildPostDiscoveryControlNudge(v1PostDiscoveryInput,"I'll turn on the Hue Go light now.",out var v1ControlNudge) || v1ControlNudge is null)
        throw new Exception("Expected v1 post-discovery control nudge to build");
    var v1ControlMsg=v1ControlNudge["messages"]!.AsArray().Last()!["content"]!.GetValue<string>();
    if(!v1ControlMsg.Contains("control_entities") || !v1ControlMsg.Contains("search_entities") || v1ControlMsg.Contains("find_entities"))
        throw new Exception($"V1 control nudge must reference control_entities and search_entities: {v1ControlMsg}");
    var readToolsInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"Was war heute auf dem Kalender und im Verlauf?"}],"tools":[{"type":"function","function":{"name":"find_entities"}},{"type":"function","function":{"name":"get_history"}},{"type":"function","function":{"name":"get_entity_history"}},{"type":"function","function":{"name":"get_todo_items"}},{"type":"function","function":{"name":"get_calendar_events"}},{"type":"function","function":{"name":"control"}}]}""")!.AsObject();
    if(!VoiceNarrationClassifier.TryBuildReadOnlyNudge(readToolsInput,"Ich schaue kurz im Verlauf nach.",out var readOnlyAllNudge) || readOnlyAllNudge is null)
        throw new Exception("Expected read-only nudge to build for history/calendar/todo tools");
    var keptReadTools=readOnlyAllNudge["tools"]!.AsArray().Select(t=>t!["function"]!["name"]!.GetValue<string>()).ToHashSet(StringComparer.Ordinal);
    foreach(var expected in new[]{"find_entities","get_history","get_entity_history","get_todo_items","get_calendar_events"})
        if(!keptReadTools.Contains(expected))
            throw new Exception($"Read-only nudge stripped {expected}");
    if(keptReadTools.Contains("control"))
        throw new Exception("Read-only nudge must never keep mutating control tool");
    var holdScanner=new NativeChatStreamScanner(allowTools:true, adaptiveBuffering:true, holdTextUntilTerminal:true);
    var holdLine=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"I'll turn on the Hue Go light now."}}""");
    if(holdScanner.FeedLine(holdLine) is not null || holdScanner.OutboundLength!=0)
        throw new Exception("holdTextUntilTerminal scanner flushed post-discovery text before done:true");
    var holdDone=Encoding.UTF8.GetBytes("""{"model":"m","done":true,"message":{"role":"assistant","content":""}}""");
    if(holdScanner.FeedLine(holdDone)!=CandidateEventKind.ValidatedTerminalOrToolBatch || holdScanner.OutboundLength==0)
        throw new Exception("holdTextUntilTerminal scanner did not flush valid text on terminal frame");
    var falseConfirmScanner=new NativeChatStreamScanner(allowTools:true, adaptiveBuffering:true, holdTextUntilTerminal:false, holdFalseCompletion:true);
    var fcChunk1=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Ich habe das für dich eingerichtet: "}}""");
    var fcChunk2=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Wenn das nächste Mal das Licht im Schlafzimmer angeht, geht auch der Fernseher im Wohnzimmer an, das Licht im Wohnzimmer geht an und das Licht im Schlafzimmer geht direkt wieder aus."}}""");
    if(falseConfirmScanner.FeedLine(fcChunk1) is not null || falseConfirmScanner.FeedLine(fcChunk2) is not null || falseConfirmScanner.OutboundLength!=0)
        throw new Exception("holdFalseCompletion scanner flushed long Round-1 false confirmation before done:true");
    var normalQaScanner=new NativeChatStreamScanner(allowTools:true, adaptiveBuffering:true, holdTextUntilTerminal:false, holdFalseCompletion:true);
    var qaChunk=Encoding.UTF8.GetBytes("""{"model":"m","done":false,"message":{"role":"assistant","content":"Die Hauptstadt von Frankreich ist Paris. "}}""");
    if(normalQaScanner.FeedLine(qaChunk)!=CandidateEventKind.VisibleText || normalQaScanner.OutboundLength==0)
        throw new Exception("holdFalseCompletion scanner unexpectedly delayed normal Round-1 Q&A text");

    // Without a unique committed prefix, the timestamp belongs to the latest user.
    var kvReq1=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"Current time is 17:58:54. Today's date is 2026-12-18.\nYou are a Home Assistant voice assistant."},{"role":"user","content":"Mach Hue Go blau."}],"tools":[{"type":"function","function":{"name":"find_entities"}}]}""")!.AsObject();
    var kvReq2=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"Current time is 17:59:12. Today's date is 2026-12-18.\nYou are a Home Assistant voice assistant."},{"role":"user","content":"Schalte das Licht aus."}],"tools":[{"type":"function","function":{"name":"find_entities"}}]}""")!.AsObject();
    if(!PromptCacheNormalizer.StabilizeSystemTimestamp(kvReq1) || !PromptCacheNormalizer.StabilizeSystemTimestamp(kvReq2))
        throw new Exception("PromptCacheNormalizer failed to relocate HA system timestamps");
    if(kvReq1["messages"]![0]!["content"]!.GetValue<string>() != kvReq2["messages"]![0]!["content"]!.GetValue<string>() ||
       kvReq1["messages"]![0]!["content"]!.GetValue<string>() != "You are a Home Assistant voice assistant.")
        throw new Exception("PromptCacheNormalizer did not produce identical static system prompts");
    if(kvReq1["messages"]![1]!["content"]!.GetValue<string>() != "[Current time is 17:58:54. Today's date is 2026-12-18.]\nMach Hue Go blau.")
        throw new Exception("PromptCacheNormalizer did not preserve timestamp on user message");
    var kvToolFollow=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"You are a Home Assistant voice assistant.\nCurrent time is 17:58:54.\nToday's date is 2026-12-18.\nUse tools."},{"role":"user","content":"Mach Hue Go blau."},{"role":"assistant","content":"","tool_calls":[{"function":{"name":"find_entities","arguments":{}}}]},{"role":"tool","content":"{}"}]}""")!.AsObject();
    if(!PromptCacheNormalizer.StabilizeSystemTimestamp(kvToolFollow) ||
       kvToolFollow["messages"]![0]!["content"]!.GetValue<string>() != "You are a Home Assistant voice assistant.\nUse tools." ||
       kvToolFollow["messages"]![1]!["content"]!.GetValue<string>() != "[Current time is 17:58:54. Today's date is 2026-12-18.]\nMach Hue Go blau.")
        throw new Exception("PromptCacheNormalizer failed on multi-line timestamp + tool continuation");
    var kvMultiTurn=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"Current time is 18:01:02. Today's date is 2026-12-18.\nStatic prompt."},{"role":"user","content":"First turn"},{"role":"assistant","content":"Done"},{"role":"user","content":"Second turn"}]}""")!.AsObject();
    if(!PromptCacheNormalizer.StabilizeSystemTimestamp(kvMultiTurn) ||
       kvMultiTurn["messages"]![1]!["content"]!.GetValue<string>() != "First turn" ||
       kvMultiTurn["messages"]![3]!["content"]!.GetValue<string>() != "[Current time is 18:01:02. Today's date is 2026-12-18.]\nSecond turn")
        throw new Exception("PromptCacheNormalizer must attach timestamp to latest user message");
    var kvNoTs=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"Answer in German. Never mention the current time unless asked."},{"role":"user","content":"Hallo"}]}""")!.AsObject();
    if(PromptCacheNormalizer.StabilizeSystemTimestamp(kvNoTs))
        throw new Exception("PromptCacheNormalizer falsely modified non-timestamp system prompt");
    // Inline, dotted (German date / a.m.), and German clock/date formats must also stabilize cleanly.
    var kvInline=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"Acknowledge briefly and stop. Current time is 3:04 a.m. Today's date is 27.12.2026.\nUse tools."},{"role":"user","content":"Hallo"}]}""")!.AsObject();
    if(!PromptCacheNormalizer.StabilizeSystemTimestamp(kvInline) ||
       kvInline["messages"]![0]!["content"]!.GetValue<string>() != "Acknowledge briefly and stop.\nUse tools." ||
       !kvInline["messages"]![1]!["content"]!.GetValue<string>().StartsWith("[Current time is 3:04 a.m. Today's date is 27.12.2026.]\n", StringComparison.Ordinal))
        throw new Exception("PromptCacheNormalizer failed on inline dotted timestamp: " + kvInline.ToJsonString());
    var kvGerman=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"Du bist ein Assistent.\nAktuelle Uhrzeit: 03:04:46. Heutiges Datum: 27.12.2026.\nNutze Tools."},{"role":"user","content":"Hallo"}]}""")!.AsObject();
    if(!PromptCacheNormalizer.StabilizeSystemTimestamp(kvGerman) ||
       kvGerman["messages"]![0]!["content"]!.GetValue<string>() != "Du bist ein Assistent.\nNutze Tools.")
        throw new Exception("PromptCacheNormalizer failed on German timestamp: " + kvGerman.ToJsonString());
    var kvClockDetect=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"Custom header 03:04:46 remaining"},{"role":"user","content":"Hallo"}]}""")!.AsObject();
    if(PromptCacheNormalizer.FindUnstabilizedTimeOffset(kvClockDetect) != 14)
        throw new Exception("FindUnstabilizedTimeOffset missed unstripped clock pattern");
    var kvDynamicHints=JsonNode.Parse("""{"model":"gateway-voice:latest","messages":[{"role":"system","content":"Static instructions.\nCurrent time is 13:03:34.\n\nreference=last_selection (1): weather.home\nPresence area hint: living_room\npending_schedules: 1"},{"role":"user","content":"Schneit es?"}]}""")!.AsObject();
    if(!PromptCacheNormalizer.StabilizeSystemTimestamp(kvDynamicHints) ||
       kvDynamicHints["messages"]![0]!["content"]!.GetValue<string>() != "Static instructions." ||
       !kvDynamicHints["messages"]![1]!["content"]!.GetValue<string>().Contains("reference=last_selection (1): weather.home") ||
       !kvDynamicHints["messages"]![1]!["content"]!.GetValue<string>().Contains("Presence area hint: living_room") ||
       !kvDynamicHints["messages"]![1]!["content"]!.GetValue<string>().Contains("pending_schedules: 1"))
        throw new Exception("PromptCacheNormalizer failed to relocate volatile tail hints: " + kvDynamicHints.ToJsonString());
    // Cross-satellite TTS echo with 1-2 ASR glitches must be suppressed ONLY when correlated playback
    // is present, without falsely suppressing genuine user follow-up requests or interruptions.
    var echoDedup=new VoiceUtteranceDeduplicator();
    echoDedup.RecordAssistantSpeechText("conv-a","Ich habe die Lichter im Treppenhaus ein kleines bisschen wärmer eingestellt.", satellite: "sat-a");
    var echoReq=JsonNode.Parse("""{"messages":[{"role":"user","content":"Ich habe dich da im Treffenhaus ein kleines bisschen wärmer eingestellt."}]}""")!.AsObject();
    var noPbEcho=echoDedup.TryCheckAndRecord(echoReq,"conv-b-nopb",4000, satellite: "sat-b");
    if(!noPbEcho.Admitted)
        throw new Exception($"Generated text alone without correlated playback must not suppress: {noPbEcho}");
    echoDedup.RecordPlayback("sat-a", active: true);
    var echoRes=echoDedup.TryCheckAndRecord(echoReq,"conv-b",4000, satellite: "sat-b", evidence: new VoiceWakeEvidence(HasCorrelatedPlayback: true));
    if(!echoRes.Suppressed || echoRes.Reason!="tts_echo")
        throw new Exception("Bigram TTS echo detection missed slightly garbled cross-satellite echo with correlated playback");
    var followUpReq=JsonNode.Parse("""{"messages":[{"role":"user","content":"Ich bin bereit. Ich hätte dich gebeten, die Lichter noch ein kleines bisschen wärmer zu machen."}]}""")!.AsObject();
    var falseEcho=echoDedup.TryCheckAndRecord(followUpReq,"conv-c",4000, satellite: "sat-b", evidence: new VoiceWakeEvidence(HasCorrelatedPlayback: true));
    if(!falseEcho.Admitted)
        throw new Exception($"Bigram TTS echo falsely suppressed genuine user follow-up: {falseEcho.Reason}");
    var negatedFollowUp=JsonNode.Parse("""{"messages":[{"role":"user","content":"Ich habe die Lichter im Treppenhaus nicht ein kleines bisschen wärmer eingestellt."}]}""")!.AsObject();
    if(!echoDedup.TryCheckAndRecord(negatedFollowUp,"conv-d",4000, satellite: "sat-b", evidence: new VoiceWakeEvidence(HasCorrelatedPlayback: true)).Admitted)
        throw new Exception("Negated interruption during playback must not be suppressed as TTS echo");

    // Exercise the same ordering as the gateway. HA keeps its original unmodified
    // messages, including the same system clock for some multi-turn conversations.
    var clockTracker = new ConversationTracker();
    JsonArray NormalizeTurn(JsonObject original, string scope, JsonObject? accepted = null)
    {
        var request = original.DeepClone().AsObject();
        var turn = new RequestObservation(context);
        turn.ObserveInput(request);
        turn.Correlate(clockTracker, request, scope, affinity:false, attribute:false);
        if (!turn.StabilizeSystemTimestamp(request) || turn.StabilizeSystemTimestamp(request))
            throw new Exception("Clock normalization must apply exactly once");
        if (accepted is not null) turn.ObserveAnswer(accepted);
        return request["messages"]!.AsArray();
    }
    const string systemClock = "Use HA.\nCurrent time is 23:59:59. Today's date is 2026-12-18.";
    var clockStart = Chat(("system",systemClock),("user","kitchen"));
    var acceptedText = new JsonObject { ["role"]="assistant", ["content"]="done" };
    var clockFirst = NormalizeTurn(clockStart, "clock", toolAnswer);
    var withResult = clockStart.DeepClone().AsObject();
    withResult["messages"]!.AsArray().Add(toolAnswer.DeepClone());
    withResult["messages"]!.AsArray().Add(new JsonObject { ["role"]="tool", ["content"]="{}" });
    var clockTool = NormalizeTurn(withResult, "clock", acceptedText);
    var spoken = withResult.DeepClone().AsObject();
    spoken["messages"]!.AsArray().Add(acceptedText.DeepClone());
    spoken["messages"]!.AsArray().Add(new JsonObject { ["role"]="user", ["content"]="and the hall" });
    var clockSpoken = NormalizeTurn(spoken, "clock", acceptedText);
    if (!JsonNode.DeepEquals(clockFirst[1],clockTool[1]) ||
        !Enumerable.Range(0,clockTool.Count).All(i=>JsonNode.DeepEquals(clockTool[i],clockSpoken[i])) ||
        clockSpoken[5]!["content"]!.ToString()!="and the hall")
        throw new Exception("A tool round or spoken follow-up changed the cached prefix");

    var nextDay = spoken.DeepClone().AsObject();
    nextDay["messages"]![0]!["content"]="Use HA.\nCurrent time is 00:00:01. Today's date is 2026-12-19.";
    nextDay["messages"]!.AsArray().Add(acceptedText.DeepClone());
    nextDay["messages"]!.AsArray().Add(new JsonObject { ["role"]="user", ["content"]="now?" });
    var refreshed = NormalizeTurn(nextDay, "clock", acceptedText);
    if (refreshed[1]!["content"]!.ToString()!="kitchen" ||
        refreshed[7]!["content"]!.ToString()!="[Current time is 00:00:01. Today's date is 2026-12-19.]\nnow?")
        throw new Exception("A refreshed clock must never be attached to a historical utterance");
    nextDay["messages"]!.AsArray().Add(acceptedText.DeepClone());
    nextDay["messages"]!.AsArray().Add(new JsonObject { ["role"]="user", ["content"]="again" });
    var later = NormalizeTurn(nextDay, "clock");
    if (!JsonNode.DeepEquals(refreshed[7],later[7]) || later[9]!["content"]!.ToString()!="again")
        throw new Exception("The newly established clock position did not survive a continuation");

    var clockSecond = Chat(("system",systemClock),("user","kitchen"),("assistant","done"),("user","hall"));
    NormalizeTurn(clockStart, "duplicate-clock", acceptedText);
    NormalizeTurn(clockStart, "duplicate-clock", acceptedText);
    NormalizeTurn(clockStart, "not-committed");
    foreach (var scope in new[] { "duplicate-clock", "not-committed", "unrelated" })
    {
        var unmatched = NormalizeTurn(clockSecond, scope);
        if (unmatched[1]!["content"]!.ToString()!="kitchen" ||
            !unmatched[3]!["content"]!.ToString().EndsWith("\nhall"))
            throw new Exception($"Clock placement leaked through {scope}");
    }
    NormalizeTurn(clockStart, "changed-system", acceptedText);
    var changedSystem = clockSecond.DeepClone().AsObject();
    changedSystem["messages"]![0]!["content"] = "New area.\n" + systemClock;
    var changedTurn = NormalizeTurn(changedSystem,"changed-system");
    if (changedTurn[1]!["content"]!.ToString() != "kitchen" || changedTurn[3]!["content"]!.ToString()=="hall")
        throw new Exception("Changed system text inherited a clock position");
    NormalizeTurn(clockStart, "trimmed", acceptedText);
    NormalizeTurn(clockSecond, "trimmed", acceptedText);
    var trimmed = NormalizeTurn(Chat(("system",systemClock),("user","hall"),("assistant","done"),("user","office")), "trimmed");
    if (trimmed[1]!["content"]!.ToString() != "hall" || !trimmed[3]!["content"]!.ToString().EndsWith("\noffice"))
        throw new Exception("Trimmed history inherited a clock position");

    // VoiceRunTelemetryStore records HA prep timings and marks unavailable stages explicitly.
    var telemetryDb=Path.Combine(folder,"voice-runs.db");
    var voiceRunsStore=new VoiceRunTelemetryStore(telemetryDb,NullLogger.Instance);
    voiceRunsStore.ObserveEvent(new VoiceRunEventInput("sat-1","sess-1","processing",EventVersion:1,RunId:"run-1",Sequence:1,MonotonicTime:10.0,HaIndexRebuildMs:0.0,HaContextBuildMs:1.25,HaToolSchemaMs:0.42),null,null,14,100);
    var sampleRow=Row(Guid.NewGuid(),DateTimeOffset.UtcNow,"conv-tel") with {VoiceRunKey="run:run-1",SatelliteKey="sat-1"};
    var pageArr=new[]{sampleRow};
    voiceRunsStore.AttachPlayback(pageArr,14,100);
    var pb=pageArr[0].Playback;
    if(pb is null || pb.HaIndexRebuildMs!=0.0 || pb.HaContextBuildMs!=1.25 || pb.HaToolSchemaMs!=0.42 || pb.StageAvailability?["haLocalIntent"]!="unavailable" || pb.StageAvailability?["phononFirstAudio"]!="unavailable" || pb.StageAvailability?["initialContextBuild"]!="measured")
        throw new Exception("VoiceRunTelemetryStore did not expose HA prep timings and unavailable stage markers");
    var bufferedVoiceInput=(JsonObject)toolInput.DeepClone(); bufferedVoiceInput["stream"]=false;
    if(ResolvedDeliveryPolicy.Resolve(voiceCfg,"/api/chat","voice",bufferedVoiceInput).AllowEarlyVisibleTextWithTools)
        throw new Exception("stream:false should stay buffered");
    var structuredVoiceInput=(JsonObject)toolInput.DeepClone(); structuredVoiceInput["format"]="json";
    if(ResolvedDeliveryPolicy.Resolve(voiceCfg,"/api/chat","voice",structuredVoiceInput).AllowEarlyVisibleTextWithTools)
        throw new Exception("structured format should stay buffered");
    if(ResolvedDeliveryPolicy.Resolve(voiceCfg,"/v1/chat/completions","voice",toolInput).AllowEarlyVisibleTextWithTools ||
       ResolvedDeliveryPolicy.Resolve(voiceCfg,"/api/chat","instant",toolInput).AllowEarlyVisibleTextWithTools ||
       ResolvedDeliveryPolicy.Resolve(voiceCfg with {VoiceDeliveryMode="legacy_complete"},"/api/chat","voice",toolInput).AllowEarlyVisibleTextWithTools)
        throw new Exception("Non-voice, OpenAI, or legacy_complete unexpectedly allowed early tools");

    var mockParent=new Microsoft.AspNetCore.Http.DefaultHttpContext();
    mockParent.Request.Path="/api/chat";
    using var offeredLoser=new IsolatedChatAttempt(mockParent,toolInput,true,mockParent.RequestServices,earlyPolicy);
    var loserStarted=new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
    using var loserCts=new CancellationTokenSource(TimeSpan.FromSeconds(10));
    var loserTask=offeredLoser.StartAsync(async (c,tok)=>{
        c.Response.StatusCode=200;
        c.Response.ContentType="application/x-ndjson";
        loserStarted.TrySetResult();
        await c.Response.Body.WriteAsync("{\"done\":false,\"message\":{\"role\":\"assistant\",\"content\":\"Hello \"}}\n"u8.ToArray(),tok);
        await c.Response.Body.WriteAsync("{\"done\":true,\"message\":{\"role\":\"assistant\",\"content\":\"world\"}}\n"u8.ToArray(),tok);
    },loserCts.Token);
    await loserStarted.Task;
    var loserCandidate=await loserTask;
    if(loserCandidate is null || !loserCandidate.Early) throw new Exception("Loser did not offer early text");
    offeredLoser.DiscardAsLoser();
    await offeredLoser.Completion.WaitAsync(loserCts.Token);
    if(offeredLoser.Outcome!="valid") throw new Exception("Discarded offered loser did not complete cleanly");

    // v1.6.1: ResolvedLocalTarget, multi-model/digest RunnerContext migration, isolated invalidation, and VoiceRunTelemetryStore.
    var target=new ResolvedLocalTarget("voice","qwen3.5:9b-mtp-q4_K_M",null,16384,"configured",7,null,true);
    var enriched=target.WithResidency("sha256:abc",Guid.NewGuid());
    if(enriched.CanonicalModel!="qwen3.5:9b-mtp-q4_K_M" || enriched.Profile!="voice" || enriched.ConfigRevision!=7 || enriched.Digest!="sha256:abc") throw new Exception("ResolvedLocalTarget immutability/evidence update failed");
    var voiceTracker=new VoiceOfferLatencyTracker();
    var vt1=VoiceOfferLatencyTracker.For(enriched.Profile,enriched.CanonicalModel,enriched.Digest,enriched.EffectiveContext,enriched.ResidencyEpoch,4096,toolInput,false);
    var vtOther=VoiceOfferLatencyTracker.For(enriched.Profile,"qwen4:latest",enriched.Digest,enriched.EffectiveContext,enriched.ResidencyEpoch,4096,toolInput,false);
    for(int i=0;i<3;i++) { voiceTracker.Observe(vt1,0.5,0,true); voiceTracker.Observe(vtOther,0.8,0,true); }
    voiceTracker.InvalidateModel("qwen3.5:9b-mtp-q4_K_M");
    if(voiceTracker.Budget(vt1,750,2000).Samples!=0 || voiceTracker.Budget(vtOther,750,2000).Samples!=3) throw new Exception("VoiceOfferLatencyTracker model invalidation affected unrelated model");
    var legacyCtxPath=Path.Combine(folder,"legacy-runner-context.json");
    File.WriteAllText(legacyCtxPath,"{\"Model\":\"qwen4:latest\",\"Context\":32768}");
    var migratedCtx=new RunnerContext(legacyCtxPath,NullLogger.Instance);
    if(migratedCtx.Learned("qwen4:latest")!=32768 || migratedCtx.Learned("qwen3.5:9b-mtp-q4_K_M") is not null) throw new Exception("Legacy RunnerContext migration or isolation failed");
    migratedCtx.Confirm("qwen3.5:9b-mtp-q4_K_M",16384,16384,"sha256:aaaa");
    if(migratedCtx.Learned("qwen4:latest")!=32768 || migratedCtx.Learned("qwen3.5:9b-mtp-q4_K_M","sha256:aaaa")!=16384) throw new Exception("Multi-model RunnerContext failed");
    if(migratedCtx.Learned("qwen3.5:9b-mtp-q4_K_M","sha256:bbbb") is not null) throw new Exception("Digest change did not invalidate learned context");
    migratedCtx.Invalidate("qwen3.5:9b-mtp-q4_K_M","sha256:bbbb");
    if(migratedCtx.Learned("qwen4:latest")!=32768 || migratedCtx.Learned("qwen3.5:9b-mtp-q4_K_M") is not null) throw new Exception("Model invalidation corrupted unrelated model");
    var reopenedMultiCtx=new RunnerContext(legacyCtxPath,NullLogger.Instance);
    if(reopenedMultiCtx.Learned("qwen4:latest")!=32768) throw new Exception("Multi-model RunnerContext persistence failed");
    var digestLatency=new LocalLatencyTracker();
    var k1=LocalLatencyTracker.For("qwen3.5:9b",16384,4096,new JsonObject(),false,"d1")!;
    var k2=LocalLatencyTracker.For("qwen3.5:9b",16384,4096,new JsonObject(),false,"d2")!;
    var kOther=LocalLatencyTracker.For("qwen4:latest",16384,4096,new JsonObject(),false,"d3")!;
    for(int i=0;i<3;i++) { digestLatency.Observe(k1,1.0,0); digestLatency.Observe(kOther,2.0,0); }
    if(digestLatency.Budget(k1,500,5000).Samples!=3 || digestLatency.Budget(k2,500,5000).Samples!=0) throw new Exception("Digest partition failed in LocalLatencyTracker");
    digestLatency.InvalidateModel("qwen3.5:9b");
    if(digestLatency.Budget(k1,500,5000).Samples!=0 || digestLatency.Budget(kOther,500,5000).Samples!=3) throw new Exception("Model latency invalidation affected unrelated model");
    // A later telemetry update from a new build must not relabel an old run.
    var pausesPath=Path.Combine(folder,"pauses.sqlite3");
    var oldVoice=new VoiceRunTelemetryStore(pausesPath,NullLogger.Instance);
    var satId=new string('a',64);
    oldVoice.RecordAudioTurn(satId,"old","silero_silence",500,210,null,null,false,null,150,14,100);
    var newVoice=new VoiceRunTelemetryStore(pausesPath,NullLogger.Instance) { Stamp=()=>baselineStamp };
    newVoice.RecordAudioTurn(satId,"old","silero_silence",501,211,null,null,false,null,150,14,100);
    newVoice.RecordAudioTurn(satId,"new","smart_turn",900,310,25,null,false,null,130,14,100,
        sttBackend:"proxmox_n100",smartTurnEvaluations:2,pauses:new(1,1,0,1));
    var voiceReport=new PerformanceReport(new(),baselineStamp);
    newVoice.CollectPerformance(voiceReport,CancellationToken.None);
    var voiceSummary=JsonSerializer.SerializeToElement(voiceReport.Result());
    var voiceCounts=voiceSummary.GetProperty("after").GetProperty("counts");
    if (voiceCounts.GetProperty("runs").GetInt32()!=1 || voiceCounts.GetProperty("resumed").GetInt32()!=1 ||
        voiceCounts.GetProperty("desktopMiss").GetInt32()!=1 || voiceCounts.TryGetProperty("heldRecheck",out _) ||
        voiceSummary.GetProperty("previous").ValueKind!=JsonValueKind.Null ||
        !voiceSummary.GetProperty("choices").ToString().Contains("unknown"))
        throw new Exception("Mixed legacy and versioned voice runs or lost pause measurements");
    var voiceStorePath=Path.Combine(folder,"voice-runs.sqlite3");
    var voiceClock=new TestClock();
    var voiceStore=new VoiceRunTelemetryStore(voiceStorePath,NullLogger.Instance,voiceClock);
    if(VoiceRunTelemetryStore.ValidEvent(new("sat","sess","listening",Sequence:-1),out _,out _)) throw new Exception("Negative sequence accepted");
    if(VoiceRunTelemetryStore.ValidEvent(new("sat","sess","listening",MonotonicTime:double.NaN),out _,out _)) throw new Exception("NaN monotonic time accepted");
    if(VoiceRunTelemetryStore.ValidEvent(new("sat","sess","listening",Quality:"high"),out _,out _)) throw new Exception("Invalid quality enum accepted");
    var reqId=Guid.NewGuid();
    if(VoiceRunTelemetryStore.ValidEvent(new("sat","sess","listening",LastSpeechMonotonic:double.PositiveInfinity),out _,out _) ||
       VoiceRunTelemetryStore.ValidEvent(new("sat","sess","processing",DeviceActionMonotonic:double.NaN),out _,out _) ||
       VoiceRunTelemetryStore.ValidEvent(new("sat","sess","listening",VadSilenceTargetMs:-1),out _,out _))
        throw new Exception("Invalid endpoint timing accepted");
    var listeningEvent=new VoiceRunEventInput("sat-b","sess-b","listening",1,"run-b",1,100.0);
    voiceStore.ObserveEvent(listeningEvent,null,null,14,100);
    voiceStore.ObserveEvent(listeningEvent with {Sequence=2,MonotonicTime=108.0},null,null,14,100);
    var timing=voiceStore.ObserveEvent(listeningEvent with {Sequence=3,Phase="responding",MonotonicTime=112.0,
        VadSpeechStartMonotonic=100.5,VadSpeechEndMonotonic=109.5,SttFinalMonotonic=109.5,
        IntentStartMonotonic=110.0,VadSilenceTargetMs=700},null,null,14,100)!;
    if(timing.ListeningToProcessingMs!=10000 || timing.ListeningToRespondingMs!=12000 ||
       timing.EndOfUtteranceDetectionMs!=null || timing.SpeechEndToSttFinalMs!=0 ||
       timing.HaTtsStartMonotonic!=null || timing.EndToEndSpeechEndToAudioMs!=null)
        throw new Exception("Listening heartbeat shifted timing or missing audio/detection timing was inferred");
    if((timing with {HaLastSpeechMonotonic=110}).EndOfUtteranceDetectionMs!=null ||
       (timing with {HaLastSpeechMonotonic=100}).EndOfUtteranceDetectionMs!=null)
        throw new Exception("Reversed speech timing must remain unavailable");
    var observed = timing with { HaDeviceActionMonotonic=110, HaFirstAudioMonotonic=111, HaPlaybackStartMonotonic=111.25 };
    if (observed.LastSpeechToDeviceActionMs != null || observed.LastSpeechToFirstAudioMs != null ||
        observed.LastSpeechToPlaybackStartMs != null)
        throw new Exception("Detector end substituted for missing last voiced frame");
    if ((observed with { HaLastSpeechMonotonic=112 }) is not
        { LastSpeechToDeviceActionMs:null, LastSpeechToFirstAudioMs:null, LastSpeechToPlaybackStartMs:null })
        throw new Exception("Reversed device or audio timing accepted");
    var action = voiceStore.ObserveEvent(listeningEvent with {Sequence=4,Phase="responding",
        LastSpeechMonotonic=109,DeviceActionMonotonic=110},null,null,14,100)!;
    var playback = voiceStore.ObserveEvent(listeningEvent with {Sequence=5,Phase="idle",
        DeviceActionMonotonic=111,PlaybackStartMonotonic=111.25},null,null,14,100)!;
    if (action.LastSpeechToDeviceActionMs!=1000 || playback.LastSpeechToDeviceActionMs!=1000 ||
        playback.LastSpeechToPlaybackStartMs!=2250 || playback.LastSpeechToFirstAudioMs!=null)
        throw new Exception("First verified change or independent playback time lost across events");
    voiceStore.Delete(timing.RunKey);
    var ev1=new VoiceRunEventInput("sat-a","sess-1","listening",1,"run-1",1,10.0,voiceClock.Now,"measured","voice","accepted","group-1",WakeDetectedMonotonic:9.5,VadSpeechStartMonotonic:10.2,VadSpeechEndMonotonic:11.0,GatewayRequestId:reqId.ToString());
    var r1=voiceStore.ObserveEvent(ev1,reqId,"started_awake_only",14,100)!;
    var evDup=ev1 with { Phase="error", Sequence=1 };
    var rDup=voiceStore.ObserveEvent(evDup,reqId,null,14,100)!;
    if(rDup.Phase!="listening") throw new Exception("Duplicate sequence overwrote state");
    var ev2=new VoiceRunEventInput("sat-a","sess-1","responding",1,"run-1",2,11.8,voiceClock.Now,"measured","voice","accepted","group-1",FirstAudioMonotonic:11.9,PipelinePath:"llm");
    var r2=voiceStore.ObserveEvent(ev2,null,null,14,100)!;
    var measured=r2 with {HaSttFinalMonotonic=11.3,HaPlaybackStartMonotonic=12.1};
    if(measured.SttFinalToFirstAudioMs!=600 || measured.SttFinalToPlaybackMs!=800 ||
        r2.SttFinalToFirstAudioMs!=null || (measured with {HaSttFinalMonotonic=13}).SttFinalToPlaybackMs!=null)
        throw new Exception("Invalid transcript-to-audio or playback timing");
    if(r2.EndToEndSpeechEndToAudioMs is not double e2e || Math.Abs(e2e-900.0)>1.0 || r2.PlaybackDurationMs is not null) throw new Exception("Monotonic delta computation or missing-stage null preservation failed");
    var hRow=new HistoryRow(reqId,voiceClock.Now,voiceClock.Now,voiceClock.Now.AddMilliseconds(400),"/api/chat",null,"voice","gateway-voice:latest","voice","instant",true,"local",null,"qwen3.5:9b-mtp-q4_K_M","local_dispatch",0.05,0.35,0.4,50,20,0m,1,200,"completed",ReportedLoadSeconds:0.1,ReportedPromptEvalSeconds:0.05,ReportedEvalSeconds:0.25,FirstByteSeconds:0.12,PromptEvalCachedCount:40,FirstDownstreamTextSeconds:0.11,ModelDigest:"sha256:abc",EffectiveContext:16384,ContextSource:"configured");
    voiceStore.CorrelateGatewayRequest(hRow,r2.RunKey,"inferred_unique",false,false,14,100);
    // Second unrelated request must not overwrite explicit binding.
    voiceStore.CorrelateGatewayRequest(hRow with {Id=Guid.NewGuid(),ActualModel="wrong-model"},r2.RunKey,"inferred_unique",false,false,14,100);
    var listed=JsonSerializer.SerializeToElement(voiceStore.List(10,0,null,null,null,null,14,100),new JsonSerializerOptions(JsonSerializerDefaults.Web));
    var run0=listed.GetProperty("runs")[0];
    if(run0.GetProperty("correlationQuality").GetString()!="explicit" || run0.GetProperty("actualModel").GetString()!="qwen3.5:9b-mtp-q4_K_M" || run0.GetProperty("coldLoad").GetBoolean() || Math.Abs(run0.GetProperty("gatewayFirstContentMs").GetDouble()-110.0)>0.1) throw new Exception("Explicit correlation, cold/warm classification, or streaming first-content correlation failed");
    if(listed.GetProperty("summary").GetProperty("percentiles").GetProperty("endToEndSpeechEndToAudioMs").GetProperty("p50").GetDouble()<899) throw new Exception("Voice run percentile summary failed");
    if(voiceStore.Delete(r2.RunKey)!=1) throw new Exception("Voice run delete failed");
    Console.WriteLine("Conversation correlation, ambiguity, expiration, isolation and warmup timing passed.");
} finally { Directory.Delete(folder,true); }

sealed class TestClock : TimeProvider { public DateTimeOffset Now { get; set; }=DateTimeOffset.UtcNow; public override DateTimeOffset GetUtcNow()=>Now; }
