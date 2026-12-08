using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Statistics;
using Microsoft.AspNetCore.Http;

namespace LocalFirstAiGateway.Routing;

// Owns an isolated HTTP response. Only the selected attempt can attach to the real
// response. Ordinary text NDJSON can offer at the first usable content frame; tools
// and structured responses offer only after complete validation.
public sealed class IsolatedChatAttempt : IDisposable
{
    private readonly TaskCompletionSource<IsolatedChatAttempt?> offered = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly TaskCompletionSource<HttpResponse> selected = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly JsonObject input;
    private readonly bool earlyText;
    private readonly bool openAi;
    private CandidateBuffer buffer;
    public Func<bool>? BeforeEarlyOffer { get; set; }
    public void ResetUnpublishedAttempt() {
        if(Early || offered.Task.IsCompleted) throw new InvalidOperationException("Cannot retry offered candidate.");
        buffer.Dispose(); buffer=new CandidateBuffer(this); Context.Response.Body=buffer; Context.Response.Headers.Clear(); Context.Response.StatusCode=200;
        Interlocked.Exchange(ref firstProgress,0); Interlocked.Exchange(ref lastProgress,0); Interlocked.Exchange(ref dispatchStarted,0);
    }
    private long firstProgress, lastProgress, dispatchStarted, readyAt;
    public long? ReadyAt { get { var t=Interlocked.Read(ref readyAt); return t==0?null:t; } }
    private void Offer() {
        Interlocked.CompareExchange(ref readyAt,System.Diagnostics.Stopwatch.GetTimestamp(),0);
        offered.TrySetResult(this);
    }
    private readonly long created=System.Diagnostics.Stopwatch.GetTimestamp();
    public long? LastProgress { get { var t=Interlocked.Read(ref lastProgress); return t==0?null:t; } }
    public long? DispatchStarted { get { var t=Interlocked.Read(ref dispatchStarted); return t==0?null:t; } }
    public void MarkDispatchStarted()=>Interlocked.CompareExchange(ref dispatchStarted,System.Diagnostics.Stopwatch.GetTimestamp(),0);
    public double? FirstProgressSeconds { get { var t=Interlocked.Read(ref firstProgress); return t==0?null:System.Diagnostics.Stopwatch.GetElapsedTime(DispatchStarted??created,t).TotalSeconds; } }
    private void Progress() {
        var now=System.Diagnostics.Stopwatch.GetTimestamp();
        Interlocked.CompareExchange(ref firstProgress,now,0); Interlocked.Exchange(ref lastProgress,now);
    }
    private readonly bool clientStreams;
    public DefaultHttpContext Context { get; } = new();
    public RequestObservation Observation { get; }
    public Task Completion { get; private set; } = Task.CompletedTask;
    public NativeChatCandidate? Answer { get; private set; }
    private readonly TaskCompletionSource prefixProgress=new(TaskCreationOptions.RunContinuationsAsynchronously);
    public Task PrefixProgress => prefixProgress.Task;
    public bool Early { get; private set; }
    public bool Launched { get; private set; }
    public string Outcome { get; private set; } = "not_started";
    public int Status => Context.Response.StatusCode;
    public IsolatedChatAttempt(HttpContext parent, JsonObject input, bool allowEarlyText,IServiceProvider services)
    {
        this.input=input;
        openAi=parent.Request.Path=="/v1/chat/completions";
        clientStreams=input["stream"]?.GetValue<bool>() ?? !openAi;
        earlyText=allowEarlyText && input["format"] is null &&
            input["response_format"] is null && input["tools"] is not JsonArray {Count:>0};
        Context.RequestServices=services;
        Context.Request.Method=parent.Request.Method;
        Context.Request.Path=parent.Request.Path;
        Context.Request.QueryString=parent.Request.QueryString;
        Context.Request.ContentType=parent.Request.ContentType;
        foreach(var name in new[]{"Accept","X-Gateway-Source"}) if(parent.Request.Headers.TryGetValue(name,out var values)) Context.Request.Headers[name]=values;
        buffer=new CandidateBuffer(this);
        Context.Response.Body=buffer;
        Observation=new RequestObservation(Context);
        Context.Items[typeof(RequestObservation)]=Observation;
    }
    public async Task<IsolatedChatAttempt?> StartAsync(Func<HttpContext,CancellationToken,Task> run,CancellationToken ct)
    {
        Launched=true; Outcome="running"; Context.RequestAborted=ct;
        Completion=RunAsync(run,ct);
        return await offered.Task.WaitAsync(ct);
    }
    private bool NativeStream => Context.Response.ContentType?.StartsWith("application/x-ndjson",StringComparison.OrdinalIgnoreCase)==true;
    private bool SseStream => Context.Response.ContentType?.StartsWith("text/event-stream",StringComparison.OrdinalIgnoreCase)==true;
    private async Task RunAsync(Func<HttpContext,CancellationToken,Task> run,CancellationToken ct)
    {
        try {
            await run(Context,ct);
            ct.ThrowIfCancellationRequested();
            // Validate every byte, including terminal frame, before committing affinity.
            if(Status is >=200 and <300) Answer=openAi?OpenAiChatCandidate.Parse(buffer.ToArray(),SseStream):NativeChatCandidate.Parse(buffer.ToArray(),NativeStream);
            if(Answer is not null && !Answer.ValidFor(input)) Answer=null;
            if(Answer is not null && !clientStreams && Answer.Streaming) {
                if(openAi) {
                    var capture=new CloudStreamCapture(); capture.Feed(Answer.Body.Span);
                    Answer=new NativeChatCandidate(System.Text.Encoding.UTF8.GetBytes(capture.Complete().ToJsonString()),Answer.Assistant,false);
                } else Answer=Answer.AsNonStreamingNative();
            }
            Outcome=Answer is not null?"valid":"invalid_or_failed";
            if(Answer is null) offered.TrySetResult(null); else Offer();
        } catch(Exception) when(ct.IsCancellationRequested) {
            Outcome="cancelled"; offered.TrySetCanceled(ct);
        } catch(Exception e) {
            Outcome="failed"; offered.TrySetException(e); throw;
        } finally { offered.TrySetResult(null); }
    }
    public async Task DeliverAsync(HttpContext real,CancellationToken ct,Action<NativeChatCandidate> accept)
    {
        real.Response.StatusCode=Status;
        real.Response.ContentType=!clientStreams?"application/json":Context.Response.ContentType??"application/json";
        real.Response.Headers["X-Gateway-Route"]=Observation.Route??"local";
        foreach(var name in new[]{"X-Gateway-Provider","X-Gateway-Cloud-Model"}) if(Context.Response.Headers.TryGetValue(name,out var values)) real.Response.Headers[name]=values;
        real.Features.Get<Microsoft.AspNetCore.Http.Features.IHttpResponseBodyFeature>()?.DisableBuffering();
        if(Early && clientStreams) {
            selected.TrySetResult(real.Response);
            await Completion.WaitAsync(ct);
            if(Answer is null) throw new IOException("Selected stream ended without a valid complete response.");
            ct.ThrowIfCancellationRequested(); accept(Answer);
            await buffer.RelayRemainder(real.Response,ct);
        } else {
            await Completion.WaitAsync(ct);
            if(Answer is null) throw new IOException("Selected candidate invalid.");
            ct.ThrowIfCancellationRequested(); accept(Answer);
            await real.Response.Body.WriteAsync(Answer.Body,ct);
            await real.Response.Body.FlushAsync(ct);
        }
    }
    public void Dispose()=>buffer.Dispose();

    private sealed class CandidateBuffer(IsolatedChatAttempt owner) : BoundedResponseBuffer(NativeChatCandidate.MaxBytes)
    {
        private int scanned, relayed, releasable;
        private readonly OpenAiStreamAccumulator sse=new();
        private bool terminal, usable;
        public override Task WriteAsync(byte[] bytes,int offset,int count,CancellationToken ct) => WriteAsync(bytes.AsMemory(offset,count),ct).AsTask();
        public override async ValueTask WriteAsync(ReadOnlyMemory<byte> bytes,CancellationToken ct=default)
        {
            await base.WriteAsync(bytes,ct);
            if(!(owner.openAi?owner.SseStream:owner.NativeStream) || owner.Status is <200 or >=300) return;
            ScanProgress();
            if(!owner.earlyText) return;
            ScanFrames();
            if(!usable) return;
            if(!owner.Early) { if(owner.BeforeEarlyOffer is {} guard && !guard()) throw new OperationCanceledException(ct); owner.Early=true; owner.Offer(); }
            // Buffered clients still arbitrate at first content, but keep collecting
            // the selected stream to construct one complete JSON response.
            if(!owner.clientStreams) return;
            // No client bytes have been written yet. Block only this attempt until
            // arbitration attaches the actual response or cancels the loser.
            var target=await owner.selected.Task.WaitAsync(ct);
            if(releasable>relayed) {
                await target.Body.WriteAsync(GetBuffer().AsMemory(relayed,releasable-relayed),ct);
                relayed=releasable;
                await target.Body.FlushAsync(ct);
            }
        }
        public async Task RelayRemainder(HttpResponse target,CancellationToken ct) {
            var count=checked((int)Length)-relayed;
            if(count>0) { await target.Body.WriteAsync(GetBuffer().AsMemory(relayed,count),ct); await target.Body.FlushAsync(ct); relayed+=count; }
        }
        private int progressScanned;
        // Observe complete, parseable generation frames without exposing them. HTTP
        // headers, empty chunks, heartbeats and partial JSON do not reset the timer.
        private void ScanProgress() {
            var bytes=GetBuffer(); var length=checked((int)Length);
            while(progressScanned<length) {
                var end=Array.IndexOf(bytes,(byte)'\n',progressScanned,length-progressScanned);
                if(end<0) return;
                var line=System.Text.Encoding.UTF8.GetString(bytes,progressScanned,end-progressScanned).Trim(); progressScanned=end+1;
                if(owner.openAi) { if(!line.StartsWith("data:",StringComparison.Ordinal)) continue; line=line[5..].Trim(); }
                if(line.Length==0 || line=="[DONE]") continue;
                try {
                    var node=JsonNode.Parse(line);
                    if(node is not JsonObject obj || obj.ContainsKey("error")) continue;
                    JsonObject? msg;
                    if(owner.openAi) {
                        if(obj["choices"] is not JsonArray {Count:1} choices || choices[0] is not JsonObject choice) continue;
                        msg=choice["delta"] as JsonObject;
                    } else {
                        if(obj["done"] is not JsonValue endValue || !endValue.TryGetValue<bool>(out _)) continue;
                        msg=obj["message"] as JsonObject;
                    }
                    if(msg is null || (msg["role"] is JsonNode role && role.ToString()!="assistant") || (!owner.openAi && msg["role"] is null)) continue;
                    bool Text(string key)=>msg[key] is JsonValue v && v.TryGetValue<string>(out var t) && !string.IsNullOrEmpty(t);
                    if(Text("content") || Text("thinking") || Text("reasoning_content") || msg["tool_calls"] is JsonArray {Count:>0}) owner.Progress();
                    if(!owner.openAi && owner.input["format"] is null && Text("content") && msg["tool_calls"] is (null or JsonArray {Count:0}))
                        owner.prefixProgress.TrySetResult();
                } catch(Exception e) when(e is JsonException or InvalidOperationException or ArgumentException) { }
            }
        }
        private void ScanFrames() {
            var bytes=GetBuffer(); var length=checked((int)Length);
            while(scanned<length) {
                var end=Array.IndexOf(bytes,(byte)'\n',scanned,length-scanned);
                if(end<0) return; // do not emit incomplete JSON/UTF-8 frames
                var line=bytes.AsSpan(scanned,end-scanned); scanned=end+1;
                if(owner.openAi) {
                    sse.ReadLine(new System.Text.UTF8Encoding(false,true).GetString(line).TrimEnd('\r'));
                    if(sse.HasCalls) throw new IOException("Unexpected tool call in plain text SSE.");
                    usable|=sse.UsableText;
                    // Final completion is withheld until complete validation/commit.
                    if(!sse.HasFinish && !sse.Done && (line.IsEmpty || (line.Length==1 && line[0]=='\r'))) releasable=scanned;
                    continue;
                }
                if(line.IsEmpty || (line.Length==1 && line[0]=='\r')) continue;
                var node=JsonNode.Parse(line) as JsonObject;
                if(terminal || node is null || node.ContainsKey("error") || node["done"] is not JsonValue endValue || !endValue.TryGetValue<bool>(out var done)) throw new IOException("Invalid native text stream frame.");
                terminal=done;
                if(!terminal) releasable=scanned;
                if(node["message"] is JsonObject message) {
                    if(message["role"]?.GetValue<string>()!="assistant" || message["tool_calls"] is not (null or JsonArray {Count:0})) throw new IOException("Unexpected tool/role in plain text stream.");
                    if(message["content"] is JsonNode content) {
                        if(content is not JsonValue text || !text.TryGetValue<string>(out var value)) throw new IOException("Invalid stream content.");
                        usable|=!string.IsNullOrEmpty(value);
                    }
                } else if(!done || node["message"] is not null) throw new IOException("Missing stream message.");
            }
        }
    }
}
