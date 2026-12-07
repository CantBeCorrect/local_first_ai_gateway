using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Statistics;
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
    reopened.Delete(secretId); if(reopened.Content(secretId,30,100) is not null) throw new Exception("Deleted text still accessible");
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
    var warmup=new WarmupTrace();
    var initial=warmup.Snapshot(); if(initial.Finished || initial.LoadSeconds is not null) throw new Exception("Unfinished timing not unknown");
    warmup.Stage("waking_desktop"); warmup.Stage("loading_model"); warmup.Stage("ready");
    var final=warmup.Snapshot(); if(final.Id!=initial.Id || !final.Finished || final.LoadSeconds is null || final.GateWaitSeconds is null || final.UpstreamWaitSeconds is null || final.ElapsedSeconds<0) throw new Exception("Warmup trace incomplete");
    Console.WriteLine("Conversation correlation, ambiguity, expiration, isolation and warmup timing passed.");
} finally { Directory.Delete(folder,true); }

sealed class TestClock : TimeProvider { public DateTimeOffset Now { get; set; }=DateTimeOffset.UtcNow; public override DateTimeOffset GetUtcNow()=>Now; }
