using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Statistics;
using Microsoft.AspNetCore.Http;

namespace LocalFirstAiGateway.Routing;

// Owns an isolated HTTP response. Only the selected attempt can attach to the real
// response. Ordinary text NDJSON (and voice early-text-with-tools NDJSON) can offer at
// the first usable content frame; tools and terminal frames are withheld until complete validation.
public sealed class IsolatedChatAttempt : IDisposable
{
    private readonly TaskCompletionSource<IsolatedChatAttempt?> offered = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly TaskCompletionSource<HttpResponse?> selected = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly JsonObject input;
    private readonly bool earlyText;
    private readonly bool allowEarlyTools;
    private readonly bool adaptiveBuffering;
    private readonly bool enableReadOnlyNudge;
    private readonly bool stripToolCallPreamble;
    private readonly bool openAi;
    private CandidateBuffer buffer;
    private int discarded;
    public Func<bool>? BeforeEarlyOffer { get; set; }
    public Func<JsonObject, CancellationToken, Task<NativeChatCandidate?>>? ReadOnlyNudgeAsync { get; set; }
    public bool PreambleSuppressed { get; private set; }
    public bool UnexecutedPromiseDetected { get; private set; }
    public bool ReadOnlyNudgeAttempted { get; private set; }
    public bool ReadOnlyNudgeRecovered { get; private set; }

    public void ResetUnpublishedAttempt()
    {
        if (Early || offered.Task.IsCompleted) throw new InvalidOperationException("Cannot retry offered candidate.");
        buffer.Dispose();
        buffer = new CandidateBuffer(this);
        Context.Response.Body = buffer;
        Context.Response.Headers.Clear();
        Context.Response.StatusCode = 200;
        Interlocked.Exchange(ref firstProgress, 0);
        Interlocked.Exchange(ref lastProgress, 0);
        Interlocked.Exchange(ref dispatchStarted, 0);
        Interlocked.Exchange(ref upstreamFirstByteAt, 0);
        Interlocked.Exchange(ref firstParseableFrameAt, 0);
        Interlocked.Exchange(ref firstReasoningAt, 0);
        Interlocked.Exchange(ref firstVisibleTextAt, 0);
        Interlocked.Exchange(ref firstToolOfferAt, 0);
        Interlocked.Exchange(ref firstDownstreamTextAt, 0);
        Interlocked.Exchange(ref terminalDeliveredAt, 0);
    }

    private long launchedAt, cancelledAt, finishedAt;
    public long QueueStart { get; set; }
    public long QueueEnd { get; set; }

    public AttemptTimeline? Timeline(RequestObservation? parent) {
        if (parent is null || !Launched) return null;
        return new(parent.Offset(launchedAt), parent.Offset(Observation.DispatchTimestamp ?? DispatchStarted), parent.Offset(ReadyAt),
            parent.Offset(Interlocked.Read(ref cancelledAt)), parent.Offset(Interlocked.Read(ref finishedAt)),
            parent.Offset(QueueStart), parent.Offset(QueueEnd), parent.Offset(Interlocked.Read(ref firstDownstreamTextAt)));
    }

    private long firstProgress, lastProgress, dispatchStarted, readyAt;
    private long upstreamFirstByteAt, firstParseableFrameAt, firstReasoningAt, firstVisibleTextAt, firstToolOfferAt, firstDownstreamTextAt, terminalDeliveredAt;
    private readonly long created = Stopwatch.GetTimestamp();

    public long? ReadyAt { get { var t = Interlocked.Read(ref readyAt); return t == 0 ? null : t; } }
    private void Offer()
    {
        Interlocked.CompareExchange(ref readyAt, Stopwatch.GetTimestamp(), 0);
        offered.TrySetResult(this);
    }

    public long? LastProgress { get { var t = Interlocked.Read(ref lastProgress); return t == 0 ? null : t; } }
    public long? DispatchStarted { get { var t = Interlocked.Read(ref dispatchStarted); return t == 0 ? null : t; } }
    public void MarkDispatchStarted() => Interlocked.CompareExchange(ref dispatchStarted, Stopwatch.GetTimestamp(), 0);
    public double? FirstProgressSeconds { get { var t = Interlocked.Read(ref firstProgress); return t == 0 ? null : Stopwatch.GetElapsedTime(DispatchStarted ?? created, t).TotalSeconds; } }
    public double? FirstVisibleUpstreamTextSeconds { get { var t = Interlocked.Read(ref firstVisibleTextAt); return t == 0 ? null : Stopwatch.GetElapsedTime(DispatchStarted ?? created, t).TotalSeconds; } }
    public double? FirstDownstreamTextSeconds { get { var t = Interlocked.Read(ref firstDownstreamTextAt); return t == 0 ? null : Stopwatch.GetElapsedTime(DispatchStarted ?? created, t).TotalSeconds; } }
    public double? FirstUsableToolOfferSeconds { get { var t = Interlocked.Read(ref firstToolOfferAt); return t == 0 ? null : Stopwatch.GetElapsedTime(DispatchStarted ?? created, t).TotalSeconds; } }
    public double? FirstUsableOfferSeconds => FirstVisibleUpstreamTextSeconds ?? FirstUsableToolOfferSeconds;
    public double? BufferedDelaySeconds
    {
        get
        {
            var vt = Interlocked.Read(ref firstVisibleTextAt);
            var dt = Interlocked.Read(ref firstDownstreamTextAt);
            if (vt != 0 && dt != 0) return Math.Max(0, Stopwatch.GetElapsedTime(vt, dt).TotalSeconds);
            var offer = Interlocked.Read(ref firstVisibleTextAt);
            if (offer == 0) offer = Interlocked.Read(ref firstToolOfferAt);
            var term = Interlocked.Read(ref terminalDeliveredAt);
            if (offer != 0 && term != 0) return Math.Max(0, Stopwatch.GetElapsedTime(offer, term).TotalSeconds);
            return null;
        }
    }

    private void MarkUpstreamFirstByte() => Interlocked.CompareExchange(ref upstreamFirstByteAt, Stopwatch.GetTimestamp(), 0);
    private void MarkParseableFrame() => Interlocked.CompareExchange(ref firstParseableFrameAt, Stopwatch.GetTimestamp(), 0);
    private void MarkReasoning() => Interlocked.CompareExchange(ref firstReasoningAt, Stopwatch.GetTimestamp(), 0);
    private void MarkVisibleText() => Interlocked.CompareExchange(ref firstVisibleTextAt, Stopwatch.GetTimestamp(), 0);
    private void MarkToolOffer() => Interlocked.CompareExchange(ref firstToolOfferAt, Stopwatch.GetTimestamp(), 0);
    private void MarkDownstreamText() => Interlocked.CompareExchange(ref firstDownstreamTextAt, Stopwatch.GetTimestamp(), 0);
    private void MarkTerminalDelivered() => Interlocked.CompareExchange(ref terminalDeliveredAt, Stopwatch.GetTimestamp(), 0);

    private void Progress()
    {
        var now = Stopwatch.GetTimestamp();
        Interlocked.CompareExchange(ref firstProgress, now, 0);
        Interlocked.Exchange(ref lastProgress, now);
    }

    private readonly bool clientStreams;
    public DefaultHttpContext Context { get; } = new();
    public RequestObservation Observation { get; }
    public Task Completion { get; private set; } = Task.CompletedTask;
    public NativeChatCandidate? Answer { get; private set; }
    private readonly TaskCompletionSource prefixProgress = new(TaskCreationOptions.RunContinuationsAsynchronously);
    public Task PrefixProgress => prefixProgress.Task;
    public bool Early { get; private set; }
    public bool Launched { get; private set; }
    public string Outcome { get; private set; } = "not_started";
    public string? PostCommitFailureReason { get; private set; }
    public int Status => Context.Response.StatusCode;

    public IsolatedChatAttempt(HttpContext parent, JsonObject input, bool allowEarlyText, IServiceProvider services, ResolvedDeliveryPolicy? deliveryPolicy = null)
    {
        this.input = input;
        openAi = parent.Request.Path == "/v1/chat/completions";
        clientStreams = input["stream"]?.GetValue<bool>() ?? !openAi;
        allowEarlyTools = deliveryPolicy?.AllowEarlyVisibleTextWithTools == true && !openAi && clientStreams;
        adaptiveBuffering = deliveryPolicy?.AdaptiveBuffering == true && !openAi && clientStreams;
        enableReadOnlyNudge = deliveryPolicy?.EnableReadOnlyNudge == true && !openAi;
        stripToolCallPreamble = deliveryPolicy?.StripToolCallPreamble == true && !openAi;
        earlyText = allowEarlyText && input["format"] is null &&
            input["response_format"] is null && (allowEarlyTools || input["tools"] is not JsonArray { Count: > 0 });
        Context.RequestServices = services;
        Context.Request.Method = parent.Request.Method;
        Context.Request.Path = parent.Request.Path;
        Context.Request.QueryString = parent.Request.QueryString;
        Context.Request.ContentType = parent.Request.ContentType;
        foreach (var name in new[] { "Accept", "X-Gateway-Source" })
            if (parent.Request.Headers.TryGetValue(name, out var values)) Context.Request.Headers[name] = values;
        buffer = new CandidateBuffer(this);
        Context.Response.Body = buffer;
        Observation = new RequestObservation(Context);
        Context.Items[typeof(RequestObservation)] = Observation;
    }

    /// <summary>Switch an unattached or losing offered candidate to a bounded discard-only sink
    /// so it never blocks waiting for a winner attachment that will never arrive.</summary>
    public void DiscardAsLoser()
    {
        Volatile.Write(ref discarded, 1);
        selected.TrySetResult(null);
    }

    public async Task<IsolatedChatAttempt?> StartAsync(Func<HttpContext, CancellationToken, Task> run, CancellationToken ct)
    {
        launchedAt = Stopwatch.GetTimestamp();
        Launched = true;
        Outcome = "running";
        Context.RequestAborted = ct;
        Completion = RunAsync(run, ct);
        return await offered.Task.WaitAsync(ct);
    }

    private bool NativeStream => Context.Response.ContentType?.StartsWith("application/x-ndjson", StringComparison.OrdinalIgnoreCase) == true;
    private bool SseStream => Context.Response.ContentType?.StartsWith("text/event-stream", StringComparison.OrdinalIgnoreCase) == true;

    private async Task RunAsync(Func<HttpContext, CancellationToken, Task> run, CancellationToken ct)
    {
        try
        {
            using var registration = ct.Register(() => Interlocked.Exchange(ref cancelledAt, Stopwatch.GetTimestamp()));
            await run(Context, ct);
            ct.ThrowIfCancellationRequested();
            // Validate every byte, including terminal frame and tool schemas, before committing affinity.
            if (Status is >= 200 and < 300)
                Answer = openAi ? OpenAiChatCandidate.Parse(buffer.ToArray(), SseStream) : NativeChatCandidate.Parse(buffer.ToArray(), NativeStream);
            if (Answer is not null && !Answer.ValidFor(input))
            {
                if (Early) PostCommitFailureReason ??= "tool_or_schema_validation_failed";
                Answer = null;
            }
            if (Answer is not null && !Early && stripToolCallPreamble)
            {
                if (Answer.Assistant["tool_calls"] is JsonArray { Count: > 0 } &&
                    Answer.Assistant["content"] is JsonValue preVal && preVal.TryGetValue<string>(out var preText) && !string.IsNullOrEmpty(preText))
                {
                    Answer = Answer.WithoutToolCallPreamble();
                    PreambleSuppressed = true;
                }
            }
            if (buffer.PreambleSuppressed) PreambleSuppressed = true;
            if (Answer is not null && input["tools"] is JsonArray { Count: > 0 } &&
                Answer.Assistant["tool_calls"] is not JsonArray { Count: > 0 } &&
                Answer.Assistant["content"] is JsonValue txtVal && txtVal.TryGetValue<string>(out var txt) &&
                VoiceNarrationClassifier.IsUnexecutedActionPromise(input, txt))
            {
                UnexecutedPromiseDetected = true;
                if (!Early && enableReadOnlyNudge && ReadOnlyNudgeAsync is not null && !ReadOnlyNudgeAttempted &&
                    VoiceNarrationClassifier.TryBuildActionNudge(input, txt, out var nudgedInput) && nudgedInput is not null)
                {
                    ReadOnlyNudgeAttempted = true;
                    try
                    {
                        var nudged = await ReadOnlyNudgeAsync(nudgedInput, ct);
                        if (nudged is not null && nudged.ValidFor(nudgedInput) &&
                            nudged.Assistant["tool_calls"] is JsonArray { Count: > 0 })
                        {
                            Answer = stripToolCallPreamble ? nudged.WithoutToolCallPreamble() : nudged;
                            ReadOnlyNudgeRecovered = true;
                            PreambleSuppressed = true;
                        }
                    }
                    catch (Exception) when (!ct.IsCancellationRequested)
                    {
                        // Nudge is strictly best-effort and bounded to one attempt; preserve original answer on error.
                    }
                }
            }
            if (Answer is not null)
            {
                if (Answer.Assistant["content"] is JsonValue cv && cv.TryGetValue<string>(out var content) && !string.IsNullOrEmpty(content))
                    MarkVisibleText();
                if (Answer.Assistant["tool_calls"] is JsonArray { Count: > 0 })
                    MarkToolOffer();
            }
            if (Answer is not null && !clientStreams && Answer.Streaming)
            {
                if (openAi)
                {
                    var capture = new CloudStreamCapture();
                    capture.Feed(Answer.Body.Span);
                    Answer = new NativeChatCandidate(Encoding.UTF8.GetBytes(capture.Complete().ToJsonString()), Answer.Assistant, false);
                }
                else Answer = Answer.AsNonStreamingNative();
            }
            Outcome = Answer is not null ? "valid" : "invalid_or_failed";
            if (Answer is null)
            {
                if (Early) PostCommitFailureReason ??= "upstream_incomplete_or_invalid";
                offered.TrySetResult(null);
            }
            else Offer();
        }
        catch (Exception) when (ct.IsCancellationRequested)
        {
            Outcome = "cancelled";
            if (Early) PostCommitFailureReason ??= "cancelled";
            offered.TrySetCanceled(ct);
        }
        catch (Exception e)
        {
            Outcome = "failed";
            if (Early) PostCommitFailureReason ??= e is IOException ? "upstream_stream_error" : "upstream_failed";
            offered.TrySetException(e);
            throw;
        }
        finally { Interlocked.Exchange(ref finishedAt, Stopwatch.GetTimestamp()); offered.TrySetResult(null); }
    }

    public async Task DeliverAsync(HttpContext real, CancellationToken ct, Action<NativeChatCandidate> accept)
    {
        real.Response.StatusCode = Status;
        real.Response.ContentType = !clientStreams ? "application/json" : Context.Response.ContentType ?? "application/json";
        real.Response.Headers["X-Gateway-Route"] = Observation.Route ?? "local";
        foreach (var name in new[] { "X-Gateway-Provider", "X-Gateway-Cloud-Model" })
            if (Context.Response.Headers.TryGetValue(name, out var values)) real.Response.Headers[name] = values;
        real.Features.Get<Microsoft.AspNetCore.Http.Features.IHttpResponseBodyFeature>()?.DisableBuffering();
        if (Early && clientStreams)
        {
            selected.TrySetResult(real.Response);
            await Completion.WaitAsync(ct);
            if (Answer is null)
            {
                PostCommitFailureReason ??= "upstream_incomplete_or_invalid";
                throw new IOException("Selected stream ended without a valid complete response.");
            }
            ct.ThrowIfCancellationRequested();
            accept(Answer);
            await buffer.RelayRemainder(real.Response, ct);
            MarkTerminalDelivered();
        }
        else
        {
            await Completion.WaitAsync(ct);
            if (Answer is null)
            {
                PostCommitFailureReason ??= "upstream_incomplete_or_invalid";
                throw new IOException("Selected candidate invalid.");
            }
            ct.ThrowIfCancellationRequested();
            accept(Answer);
            await real.Response.Body.WriteAsync(Answer.Body, ct);
            await real.Response.Body.FlushAsync(ct);
            if (Answer.Assistant["content"] is JsonValue cv && cv.TryGetValue<string>(out var content) && !string.IsNullOrEmpty(content))
                MarkDownstreamText();
            MarkTerminalDelivered();
        }
    }

    public void Dispose() => buffer.Dispose();

    private sealed class CandidateBuffer(IsolatedChatAttempt owner) : BoundedResponseBuffer(NativeChatCandidate.MaxBytes)
    {
        private int scanned, outboundRelayed, sseRelayed, sseReleasable;
        private readonly OpenAiStreamAccumulator sse = new();
        private readonly NativeChatStreamScanner nativeScanner = new(
            owner.allowEarlyTools,
            owner.adaptiveBuffering,
            holdTextUntilTerminal: owner.adaptiveBuffering && VoiceNarrationClassifier.ShouldHoldTextUntilTerminal(owner.input),
            holdFalseCompletion: owner.adaptiveBuffering && VoiceNarrationClassifier.ShouldHoldFalseCompletionInAdaptive(owner.input));
        private bool usable, discarding;
        private readonly StringBuilder progressVisible = new();
        public bool PreambleSuppressed => nativeScanner.PreambleSuppressed;

        public override Task WriteAsync(byte[] bytes, int offset, int count, CancellationToken ct) => WriteAsync(bytes.AsMemory(offset, count), ct).AsTask();

        public override async ValueTask WriteAsync(ReadOnlyMemory<byte> bytes, CancellationToken ct = default)
        {
            if (bytes.Length > 0) owner.MarkUpstreamFirstByte();
            await base.WriteAsync(bytes, ct);
            if (!(owner.openAi ? owner.SseStream : owner.NativeStream) || owner.Status is < 200 or >= 300) return;
            ScanProgress();
            if (discarding || Volatile.Read(ref owner.discarded) != 0)
            {
                discarding = true;
                return;
            }
            if (!owner.earlyText) return;
            ScanFrames();
            if (!usable) return;
            // If the native stream already reached done:true before offering, let RunAsync
            // validate the full response (including ValidFor tool/schema checks) before offering.
            if (!owner.Early && !owner.openAi && nativeScanner.Terminal) return;
            if (!owner.Early)
            {
                if (owner.BeforeEarlyOffer is { } guard && !guard()) throw new OperationCanceledException(ct);
                owner.Early = true;
                owner.Offer();
            }
            // Buffered clients still arbitrate at first content, but keep collecting
            // the selected stream to construct one complete JSON response.
            if (!owner.clientStreams) return;
            // No client bytes have been written yet. Block only this attempt until
            // arbitration attaches the actual response or switches loser to discard sink.
            var target = await owner.selected.Task.WaitAsync(ct);
            if (target is null)
            {
                discarding = true;
                return;
            }
            if (owner.openAi)
            {
                if (sseReleasable > sseRelayed)
                {
                    await target.Body.WriteAsync(GetBuffer().AsMemory(sseRelayed, sseReleasable - sseRelayed), ct);
                    sseRelayed = sseReleasable;
                    await target.Body.FlushAsync(ct);
                    owner.MarkDownstreamText();
                }
            }
            else
            {
                var chunk = nativeScanner.TakeOutbound(ref outboundRelayed);
                if (!chunk.IsEmpty)
                {
                    await target.Body.WriteAsync(chunk, ct);
                    await target.Body.FlushAsync(ct);
                    owner.MarkDownstreamText();
                }
            }
        }

        public async Task RelayRemainder(HttpResponse target, CancellationToken ct)
        {
            if (owner.openAi)
            {
                var count = checked((int)Length) - sseRelayed;
                if (count > 0)
                {
                    await target.Body.WriteAsync(GetBuffer().AsMemory(sseRelayed, count), ct);
                    await target.Body.FlushAsync(ct);
                    sseRelayed += count;
                }
                return;
            }
            var tail = nativeScanner.TakeOutbound(ref outboundRelayed);
            if (!tail.IsEmpty)
            {
                await target.Body.WriteAsync(tail, ct);
                owner.MarkDownstreamText();
            }
            var held = nativeScanner.HeldBytes();
            if (!held.IsEmpty)
            {
                await target.Body.WriteAsync(held, ct);
            }
            if (!tail.IsEmpty || !held.IsEmpty)
                await target.Body.FlushAsync(ct);
        }

        private int progressScanned;

        // Observe complete, parseable generation frames without exposing them. HTTP
        // headers, empty chunks, heartbeats and partial JSON do not reset the timer.
        private void ScanProgress()
        {
            var bytes = GetBuffer();
            var length = checked((int)Length);
            while (progressScanned < length)
            {
                var end = Array.IndexOf(bytes, (byte)'\n', progressScanned, length - progressScanned);
                if (end < 0) return;
                var line = Encoding.UTF8.GetString(bytes, progressScanned, end - progressScanned).Trim();
                progressScanned = end + 1;
                if (owner.openAi) { if (!line.StartsWith("data:", StringComparison.Ordinal)) continue; line = line[5..].Trim(); }
                if (line.Length == 0 || line == "[DONE]") continue;
                try
                {
                    var node = JsonNode.Parse(line);
                    if (node is not JsonObject obj || obj.ContainsKey("error")) continue;
                    JsonObject? msg;
                    if (owner.openAi)
                    {
                        if (obj["choices"] is not JsonArray { Count: 1 } choices || choices[0] is not JsonObject choice) continue;
                        msg = choice["delta"] as JsonObject;
                    }
                    else
                    {
                        if (obj["done"] is not JsonValue endValue || !endValue.TryGetValue<bool>(out _)) continue;
                        msg = obj["message"] as JsonObject;
                    }
                    if (msg is null || (msg["role"] is JsonNode role && role.ToString() != "assistant") || (!owner.openAi && msg["role"] is null)) continue;
                    owner.MarkParseableFrame();
                    bool Text(string key) => msg[key] is JsonValue v && v.TryGetValue<string>(out var t) && !string.IsNullOrEmpty(t);
                    if (Text("thinking") || Text("reasoning_content") || msg["tool_calls"] is JsonArray { Count: > 0 })
                        owner.MarkReasoning();
                    if (Text("content"))
                    {
                        progressVisible.Append(msg["content"]!.GetValue<string>());
                        if (NativeChatCandidate.IsMeaningfulVisibleText(progressVisible.ToString()))
                            owner.MarkVisibleText();
                    }
                    if (Text("content") || Text("thinking") || Text("reasoning_content") || msg["tool_calls"] is JsonArray { Count: > 0 })
                        owner.Progress();
                    if (!owner.openAi && owner.input["format"] is null && Text("content") && msg["tool_calls"] is (null or JsonArray { Count: 0 }))
                        owner.prefixProgress.TrySetResult();
                }
                catch (Exception e) when (e is JsonException or InvalidOperationException or ArgumentException) { }
            }
        }

        private void ScanFrames()
        {
            var bytes = GetBuffer();
            var length = checked((int)Length);
            while (scanned < length)
            {
                var end = Array.IndexOf(bytes, (byte)'\n', scanned, length - scanned);
                if (end < 0) return; // do not emit incomplete JSON/UTF-8 frames
                var line = bytes.AsSpan(scanned, end - scanned);
                scanned = end + 1;
                if (owner.openAi)
                {
                    sse.ReadLine(new UTF8Encoding(false, true).GetString(line).TrimEnd('\r'));
                    if (sse.HasCalls) throw new IOException("Unexpected tool call in plain text SSE.");
                    if (sse.UsableText)
                    {
                        usable = true;
                        owner.MarkVisibleText();
                    }
                    // Final completion is withheld until complete validation/commit.
                    if (!sse.HasFinish && !sse.Done && (line.IsEmpty || (line.Length == 1 && line[0] == '\r'))) sseReleasable = scanned;
                    continue;
                }
                var kind = nativeScanner.FeedLine(line);
                if (nativeScanner.SawParseableFrame) owner.MarkParseableFrame();
                if (nativeScanner.SawReasoningOrPendingTool) owner.MarkReasoning();
                if (kind == CandidateEventKind.VisibleText && nativeScanner.UsableVisibleText)
                {
                    usable = true;
                    owner.MarkVisibleText();
                }
            }
        }
    }
}
