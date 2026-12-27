using System.Text.Json;
using Microsoft.Data.Sqlite;

namespace LocalFirstAiGateway.Statistics;

public record PerformanceStamp(string Release, long Revision, string? Integration, string? Agent, string? Schema);
public record PerformanceFilter(string? Current = null, string? Previous = null, Dictionary<string,string>? Filters = null,
    int Days = 90, string GroupBy = "release");

// Group only on operational dimensions. Never put prompts, transcripts, action arguments,
// device targets, request identifiers or conversation IDs into long-lived aggregates.
public sealed record Workload(string Release, string Revision, string Integration, string Agent, string Schema,
    string Profile, string Model, string Digest, string Satellite, string Load, string Kind, string Tools,
    string Stt, string Turn, string Route)
{
    public const string Missing = "unknown";
    public static Workload For(PerformanceStamp? stamp, string? profile, string? model, string? digest,
        string? satellite, bool? cold, bool voice, bool? tools, string? stt, string? turn, string? route) =>
        new(stamp?.Release ?? Missing, stamp?.Revision.ToString() ?? Missing, stamp?.Integration ?? Missing,
            stamp?.Agent ?? Missing, stamp?.Schema ?? Missing, profile ?? Missing, model ?? Missing, digest ?? Missing,
            satellite ?? Missing, cold switch { true => "cold", false => "warm", _ => Missing },
            voice ? "voice" : "regular", tools?.ToString() ?? Missing, stt ?? Missing, turn ?? Missing, route ?? Missing);
    public Dictionary<string,string> Fields() => new()
    {
        ["release"]=Release, ["revision"]=Revision, ["integration"]=Integration, ["agent"]=Agent,
        ["schema"]=Schema, ["profile"]=Profile, ["model"]=Model, ["digest"]=Digest, ["satellite"]=Satellite,
        ["load"]=Load, ["kind"]=Kind, ["tools"]=Tools, ["stt"]=Stt, ["turn"]=Turn, ["route"]=Route
    };
}

// Merge distributions, never percentiles. Rounding to 10 ms keeps archived histograms small.
public sealed class Measurements
{
    public Dictionary<string,long> Counts { get; set; } = new();
    public Dictionary<string,Dictionary<int,long>> Times { get; set; } = new();
    public decimal Cost { get; set; }
    public void Count(string key, bool include = true, long n = 1)
    {
        if (include) Counts[key] = Counts.GetValueOrDefault(key) + n;
    }
    public void Time(string key, double? ms, long n=1)
    {
        if (ms is not double value || !double.IsFinite(value) || value < 0 || value > 86400000) return;
        if (!Times.TryGetValue(key, out var hist)) Times[key] = hist = new();
        int bucket = (int)Math.Round(value/10)*10;
        hist[bucket] = hist.GetValueOrDefault(bucket) + n;
    }
    public void Merge(Measurements other)
    {
        foreach (var (key,n) in other.Counts) Count(key,true,n);
        foreach (var (key,hist) in other.Times)
            foreach (var (bucket,n) in hist) Time(key,bucket,n);
        Cost += other.Cost;
    }
    private static object Percentiles(Dictionary<int,long> hist)
    {
        long total = hist.Values.Sum();
        var ordered = hist.OrderBy(x => x.Key).ToArray();
        int Rank(double p)
        {
            long remaining=(long)Math.Ceiling(p*total);
            foreach (var (ms,count) in ordered) if ((remaining-=count)<=0) return ms;
            return 0;
        }
        return new { n=total, p50=Rank(.5), p95=Rank(.95) };
    }
    public object Report() => new { counts=Counts, times=Times.ToDictionary(p=>p.Key,p=>Percentiles(p.Value)), costUsd=Cost };
}

public sealed class PerformanceSeries(bool voice, Func<int>? archiveDays = null)
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private string Archive => voice ? "voice_totals" : "request_totals";
    private string Table => voice ? "voice_runs" : "request_history";
    private string Timestamp => voice ? "updated_at" : "completed";
    private string Payload => voice ? "payload" :
        "CASE WHEN json_valid(payload) THEN json_remove(payload,'$.promptText','$.responseText','$.toolCalls','$.toolResults','$.failureDetail','$.handover.localFailureDetail') END";
    private int RetentionDays => archiveDays?.Invoke() ?? 90;
    public void Initialize(SqliteConnection db)
    {
        using var cmd = db.CreateCommand();
        cmd.CommandText = $"CREATE TABLE IF NOT EXISTS {Archive}(day INTEGER, dimensions TEXT, metrics TEXT, PRIMARY KEY(day,dimensions))";
        cmd.ExecuteNonQuery();
    }

    private (Workload,Measurements) Project(string json, out string? intended)
    {
        intended = null;
        var m = new Measurements();
        if (voice)
        {
            var v = JsonSerializer.Deserialize<VoiceRunRecord>(json,Json)!;
            var w = Workload.For(v.Stamp,v.Profile,v.ActualModel,v.ModelDigest,v.SatelliteKey,v.ColdLoad,true,
                v.HasTools,v.AudioSttBackend,v.AudioSmartTurnBackend,v.Route);
            m.Count("runs");
            m.Count("voiceErrors", v.ErrorStage is not null);
            m.Time("lastSpeechToDeviceAction",v.LastSpeechToDeviceActionMs);
            m.Time("lastSpeechToFirstAudio",v.LastSpeechToFirstAudioMs);
            m.Time("lastSpeechToPlaybackStart",v.LastSpeechToPlaybackStartMs);
            m.Time("speechToAudio",v.EndToEndSpeechEndToAudioMs);
            m.Time("endpoint",v.AudioEndpointLatencyMs ?? v.EndOfUtteranceDetectionMs);
            m.Time("stt",v.AudioUpstreamSttMs);
            m.Time("smartTurn",v.AudioSmartTurnMs);
            m.Time("context",v.HaContextBuildMs);
            m.Time("tts",v.TtsToFirstAudioMs);
            if (v.Pauses is { } p)
            {
                m.Count("pauseRuns");
                m.Count("held", p.Holds > 0);
                m.Count("resumed", p.Resumes > 0);
                m.Count("heldRecheck", p.Holds > 0 && p.Resumes == 0 && p.Timeouts == 0 && v.AudioSmartTurnEvaluations > 1);
                m.Count("turnTimeout", p.Timeouts > 0);
                m.Count("desktopMiss", p.DesktopMisses > 0);
            }
            m.Count("reevaluated",v.AudioSmartTurnEvaluations > 1);
            m.Count("turns",v.AudioSmartTurnEvaluations > 0);
            m.Count("speechTurns",v.AudioEndpointReason is not null);
            m.Count("speakerChanges",v.AudioEndpointReason=="speaker_change");
            m.Count("maxWait",v.AudioEndpointReason=="smart_turn_max_wait");
            m.Count("sttMeasured",v.AudioUpstreamSttMs.HasValue);
            m.Count("slowStt",v.AudioUpstreamSttMs>=1000);
            m.Count("isolated",v.AudioGpuTseUsed==true);
            return (w,m);
        }
        var r = JsonSerializer.Deserialize<HistoryRow>(json,Json)!;
        bool isVoice = r.VoiceRunKey != null || r.Profile is "voice" or "voice-private";
        var key = Workload.For(r.Stamp,r.Profile,r.ActualModel,r.ModelDigest,r.SatelliteKey,
            r.ReportedLoadSeconds is double load ? load>.5 : null,isVoice,r.WithTools,null,null,r.Route);
        m.Count("requests");
        if (r.Feedback is { Rating: string rating } feedback && feedback.Valid())
        {
            if (rating == "wrong_satellite") intended = feedback.IntendedKey;
            m.Count("rated");
            m.Count("rating_"+rating);
        }
        m.Count("completed",r.Outcome=="completed");
        m.Count("failed",r.Outcome=="failed");
        m.Count("local",r.Route=="local" && r.Outcome=="completed");
        m.Count("cloud",r.Route=="cloud" && r.Outcome=="completed");
        m.Count("dispatched",r.CloudDispatchCount>0 || r.Route=="cloud");
        m.Count("suppressed",r.DuplicateOf!=null);
        m.Count("localOnly", !r.CloudAllowed);
        m.Count("continued", r.Continued == true);
        m.Count("toolFollowup", r.ToolRounds > 0);
        m.Count("repeatedTools", r.ToolRounds > 1);
        m.Count("nudged", r.ReadOnlyNudgeAttempted == true);
        m.Count("recovered", r.ReadOnlyNudgeRecovered == true);
        m.Count("localAfterDispatch", r.Outcome == "completed" && r.Route == "local" && r.CloudDispatchCount > 0);
        m.Time("toolOffer", r.FirstUsableToolOfferSeconds * 1000);
        if (r.Handover is { } h)
        {
            m.Time("budget", h.FirstContentBudgetMilliseconds);
            m.Count("races", h.LocalAttempted && h.CloudAttempted);
            m.Count("waitExpired", h.FallbackTrigger == "first_content_timeout");
            m.Count("queueExpired", h.FallbackTrigger == "local_queue_timeout");
            m.Count("stalled", h.FallbackTrigger == "generation_stalled");
            if (h.LocalTimeline?.Offer is double offer && h.CloudTimeline?.Dispatch is double sent
                && offer >= sent && h.FallbackTrigger == "first_content_timeout")
            {
                m.Time("offerLag", (offer - sent) * 1000);
                m.Count("nearMiss", r.CloudAllowed && r.Route == "cloud" && r.Outcome == "completed"
                    && h.LocalOutcome is "discarded_valid" or "discarded_after_first_content" && offer - sent <= .1);
            }
        }
        m.Count("unknownCost",r.EstimatedApiCostUsd==null && (r.Route=="cloud" || r.CloudDispatchCount>0));
        m.Cost=r.EstimatedApiCostUsd ?? 0;
        if (r.Outcome=="completed")
        {
            m.Time("total",r.TotalSeconds*1000);
            m.Time("queue",r.QueueWaitSeconds*1000);
            m.Time("load",r.ReportedLoadSeconds*1000);
            m.Time("firstText",r.FirstDownstreamTextSeconds*1000);
            m.Count("lateLocal",r.Route=="cloud" && r.Handover?.FallbackTrigger=="first_content_timeout"
                && r.Handover.LocalOutcome is "discarded_valid" or "discarded_after_first_content");
            m.Count("heavyLoad",r.ReportedLoadSeconds>=1 && r.ReportedLoadSeconds>=r.TotalSeconds*.3);
            m.Count("queued",r.QueueWaitSeconds>=.5 && r.QueueWaitSeconds>=r.TotalSeconds*.25);
        }
        return (key,m);
    }

    // Fold only automatically expiring rows into daily totals. Explicit deletions bypass this path.
    public void Prune(SqliteConnection db, string id, long cutoff, int maxRows, DateTimeOffset now)
    {
        var days = RetentionDays;
        long firstDay = now.ToUnixTimeSeconds()/86400 - days + 1;
        using var tx=db.BeginTransaction();
        using var cmd=db.CreateCommand();
        cmd.Transaction=tx;
        cmd.CommandText=$"DELETE FROM {Archive} WHERE day < $day";
        cmd.Parameters.AddWithValue("$day",firstDay);
        cmd.ExecuteNonQuery();
        cmd.CommandText=$"""
            DELETE FROM {Table} WHERE {id} IN
              (SELECT {id} FROM {Table} WHERE {Timestamp} < $cutoff
               UNION ALL SELECT {id} FROM (SELECT {id} FROM {Table} ORDER BY {Timestamp} DESC,{id} DESC LIMIT -1 OFFSET $max))
            RETURNING {Timestamp}, {Payload}
            """;
        cmd.Parameters.AddWithValue("$cutoff",cutoff);
        cmd.Parameters.AddWithValue("$max",maxRows);
        var totals = new Dictionary<(long,string),Measurements>();
        using (var read=cmd.ExecuteReader())
        {
            while (read.Read())
            {
                long day=read.GetInt64(0)/86400000;
                if(day<firstDay || days==0 || read.IsDBNull(1)) continue;
                try
                {
                    string payload=read.GetString(1);
                    if (payload=="null") continue;
                    var (work,metrics)=Project(payload, out _);
                    var key=(day,JsonSerializer.Serialize(work,Json));
                    if(totals.TryGetValue(key,out var existing)) existing.Merge(metrics);
                    else totals[key]=metrics;
                }
                catch(JsonException) { /* A damaged measurement must never prevent expiration. */ }
            }
        }
        foreach(var ((day,key),metrics) in totals)
        {
            cmd.Parameters.Clear();
            cmd.Parameters.AddWithValue("$day",day);
            cmd.Parameters.AddWithValue("$key",key);
            cmd.CommandText=$"SELECT metrics FROM {Archive} WHERE day=$day AND dimensions=$key";
            if(cmd.ExecuteScalar() is string previous) metrics.Merge(JsonSerializer.Deserialize<Measurements>(previous,Json)!);
            cmd.CommandText=$"INSERT OR REPLACE INTO {Archive} VALUES ($day,$key,$metrics)";
            cmd.Parameters.AddWithValue("$metrics",JsonSerializer.Serialize(metrics,Json));
            cmd.ExecuteNonQuery();
        }
        tx.Commit();
    }

    public void Collect(SqliteConnection db, PerformanceReport report, CancellationToken ct)
    {
        using var cmd=db.CreateCommand();
        cmd.CommandText=$"""
            SELECT {Timestamp}/86400000, NULL, {Payload} FROM {Table} WHERE {Timestamp} >= $since
            UNION ALL SELECT day,dimensions,metrics FROM {Archive} WHERE day >= $day
            """;
        cmd.Parameters.AddWithValue("$since",report.FirstDay*86400000);
        cmd.Parameters.AddWithValue("$day",Math.Max(report.FirstDay, DateTimeOffset.UtcNow.ToUnixTimeSeconds()/86400-RetentionDays+1));
        using var read=cmd.ExecuteReader();
        while(read.Read())
        {
            ct.ThrowIfCancellationRequested();
            if (read.IsDBNull(2)) continue;
            var payload=read.GetString(2);
            if (payload=="null") continue;
            try
            {
                string? intended = null;
                var (key,value)=read.IsDBNull(1) ? Project(payload, out intended) :
                    (JsonSerializer.Deserialize<Workload>(read.GetString(1),Json)!,JsonSerializer.Deserialize<Measurements>(payload,Json)!);
                report.Add(read.GetInt64(0),key,value,intended);
            }
            catch (JsonException) { /* Skip malformed measurements without losing the entire report. */ }
        }
    }
    public void Clear(SqliteConnection db)
    {
        using var command=db.CreateCommand();
        command.CommandText=$"DELETE FROM {Archive}";
        command.ExecuteNonQuery();
    }
}

public sealed class PerformanceReport(PerformanceFilter query, PerformanceStamp? active=null)
{
    public long FirstDay { get; } = DateTimeOffset.UtcNow.ToUnixTimeSeconds()/86400-query.Days+1;
    private readonly Dictionary<string,HashSet<string>> options=new();
    private readonly Dictionary<string,Measurements> groups=new();
    private readonly Dictionary<string,long> latest=new();
    private readonly Dictionary<Workload,Measurements> comparable=new();
    // Corrections are visible only as long as their original request is retained.
    private readonly Dictionary<(string Group,string Actual,string Intended),int> corrections=new();
    public void Add(long day, Workload key, Measurements metrics, string? intended = null)
    {
        var fields=key.Fields();
        foreach(var (name,value) in fields)
        {
            if(!options.TryGetValue(name,out var values)) options[name]=values=new();
            if(values.Count<200) values.Add(value);
        }
        if(query.Filters?.Any(f=>fields.GetValueOrDefault(f.Key)!=f.Value)==true) return;
        if (active!=null && key.Release==active.Release && key.Revision==active.Revision.ToString()
            && key.Schema==active.Schema && key.Integration==active.Integration && key.Agent==(active.Agent??Workload.Missing))
        {
            if(!comparable.TryGetValue(key,out var sample)) comparable[key]=sample=new();
            sample.Merge(metrics);
        }
        var group=fields[query.GroupBy];
        if (intended != null && key.Satellite != Workload.Missing && intended != key.Satellite)
        {
            var pair=(group,key.Satellite,intended);
            corrections[pair]=corrections.GetValueOrDefault(pair)+1;
        }
        if(!groups.TryGetValue(group,out var destination)) groups[group]=destination=new();
        destination.Merge(metrics);
        latest[group]=Math.Max(day,latest.GetValueOrDefault(group));
    }
    public object Result(object? recordings = null)
    {
        var choices=groups.Keys.OrderBy(k=>k==Workload.Missing).ThenByDescending(k=>latest[k])
            .ThenByDescending(k=>query.GroupBy=="revision" && long.TryParse(k,out var revision)?revision:0)
            .ThenByDescending(k=>Version.TryParse(k.TrimStart('v'),out var v)?v:null).ThenByDescending(k=>k).ToArray();
        string? a=query.Current ?? choices.FirstOrDefault();
        string? b=query.Previous ?? choices.FirstOrDefault(k=>k!=a && k!=Workload.Missing);
        object? Side(string? name)=>name!=null && groups.TryGetValue(name,out var m) ? m.Report() : null;
        var evidence=comparable.Where(pair=>pair.Key.Fields()[query.GroupBy]==a)
            .OrderByDescending(pair=>pair.Value.Counts.GetValueOrDefault("requests")+pair.Value.Counts.GetValueOrDefault("runs"))
            .Take(100).Select(pair=>new {workload=pair.Key,counts=pair.Value.Counts}).ToArray();
        var targets = corrections.Where(p=>p.Key.Group==a).OrderByDescending(p=>p.Value).Take(100)
            .Select(p=>new {actual=p.Key.Actual, intended=p.Key.Intended, count=p.Value}).ToArray();
        return new { options, active, evidence, recordings, corrections=targets, choices=choices.Take(200), current=a, previous=b, after=Side(a), before=Side(b) };
    }
}
