using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Scheduling;
using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Statistics;
using LocalFirstAiGateway.Pricing;

namespace LocalFirstAiGateway.Routing;

public sealed record RoutingProfile(string Name, InferencePriority Priority, int LocalWaitSeconds, bool AllowCloud);
public sealed class HybridRouter
{
    private readonly RuntimeSettings cfg;
    private readonly UsageLedger usage;
    private readonly PriceCatalog pricing;
    private readonly HttpClient client;
    private readonly Uri upstream;
    private readonly CancellationToken stopping;
    private readonly Func<CancellationToken, Task<bool>> wake;
    private readonly SemaphoreSlim localGate;
    private readonly ILogger log;
    private readonly Func<CancellationToken,Task> beforeWarmup;
    private readonly Func<bool> allowWake;
    private readonly Func<CancellationToken,Task<bool>> allowLoad;
    private readonly Func<IDisposable?> enterGpuWork;
    private readonly object sync = new();
    private readonly Action? localStateChanged;
    private readonly Func<string,CancellationToken,Task<ModelLibrary.Model?>>? captureColdLoad;
    private readonly Func<ModelLibrary.Model?,CancellationToken,Task>? confirmColdLoad;
    private long probeSequence;
    private long appliedProbeSequence;
    private Task<bool>? warming;
    private WarmupTrace? warmupTrace;
    private long readyAt;
    private readonly RunnerContext? runnerContext;
    private int? loadedContext, warmingContext;
    private ContextSelection? lastContext;
    private long sharedPreparationJoins, incompatiblePreparationWaits;
    private string? lastPreparationDecision;
    private readonly Action noteCancelledGpuWork;
    private Guid residencyEpoch=Guid.NewGuid();
    private string? loadedDigest;
    private long contextChanges, preparationLoads;
    private string? lastLoadReason;
    private CancellationTokenSource? warmupCancellation;
    public void CancelWarmupForExternalActivity() { lock(sync) warmupCancellation?.Cancel(); }
    public void RecordRequestedContext(ContextSelection context) { lock(sync) lastContext=context; }
    public bool LatestReady { get { lock(sync) return ReadyFor(lastContext?.Effective ?? DefaultContext()); } }
    private int? DefaultContext() => SelectContext(new JsonObject()).Effective;
    public ContextSelection SelectContext(JsonObject input) {
        lock(sync) return ContextSelection.Resolve(input,cfg.WarmupContextTokens,runnerContext?.Learned(LocalModel),Ready?loadedContext:null);
    }
    public bool RecoveryMatchesLatest(int? context) { lock(sync) return context is null || lastContext is null || lastContext.Effective==context; }
    public Guid ResidencyEpoch { get { lock(sync) return residencyEpoch; } }
    public bool ReadyFor(int? context) { lock(sync) return RunnerContext.Compatible(Ready,loadedContext,context); }
    public int? ContextFor(JsonObject input) => SelectContext(input).Effective;
    public object RunnerStatus() { lock(sync) {
        var selection=lastContext??SelectContext(new JsonObject());
        return new { requestedContext=lastContext?.Requested, effectiveContext=selection.Effective, contextSource=selection.Source,
            loadedContext=Ready?loadedContext:null, learnedContext=runnerContext?.Learned(LocalModel), warmingContext=Warming?warmingContext:null,
            contextChanges, preparationLoads, lastLoadReason, compatible=LatestReady,
            contextVerified=selection.Authoritative && selection.Effective is not null && ReadyFor(selection.Effective), preparationActive=Warming,
            sharedPreparationJoins, incompatiblePreparationWaits, lastPreparationDecision };
    } }
    public async Task ConfirmContext(int? context,CancellationToken ct) {
        if(context is not int n || runnerContext is null) return;
        // Already verified preferences do not require a second inventory request
        // on every successful voice turn; normal readiness polling continues.
        if(runnerContext.Learned(LocalModel)==n && ReadyFor(n)) return;
        if(await CheckReady(ct)) { lock(sync) runnerContext.Confirm(LocalModel,n,loadedContext); }
    }
    private int readinessFailures;
    private bool confirmedUnloaded;
    public bool ConfirmedUnloaded { get { lock(sync) return confirmedUnloaded; } }
    public bool ConfirmedUnavailable { get { lock(sync) return confirmedUnloaded || readinessFailures>=cfg.ReadinessFailureTolerance; } }
    public bool ReadinessUncertain { get { lock(sync) return readinessFailures>0; } }
    public Task<bool> RefreshReadiness(CancellationToken ct)=>CheckReady(ct);
    private string warmupStage = "idle";
    private long failedAt;
    private readonly SemaphoreSlim cloudSlots;
    private readonly ConcurrentDictionary<Guid, object> cloudRequests = new();
    private readonly Dictionary<string, RoutingProfile> profiles = new(StringComparer.Ordinal);
    private readonly Dictionary<string, SemaphoreSlim> providerSlots;
    private readonly int keepAlive;
    private readonly int warmTimeout;
    private readonly int cloudTimeout;
    public string LocalModel { get; }
    public bool CloudEnabled { get; }
    public bool Enabled => LocalModel.Length > 0;
    public bool Ready { get { lock (sync) return readyAt != 0 && Stopwatch.GetElapsedTime(readyAt) < TimeSpan.FromSeconds((cfg.ReadinessPollSeconds + cfg.ProbeTimeoutSeconds) * cfg.ReadinessFailureTolerance); } }
    public bool Warming { get { lock (sync) return warming is { IsCompleted: false }; } }
    public string WarmupStage { get { lock (sync) return warmupStage; } }
    public int CloudActive => cloudRequests.Count;
    public object[] CloudRequests => cloudRequests.Values.ToArray();
    public IReadOnlyDictionary<string, RoutingProfile> Profiles => profiles;

    public HybridRouter(RuntimeSettings cfg, HttpClient client, Uri upstream, SemaphoreSlim localGate,
        Func<CancellationToken, Task<bool>> wake, CancellationToken stopping, ILogger log, UsageLedger usage, PriceCatalog pricing, Func<CancellationToken,Task>? beforeWarmup = null, Func<bool>? allowWake=null, Func<CancellationToken,Task<bool>>? allowLoad=null, Func<IDisposable?>? enterGpuWork=null, Action? localStateChanged=null,
        Func<string,CancellationToken,Task<ModelLibrary.Model?>>? captureColdLoad=null, Func<ModelLibrary.Model?,CancellationToken,Task>? confirmColdLoad=null, RunnerContext? runnerContext=null, Action? noteCancelledGpuWork=null)
    {
        this.usage = usage; this.pricing = pricing; this.cfg = cfg; this.client = client; this.upstream = upstream; this.localGate = localGate;
        this.noteCancelledGpuWork=noteCancelledGpuWork??(()=>{}); this.runnerContext=runnerContext; this.captureColdLoad=captureColdLoad; this.confirmColdLoad=confirmColdLoad;
        this.wake = wake; this.stopping = stopping; this.log = log; this.localStateChanged=localStateChanged;
        this.beforeWarmup = beforeWarmup ?? (_ => Task.CompletedTask);
        this.allowWake=allowWake??(()=>true); this.allowLoad=allowLoad??(_=>Task.FromResult(true)); this.enterGpuWork=enterGpuWork??(()=>null);
        LocalModel = cfg.LocalModel;
        CloudEnabled = cfg.CloudEnabled;
        keepAlive = cfg.KeepAliveSeconds;
        warmTimeout = cfg.WarmupTimeoutSeconds;
        cloudTimeout = cfg.CloudTimeoutSeconds;
        cloudSlots = new SemaphoreSlim(cfg.CloudConcurrency);
        providerSlots = cfg.Providers.ToDictionary(p => p.Id, p => new SemaphoreSlim(p.Concurrency));
        if (Enabled) foreach (var (name,p) in cfg.Profiles)
            profiles.Add($"gateway-{name}:latest", new(name, name=="instant"?InferencePriority.Instant:RuntimeSettings.Priority(p.Priority), p.LocalWaitSeconds,
                p.AllowCloud && !name.StartsWith("private", StringComparison.Ordinal)));
        if (Enabled) profiles.Add("gateway-balanced:latest",profiles["gateway-interactive:latest"]);
    }
    public RoutingProfile? Resolve(string? model)
    {
        if (model is null) return null;
        if (profiles.TryGetValue(model, out var p)) return p;
        return profiles.GetValueOrDefault(model + ":latest");
    }
    public bool Matches(string? model) => !string.IsNullOrEmpty(model) && (model == LocalModel || (model + ":latest") == LocalModel || model == LocalModel + ":latest");
    public async Task PollAsync()
    {
        if (!Enabled) return;
        try {
            while (!stopping.IsCancellationRequested) {
                await CheckReady(stopping);
                await Task.Delay(TimeSpan.FromSeconds(cfg.ReadinessPollSeconds), stopping);
            }
        } catch (OperationCanceledException) when (stopping.IsCancellationRequested) { }
    }
    private async Task<bool> CheckReady(CancellationToken ct)
    {
        var sequence = Interlocked.Increment(ref probeSequence);
        bool ready = false, valid=false; int? context=null; string? digest=null;
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(cfg.ProbeTimeoutSeconds));
        try {
            using var response = await client.GetAsync(new Uri(upstream, "api/ps"), timeout.Token);
            if (response.IsSuccessStatusCode) {
                var json = JsonNode.Parse(await response.Content.ReadAsStringAsync(timeout.Token));
                if(json?["models"] is JsonArray models) {
                    var resident=models.FirstOrDefault(m => Matches(m?["name"]?.GetValue<string>()) || Matches(m?["model"]?.GetValue<string>()));
                    ready=resident is not null; context=RunnerContext.Loaded(resident);
                    digest=resident?["digest"] is JsonValue dv && dv.TryGetValue<string>(out var d)?d:null; valid=true;
                }
            }
        } catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException or JsonException or InvalidOperationException) { }
        ct.ThrowIfCancellationRequested();
        bool changed=false;
        lock (sync) {
            if (sequence >= appliedProbeSequence) {
                var before=(readyAt!=0,confirmedUnloaded,readinessFailures>0);
                appliedProbeSequence = sequence;
                if(valid) {
                    if(ready!=(readyAt!=0) || loadedContext!=context || loadedDigest!=digest) {
                        if(ready && readyAt!=0 && loadedContext!=context) contextChanges++;
                        residencyEpoch=Guid.NewGuid();
                    }
                    readinessFailures=0; confirmedUnloaded=!ready; readyAt=ready?Stopwatch.GetTimestamp():0;
                    loadedContext=context; loadedDigest=digest;
                } else if(++readinessFailures>=cfg.ReadinessFailureTolerance) { readyAt=0; residencyEpoch=Guid.NewGuid(); }
                changed=before!=(readyAt!=0,confirmedUnloaded,readinessFailures>0);
            }
        }
        if(changed) localStateChanged?.Invoke();
        return ready;
    }
    // Only a confirmed transport failure invalidates readiness. A losing/cancelled or
    // merely slow attempt must not trigger Wake-on-LAN or disturb another request.
    public void InvalidateReadiness() {
        var sequence=Interlocked.Increment(ref probeSequence);
        lock(sync) { if(sequence>=appliedProbeSequence) { appliedProbeSequence=sequence; readyAt=0; residencyEpoch=Guid.NewGuid(); } }
    }
    public Task<bool> StartWarmup(bool force = false, RequestObservation? observer = null, int? requiredContext = null, bool learnContext=false)
    {
        if(!allowWake()) return Task.FromResult(false);
        lock (sync) {
            if(requiredContext is null) { var selection=SelectContext(new JsonObject()); requiredContext=selection.Effective; learnContext=selection.Authoritative; }
            if (warming is { IsCompleted: false }) {
                // A different request cannot relabel or cancel an in-flight load.
                // A waiting local caller rechecks its own context after this task.
                if(warmingContext==requiredContext) {
                    sharedPreparationJoins++; lastPreparationDecision="joined_compatible";
                    if(observer is not null) observer.SharedWarmup=warmupTrace;
                } else { incompatiblePreparationWaits++; lastPreparationDecision="other_context_in_progress"; }
                return warming;
            }
            if (!force && ReadyFor(requiredContext)) { lastPreparationDecision="resident_compatible"; return Task.FromResult(true); }
            if (!force && failedAt != 0 && Stopwatch.GetElapsedTime(failedAt) < TimeSpan.FromSeconds(cfg.WarmupCooldownSeconds)) return Task.FromResult(false);
            warmupStage = "waiting_for_local_slot";
            // Lifetime is independent of the triggering client and cloud response.
            var trace=new WarmupTrace(); warmupTrace=trace;
            if(observer is not null) observer.SharedWarmup=trace;
            warmingContext=requiredContext; lastPreparationDecision="started";
            return warming = Task.Run(()=>WarmAsync(trace,requiredContext,learnContext));
        }
    }
    private void Stage(string value) { lock (sync) { warmupStage = value; if (value.EndsWith("failed", StringComparison.Ordinal)) failedAt = Stopwatch.GetTimestamp(); } }
    private async Task<bool> WarmAsync(WarmupTrace trace,int? requiredContext,bool learnContext)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(stopping);
        lock(sync) warmupCancellation=timeout;
        timeout.CancelAfter(TimeSpan.FromSeconds(warmTimeout));
        var ct = timeout.Token;
        bool held = false;
        void RecordStage(string stage) { trace.Stage(stage); Stage(stage); }
        try {
            await beforeWarmup(ct);
            await localGate.WaitAsync(ct); held = true;
            if (await CheckReady(ct) && ReadyFor(requiredContext)) { RecordStage("ready"); return true; }
            if(!allowWake()) { RecordStage("desktop_protected_failed"); return false; }
            RecordStage("waking_desktop");
            if (!await wake(ct)) { RecordStage("wake_failed"); return false; }
            if(!await allowLoad(ct)) { RecordStage("desktop_protected_failed"); return false; }
            var before=captureColdLoad is null?null:await captureColdLoad(LocalModel,ct);
            if(!await allowLoad(ct)) { RecordStage("desktop_protected_failed"); return false; }
            using var gpuWork=enterGpuWork();
            lock(sync) {
                lastLoadReason=Ready?"runner_context_mismatch":"model_not_resident";
                preparationLoads++; residencyEpoch=Guid.NewGuid(); readyAt=0;
            }
            RecordStage("loading_model");
            // A load request is not a user inference. It is shared independently
            // of cloud victory or client disconnect, with a captured context.
            var payload=new JsonObject { ["model"]=LocalModel,["prompt"]="",["stream"]=false,["keep_alive"]=$"{keepAlive}s" };
            if(requiredContext is int n) payload["options"]=new JsonObject { ["num_ctx"]=n };
            using var request = new HttpRequestMessage(HttpMethod.Post, new Uri(upstream, "api/generate")) {
                Content = new StringContent(payload.ToJsonString(), Encoding.UTF8, "application/json")
            };
            try {
                using var response = await client.SendAsync(request, ct);
                if (!response.IsSuccessStatusCode || !await CheckReady(ct) || !ReadyFor(requiredContext)) { RecordStage("load_failed"); return false; }
                if(learnContext && requiredContext is int confirmed) { lock(sync) runnerContext?.Confirm(LocalModel,confirmed,loadedContext); }
                if(before is not null && confirmColdLoad is not null) await confirmColdLoad(before,ct);
                RecordStage("ready"); return true;
            } finally { if(ct.IsCancellationRequested) noteCancelledGpuWork(); }
        } catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException or System.Net.Sockets.SocketException) {
            RecordStage("warmup_failed"); log.LogWarning("Local warm-up failed: {Type}", ex.GetType().Name); return false;
        } finally { lock(sync) { if(ReferenceEquals(warmupCancellation,timeout)) warmupCancellation=null; } if (held) localGate.Release(); localStateChanged?.Invoke(); }
    }
    // Cloud permission is a captured request property, never derived from effective queue priority.
    public async Task CloudAsync(HttpContext ctx, JsonObject input, string alias, RoutingProfile policy, Guid id, string reason, CancellationToken ct, bool relaySpeculativeStream=false)
    {
        if (!policy.AllowCloud || !CloudEnabled) { await Error(ctx, 503, "Local execution unavailable; cloud fallback prohibited or disabled."); return; }
        // Provider selection is limited to this profile's allowlist/order. No dispatch without captured consent.
        var path = ctx.Request.Path.Value!;
        if(!EndpointPolicy.For(path).CloudAdapter) { await Error(ctx,503,"No semantics-preserving cloud adapter for this endpoint."); return; }
        var order = cfg.Profiles[policy.Name].ModelOrder;
        var candidates = cfg.Providers.Where(p => p.Enabled && !string.IsNullOrEmpty(p.ApiKey))
            .SelectMany(p => p.Models.Where(m => m.Enabled).Select(m => (Provider:p, Model:pricing.Effective(cfg,p,m))))
            .Where(x => order.Length == 0 || order.Contains(x.Provider.Id + "/" + x.Model.Id, StringComparer.Ordinal))
            .OrderBy(x => order.Length == 0 ? 0 : Array.IndexOf(order, x.Provider.Id + "/" + x.Model.Id)).ToArray();
        // Stable sorting preserves configured order for ties. Never expand the allowlist.
        candidates = cfg.Profiles[policy.Name].SelectionStrategy switch {
            "cheapest" => candidates.OrderBy(x => x.Model.InputUsdPerMillion is decimal i && x.Model.OutputUsdPerMillion is decimal o ? i * cfg.CostInputWeight + o : decimal.MaxValue).ToArray(),
            "fastest" => candidates.OrderBy(x => usage.Latency(x.Provider.Id, x.Model.Id)).ToArray(),
            _ => candidates
        };
        if (!await cloudSlots.WaitAsync(0, ct)) { await Error(ctx, 429, "Cloud concurrency limit reached."); return; }
        try {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct, stopping);
            timeout.CancelAfter(TimeSpan.FromSeconds(cloudTimeout));
            bool compatible = false, budgetBlocked = false;
            foreach (var (provider,model) in candidates) {
                timeout.Token.ThrowIfCancellationRequested();
                JsonObject payload;
                try {
                    payload = CloudPayload(path, input, model.Model);
                    // Respect per-model streaming and usage-report capabilities.
                    // Never replay a paid request merely to recover from a streaming error.
                    bool clientStreaming=input["stream"]?.GetValue<bool>() ?? (path!="/v1/chat/completions");
                    if (cfg.CloudNativeStreamingEnabled && model.SupportsStreaming &&
                        (path != "/v1/chat/completions" || !clientStreaming && CanAggregateOpenAi(input))) {
                        payload["stream"]=true;
                        if(model.SupportsStreamUsage) payload["stream_options"]=new JsonObject{["include_usage"]=true};
                    }
                    // A non-streaming provider can still serve the standard SSE client
                    // contract by emitting a validated buffered answer as a single delta.
                    if(path=="/v1/chat/completions" && clientStreaming && !model.SupportsStreaming && CanAggregateOpenAi(input)) {
                        payload["stream"]=false; payload.Remove("stream_options");
                    }
                    if(!model.SupportsStreamUsage && payload["stream_options"] is JsonObject usageOptions && usageOptions.All(x=>x.Key=="include_usage")) payload.Remove("stream_options");
                    if (!Compatible(payload, model)) continue;
                    if (model.ReasoningEffort is not null) payload["reasoning_effort"] = model.ReasoningEffort;
                    if (model.Temperature is double temperature) payload["temperature"] = temperature;
                    if (model.MaxCompletionTokens is int max) {
                        payload.Remove("max_tokens");
                        payload["max_completion_tokens"] = max;
                    }
                } catch (NotSupportedException) { continue; }
                catch (Exception ex) when (ex is InvalidOperationException or JsonException or ArgumentException) { await Error(ctx, 400, "Invalid cloud-compatible request."); return; }
                compatible = true;
                var slot = providerSlots[provider.Id];
                if (!await slot.WaitAsync(0, timeout.Token)) continue;
                if (!usage.TryBegin(cfg, provider, model, reason, out var ticket)) { budgetBlocked = true; slot.Release(); continue; }
                bool success = false, rejected = false;
                long? inputTokens = null, outputTokens = null;
                var started = Stopwatch.GetTimestamp();
                var observation=RequestObservation.Get(ctx);
                CloudStreamCapture? capture=null;
                observation?.Dispatch("cloud",provider.Id,model.Model,reason);
                cloudRequests[id] = new { id, profile = policy.Name, privacy = "cloud_allowed", stage = "cloud", reason, provider = provider.Id, model = model.Id, startedAt = DateTimeOffset.UtcNow };
                try {
                    using var request = new HttpRequestMessage(HttpMethod.Post, provider.Endpoint) { Content = new StringContent(payload.ToJsonString(), Encoding.UTF8, "application/json") };
                    request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", provider.ApiKey);
                    using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, timeout.Token);
                    if(observation is not null) observation.UpstreamStatus=(int)response.StatusCode;
                    // Only explicit rate-limit rejection permits retry. Never replay after ambiguous failure or response start.
                    if ((int)response.StatusCode == 429) { rejected = true; continue; }
                    if (!response.IsSuccessStatusCode) { await Error(ctx, 502, $"Cloud provider returned HTTP {(int)response.StatusCode}."); return; }
                    ctx.Response.Headers["X-Gateway-Route"] = "cloud";
                    ctx.Response.Headers["X-Gateway-Provider"] = provider.Id;
                    ctx.Response.Headers["X-Gateway-Cloud-Model"] = model.Id;
                    bool openAi=path=="/v1/chat/completions";
                    bool upstreamStream=response.Content.Headers.ContentType?.MediaType=="text/event-stream";
                    // The isolated adapter can receive a stream even when the real
                    // client wants buffered JSON. It alone performs final assembly.
                    bool stream=(input["stream"]?.GetValue<bool>() ?? !openAi) || relaySpeculativeStream && upstreamStream;
                    if (openAi && (upstreamStream && stream || !upstreamStream && !stream)) {
                        ctx.Response.ContentType = response.Content.Headers.ContentType?.ToString() ?? "application/json";
                        (inputTokens, outputTokens) = await CopyWithUsage(response, ctx, timeout.Token,started);
                        success = true; return;
                    }
                    JsonNode? json;
                    // Only ordinary native text can be translated and exposed early.
                    // Tool/structured output is withheld until complete validation.
                    bool relayNative=!openAi && stream && upstreamStream && input["format"] is null && input["tools"] is not JsonArray {Count:>0};
                    var relayedText=new StringBuilder();
                    if(upstreamStream) {
                        capture=new CloudStreamCapture();
                        if(relayNative) {
                            ctx.Response.ContentType="application/x-ndjson";
                            ctx.Features.Get<Microsoft.AspNetCore.Http.Features.IHttpResponseBodyFeature>()?.DisableBuffering();
                        }
                        await using var source=await response.Content.ReadAsStreamAsync(timeout.Token);
                        var bytes=new byte[16384]; int read;
                        while((read=await source.ReadAsync(bytes.AsMemory(),timeout.Token))!=0) {
                            observation?.FirstByte(); capture.Feed(bytes.AsSpan(0,read));
                            var text=capture.TakeText();
                            if(relayNative) {
                                if(capture.HasCalls) throw new IOException("Unexpected tool call in plain cloud stream.");
                                if(text.Length>0) {
                                    relayedText.Append(text);
                                    await WriteNativeFrame(ctx,NativeTextFrame(path,alias,text),true,timeout.Token);
                                }
                            }
                        }
                        json=capture.Complete();
                        (inputTokens,outputTokens)=UsageLedger.ReadUsage(json);
                        observation?.ObserveCloudStream(capture,started);
                    } else {
                        using var bounded=new BoundedResponseBuffer(NativeChatCandidate.MaxBytes);
                        await response.Content.CopyToAsync(bounded,timeout.Token);
                        json=JsonNode.Parse(bounded.ToArray());
                    }
                    (inputTokens, outputTokens) = UsageLedger.ReadUsage(json);
                    if(openAi) {
                        if(json is not JsonObject complete || OpenAiChatCandidate.Parse(Encoding.UTF8.GetBytes(complete.ToJsonString()),false) is not {} candidate || !candidate.ValidFor(input)) throw new IOException("Invalid assembled cloud response.");
                        observation?.ObserveAnswer(candidate.Assistant);
                        if(stream) {
                            if(!CanAggregateOpenAi(input)) throw new IOException("Cannot translate non-streaming advanced completion to SSE.");
                            var wire=OpenAiChatCandidate.AsStreamingResponse(complete,input["stream_options"]?["include_usage"]?.GetValue<bool>()==true);
                            ctx.Response.ContentType="text/event-stream";
                            await ctx.Response.WriteAsync(wire,timeout.Token); await ctx.Response.Body.FlushAsync(timeout.Token);
                        } else {
                            ctx.Response.ContentType="application/json";
                            await ctx.Response.WriteAsync(complete.ToJsonString(),timeout.Token);
                        }
                        success=true; return;
                    }
                    var result = NativeResponse(path, alias, json!);
                    var assistant=path=="/api/generate"?new JsonObject{["role"]="assistant",["content"]=result["response"]?.DeepClone()}:result["message"]?.AsObject();
                    if(upstreamStream && (assistant is null || !new NativeChatCandidate(ReadOnlyMemory<byte>.Empty,assistant,false).ValidFor(input))) throw new IOException("Cloud stream failed output validation.");
                    if(!relayNative) ctx.Response.ContentType = stream ? "application/x-ndjson" : "application/json";
                    observation?.FirstByte();
                    if(assistant is not null) observation?.ObserveAnswer(assistant);
                    if(relayNative) {
                        // The terminal frame carries usage and any remaining content,
                        // never a duplicate of text already sent to the client.
                        var content=assistant?["content"]?.GetValue<string>()??"";
                        var prefix=relayedText.ToString();
                        if(!content.StartsWith(prefix,StringComparison.Ordinal)) throw new IOException("Cloud stream content mismatch.");
                        if(path=="/api/generate") result["response"]=content[prefix.Length..];
                        else result["message"]!["content"]=content[prefix.Length..];
                    }
                    await WriteNativeFrame(ctx,result,stream,timeout.Token); success = true;
                    return;
                } finally {
                    // A losing/cancelled stream can have received usage already.
                    if(capture is not null) {
                        var reported=UsageLedger.ReadUsage(new JsonObject{["usage"]=capture.Usage?.DeepClone()});
                        inputTokens??=reported.Input; outputTokens??=reported.Output;
                        observation?.ObserveCloudStream(capture,started);
                    }
                    decimal? estimated = rejected ? 0m : inputTokens is >=0 && outputTokens is >=0 && model.InputUsdPerMillion is decimal ip && model.OutputUsdPerMillion is decimal op ? (inputTokens.Value*ip+outputTokens.Value*op)/1_000_000m : null;
                    observation?.FinishDispatch(success,inputTokens,outputTokens,estimated);
                    try { usage.Finish(cfg, ticket!, model, success, rejected, inputTokens, outputTokens, Stopwatch.GetElapsedTime(started).TotalSeconds); }
                    finally { cloudRequests.TryRemove(id, out _); slot.Release(); }
                }
            }
            await Error(ctx, compatible ? 429 : 503, budgetBlocked ? "Eligible cloud models blocked by budget or unknown usage/pricing." : compatible ? "Eligible cloud providers busy or rate limited." : "No compatible cloud model; nothing sent to the cloud.");
        } catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException or JsonException or InvalidOperationException) {
            if (!ct.IsCancellationRequested && !ctx.Response.HasStarted) { ctx.Response.Clear(); await Error(ctx, 502, "Cloud inference failed."); }
            else if (ctx.Response.HasStarted) ctx.Abort();
        } finally { cloudSlots.Release(); }
    }
    // Forward exact upstream bytes; capture only a bounded transient prefix for usage accounting.
    private static async Task<(long? Input,long? Output)> CopyWithUsage(HttpResponseMessage response, HttpContext ctx, CancellationToken ct,long started)
    {
        const int cap = 4 * 1024 * 1024;
        using var sample = new MemoryStream(); bool overflow = false;
        CloudStreamCapture? capture=response.Content.Headers.ContentType?.MediaType=="text/event-stream"?new():null;
        await using var source = await response.Content.ReadAsStreamAsync(ct);
        var buffer = new byte[16384]; int read;
        while ((read = await source.ReadAsync(buffer.AsMemory(),ct)) != 0) {
            if (!overflow && sample.Length + read <= cap) sample.Write(buffer,0,read); else overflow = true;
            RequestObservation.Get(ctx)?.FirstByte();
            if(capture is not null) try {capture.Feed(buffer.AsSpan(0,read));} catch(Exception e) when(e is IOException or JsonException or InvalidOperationException or ArgumentException or FormatException or OverflowException) {capture=null;}
            await ctx.Response.Body.WriteAsync(buffer.AsMemory(0,read),ct);
            await ctx.Response.Body.FlushAsync(ct);
        }
        if(capture is not null) try {capture.Complete(); RequestObservation.Get(ctx)?.ObserveCloudStream(capture,started);} catch(Exception e) when(e is IOException or JsonException or InvalidOperationException or ArgumentException or FormatException or OverflowException) { }
        if (overflow) return (null,null);
        if(RequestObservation.Get(ctx) is {} observed && OpenAiChatCandidate.Parse(sample.ToArray(),response.Content.Headers.ContentType?.MediaType=="text/event-stream") is {} accepted) observed.ObserveAnswer(accepted.Assistant);
        try {
            if (response.Content.Headers.ContentType?.MediaType == "text/event-stream") {
                (long? Input,long? Output) result = (null,null);
                using var reader = new StringReader(Encoding.UTF8.GetString(sample.ToArray()));
                while (reader.ReadLine() is string line) {
                    if (!line.StartsWith("data:",StringComparison.Ordinal)) continue;
                    var data = line[5..].Trim(); if (data.Length == 0 || data == "[DONE]") continue;
                    var found = UsageLedger.ReadUsage(JsonNode.Parse(data));
                    if (found.Input is not null) result = found;
                }
                return result;
            }
            return UsageLedger.ReadUsage(JsonNode.Parse(sample.ToArray()));
        } catch (JsonException) { return (null,null); }
    }
    public static bool CanAggregateOpenAi(JsonObject input) {
        // Do not transform advanced provider-specific response shapes, stateful
        // requests, multimodal output or multi-choice/logprob requests.
        var fields=new HashSet<string>(StringComparer.Ordinal){"model","messages","stream","temperature","top_p","max_tokens","max_completion_tokens","stop","seed","frequency_penalty","presence_penalty","response_format","tools","tool_choice","parallel_tool_calls","reasoning_effort","n","user","stream_options"};
        return input.All(x=>fields.Contains(x.Key)) && (input["n"] is null || input["n"] is JsonValue v && v.TryGetValue<int>(out var n) && n==1) &&
            (input["stream_options"] is null || input["stream_options"] is JsonObject opts && opts.All(x=>x.Key=="include_usage" && x.Value is JsonValue b && b.TryGetValue<bool>(out _)));
    }
    private static JsonObject NativeTextFrame(string path,string alias,string text) {
        var frame=new JsonObject{["model"]=alias,["created_at"]=DateTimeOffset.UtcNow.ToString("O"),["done"]=false};
        if(path=="/api/generate") frame["response"]=text;
        else frame["message"]=new JsonObject{["role"]="assistant",["content"]=text};
        return frame;
    }
    private static async Task WriteNativeFrame(HttpContext ctx,JsonObject frame,bool stream,CancellationToken ct) {
        await ctx.Response.WriteAsync(frame.ToJsonString()+(stream?"\n":""),ct);
        if(stream) await ctx.Response.Body.FlushAsync(ct);
    }
    private static bool Compatible(JsonObject payload, CloudModel model)
    {
        if (!model.SupportsTools && (payload["tools"] is JsonArray { Count: > 0 } || payload["messages"] is JsonArray messages && messages.Any(m => m is JsonObject obj && (obj.ContainsKey("tool_calls") || obj.ContainsKey("tool_call_id"))))) return false;
        if (!model.SupportsJson && payload["response_format"] is not null) return false;
        if (!model.SupportsStreaming && payload["stream"]?.GetValue<bool>() == true) return false;
        return true;
    }
    private JsonObject CloudPayload(string path, JsonObject input, string cloudModel)
    {
        if (path == "/v1/chat/completions") {
            var direct = (JsonObject)input.DeepClone(); direct["model"] = cloudModel; return direct;
        }
        if (path != "/api/chat" && path != "/api/generate") throw new NotSupportedException();
        // Fail closed on fields whose semantics the adapter cannot preserve.
        var supported = new HashSet<string> { "model", "messages", "prompt", "system", "stream", "format", "options", "keep_alive", "tools", "think" };
        // Ollama thinking settings are backend-specific; they do not enable or disable cloud reasoning.
        if (input.Any(x => !supported.Contains(x.Key))) throw new NotSupportedException();
        var messages = new JsonArray();
        if (path == "/api/generate") {
            if (input["system"] is JsonNode system) messages.Add(new JsonObject { ["role"] = "system", ["content"] = system.DeepClone() });
            messages.Add(new JsonObject { ["role"] = "user", ["content"] = input["prompt"]?.DeepClone() ?? JsonValue.Create("") });
        } else {
            if (input["messages"] is not JsonArray source) throw new NotSupportedException();
            var calls = new Queue<(string Name, string Id)>(); int callNumber = 0;
            foreach (var node in source) {
                if (node is not JsonObject m || m.Any(x => x.Key is not ("role" or "content" or "tool_calls" or "tool_name" or "thinking"))) throw new NotSupportedException();
                var role = m["role"]?.GetValue<string>();
                if (role is not ("system" or "user" or "assistant" or "tool")) throw new NotSupportedException();
                var msg = new JsonObject { ["role"] = role, ["content"] = m["content"]?.DeepClone() ?? JsonValue.Create("") };
                if (m["tool_calls"] is JsonArray tools) {
                    var converted = new JsonArray();
                    foreach (var tool in tools) {
                        var fn = tool?["function"] ?? throw new NotSupportedException();
                        var name = fn["name"]?.GetValue<string>() ?? throw new NotSupportedException();
                        var args = fn["arguments"] ?? throw new NotSupportedException();
                        var id = $"call_gateway_{++callNumber}"; calls.Enqueue((name,id));
                        converted.Add(new JsonObject { ["id"] = id, ["type"] = "function", ["function"] = new JsonObject { ["name"] = name, ["arguments"] = args is JsonValue v && v.TryGetValue<string>(out var s) ? s : args.ToJsonString() } });
                    }
                    msg["tool_calls"] = converted;
                }
                if (role == "tool") {
                    if (!calls.TryDequeue(out var call) || (m["tool_name"] is JsonValue name && name.GetValue<string>() != call.Name)) throw new NotSupportedException();
                    msg["tool_call_id"] = call.Id;
                }
                messages.Add(msg);
            }
        }
        var payload = new JsonObject { ["model"] = cloudModel, ["messages"] = messages, ["stream"] = false };
        if (input["tools"] is JsonNode definitions) payload["tools"] = definitions.DeepClone();
        if (input["format"] is JsonObject schema) payload["response_format"] = new JsonObject { ["type"] = "json_schema", ["json_schema"] = new JsonObject { ["name"] = "gateway_response", ["schema"] = schema.DeepClone(), ["strict"] = false } };
        else if (input["format"] is JsonValue format && format.GetValue<string>() == "json") payload["response_format"] = new JsonObject { ["type"] = "json_object" };
        else if (input["format"] is not null && input["format"]?.ToString() != "") throw new NotSupportedException();
        if (input["options"] is JsonObject options) {
            foreach (var (key,value) in options) {
                if (key is "num_ctx" or "num_gpu" or "num_thread" or "num_batch") continue; // local runtime settings
                if (key is "temperature" or "top_p" or "seed" or "stop") payload[key] = value?.DeepClone();
                else if (key == "num_predict" && value?.GetValue<int>() > 0) payload["max_completion_tokens"] = value.DeepClone();
                else if (key != "num_predict") throw new NotSupportedException();
            }
        }
        return payload;
    }
    private static JsonObject NativeResponse(string path, string alias, JsonNode response)
    {
        var choice = response["choices"]?[0] ?? throw new InvalidOperationException();
        var message = choice["message"] ?? throw new InvalidOperationException();
        var content = message["content"]?.GetValue<string>() ?? "";
        var result = new JsonObject { ["model"] = alias, ["created_at"] = DateTimeOffset.UtcNow.ToString("O"), ["done"] = true, ["done_reason"] = choice["finish_reason"]?.GetValue<string>() == "length" ? "length" : "stop", ["prompt_eval_count"] = response["usage"]?["prompt_tokens"]?.DeepClone(), ["eval_count"] = response["usage"]?["completion_tokens"]?.DeepClone() };
        if (path == "/api/generate") result["response"] = content;
        else {
            var converted = new JsonObject { ["role"] = "assistant", ["content"] = content };
            if (message["tool_calls"] is JsonArray calls) {
                var tools = new JsonArray();
                foreach (var tool in calls) {
                    var fn = tool?["function"] ?? throw new InvalidOperationException();
                    var args = JsonNode.Parse(fn["arguments"]?.GetValue<string>() ?? "{}") as JsonObject ?? throw new InvalidOperationException();
                    tools.Add(new JsonObject { ["function"] = new JsonObject { ["name"] = fn["name"]?.DeepClone(), ["arguments"] = args } });
                }
                converted["tool_calls"] = tools;
            }
            result["message"] = converted;
        }
        return result;
    }
    private static Task Error(HttpContext ctx, int status, string message) { if(RequestObservation.Get(ctx) is {} observed) observed.FailureDetail=message; ctx.Response.StatusCode = status; return ctx.Response.WriteAsJsonAsync(new { error = message }, ctx.RequestAborted); }
}
