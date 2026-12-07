using System.Text.Json;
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
    Console.WriteLine("History persistence, retention, filtering, deletion and capacity passed.");
} finally { Directory.Delete(folder,true); }
