using System.Diagnostics;
using System.Text.Json;
using Microsoft.Data.Sqlite;
using LocalFirstAiGateway.Routing;
using LocalFirstAiGateway.Pricing;

namespace LocalFirstAiGateway.Statistics;

// Metadata by default. Optional bounded native text capture is explicit; never store headers or IP addresses.
public sealed class RequestObservation
{
    public Guid Id { get; } = Guid.NewGuid();
    public DateTimeOffset SubmittedAt { get; } = DateTimeOffset.UtcNow;
    private readonly long submitted = Stopwatch.GetTimestamp();
    private long? dispatched;
    private long? delivered;
    private DateTimeOffset? deliveredAt;
    private readonly TaskCompletionSource persisted=new(TaskCreationOptions.RunContinuationsAsynchronously);
    public Task HistoryPersisted=>persisted.Task;
    public void MarkHistoryPersisted()=>persisted.TrySetResult();
    public string Endpoint { get; }
    public string? ConversationId { get; private set; }
    public string ConversationAttribution { get; private set; } = "unassigned";
    private ConversationTracker? tracker;
    private ConversationTracker.Match? match;
    private bool affinityEnabled;
    private int affinityMinutes=30;
    public bool LocalAffinity => affinityEnabled && match?.LocalAffinity==true;
    public bool CanTrackAffinity => affinityEnabled && match is not null;
    public bool IsContinuation => affinityEnabled && match?.Continued==true;
    // Only the internally correlated, unique accepted-prefix ID is used to
    // preserve detached work. An arbitrary caller-supplied label is not enough.
    public string? PreparationConversation => affinityEnabled?match?.Id:null;
    public bool PreparedFor(Guid epoch) => affinityEnabled && match?.PreparedEpoch==epoch;
    public bool MarkPrepared(Guid epoch) => affinityEnabled && match is not null && tracker?.MarkPrepared(match,epoch)==true;
    public int LocalAffinityFailures => match?.Failures??0;
    public bool? AffinityAfter {get;set;}
    public int AffinityFailuresAfter {get;set;}
    public string? AffinityDecision {get;set;}
    public HandoverMetrics? Handover { get; set; }
    public double? QueueWaitSeconds { get; set; }
    public double? LocalReadyWaitSeconds { get; set; }
    public double? UpstreamWaitSeconds { get; set; }
    public double? FirstByteSeconds { get; private set; }
    public double? ReportedLoadSeconds { get; set; }
    public double? ReportedPromptEvalSeconds { get; set; }
    public long? PromptEvalCachedCount {get;set;}
    public double? ReportedEvalSeconds { get; set; }
    public double? CloudFirstContentSeconds { get; private set; }
    public double? CloudOutputWindowSeconds { get; private set; }
    public long? CloudReasoningTokens { get; private set; }
    public void ObserveCloudStream(CloudStreamCapture capture,long started) {
        CloudFirstContentSeconds=capture.FirstContentSeconds(started);
        CloudOutputWindowSeconds=capture.OutputWindowSeconds;
        CloudReasoningTokens=capture.ReasoningTokens;
    }
    public WarmupTrace? SharedWarmup { get; set; }
    public string? Source { get; }
    public string? RequestedModel { get; set; }
    public string Profile { get; set; } = "local";
    public string? Priority { get; set; }
    public bool CloudAllowed { get; set; }
    public string? Route { get; private set; }
    public string? Provider { get; private set; }
    public string? ActualModel { get; private set; }
    public string? Reason { get; set; }
    public string? FailureDetail { get; set; }
    public int? UpstreamStatus { get; set; }
    public DateTimeOffset? StartedAt { get; private set; }
    public double? PreDispatchSeconds { get; private set; }
    public double? ExecutionSeconds { get; private set; }
    public long? InputTokens { get; private set; }
    public long? OutputTokens { get; private set; }
    public int? AnswerWordCount { get; private set; }
    public decimal? EstimatedApiCostUsd { get; private set; }
    public int Attempts { get; private set; }
    public bool? DispatchSucceeded { get; private set; }
    private readonly bool captureContent;
    private string? promptText, responseText;
    public RequestObservation(HttpContext ctx,bool captureContent=false) {
        this.captureContent=captureContent;
        Endpoint = ctx.Request.Path.Value ?? "";
        ConversationId = Identifier(ctx, "X-Gateway-Conversation-Id");
        Source = Identifier(ctx, "X-Gateway-Source");
        if(ConversationId is not null) ConversationAttribution="explicit";
    }
    // Explicit, caller-supplied opaque labels only. Not an authenticated identity.
    private static string? Identifier(HttpContext ctx, string key) {
        var v = ctx.Request.Headers[key];
        var s = v.ToString();
        return v.Count == 1 && s.Length is > 0 and <= 128 && s.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_' or '.' or ':') ? s : null;
    }
    public void Correlate(ConversationTracker index, System.Text.Json.Nodes.JsonObject input, string scope, bool affinity=false, int minutes=30, bool attribute=true) {
        if(Endpoint is not ("/api/chat" or "/v1/chat/completions")) return;
        affinityEnabled=affinity; affinityMinutes=minutes;
        match=index.Begin(input,scope+"|"+Endpoint+"|"+(ConversationId??"")); tracker=index;
        if(match is not null && ConversationId is null && attribute) { ConversationId=match.Id; ConversationAttribution="inferred"; }
    }
    private static string? BoundedText(System.Text.Json.Nodes.JsonNode? node) {
        if(node is not System.Text.Json.Nodes.JsonValue v || !v.TryGetValue<string>(out var text) || string.IsNullOrEmpty(text)) return null;
        const int max=8192;
        if(text.Length<=max) return text;
        var n=char.IsHighSurrogate(text[max-1]) ? max-1 : max;
        return text[..n]+" [truncated]";
    }
    public void ObserveInput(System.Text.Json.Nodes.JsonObject input) {
        if(!captureContent) return;
        if(Endpoint=="/api/generate") promptText=BoundedText(input["prompt"]);
        else if(Endpoint=="/api/chat" && input["messages"] is System.Text.Json.Nodes.JsonArray messages && messages.Count>0 && messages[^1] is System.Text.Json.Nodes.JsonObject msg && msg["role"]?.ToString()=="user") promptText=BoundedText(msg["content"]);
    }
    public void ObserveAnswer(System.Text.Json.Nodes.JsonObject answer) {
        if(answer["content"] is System.Text.Json.Nodes.JsonValue v && v.TryGetValue<string>(out var text) && text is not null) AnswerWordCount=text.Split((char[]?)null,StringSplitOptions.RemoveEmptyEntries).Length;
        if(match is not null) tracker?.Finish(match,answer,affinityEnabled && (AffinityAfter??(Route=="local")),affinityMinutes,AffinityFailuresAfter);
        if(captureContent && (Endpoint is "/api/chat" or "/api/generate")) responseText=BoundedText(answer["content"]);
    }
    // Copy only the winning isolated transport observation. Losing attempts cannot commit content.
    public void AdoptWinner(RequestObservation winner, string reason, int attempts) {
        Route=winner.Route; Provider=winner.Provider; ActualModel=winner.ActualModel; Reason=reason;
        StartedAt=winner.StartedAt; dispatched=winner.dispatched;
        PreDispatchSeconds=StartedAt is {} t ? Math.Max(0,(t-SubmittedAt).TotalSeconds) : null;
        ExecutionSeconds=winner.ExecutionSeconds; InputTokens=winner.InputTokens; OutputTokens=winner.OutputTokens; AnswerWordCount=winner.AnswerWordCount;
        EstimatedApiCostUsd=winner.EstimatedApiCostUsd; DispatchSucceeded=winner.DispatchSucceeded;
        UpstreamStatus=winner.UpstreamStatus; FailureDetail=winner.FailureDetail; Attempts=attempts;
        FirstByteSeconds=winner.FirstByteSeconds; ReportedLoadSeconds=winner.ReportedLoadSeconds;
        PromptEvalCachedCount=winner.PromptEvalCachedCount; ReportedPromptEvalSeconds=winner.ReportedPromptEvalSeconds; ReportedEvalSeconds=winner.ReportedEvalSeconds;
        CloudFirstContentSeconds=winner.CloudFirstContentSeconds; CloudOutputWindowSeconds=winner.CloudOutputWindowSeconds; CloudReasoningTokens=winner.CloudReasoningTokens;
        QueueWaitSeconds=winner.QueueWaitSeconds; LocalReadyWaitSeconds=winner.LocalReadyWaitSeconds;
    }
    public void AccountHandover(HandoverMetrics metrics, RequestObservation local, RequestObservation cloud) {
        Handover=metrics; Attempts=local.Attempts+cloud.Attempts;
        if(cloud.Attempts>0) EstimatedApiCostUsd=cloud.EstimatedApiCostUsd; // includes a losing provider, or unknown cost
    }
    public void FirstByte() { if(dispatched is long t) FirstByteSeconds ??= Stopwatch.GetElapsedTime(t).TotalSeconds; }
    public static RequestObservation? Get(HttpContext ctx) => ctx.Items.TryGetValue(typeof(RequestObservation), out var value) ? value as RequestObservation : null;
    public void Dispatch(string route, string? provider, string? model, string? reason) {
        Route = route; Provider = provider; ActualModel = model; Reason = reason;
        StartedAt = DateTimeOffset.UtcNow; dispatched = Stopwatch.GetTimestamp();
        PreDispatchSeconds = Stopwatch.GetElapsedTime(submitted).TotalSeconds;
        InputTokens = OutputTokens = null; EstimatedApiCostUsd = null; DispatchSucceeded = null; FirstByteSeconds=null; FailureDetail=null; UpstreamStatus=null; CloudFirstContentSeconds=null; CloudOutputWindowSeconds=null; CloudReasoningTokens=null; PromptEvalCachedCount=null; ReportedLoadSeconds=null; ReportedPromptEvalSeconds=null; ReportedEvalSeconds=null; Attempts++;
    }
    public void LocalUsage(long? input, long? output) { InputTokens=input; OutputTokens=output; }
    public void FinishDispatch(bool success, long? input, long? output, decimal? cost) {
        DispatchSucceeded = success; InputTokens = input; OutputTokens = output; EstimatedApiCostUsd = cost;
        if (dispatched is long t) ExecutionSeconds = Stopwatch.GetElapsedTime(t).TotalSeconds;
    }
    public void MarkDelivered() { delivered=Stopwatch.GetTimestamp(); deliveredAt=DateTimeOffset.UtcNow; }
    public HistoryRow Complete(int status, bool aborted, bool failed) => new(
        Id, SubmittedAt, StartedAt, deliveredAt??DateTimeOffset.UtcNow, Endpoint, ConversationId, Source,
        RequestedModel, Profile, Priority, CloudAllowed, Route, Provider, ActualModel, Reason,
        PreDispatchSeconds, ExecutionSeconds, (delivered is long end ? Stopwatch.GetElapsedTime(submitted,end) : Stopwatch.GetElapsedTime(submitted)).TotalSeconds,
        InputTokens, OutputTokens, EstimatedApiCostUsd, Attempts, status,
        aborted && delivered is null ? "disconnected" : failed || DispatchSucceeded == false || status >= 400 ? (status == 409 ? "cancelled" : "failed") : "completed", ConversationAttribution, QueueWaitSeconds, LocalReadyWaitSeconds, UpstreamWaitSeconds, FirstByteSeconds, ReportedLoadSeconds, SharedWarmup?.Snapshot(), promptText is not null || responseText is not null, promptText,responseText,FailureDetail,UpstreamStatus,Handover,ReportedPromptEvalSeconds,ReportedEvalSeconds,CloudFirstContentSeconds,CloudOutputWindowSeconds,CloudReasoningTokens,PromptEvalCachedCount);
}
public sealed record HistoryRow(Guid Id, DateTimeOffset SubmittedAt, DateTimeOffset? StartedAt,
    DateTimeOffset CompletedAt, string Endpoint, string? ConversationId, string? Source,
    string? RequestedModel, string Profile, string? Priority, bool CloudAllowed,
    string? Route, string? Provider, string? ActualModel, string? Reason,
    double? PreDispatchSeconds, double? ExecutionSeconds, double TotalSeconds,
    long? InputTokens, long? OutputTokens, decimal? EstimatedApiCostUsd, int Attempts, int HttpStatus, string Outcome, string? ConversationAttribution = null,
    double? QueueWaitSeconds = null, double? LocalReadyWaitSeconds = null, double? UpstreamWaitSeconds = null,
    double? FirstByteSeconds = null, double? ReportedLoadSeconds = null, WarmupMetrics? SharedWarmup = null, bool HasContent=false, string? PromptText=null, string? ResponseText=null, string? FailureDetail=null, int? UpstreamStatus=null, HandoverMetrics? Handover=null, double? ReportedPromptEvalSeconds=null, double? ReportedEvalSeconds=null,double? CloudFirstContentSeconds=null,double? CloudOutputWindowSeconds=null,long? CloudReasoningTokens=null,long? PromptEvalCachedCount=null) {
    public double? PromptCacheHitPercent => Route=="local" && InputTokens is >0 && PromptEvalCachedCount is long cached && cached>=0 && cached<=InputTokens ? 100d*cached/InputTokens.Value:null;
    public double? UncachedPromptTokensPerSecond => PromptCacheHitPercent is not null && ReportedPromptEvalSeconds is >0 && InputTokens is long count && PromptEvalCachedCount is long c ? (count-c)/ReportedPromptEvalSeconds.Value:null;
}
public sealed record HandoverMetrics(string Mode, double? LocalSeconds, double? CloudSeconds, int CloudPenaltyPercent, bool LocalAffinityBefore, bool LocalAffinityAfter, bool LocalAttempted, bool CloudAttempted, decimal? CloudCostUsd, string? CloudOutcome, bool LocalBackgroundWarmup=false, string? LocalOutcome=null,
    string? FallbackTrigger=null, string? AffinityDecision=null, int? ConsecutiveLocalFailures=null,
    double? LocalFirstProgressSeconds=null,double? LocalPromptSeconds=null,double? LocalGenerationSeconds=null,long? LocalOutputTokens=null,double? CloudFirstProgressSeconds=null,
    double? LocalQueueSeconds=null,double? LocalLoadSeconds=null,double? LocalFirstByteSeconds=null,int? LocalHttpStatus=null,
    double? CloudFirstByteSeconds=null,long? CloudOutputTokens=null,double? CloudFirstContentSeconds=null,double? CloudOutputWindowSeconds=null,long? CloudReasoningTokens=null,string? WinnerSelectionBasis=null,string? LocalFailureDetail=null,string? LocalCancellationReason=null,bool LocalPreparedBefore=false,bool LocalPreparedAfter=false,long? LocalCachedPromptTokens=null,long? LocalInputTokens=null,int? FirstContentBudgetMilliseconds=null,int? FirstContentSampleCount=null);

// Bounded, indexed metadata store. The existing usage ledger remains the billing authority.
public sealed class RequestHistory
{
    private readonly object gate = new();
    private readonly string path;
    private readonly ILogger log;
    private readonly JsonSerializerOptions json = new(JsonSerializerDefaults.Web);
    private bool initialized;
    private long modelPerformanceAt;
    private object[] modelPerformanceCache=[];
    public RequestHistory(string path, ILogger log) { this.path = path; this.log = log; }
    private SqliteConnection Open() {
        var connection = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = path, Pooling = false, DefaultTimeout = 2 }.ToString());
        try {
            connection.Open();
            if (!initialized) {
                // No persistent journal containing deleted rows; enable SQLite secure deletion.
                using var cmd = connection.CreateCommand();
                cmd.CommandText = "PRAGMA journal_mode=DELETE; CREATE TABLE IF NOT EXISTS request_history (id TEXT PRIMARY KEY, completed INTEGER NOT NULL, conversation TEXT, source TEXT, route TEXT, outcome TEXT NOT NULL, payload TEXT NOT NULL); CREATE INDEX IF NOT EXISTS ix_history_completed ON request_history(completed DESC,id DESC); CREATE INDEX IF NOT EXISTS ix_history_conversation ON request_history(conversation,completed DESC,id DESC);";
                cmd.ExecuteNonQuery();
                if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(path, UnixFileMode.UserRead | UnixFileMode.UserWrite);
                initialized = true;
            }
            using var pragma = connection.CreateCommand(); pragma.CommandText = "PRAGMA secure_delete=ON"; pragma.ExecuteNonQuery();
            return connection;
        } catch { connection.Dispose(); throw; }
    }
    private static void Param(SqliteCommand cmd, string key, object? value) => cmd.Parameters.AddWithValue(key, value ?? DBNull.Value);
    private static bool StorageError(Exception e) => e is SqliteException or IOException or UnauthorizedAccessException or InvalidOperationException or TypeInitializationException or DllNotFoundException;
    private void Prune(SqliteConnection connection, int days, int maxRows) {
        using var cmd = connection.CreateCommand();
        cmd.CommandText = "DELETE FROM request_history WHERE completed < $cutoff; DELETE FROM request_history WHERE id IN (SELECT id FROM request_history ORDER BY completed DESC,id DESC LIMIT -1 OFFSET $max);";
        Param(cmd,"$cutoff",DateTimeOffset.UtcNow.AddDays(-days).ToUnixTimeMilliseconds()); Param(cmd,"$max",maxRows); cmd.ExecuteNonQuery();
    }
    public void Record(HistoryRow row, int days, int maxRows) {
        lock (gate) try {
            using var connection = Open(); using var cmd = connection.CreateCommand();
            cmd.CommandText = "INSERT INTO request_history(id,completed,conversation,source,route,outcome,payload) VALUES ($id,$completed,$conversation,$source,$route,$outcome,$payload)";
            Param(cmd,"$id",row.Id.ToString()); Param(cmd,"$completed",row.CompletedAt.ToUnixTimeMilliseconds());
            Param(cmd,"$conversation",row.ConversationId); Param(cmd,"$source",row.Source); Param(cmd,"$route",row.Route); Param(cmd,"$outcome",row.Outcome);
            Param(cmd,"$payload",JsonSerializer.Serialize(row,json)); cmd.ExecuteNonQuery();
            Prune(connection,days,maxRows);
        } catch (Exception e) when (StorageError(e)) { log.LogWarning("Request history write failed ({Type})",e.GetType().Name); }
    }
    // Background local warm-up may finish after the accepted response and history
    // insertion. Update only bounded metadata, never a discarded answer or a deleted row.
    public void UpdateHandover(Guid id,HandoverMetrics metrics,int attempts) {
        lock(gate) try {
            if(!File.Exists(path)) return;
            using var connection=Open(); using var read=connection.CreateCommand();
            read.CommandText="SELECT payload FROM request_history WHERE id=$id"; Param(read,"$id",id.ToString());
            if(read.ExecuteScalar() is not string payload) return;
            var row=JsonSerializer.Deserialize<HistoryRow>(payload,json); if(row is null) return;
            using var update=connection.CreateCommand();
            update.CommandText="UPDATE request_history SET payload=$payload WHERE id=$id";
            Param(update,"$payload",JsonSerializer.Serialize(row with {Handover=metrics,Attempts=attempts},json)); Param(update,"$id",id.ToString());
            update.ExecuteNonQuery();
        } catch(Exception e) when(StorageError(e) || e is JsonException) { log.LogWarning("Handover history update failed ({Type})",e.GetType().Name); }
    }
    public void Sweep(int days,int maxRows) {
        lock(gate) try { if (File.Exists(path)) { using var connection = Open(); Prune(connection,days,maxRows); } }
        catch(Exception e) when(StorageError(e)) { log.LogWarning("Request history retention failed ({Type})",e.GetType().Name); }
    }
    public object List(int limit,int offset,string? conversation,string? source,string? route,string? outcome,int days,int maxRows,CurrencyView? currency=null) {
        lock(gate) {
            using var connection = Open(); Prune(connection,days,maxRows); using var cmd = connection.CreateCommand();
            cmd.CommandText = "SELECT payload FROM request_history WHERE ($conversation IS NULL OR conversation=$conversation) AND ($source IS NULL OR source=$source) AND ($route IS NULL OR route=$route) AND ($outcome IS NULL OR outcome=$outcome) ORDER BY completed DESC,id DESC LIMIT $limit OFFSET $offset";
            Param(cmd,"$conversation",conversation); Param(cmd,"$source",source); Param(cmd,"$route",route); Param(cmd,"$outcome",outcome); Param(cmd,"$limit",limit+1); Param(cmd,"$offset",offset);
            using var reader=cmd.ExecuteReader(); var rows=new List<HistoryRow>();
            while(reader.Read()) { var row=JsonSerializer.Deserialize<HistoryRow>(reader.GetString(0),json)!; rows.Add(row with { PromptText=null,ResponseText=null }); }
            return new { requests=rows.Take(limit).ToArray(), nextOffset=rows.Count>limit ? (int?)(offset+limit) : null, displayCurrency=currency?.DisplayCurrency??"USD", usdToDisplay=currency is null?1m:currency.UsdToDisplay, exchangeRateDate=currency?.FixingDate };
        }
    }
    public object[] ModelPerformance() {
        lock(gate) try {
            if(modelPerformanceAt!=0 && Stopwatch.GetElapsedTime(modelPerformanceAt).TotalSeconds<30) return modelPerformanceCache;
            if(!File.Exists(path)) return [];
            using var connection=Open(); using var cmd=connection.CreateCommand();
            cmd.CommandText="SELECT payload FROM request_history WHERE outcome='completed' ORDER BY completed DESC LIMIT 2000";
            using var reader=cmd.ExecuteReader(); var rows=new List<HistoryRow>();
            while(reader.Read()) { var row=JsonSerializer.Deserialize<HistoryRow>(reader.GetString(0),json); if(row?.ActualModel is not null) rows.Add(row); }
            static double? Mean(IEnumerable<double?> values) { var v=values.OfType<double>().Where(double.IsFinite).ToArray(); return v.Length>0?v.Average():null; }
            modelPerformanceCache=rows.GroupBy(r=>new {r.Route,r.Provider,r.ActualModel}).Select(g=>(object)new {g.Key.Route,g.Key.Provider,model=g.Key.ActualModel,samples=g.Count(),
                meanFirstByteSeconds=Mean(g.Select(r=>r.FirstByteSeconds)),meanLocalFirstProgressSeconds=Mean(g.Select(r=>r.Route=="local"?r.Handover?.LocalFirstProgressSeconds:null)),meanTotalSeconds=Mean(g.Select(r=>(double?)r.TotalSeconds)),
                meanPromptCacheHitPercent=Mean(g.Select(r=>r.PromptCacheHitPercent)),meanUncachedPromptTokensPerSecond=Mean(g.Select(r=>r.UncachedPromptTokensPerSecond)),meanLoadSeconds=Mean(g.Select(r=>r.ReportedLoadSeconds)),meanPromptSeconds=Mean(g.Select(r=>r.ReportedPromptEvalSeconds)),
                meanTokensPerSecond=Mean(g.Select(r=>r.Route=="local" && r.ReportedEvalSeconds>0 && r.OutputTokens.HasValue?r.OutputTokens.Value/r.ReportedEvalSeconds:null)),
                meanObservedCloudTokensPerSecond=Mean(g.Select(r=>r.Route=="cloud" && r.CloudOutputWindowSeconds>0 && r.OutputTokens.HasValue?r.OutputTokens.Value/r.CloudOutputWindowSeconds:null)),
                meanEffectiveTokensPerSecond=Mean(g.Select(r=>r.TotalSeconds>0 && r.OutputTokens.HasValue?(double?)r.OutputTokens.Value/r.TotalSeconds:null)),
                meanCloudFirstContentSeconds=Mean(g.Select(r=>r.CloudFirstContentSeconds))}).ToArray();
            modelPerformanceAt=Stopwatch.GetTimestamp(); return modelPerformanceCache;
        } catch(Exception e) when(StorageError(e)||e is JsonException) { return []; }
    }
    public object? Content(Guid id,int days,int maxRows) {
        lock(gate) {
            using var connection=Open(); Prune(connection,days,maxRows); using var cmd=connection.CreateCommand();
            cmd.CommandText="SELECT payload FROM request_history WHERE id=$id"; Param(cmd,"$id",id.ToString());
            if(cmd.ExecuteScalar() is not string payload) return null;
            var row=JsonSerializer.Deserialize<HistoryRow>(payload,json)!;
            return new {id=row.Id,hasContent=row.HasContent,promptText=row.PromptText,responseText=row.ResponseText};
        }
    }
    public int Delete(Guid? id) {
        lock(gate) { modelPerformanceAt=0; modelPerformanceCache=[]; using var connection=Open(); using var cmd=connection.CreateCommand();
            cmd.CommandText=id is null ? "DELETE FROM request_history" : "DELETE FROM request_history WHERE id=$id";
            if(id is Guid value) Param(cmd,"$id",value.ToString()); return cmd.ExecuteNonQuery(); }
    }
}
