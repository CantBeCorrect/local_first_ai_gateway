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
    if(!VoiceResponsePolicy.Apply(voice,30) || !voice["messages"]![0]!["content"]!.ToString().Contains("30 words") || voice["tools"]!.AsArray().Count!=1) throw new Exception("Voice guidance failed");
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
    Console.WriteLine("Conversation correlation, ambiguity, expiration, isolation and warmup timing passed.");
} finally { Directory.Delete(folder,true); }

sealed class TestClock : TimeProvider { public DateTimeOffset Now { get; set; }=DateTimeOffset.UtcNow; public override DateTimeOffset GetUtcNow()=>Now; }
