using System.Diagnostics;
using System.Text.Json;
using System.Text.Json.Nodes;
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
    internal double? Offset(long? timestamp) => timestamp is > 0
        ? Stopwatch.GetElapsedTime(submitted, timestamp.Value).TotalSeconds : null;
    public double? QueueStartSeconds { get; set; }
    public double? ReadinessStartSeconds { get; set; }
    private long? dispatched;
    internal long? DispatchTimestamp => dispatched;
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
    private Action<string, System.Text.Json.Nodes.JsonArray>? toolCallsObserver;
    private bool toolCallsRecorded;
    public bool PrivacyTainted { get; set; }
    public bool InheritedPrivacyTaint => match?.PrivacyTainted == true;
    public bool HasToolRouteObserver => toolCallsObserver is not null;
    public void SetToolRouteObserver(Action<string, System.Text.Json.Nodes.JsonArray> observer) => toolCallsObserver = observer;
    public void ObserveToolCalls(string route, System.Text.Json.Nodes.JsonObject? assistant) {
        if(toolCallsObserver is null || toolCallsRecorded) return;
        if(assistant?["tool_calls"] is not System.Text.Json.Nodes.JsonArray { Count: > 0 } calls) return;
        toolCallsRecorded = true;
        toolCallsObserver(route, calls);
    }
    public void ObserveStreamingToolCallChunk(string route, System.Text.Json.Nodes.JsonArray calls) {
        if(toolCallsObserver is null || calls.Count == 0) return;
        toolCallsRecorded = true;
        toolCallsObserver(route, calls);
    }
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
    public string? DeliveryMode { get; set; }
    public string? CommitRoute { get; set; }
    public string? CommitReason { get; set; }
    public double? FirstVisibleUpstreamTextSeconds { get; set; }
    public double? FirstDownstreamTextSeconds { get; set; }
    public double? FirstUsableToolOfferSeconds { get; set; }
    public double? ArbitrationWaitSeconds { get; set; }
    public double? BufferedDelaySeconds { get; set; }
    public string? TerminalStatus { get; set; }
    public string? PostCommitFailureReason { get; set; }
    public int? CloudDispatchCount { get; set; }
    public bool? PreambleSuppressed { get; set; }
    public bool? UnexecutedPromiseDetected { get; set; }
    public bool? ReadOnlyNudgeAttempted { get; set; }
    public bool? ReadOnlyNudgeRecovered { get; set; }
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
    public string? ModelDigest { get; set; }
    public int? EffectiveContext { get; set; }
    public string? ContextSource { get; set; }
    public Guid? ResidencyEpoch { get; set; }
    public string? SatelliteKey { get; set; }
    public Guid? DuplicateOf { get; set; }
    public double? DuplicateDelayMs { get; set; }
    public void LabelAssistConversation(string? conversation) {
        if (conversation is null || ConversationAttribution == "explicit") return;
        ConversationId = conversation;
        ConversationAttribution = "home_assistant";
    }
    public string? VoiceRunKey { get; set; }
    public string? VoiceCorrelationQuality { get; set; }
    public void ApplyTarget(ResolvedLocalTarget target) {
        EffectiveContext=target.EffectiveContext;
        ContextSource=target.ContextSource;
        ModelDigest=target.Digest;
        ResidencyEpoch=target.ResidencyEpoch;
    }
    public int? UpstreamStatus { get; set; }
    public DateTimeOffset? StartedAt { get; private set; }
    public double? PreDispatchSeconds { get; private set; }
    public double? ExecutionSeconds { get; private set; }
    public long? InputTokens { get; private set; }
    public long? OutputTokens { get; private set; }
    public int? AnswerWordCount { get; private set; }
    public decimal? EstimatedApiCostUsd { get; private set; }
    public LocalElectricityCost? LocalElectricityCost { get; set; }
    public int Attempts { get; private set; }
    public bool? DispatchSucceeded { get; private set; }
    public bool HasToolsInput { get; private set; }
    private int? toolRounds;
    private readonly bool captureContent;
    private string? promptText, responseText;
    private const int MaxToolEntries = 16, MaxToolValueLength = 2048, MaxToolLabelLength = 256;
    private IReadOnlyList<RetainedToolCall>? toolCalls;
    private IReadOnlyList<RetainedToolResult>? toolResults;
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
    public bool StabilizeSystemTimestamp(JsonObject input) =>
        PromptCacheNormalizer.StabilizeSystemTimestamp(input, tracker is not null && match is not null
            ? (system, latest) => tracker.PlaceTimestamp(match, system, latest) : null);

    private static string? BoundedText(JsonNode? node, int max=8192) =>
        node is JsonValue value && value.TryGetValue<string>(out var text) && !string.IsNullOrEmpty(text)
            ? Bound(text,max) : null;

    private static string? Bound(string? text, int max) {
        if(text is null || text.Length<=max) return text;
        var length=char.IsHighSurrogate(text[max-1]) ? max-1 : max;
        return text[..length]+" [truncated]";
    }

    private static string? ToolValue(JsonNode? node) =>
        node is JsonValue value && value.TryGetValue<string>(out var text)
            ? Bound(text,MaxToolValueLength)
            : Bound(node?.ToJsonString(),MaxToolValueLength);

    private static JsonObject? ToolFunction(JsonNode? call) =>
        call is JsonObject obj ? obj["function"] as JsonObject : null;

    public void ObserveInput(JsonObject input) {
        HasToolsInput = input["tools"] is JsonArray { Count: > 0 };
        // Count tool result batches in this turn, even when text capture is disabled.
        if (input["messages"] is JsonArray conversation)
        {
            int rounds = 0;
            bool inBatch = false;
            for (int i = conversation.Count - 1; i >= 0; --i)
            {
                if (conversation[i] is not JsonObject message) break;
                var role = BoundedText(message["role"], 16);
                if (role == "user") break;
                if (role == "tool" && !inBatch) rounds++;
                inBatch = role == "tool";
            }
            toolRounds = rounds;
        }
        if(!captureContent) return;
        if(Endpoint=="/api/generate") promptText=BoundedText(input["prompt"]);
        if(Endpoint!="/api/chat" || input["messages"] is not JsonArray {Count: >0} messages) return;
        if(messages[^1] is JsonObject last && BoundedText(last["role"])=="user")
            promptText=BoundedText(last["content"]);

        // Only the result batch submitted for this round, excluding earlier tool exchanges.
        var start=messages.Count;
        while(start>0 && messages[start-1] is JsonObject message && BoundedText(message["role"])=="tool") start--;
        if(start==messages.Count) return;
        var precedingCalls=start>0 && messages[start-1] is JsonObject previous && BoundedText(previous["role"])=="assistant"
            ? previous["tool_calls"] as JsonArray : null;
        var results=new List<RetainedToolResult>();
        for(var i=start;i<messages.Count && results.Count<MaxToolEntries;i++) {
            var message=(JsonObject)messages[i]!;
            var id=BoundedText(message["tool_call_id"],MaxToolLabelLength);
            var name=BoundedText(message["tool_name"],MaxToolLabelLength) ?? BoundedText(message["name"],MaxToolLabelLength);
            // Native Ollama clients can return results in call order without IDs or names.
            if(name is null && id is null && precedingCalls?.Count==messages.Count-start)
                name=BoundedText(ToolFunction(precedingCalls[i-start])?["name"],MaxToolLabelLength);
            results.Add(new(name,id,ToolValue(message["content"])));
        }
        toolResults=results;
    }
    public void ObserveAnswer(System.Text.Json.Nodes.JsonObject answer) {
        if(answer["content"] is System.Text.Json.Nodes.JsonValue v && v.TryGetValue<string>(out var text) && text is not null) AnswerWordCount=text.Split((char[]?)null,StringSplitOptions.RemoveEmptyEntries).Length;
        ObserveToolCalls(Route ?? "local", answer);
        if(match is not null) tracker?.Finish(match,answer,affinityEnabled && (AffinityAfter??(Route=="local")),affinityMinutes,AffinityFailuresAfter,ActualModel,PrivacyTainted || InheritedPrivacyTaint);
        if(!captureContent || Endpoint is not ("/api/chat" or "/api/generate")) return;
        responseText=BoundedText(answer["content"]);
        if(Endpoint!="/api/chat" || answer["tool_calls"] is not JsonArray {Count: >0} calls) return;
        var retained=new List<RetainedToolCall>();
        foreach(var call in calls.Take(MaxToolEntries)) {
            var function=ToolFunction(call);
            if(function is null || BoundedText(function["name"],MaxToolLabelLength) is not {} name) continue;
            retained.Add(new(name,BoundedText(((JsonObject)call!)["id"],MaxToolLabelLength),ToolValue(function["arguments"])));
        }
        if(retained.Count>0) toolCalls=retained;
    }
    // Copy only the winning isolated transport observation. Losing attempts cannot commit content.
    public void AdoptWinner(RequestObservation winner, string reason, int attempts) {
        Route=winner.Route; Provider=winner.Provider; ActualModel=winner.ActualModel; Reason=reason;
        StartedAt=winner.StartedAt; dispatched=winner.dispatched;
        PreDispatchSeconds=StartedAt is {} t ? Math.Max(0,(t-SubmittedAt).TotalSeconds) : null;
        ExecutionSeconds=winner.ExecutionSeconds; InputTokens=winner.InputTokens; OutputTokens=winner.OutputTokens; AnswerWordCount=winner.AnswerWordCount;
        EstimatedApiCostUsd=winner.EstimatedApiCostUsd; LocalElectricityCost=winner.LocalElectricityCost; DispatchSucceeded=winner.DispatchSucceeded;
        UpstreamStatus=winner.UpstreamStatus; FailureDetail=winner.FailureDetail; Attempts=attempts;
        FirstByteSeconds=winner.FirstByteSeconds; ReportedLoadSeconds=winner.ReportedLoadSeconds;
        PromptEvalCachedCount=winner.PromptEvalCachedCount; ReportedPromptEvalSeconds=winner.ReportedPromptEvalSeconds; ReportedEvalSeconds=winner.ReportedEvalSeconds;
        CloudFirstContentSeconds=winner.CloudFirstContentSeconds; CloudOutputWindowSeconds=winner.CloudOutputWindowSeconds; CloudReasoningTokens=winner.CloudReasoningTokens;
        QueueWaitSeconds=winner.QueueWaitSeconds; LocalReadyWaitSeconds=winner.LocalReadyWaitSeconds;
        DeliveryMode??=winner.DeliveryMode; CommitRoute??=winner.CommitRoute; CommitReason??=winner.CommitReason;
        FirstVisibleUpstreamTextSeconds??=winner.FirstVisibleUpstreamTextSeconds; FirstDownstreamTextSeconds??=winner.FirstDownstreamTextSeconds;
        FirstUsableToolOfferSeconds??=winner.FirstUsableToolOfferSeconds; ArbitrationWaitSeconds??=winner.ArbitrationWaitSeconds;
        BufferedDelaySeconds??=winner.BufferedDelaySeconds; TerminalStatus??=winner.TerminalStatus;
        PostCommitFailureReason??=winner.PostCommitFailureReason; CloudDispatchCount??=winner.CloudDispatchCount;
        PreambleSuppressed??=winner.PreambleSuppressed; UnexecutedPromiseDetected??=winner.UnexecutedPromiseDetected;
        ReadOnlyNudgeAttempted??=winner.ReadOnlyNudgeAttempted; ReadOnlyNudgeRecovered??=winner.ReadOnlyNudgeRecovered;
    }
    public void AccountHandover(HandoverMetrics metrics, RequestObservation local, RequestObservation cloud) {
        Handover=metrics; Attempts=local.Attempts+cloud.Attempts;
        CloudDispatchCount=cloud.CloudDispatchCount??0;
        if(cloud.Attempts>0) EstimatedApiCostUsd=cloud.EstimatedApiCostUsd; // includes a losing provider, or unknown cost
        if(local.LocalElectricityCost is not null) LocalElectricityCost=local.LocalElectricityCost;
    }
    public void FirstByte() { if(dispatched is long t) FirstByteSeconds ??= Stopwatch.GetElapsedTime(t).TotalSeconds; }
    public static RequestObservation? Get(HttpContext ctx) => ctx.Items.TryGetValue(typeof(RequestObservation), out var value) ? value as RequestObservation : null;
    public void Dispatch(string route, string? provider, string? model, string? reason) {
        Route = route; Provider = provider; ActualModel = model; Reason = reason;
        StartedAt = DateTimeOffset.UtcNow; dispatched = Stopwatch.GetTimestamp();
        PreDispatchSeconds = Stopwatch.GetElapsedTime(submitted).TotalSeconds;
        if(route=="cloud") CloudDispatchCount=(CloudDispatchCount??0)+1;
        InputTokens = OutputTokens = null; EstimatedApiCostUsd = null; DispatchSucceeded = null; FirstByteSeconds=null; FailureDetail=null; UpstreamStatus=null; CloudFirstContentSeconds=null; CloudOutputWindowSeconds=null; CloudReasoningTokens=null; PromptEvalCachedCount=null; ReportedLoadSeconds=null; ReportedPromptEvalSeconds=null; ReportedEvalSeconds=null;
        FirstVisibleUpstreamTextSeconds=null; FirstDownstreamTextSeconds=null; FirstUsableToolOfferSeconds=null; BufferedDelaySeconds=null; PostCommitFailureReason=null; TerminalStatus=null; Attempts++;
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
        aborted && delivered is null ? "disconnected" : failed || DispatchSucceeded == false || status >= 400 ? (status == 409 ? "cancelled" : "failed") : "completed", ConversationAttribution, QueueWaitSeconds, LocalReadyWaitSeconds, UpstreamWaitSeconds, FirstByteSeconds, ReportedLoadSeconds, SharedWarmup?.Snapshot(), promptText is not null || responseText is not null || toolCalls is not null || toolResults is not null, promptText,responseText,FailureDetail,UpstreamStatus,Handover,ReportedPromptEvalSeconds,ReportedEvalSeconds,CloudFirstContentSeconds,CloudOutputWindowSeconds,CloudReasoningTokens,PromptEvalCachedCount,
        DeliveryMode, CommitRoute, CommitReason, FirstVisibleUpstreamTextSeconds, FirstDownstreamTextSeconds, FirstUsableToolOfferSeconds, ArbitrationWaitSeconds, BufferedDelaySeconds, TerminalStatus, PostCommitFailureReason, CloudDispatchCount,
        ModelDigest, EffectiveContext, ContextSource, ResidencyEpoch, VoiceRunKey, VoiceCorrelationQuality, toolCalls, toolResults, QueueStartSeconds, ReadinessStartSeconds, SatelliteKey, DuplicateOf, DuplicateDelayMs,
        PreambleSuppressed: PreambleSuppressed, UnexecutedPromiseDetected: UnexecutedPromiseDetected, ReadOnlyNudgeAttempted: ReadOnlyNudgeAttempted, ReadOnlyNudgeRecovered: ReadOnlyNudgeRecovered, ToolRounds: toolRounds, Continued: IsContinuation, LocalElectricityCost: LocalElectricityCost);
}
public sealed record HistoryPage(HistoryRow[] Requests, int? NextOffset, string DisplayCurrency,
    decimal? UsdToDisplay, DateOnly? ExchangeRateDate);

public sealed record TurnFeedback(string? Rating, string? IntendedKey = null)
{
    public bool Valid() => (Rating is null or "correct" or "wrong_satellite" or "cut_off"
        or "transcription" or "wrong_entity" or "wrong_action" or "wrong_answer" or "slow" or "duplicate" or "other")
        && (IntendedKey is null || (Rating is "wrong_satellite" or "wrong_entity"
            && IntendedKey.Length == 64 && IntendedKey.All(Uri.IsHexDigit)));
}

public sealed record HistoryRow(Guid Id, DateTimeOffset SubmittedAt, DateTimeOffset? StartedAt,
    DateTimeOffset CompletedAt, string Endpoint, string? ConversationId, string? Source,
    string? RequestedModel, string Profile, string? Priority, bool CloudAllowed,
    string? Route, string? Provider, string? ActualModel, string? Reason,
    double? PreDispatchSeconds, double? ExecutionSeconds, double TotalSeconds,
    long? InputTokens, long? OutputTokens, decimal? EstimatedApiCostUsd, int Attempts, int HttpStatus, string Outcome, string? ConversationAttribution = null,
    double? QueueWaitSeconds = null, double? LocalReadyWaitSeconds = null, double? UpstreamWaitSeconds = null,
    double? FirstByteSeconds = null, double? ReportedLoadSeconds = null, WarmupMetrics? SharedWarmup = null, bool HasContent=false, string? PromptText=null, string? ResponseText=null, string? FailureDetail=null, int? UpstreamStatus=null, HandoverMetrics? Handover=null, double? ReportedPromptEvalSeconds=null, double? ReportedEvalSeconds=null,double? CloudFirstContentSeconds=null,double? CloudOutputWindowSeconds=null,long? CloudReasoningTokens=null,long? PromptEvalCachedCount=null,
    string? DeliveryMode = null, string? CommitRoute = null, string? CommitReason = null, double? FirstVisibleUpstreamTextSeconds = null, double? FirstDownstreamTextSeconds = null, double? FirstUsableToolOfferSeconds = null, double? ArbitrationWaitSeconds = null, double? BufferedDelaySeconds = null, string? TerminalStatus = null, string? PostCommitFailureReason = null, int? CloudDispatchCount = null,
    string? ModelDigest=null,int? EffectiveContext=null,string? ContextSource=null,Guid? ResidencyEpoch=null,string? VoiceRunKey=null,string? VoiceCorrelationQuality=null,
    IReadOnlyList<RetainedToolCall>? ToolCalls=null, IReadOnlyList<RetainedToolResult>? ToolResults=null, double? QueueStartSeconds=null, double? ReadinessStartSeconds=null,
    string? SatelliteKey=null, Guid? DuplicateOf=null, double? DuplicateDelayMs=null, PlaybackDiagnostics? Playback=null,
    bool? PreambleSuppressed=null, bool? UnexecutedPromiseDetected=null, bool? ReadOnlyNudgeAttempted=null, bool? ReadOnlyNudgeRecovered=null, PerformanceStamp? Stamp=null, bool? WithTools=null, TurnFeedback? Feedback=null, int? ToolRounds=null, bool? Continued=null, LocalElectricityCost? LocalElectricityCost=null) {
    public double? PromptCacheHitPercent => Route=="local" && InputTokens is >0 && PromptEvalCachedCount is long cached && cached>=0 && cached<=InputTokens ? 100d*cached/InputTokens.Value:null;
    public double? UncachedPromptTokensPerSecond => PromptCacheHitPercent is not null && ReportedPromptEvalSeconds is >0 && InputTokens is long count && PromptEvalCachedCount is long c ? (count-c)/ReportedPromptEvalSeconds.Value:null;
}
public sealed record RetainedToolCall(string Name, string? Id, string? Arguments);
public sealed record RetainedToolResult(string? Name, string? Id, string? Content);
// Absolute offsets from the parent request's monotonic clock, including detached work.
public sealed record AttemptTimeline(double? Start, double? Dispatch, double? Offer, double? Cancel, double? End,
    double? QueueStart, double? QueueEnd, double? Downstream);
public sealed record HandoverMetrics(string Mode, double? LocalSeconds, double? CloudSeconds, int CloudPenaltyPercent, bool LocalAffinityBefore, bool LocalAffinityAfter, bool LocalAttempted, bool CloudAttempted, decimal? CloudCostUsd, string? CloudOutcome, bool LocalBackgroundWarmup=false, string? LocalOutcome=null,
    string? FallbackTrigger=null, string? AffinityDecision=null, int? ConsecutiveLocalFailures=null,
    double? LocalFirstProgressSeconds=null,double? LocalPromptSeconds=null,double? LocalGenerationSeconds=null,long? LocalOutputTokens=null,double? CloudFirstProgressSeconds=null,
    double? LocalQueueSeconds=null,double? LocalLoadSeconds=null,double? LocalFirstByteSeconds=null,int? LocalHttpStatus=null,
    double? CloudFirstByteSeconds=null,long? CloudOutputTokens=null,double? CloudFirstContentSeconds=null,double? CloudOutputWindowSeconds=null,long? CloudReasoningTokens=null,string? WinnerSelectionBasis=null,string? LocalFailureDetail=null,string? LocalCancellationReason=null,bool LocalPreparedBefore=false,bool LocalPreparedAfter=false,long? LocalCachedPromptTokens=null,long? LocalInputTokens=null,int? FirstContentBudgetMilliseconds=null,int? FirstContentSampleCount=null,
    AttemptTimeline? LocalTimeline=null, AttemptTimeline? CloudTimeline=null, double? SelectedAtSeconds=null);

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
                cmd.CommandText = "PRAGMA journal_mode=DELETE; CREATE TABLE IF NOT EXISTS request_history (id TEXT PRIMARY KEY, completed INTEGER NOT NULL, conversation TEXT, source TEXT, route TEXT, outcome TEXT NOT NULL, payload TEXT NOT NULL); CREATE INDEX IF NOT EXISTS ix_history_completed ON request_history(completed DESC,id DESC); CREATE INDEX IF NOT EXISTS ix_history_conversation ON request_history(conversation,completed DESC,id DESC); CREATE TABLE IF NOT EXISTS schema_migrations (id TEXT PRIMARY KEY, applied_at INTEGER NOT NULL);";
                cmd.ExecuteNonQuery();
                MigrateStreamingColumns(connection);
                if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(path, UnixFileMode.UserRead | UnixFileMode.UserWrite);
                Series.Initialize(connection);
                initialized = true;
            }
            using var pragma = connection.CreateCommand(); pragma.CommandText = "PRAGMA secure_delete=ON"; pragma.ExecuteNonQuery();
            return connection;
        } catch { connection.Dispose(); throw; }
    }
    private static void MigrateStreamingColumns(SqliteConnection connection) {
        var existing = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        using (var info = connection.CreateCommand()) {
            info.CommandText = "PRAGMA table_info(request_history);";
            using var reader = info.ExecuteReader();
            while (reader.Read()) existing.Add(reader.GetString(1));
        }
        foreach (var (column, sqlType) in new[] {
            ("delivery_mode", "TEXT"),
            ("commit_route", "TEXT"),
            ("commit_reason", "TEXT"),
            ("first_visible_upstream_text_seconds", "REAL"),
            ("first_downstream_text_seconds", "REAL"),
            ("first_usable_tool_offer_seconds", "REAL"),
            ("arbitration_wait_seconds", "REAL"),
            ("buffered_delay_seconds", "REAL"),
            ("terminal_status", "TEXT"),
            ("post_commit_failure_reason", "TEXT"),
            ("cloud_dispatch_count", "INTEGER")
        }) {
            if (existing.Contains(column)) continue;
            using var alter = connection.CreateCommand();
            alter.CommandText = $"ALTER TABLE request_history ADD COLUMN {column} {sqlType};";
            alter.ExecuteNonQuery();
        }
        using var mark = connection.CreateCommand();
        mark.CommandText = "INSERT OR IGNORE INTO schema_migrations(id, applied_at) VALUES ($id, $at);";
        Param(mark, "$id", "v1_6_0_a_voice_streaming_columns");
        Param(mark, "$at", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds());
        mark.ExecuteNonQuery();
    }
    private static void Param(SqliteCommand cmd, string key, object? value) => cmd.Parameters.AddWithValue(key, value ?? DBNull.Value);
    private static bool StorageError(Exception e) => e is SqliteException or IOException or UnauthorizedAccessException or InvalidOperationException or TypeInitializationException or DllNotFoundException;
    public Func<PerformanceStamp>? Stamp { get; init; }
    public PerformanceSeries Series { get; init; } = new(false);

    public void CollectPerformance(PerformanceReport report, CancellationToken ct)
    {
        if (!File.Exists(path)) return;
        lock (gate) { if (!initialized) Open().Dispose(); }
        using var db = Open();
        Series.Collect(db, report, ct);
    }

    private void Prune(SqliteConnection connection, int days, int maxRows)
    {
        var now = DateTimeOffset.UtcNow;
        Series.Prune(connection, "id", now.AddDays(-days).ToUnixTimeMilliseconds(), maxRows, now);
    }
    public void Record(HistoryRow row, int days, int maxRows) {
        lock (gate) try {
            using var connection = Open(); using var cmd = connection.CreateCommand();
            cmd.CommandText = "INSERT INTO request_history(id,completed,conversation,source,route,outcome,payload,delivery_mode,commit_route,commit_reason,first_visible_upstream_text_seconds,first_downstream_text_seconds,first_usable_tool_offer_seconds,arbitration_wait_seconds,buffered_delay_seconds,terminal_status,post_commit_failure_reason,cloud_dispatch_count) VALUES ($id,$completed,$conversation,$source,$route,$outcome,$payload,$delivery_mode,$commit_route,$commit_reason,$first_visible_upstream_text_seconds,$first_downstream_text_seconds,$first_usable_tool_offer_seconds,$arbitration_wait_seconds,$buffered_delay_seconds,$terminal_status,$post_commit_failure_reason,$cloud_dispatch_count)";
            Param(cmd,"$id",row.Id.ToString()); Param(cmd,"$completed",row.CompletedAt.ToUnixTimeMilliseconds());
            Param(cmd,"$conversation",row.ConversationId); Param(cmd,"$source",row.Source); Param(cmd,"$route",row.Route); Param(cmd,"$outcome",row.Outcome);
            row = row with { Stamp = row.Stamp ?? Stamp?.Invoke() };
            Param(cmd,"$payload",JsonSerializer.Serialize(row,json));
            Param(cmd,"$delivery_mode",row.DeliveryMode); Param(cmd,"$commit_route",row.CommitRoute); Param(cmd,"$commit_reason",row.CommitReason);
            Param(cmd,"$first_visible_upstream_text_seconds",row.FirstVisibleUpstreamTextSeconds);
            Param(cmd,"$first_downstream_text_seconds",row.FirstDownstreamTextSeconds);
            Param(cmd,"$first_usable_tool_offer_seconds",row.FirstUsableToolOfferSeconds);
            Param(cmd,"$arbitration_wait_seconds",row.ArbitrationWaitSeconds);
            Param(cmd,"$buffered_delay_seconds",row.BufferedDelaySeconds);
            Param(cmd,"$terminal_status",row.TerminalStatus);
            Param(cmd,"$post_commit_failure_reason",row.PostCommitFailureReason);
            Param(cmd,"$cloud_dispatch_count",row.CloudDispatchCount);
            cmd.ExecuteNonQuery();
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
    public void UpdateLocalElectricityCosts(IReadOnlyDictionary<Guid, LocalElectricityCost> updates) {
        if (updates.Count == 0) return;
        lock(gate) try {
            if(!File.Exists(path)) return;
            using var connection=Open();
            foreach (var (id, cost) in updates) {
                using var read=connection.CreateCommand();
                read.CommandText="SELECT payload FROM request_history WHERE id=$id"; Param(read,"$id",id.ToString());
                if(read.ExecuteScalar() is not string payload) continue;
                var row=JsonSerializer.Deserialize<HistoryRow>(payload,json); if(row is null) continue;
                using var update=connection.CreateCommand();
                update.CommandText="UPDATE request_history SET payload=$payload WHERE id=$id";
                Param(update,"$payload",JsonSerializer.Serialize(row with {LocalElectricityCost=cost},json)); Param(update,"$id",id.ToString());
                update.ExecuteNonQuery();
            }
        } catch(Exception e) when(StorageError(e) || e is JsonException) { log.LogWarning("Local electricity history update failed ({Type})",e.GetType().Name); }
    }
    public void Sweep(int days,int maxRows) {
        lock(gate) try { if (File.Exists(path)) { using var connection = Open(); Prune(connection,days,maxRows); } }
        catch(Exception e) when(StorageError(e)) { log.LogWarning("Request history retention failed ({Type})",e.GetType().Name); }
    }
    public HistoryPage List(int limit,int offset,string? conversation,string? source,string? route,string? outcome,int days,int maxRows,CurrencyView? currency=null) {
        lock(gate) {
            using var connection = Open(); Prune(connection,days,maxRows); using var cmd = connection.CreateCommand();
            cmd.CommandText = "SELECT payload FROM request_history WHERE ($conversation IS NULL OR conversation=$conversation) AND ($source IS NULL OR source=$source) AND ($route IS NULL OR route=$route) AND ($outcome IS NULL OR outcome=$outcome) ORDER BY completed DESC,id DESC LIMIT $limit OFFSET $offset";
            Param(cmd,"$conversation",conversation); Param(cmd,"$source",source); Param(cmd,"$route",route); Param(cmd,"$outcome",outcome); Param(cmd,"$limit",limit+1); Param(cmd,"$offset",offset);
            using var reader=cmd.ExecuteReader(); var rows=new List<HistoryRow>();
            while(reader.Read()) { var row=JsonSerializer.Deserialize<HistoryRow>(reader.GetString(0),json)!; rows.Add(row with { PromptText=null,ResponseText=null,ToolCalls=null,ToolResults=null }); }
            return new HistoryPage(rows.Take(limit).ToArray(), rows.Count > limit ? offset + limit : null,
                currency?.DisplayCurrency ?? "USD", currency is null ? 1m : currency.UsdToDisplay, currency?.FixingDate);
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
    public HistoryRow? BindVoiceRun(Guid id, VoiceRunRecord run, int days, int maxRows) {
        lock(gate) try {
            if(!File.Exists(path)) return null;
            using var connection=Open(); Prune(connection,days,maxRows); using var cmd=connection.CreateCommand();
            cmd.CommandText="SELECT payload FROM request_history WHERE id=$id"; Param(cmd,"$id",id.ToString());
            if(cmd.ExecuteScalar() is not string payload) return null;
            var row = JsonSerializer.Deserialize<HistoryRow>(payload, json);
            if (row is null || (row.VoiceCorrelationQuality == "explicit" && row.VoiceRunKey != run.RunKey)) return null;
            var bound = row with { SatelliteKey = run.SatelliteKey, VoiceRunKey = run.RunKey, VoiceCorrelationQuality = "explicit" };
            using var update = connection.CreateCommand();
            update.CommandText = "UPDATE request_history SET payload=$payload WHERE id=$id";
            Param(update, "$payload", JsonSerializer.Serialize(bound, json));
            Param(update, "$id", id.ToString());
            return update.ExecuteNonQuery() == 1 ? bound : null;
        } catch(Exception e) when(StorageError(e)||e is JsonException) { return null; }
    }
    public object? Content(Guid id,int days,int maxRows) {
        lock(gate) {
            using var connection=Open(); Prune(connection,days,maxRows); using var cmd=connection.CreateCommand();
            cmd.CommandText="SELECT payload FROM request_history WHERE id=$id"; Param(cmd,"$id",id.ToString());
            if(cmd.ExecuteScalar() is not string payload) return null;
            var row=JsonSerializer.Deserialize<HistoryRow>(payload,json)!;
            return new {id=row.Id,hasContent=row.HasContent,promptText=row.PromptText,responseText=row.ResponseText,toolCalls=row.ToolCalls,toolResults=row.ToolResults};
        }
    }
    public string? GetVoiceRunKey(Guid id) {
        lock(gate) try {
            if(!File.Exists(path)) return null;
            using var connection=Open(); using var cmd=connection.CreateCommand();
            cmd.CommandText="SELECT payload FROM request_history WHERE id=$id"; Param(cmd,"$id",id.ToString());
            if(cmd.ExecuteScalar() is not string payload) return null;
            return JsonSerializer.Deserialize<HistoryRow>(payload,json)?.VoiceRunKey;
        } catch(Exception e) when(StorageError(e)||e is JsonException) { return null; }
    }
    public bool Rate(Guid id, TurnFeedback feedback)
    {
        if (!feedback.Valid()) return false;
        lock (gate)
        {
            using var db = Open();
            using var cmd = db.CreateCommand();
            cmd.CommandText = "UPDATE request_history SET payload=json_set(payload,'$.feedback',json($rating)) WHERE id=$id";
            Param(cmd,"$rating",feedback.Rating is null ? "null" : JsonSerializer.Serialize(feedback,json));
            Param(cmd,"$id",id.ToString());
            return cmd.ExecuteNonQuery()==1;
        }
    }

    public int Delete(Guid? id) {
        lock(gate) { modelPerformanceAt=0; modelPerformanceCache=[]; using var connection=Open(); using var cmd=connection.CreateCommand();
            if (id is null) Series.Clear(connection);
            cmd.CommandText=id is null ? "DELETE FROM request_history" : "DELETE FROM request_history WHERE id=$id";
            if(id is Guid value) Param(cmd,"$id",value.ToString()); return cmd.ExecuteNonQuery(); }
    }
}
