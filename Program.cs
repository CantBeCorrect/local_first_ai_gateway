using LocalFirstAiGateway.Deferred;
using LocalFirstAiGateway.Statistics;
using LocalFirstAiGateway.Pricing;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Routing;
using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Scheduling;
using LocalFirstAiGateway.Power;
using Microsoft.AspNetCore.Http.Features;

// Explicit offline recovery command: never print or overwrite plaintext credentials.
if(args.Length==3 && args[0]=="--export-rollback-settings") {
    EncryptedSettings.ExportForRollback(args[1],args[2]); return;
}
var builder = WebApplication.CreateBuilder(args);
builder.WebHost.ConfigureKestrel(o => o.Limits.MaxRequestBodySize = 64 * 1024 * 1024);
var config = builder.Configuration.GetSection("Gateway");
if (!Uri.TryCreate(config["Upstream"], UriKind.Absolute, out var upstream)
    || (upstream.Scheme != "http" && upstream.Scheme != "https")
    || string.IsNullOrEmpty(upstream.Host))
    throw new InvalidOperationException("Configure Gateway:Upstream with an absolute HTTP(S) URL.");
var macText = config["Mac"];
if (string.IsNullOrWhiteSpace(macText))
    throw new InvalidOperationException("Configure Gateway:Mac with the target computer's MAC address.");
var mac = Convert.FromHexString(macText.Replace(":", "").Replace("-", ""));
if (mac.Length != 6 || mac.All(b => b == 0)) throw new InvalidOperationException("Invalid MAC address.");
if (!IPAddress.TryParse(config["Broadcast"], out var broadcast) || broadcast.AddressFamily != AddressFamily.InterNetwork)
    throw new InvalidOperationException("Configure Gateway:Broadcast with an IPv4 broadcast address.");
var allowedNetworks = (config.GetSection("AllowedNetworks").Get<string[]>() ?? [])
    .Select(System.Net.IPNetwork.Parse).ToArray();
if (allowedNetworks.Any(network => network.BaseAddress.AddressFamily != AddressFamily.InterNetwork))
    throw new InvalidOperationException("Gateway:AllowedNetworks must contain IPv4 CIDR ranges.");
var cacheDir = config["CacheDirectory"]!;
Directory.CreateDirectory(cacheDir);
using var client = new HttpClient(new SocketsHttpHandler {
    ConnectTimeout = TimeSpan.FromSeconds(2), PooledConnectionIdleTimeout = TimeSpan.FromSeconds(15),
    AllowAutoRedirect = false, UseProxy = false, UseCookies = false
}) { Timeout = Timeout.InfiniteTimeSpan };
var store = new SettingsStore(builder.Configuration["Management:StateFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".settings.json", RuntimeSettings.FromLegacy(builder.Configuration));
var settings = store.Current.Settings;
var models = new ModelLibrary(client,upstream,Path.TrimEndingDirectorySeparator(cacheDir)+".model-jobs.json");
Task? modelWork=null;
var scheduler = new InferenceScheduler(settings.QueueLimit, TimeSpan.FromSeconds(settings.PriorityAgingSeconds));
var defaultPriority = RuntimeSettings.Priority(settings.DefaultPriority);
var admission = new object();
var operations = new Operations(windowsUpdatePath: Path.TrimEndingDirectorySeparator(cacheDir)+".windows-update-reservation");
var installedVersionFile = Path.Combine(AppContext.BaseDirectory,".release-version");
var installedVersion = File.Exists(installedVersionFile) ? File.ReadAllText(installedVersionFile).Trim() : null;
var updaterStatusPath = builder.Configuration["Management:UpdaterStatusFile"] ?? "/var/lib/local-first-ai-gateway-updater-public/status.json";
var admitted = 0;
long metadataRevalidateTicks=0;
var inferenceAdmitted = 0;
// Guarded by admission. A discarded local attempt may warm only while no
// other foreground work is admitted; the next request cancels it.
CancellationTokenSource? losingLocalWarmup = null;
var detachedWarmups=new List<Task>();
var agentToken = builder.Configuration["PowerAgent:Token"];
if (!string.IsNullOrEmpty(agentToken) && agentToken.Length < 32) throw new InvalidOperationException("Power agent token must contain at least 32 characters.");
var agentHash = string.IsNullOrEmpty(agentToken) ? null : SHA256.HashData(Encoding.UTF8.GetBytes(agentToken));

var managementToken = builder.Configuration["Management:Token"];
if (!string.IsNullOrEmpty(managementToken) && managementToken.Length < 32) throw new InvalidOperationException("Management token must contain at least 32 characters.");
var tokenHash = string.IsNullOrEmpty(managementToken) ? null : SHA256.HashData(Encoding.UTF8.GetBytes(managementToken));
var inferenceToken = builder.Configuration["Inference:Token"];
if (!string.IsNullOrEmpty(inferenceToken) && (inferenceToken.Length < 32 || inferenceToken.Any(char.IsWhiteSpace) || inferenceToken == managementToken || inferenceToken == agentToken))
    throw new InvalidOperationException("Inference token must be distinct, at least 32 characters and contain no whitespace.");
var inferenceHash = string.IsNullOrEmpty(inferenceToken) ? null : SHA256.HashData(Encoding.UTF8.GetBytes(inferenceToken));
using var wakeLock = new SemaphoreSlim(1);
var app = builder.Build();
var log = app.Logger;
var power = new PowerCoordinator(agentHash is not null, log: message => log.LogInformation("{PowerDecision}",message));
var usage = new UsageLedger(builder.Configuration["Management:UsageFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".usage.json", log);
var conversations = new ConversationTracker();
var history = new RequestHistory(builder.Configuration["Management:HistoryFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".history.sqlite3", log);
var deferred = new DeferredStore(builder.Configuration["Management:DeferredFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".deferred.json", log);
var pricing = new PriceCatalog(builder.Configuration["Management:PricingFile"] ?? Path.TrimEndingDirectorySeparator(cacheDir) + ".pricing.json",client,log);
RuntimeSettings CurrentSettings() { lock(admission) return settings; }
var pricingPoll = pricing.RunAsync(CurrentSettings,app.Lifetime.ApplicationStopping);
using var localGate = new SemaphoreSlim(1);
var pollLifetime = CancellationTokenSource.CreateLinkedTokenSource(app.Lifetime.ApplicationStopping);
var router = new HybridRouter(settings, client, upstream, localGate,
    ct => EnsureAwake(ct, null), pollLifetime.Token, log, usage, pricing, WaitForPowerTransition);
var readinessPoll = router.PollAsync();
var inference = new HashSet<string>(StringComparer.Ordinal) {
    "/api/chat", "/api/generate", "/api/embed", "/api/embeddings",
    "/v1/chat/completions", "/v1/completions", "/v1/embeddings", "/v1/responses"
};
var discovery = new HashSet<string>(StringComparer.Ordinal) {
    "/api/tags", "/api/version", "/v1/models"
};
var hop = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
    "Connection", "Keep-Alive", "Transfer-Encoding", "TE", "Trailer", "Upgrade",
    "Proxy-Authenticate", "Proxy-Authorization", "Proxy-Connection", "Server"
};

// LAN only. Do not trust X-Forwarded-For supplied by clients.
app.Use(async (ctx, next) => {
    var ip = ctx.Connection.RemoteIpAddress;
    if (ip?.IsIPv4MappedToIPv6 == true) ip = ip.MapToIPv4();
    if (ip is null || (!IPAddress.IsLoopback(ip) &&
        !(ip.AddressFamily == AddressFamily.InterNetwork && allowedNetworks.Any(network => network.Contains(ip))))) {
        ctx.Response.StatusCode = 403;
        return;
    }
    await next(ctx);
});
// A separate agent credential cannot change settings or access management endpoints.
app.Use(async (ctx, next) => {
    if (!ctx.Request.Path.StartsWithSegments("/gateway/agent")) { await next(ctx); return; }
    ctx.Response.Headers.CacheControl = "no-store";
    if (agentHash is null) { await Error(ctx, 503, "Power agent API disabled."); return; }
    var auth = ctx.Request.Headers.Authorization; var value = auth.ToString();
    if (auth.Count != 1 || !value.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase) ||
        !CryptographicOperations.FixedTimeEquals(agentHash, SHA256.HashData(Encoding.UTF8.GetBytes(value[7..])))) {
        await Error(ctx, 401, "Agent authentication required."); return;
    }
    var size = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if (size is { IsReadOnly: false }) size.MaxRequestBodySize = 4096;
    if (ctx.Request.ContentLength is >4096) { await Error(ctx, 413, "Agent report too large."); return; }
    await next(ctx);
});
// Management is opt-in. Never expose the bearer token or API keys in responses.
app.Use(async (ctx, next) => {
    if (ctx.Request.Path.StartsWithSegments("/gateway/manage")) {
        ctx.Response.Headers.CacheControl = "no-store";
        if (tokenHash is null) { await Error(ctx, 503, "Management API is disabled."); return; }
        var auth = ctx.Request.Headers.Authorization;
        var value = auth.ToString();
        if (auth.Count != 1 || !value.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase) ||
            !CryptographicOperations.FixedTimeEquals(tokenHash, SHA256.HashData(Encoding.UTF8.GetBytes(value[7..])))) {
            await Error(ctx, 401, "Management authentication required."); return;
        }
        await next(ctx); return;
    }
    if (ctx.Request.Path.StartsWithSegments("/gateway/agent")) { await next(ctx); return; }
    // Separate optional inference credential, including discovery. Never forward it upstream.
    var path = ctx.Request.Path.Value ?? "";
    if (inferenceHash is not null && (inference.Contains(path) || discovery.Contains(path) || (path is "/api/show" or "/api/ps") || path.StartsWith("/v1/models/",StringComparison.Ordinal))) {
        var auth = ctx.Request.Headers.Authorization; var value = auth.ToString();
        if (auth.Count != 1 || !value.StartsWith("Bearer ",StringComparison.OrdinalIgnoreCase) ||
            !CryptographicOperations.FixedTimeEquals(inferenceHash,SHA256.HashData(Encoding.UTF8.GetBytes(value[7..])))) {
            ctx.Response.Headers["WWW-Authenticate"] = "Bearer"; await Error(ctx,401,"Inference authentication required."); return;
        }
    }
    // Hold a logical admission lease for all proxy requests. Config commits are allowed only
    // when no work (including independent warmup) can observe partially replaced settings.
    var isWork = HttpMethods.IsPost(ctx.Request.Method) && inference.Contains(ctx.Request.Path.Value ?? "");
    bool blocked;
    lock (admission) {
        blocked = isWork && operations.Blocked;
        if (!blocked) {
            if(isWork && losingLocalWarmup is not null) {
                // Cancellation registration is owned by the earlier request until
                // it clears this reference under the same lock.
                losingLocalWarmup.Cancel(); losingLocalWarmup=null;
            }
            admitted++;
            if (isWork) { inferenceAdmitted++; power.ObserveWork(true); }
        }
    }
    var observed = CurrentSettings();
    RequestObservation? observation = null;
    if (isWork && (observed.HistoryEnabled || (observed.SpeculativeHandoverEnabled && (ctx.Request.Path=="/api/chat" || ctx.Request.Path=="/v1/chat/completions")))) {
        observation = new RequestObservation(ctx, observed.HistoryEnabled && observed.HistoryContentEnabled);
        ctx.Items[typeof(RequestObservation)] = observation;
        ctx.Response.Headers["X-Gateway-Request-Id"] = observation.Id.ToString();
    }
    bool failed = false;
    try {
        if (blocked) { await Error(ctx,503,"Gateway is draining or in maintenance mode."); return; }
        await next(ctx);
    } catch { failed = true; throw; }
    finally {
      try {
        if (observation is not null && observed.HistoryEnabled) history.Record(observation.Complete(ctx.Response.StatusCode,ctx.RequestAborted.IsCancellationRequested,failed),observed.HistoryRetentionDays,observed.HistoryMaxRows);
      } finally { observation?.MarkHistoryPersisted(); if (!blocked) lock (admission) {
        admitted--;
        if (isWork) { inferenceAdmitted--; power.ObserveWork(PowerBusy()); }
    } } }
});
app.MapGet("/gateway/manage/settings", () => { lock (admission) return Results.Json(store.Public()); });
app.MapPut("/gateway/manage/settings", async (HttpContext ctx) => {
    if (ctx.Request.ContentLength is > 1048576) return Results.Json(new { error="Settings payload too large." },statusCode:413);
    SettingsDocument? submitted;
    try {
        // Bound chunked as well as fixed-length request bodies.
        using var buffer = new MemoryStream(); var bytes = new byte[8192]; int n;
        while ((n = await ctx.Request.Body.ReadAsync(bytes.AsMemory(), ctx.RequestAborted)) != 0) {
            if (buffer.Length + n > 1048576) return Results.Json(new { error="Settings payload too large." },statusCode:413);
            buffer.Write(bytes,0,n);
        }
        submitted = JsonSerializer.Deserialize<SettingsDocument>(buffer.ToArray(),SettingsStore.Json);
    } catch (JsonException) { return Results.Json(new { error="Invalid settings JSON." },statusCode:400); }
    if (submitted is null) return Results.BadRequest(new { error="Settings document required." });
    return ApplySettings(submitted);
});
IResult ApplySettings(SettingsDocument submitted) {
    lock (admission) {
        if (submitted.Revision != store.Current.Revision) return Results.Conflict(new { error="Configuration revision changed; reload settings." });
        if (operations.DeploymentActive || operations.WindowsUpdateActive || power.Pending || admitted != 0 || router.Warming || router.CloudActive != 0 || scheduler.Snapshot().Active) return Results.Conflict(new { error="Gateway busy; retry when idle." });
        SettingsDocument updated;
        try { updated = store.Prepare(submitted); }
        catch (SettingsException ex) { return Results.BadRequest(new { error=ex.Message }); }
        var nextLifetime = CancellationTokenSource.CreateLinkedTokenSource(app.Lifetime.ApplicationStopping);
        var nextRouter = new HybridRouter(updated.Settings, client, upstream, localGate, ct => EnsureAwake(ct, null), nextLifetime.Token, log, usage, pricing, WaitForPowerTransition);
        var nextScheduler = new InferenceScheduler(updated.Settings.QueueLimit, TimeSpan.FromSeconds(updated.Settings.PriorityAgingSeconds));
        try { store.Commit(updated); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or CryptographicException) { nextLifetime.Dispose(); return Results.Json(new { error="Unable to persist configuration." },statusCode:500); }
        var oldLifetime = pollLifetime; var oldPoll = readinessPoll;
        if (!updated.Settings.PowerManagementEnabled) power.Disable();
        conversations.Clear(); // Settings changes invalidate routing affinity and prior correlation.
        if(settings.LocalModel!=updated.Settings.LocalModel) Interlocked.Exchange(ref metadataRevalidateTicks,DateTime.UtcNow.Ticks);
        power.CancelManualRestore();
        settings = updated.Settings; scheduler = nextScheduler; defaultPriority = RuntimeSettings.Priority(settings.DefaultPriority);
        router = nextRouter; pollLifetime = nextLifetime; readinessPoll = router.PollAsync();
        oldLifetime.Cancel(); _ = oldPoll.ContinueWith(_ => oldLifetime.Dispose(), TaskScheduler.Default);
        return Results.Json(store.Public());
    }
}
// Administrator-only model library. No discovery or job endpoint is exposed on the inference API.
app.MapGet("/gateway/manage/models", async (CancellationToken ct) => {
    var cfg=CurrentSettings(); ModelLibrary.Model[] local=[]; bool online=false;
    try { local=await models.Local(ct); online=true; } catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { }
    return Results.Json(new {online,local=online?local:models.CachedInventory,activeModel=cfg.LocalModel,jobs=models.Jobs,
        providers=ModelLibrary.Providers.Select(p=>new {p.Id,p.Name,keyConfigured=cfg.Providers.Any(x=>x.Endpoint==p.Endpoint && ModelLibrary.ValidKey(x.ApiKey))}),
        configured=cfg.Providers.SelectMany(p=>p.Models.Select(m=>new {provider=p.Id,providerPreset=ModelLibrary.Providers.FirstOrDefault(x=>x.Endpoint==p.Endpoint)?.Id,model=m.Model,m.Enabled,price=pricing.Quote(cfg,p,m)})),
        performance=history.ModelPerformance(),hardware=models.Hardware()});
});
app.MapPost("/gateway/manage/models/discover", async (ModelDiscoveryRequest request,CancellationToken ct) => {
    var provider=ModelLibrary.Providers.FirstOrDefault(p=>p.Id==request.Provider);
    if(provider is null) return Results.BadRequest(new {error="Unknown provider."});
    var cfg=CurrentSettings(); var key=request.ApiKey??cfg.Providers.FirstOrDefault(p=>p.Endpoint==provider.Endpoint)?.ApiKey;
    if(!ModelLibrary.ValidKey(key)) return Results.BadRequest(new {error="Provider key required."});
    try {
        var discovered=await models.Discover(provider,key!,ct);
        var target=cfg.Providers.FirstOrDefault(p=>p.Endpoint==provider.Endpoint)??new CloudProvider(provider.Id,provider.Endpoint,null,false,1,[]);
        return Results.Json(new {models=discovered.Select(m=> {
            var quote=pricing.Quote(cfg,target,new CloudModel("catalog",m.Id));
            return m with {InputPrice=m.InputPrice??quote.Input,OutputPrice=m.OutputPrice??quote.Output,PriceSource=m.PriceSource??quote.Source};
        })});
    }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { return Results.Json(new {error="Provider discovery failed."},statusCode:502); }
});
app.MapPost("/gateway/manage/models/cloud", async (ModelAddRequest request,CancellationToken ct) => {
    var provider=ModelLibrary.Providers.FirstOrDefault(p=>p.Id==request.Provider);
    if(provider is null || request.Model is not {Length:>0 and <=256} || !request.Confirm) return Results.BadRequest(new {error="Confirm provider/model selection."});
    SettingsDocument snapshot; lock(admission) snapshot=store.Current;
    var cfg=snapshot.Settings; var existing=cfg.Providers.FirstOrDefault(p=>p.Endpoint==provider.Endpoint);
    var key=request.ApiKey??existing?.ApiKey;
    if(!ModelLibrary.ValidKey(key)) return Results.BadRequest(new {error="Provider key required."});
    ModelLibrary.Model? model;
    try { model=(await models.Discover(provider,key!,ct)).FirstOrDefault(m=>m.Id==request.Model); }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { return Results.Json(new {error="Provider validation failed."},statusCode:502); }
    if(model is null) return Results.BadRequest(new {error="Model is not in provider catalog."});
    if(existing?.Models.Any(m=>m.Model==model.Id)==true) return Results.Conflict(new {error="Model already configured."});
    var id=existing?.Id??provider.Id;
    if(existing is null && cfg.Providers.Any(p=>p.Id==id)) return Results.Conflict(new {error="Provider ID already in use."});
    var mid="model-"+Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(model.Id)))[..16].ToLowerInvariant();
    // Catalog inclusion alone is not consent to spend. Enable only on explicit request.
    if(request.Enable && existing is {Enabled:false} && existing.Models.Any(m=>m.Enabled)) return Results.Conflict(new {error="Review disabled provider before enabling additional models."});
    var added=new CloudModel(mid,model.Id,request.Enable,request.SupportsTools??(model.Capabilities?.Contains("tools")==true),request.SupportsJson??(model.Capabilities?.Contains("json")==true),true);
    var target=existing is null?new CloudProvider(id,provider.Endpoint,key,request.Enable,2,[added]):existing with {ApiKey=key,Enabled=existing.Enabled||request.Enable,Models=[..existing.Models,added]};
    CloudProvider[] nextProviders=existing is null?[..cfg.Providers,target]:cfg.Providers.Select(p=>p.Id==id?target:p).ToArray();
    return ApplySettings(new SettingsDocument(snapshot.Revision,cfg with {Providers=nextProviders}));
});
app.MapPost("/gateway/manage/models/browse", async (ModelBrowseRequest request,CancellationToken ct) => {
    try { return Results.Json(new {models=await models.Browse(request.Query,request.Family,ct)}); }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException or System.Text.RegularExpressions.RegexMatchTimeoutException) { return Results.Json(new {error="Public Ollama catalog unavailable; enter exact tag."},statusCode:502); }
});
app.MapPost("/gateway/manage/models/remote-size", async (ModelDetailRequest request,CancellationToken ct) => {
    try { return Results.Json(await models.RemoteSize(request.Model,ct)); }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { return Results.Json(new ModelLibrary.Model(request.Model,Source:"unknown")); }
});
app.MapPost("/gateway/manage/models/detail", async (ModelDetailRequest request,CancellationToken ct) => {
    try { return Results.Json(await models.Detail(request.Model,ct)); }
    catch(Exception e) when(e is HttpRequestException or SettingsException or OperationCanceledException or JsonException or InvalidOperationException) { return Results.BadRequest(new {error="Model details unavailable."}); }
});
app.MapPost("/gateway/manage/models/job", (ModelJobRequest request) => {
    if(!request.Confirm || !ModelLibrary.ValidModel(request.Model) || request.Kind is not ("select" or "pull" or "benchmark" or "delete")) return Results.BadRequest(new {error="Confirm valid model operation."});
    lock(admission) {
        if(modelWork is {IsCompleted:false}) return Results.Conflict(new {error="Another model job is pending."});
        bool IsActiveModel()=>!string.IsNullOrEmpty(settings.LocalModel) && ModelLibrary.Canonical(settings.LocalModel).Equals(ModelLibrary.Canonical(request.Model),StringComparison.OrdinalIgnoreCase);
        if(request.Kind=="delete" && (IsActiveModel() || deferred.HasPendingModel(request.Model))) return Results.Conflict(new {error="Active or deferred model cannot be deleted."});
        ModelLibrary.Job job; CancellationToken token;
        try { job=models.Begin(request.Model,request.Kind,request.Scenario,app.Lifetime.ApplicationStopping,out token); }
        catch(Exception e) when(e is SettingsException or IOException or UnauthorizedAccessException) { return Results.Conflict(new {error="Unable to start model operation."}); }
        var previous=settings.LocalModel;
        modelWork=Task.Run(async()=>{
            var result=job; bool held=false;
            try {
                // Waiting jobs do not inhibit sleep or reserve the inference slot.
                while(!token.IsCancellationRequested) {
                    bool reachable=request.Wake||await Probe(token);
                    if(reachable) lock(admission) {
                        if(request.Kind=="delete" && (IsActiveModel()||deferred.HasPendingModel(request.Model))) throw new SettingsException("Model in use.");
                        if(!operations.Blocked && !power.Pending && admitted==0 && !PowerBusy() && localGate.Wait(0)) {
                            held=true; admitted++; inferenceAdmitted++; power.ObserveWork(true);
                        }
                    }
                    if(held) break;
                    await Task.Delay(TimeSpan.FromSeconds(5),token);
                }
                token.ThrowIfCancellationRequested();
                job=models.Running(job);
                if(!(request.Wake?await EnsureAwake(token,null):await Probe(token))) throw new SettingsException("Desktop unavailable.");
                if(job.Kind is "select" or "pull") await models.CheckDiskSpace(job.Model,token);
                result=await models.Execute(job,token);
                if(job.Kind=="select") {
                    var details=await models.Detail(job.Model,token);
                    if(details.Capabilities is {Length:>0} caps && !caps.Contains("completion")) throw new SettingsException("Selected model does not advertise completion capability.");
                    if(request.Benchmark) {
                        var benchmark=await models.Execute(job with {Kind="benchmark"},token);
                        result=result with {Seconds=benchmark.Seconds,TokensPerSecond=benchmark.TokensPerSecond,LoadSeconds=benchmark.LoadSeconds,PromptSeconds=benchmark.PromptSeconds,CheckPassed=benchmark.CheckPassed};
                        if(benchmark.CheckPassed==false) result=result with {State="installed_not_selected",Error="benchmark_check_failed"};
                    }
                }
            } catch(OperationCanceledException) { result=job with {State="cancelled",Error="cancelled_or_timed_out"}; }
            catch(SettingsException e) { result=job with {State="failed",Error=e.Message}; }
            catch(Exception e) { log.LogWarning("Model operation failed ({Type})",e.GetType().Name); result=job with {State="failed",Error="model_operation_failed"}; }
            finally { if(held) lock(admission) { localGate.Release(); admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy()); Interlocked.Exchange(ref metadataRevalidateTicks,DateTime.UtcNow.Ticks); } }
            try {
                if(job.Kind=="select" && result.State=="completed") {
                    bool selected=false;
                    for(int i=0;i<120 && !token.IsCancellationRequested;i++) {
                        lock(admission) {
                            if(token.IsCancellationRequested || settings.LocalModel!=previous || (previous!=job.Model && deferred.HasPendingModel(previous))) break;
                            if(!operations.Blocked && !power.Pending && admitted==0 && !PowerBusy()) {
                                var applied=ApplySettings(new SettingsDocument(store.Current.Revision,settings with {LocalModel=job.Model}));
                                selected=applied is IStatusCodeHttpResult code && (code.StatusCode??200)==200;
                                break;
                            }
                        }
                        await Task.Delay(500,app.Lifetime.ApplicationStopping);
                    }
                    if(!selected) result=result with {State="installed_not_selected",Error="activation_busy_or_settings_changed"};
                }
            } catch(Exception e) { log.LogWarning("Model activation failed ({Type})",e.GetType().Name); result=result with {State="installed_not_selected",Error="activation_failed"}; }
            finally { try { models.Finish(result); } catch(Exception e) { log.LogWarning("Model job state persistence failed ({Type})",e.GetType().Name); } }
        });
        return Results.Json(job);
    }
});
app.MapPost("/gateway/manage/models/job/{id:guid}/cancel", (Guid id) => models.Cancel(id)?Results.Json(new {cancelled=true}):Results.Conflict(new {error="Job no longer running."}));
// Waiting requests only: active local/cloud work is never interrupted by these controls.
app.MapPost("/gateway/manage/queue/{id:guid}/cancel", (Guid id) => {
    lock(admission) return scheduler.Cancel(id) ? Results.Json(new {cancelled=true}) : Results.Conflict(new {error="Request is no longer waiting."});
});
app.MapPost("/gateway/manage/queue/{id:guid}/priority/{priority}", (Guid id,string priority) => {
    if(!TryPriority(priority,out var p)) return Results.BadRequest(new {error="Invalid priority."});
    lock(admission) return scheduler.Reprioritize(id,p) ? Results.Json(new {updated=true}) : Results.Conflict(new {error="Request is no longer waiting."});
});
app.MapPost("/gateway/manage/queue/clear", () => { lock(admission) return Results.Json(new {cancelled=scheduler.ClearWaiting()}); });
app.MapPost("/gateway/manage/power/wake", (Func<HttpContext,Task<IResult>>)(async ctx => {
    if(ctx.Request.Query["confirm"]!="true") return Results.BadRequest(new {error="Confirmation required."});
    lock(admission) {
        if(!settings.WakeEnabled || operations.Blocked || power.Pending || PowerBusy() || admitted!=0) return Results.Conflict(new {error="Wake not available while busy, disabled or in maintenance.",reason=!settings.WakeEnabled ? "wake_disabled" : power.Pending ? "transition_pending" : "gateway_busy_or_maintenance"});
        power.NoteManualWake(); admitted++; inferenceAdmitted++;
    }
    try { await SendWakePacket(ctx.RequestAborted); return Results.Json(new {requested=true,action="wake",automaticRestore=false}); }
    finally { lock(admission) { admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy()); } }
}));
app.MapPost("/gateway/manage/power/restore/{action}", (string action,bool? confirm) => {
    if(confirm!=true || action is not ("sleep" or "shutdown")) return Results.BadRequest(new {error="Explicit confirmation and valid action required."});
    lock(admission) {
        if(operations.Blocked || !power.RequestRestore(settings,action,PowerBusy())) return Results.Conflict(new {error="Unsafe or unavailable restoration.", reason=power.RestoreBlockReason(settings,PowerBusy() || operations.Blocked) is "eligible" or "waiting_for_idle_or_minimum_awake" ? "requested_action_not_eligible" : power.RestoreBlockReason(settings,PowerBusy() || operations.Blocked)});
        return Results.Json(new {requested=true,action});
    }
});
app.MapPost("/gateway/manage/power/manual/{action}", (string action,bool? confirm) => {
    if(confirm!=true || action is not ("sleep" or "shutdown")) return Results.BadRequest(new {error="Explicit confirmation and valid action required."});
    lock(admission) {
        var busy=PowerBusy() || operations.Blocked;
        if(!power.RequestManual(settings,action,busy)) return Results.Conflict(new {error="Manual power unavailable.",reason=power.ManualBlockReason(settings,busy)});
        return Results.Json(new {requested=true,action});
    }
});
app.MapPost("/gateway/manage/maintenance/start", () => { lock(admission) { operations.StartMaintenance(settings.MaintenanceLeaseSeconds); return Results.Json(operations.Status(installedVersion,updaterStatusPath)); } });
app.MapPost("/gateway/manage/maintenance/stop", () => { lock(admission) { operations.StopMaintenance(); return Results.Json(operations.Status(installedVersion,updaterStatusPath)); } });
app.MapGet("/gateway/manage/deployment", () => { lock(admission) return Results.Json(operations.Status(installedVersion,updaterStatusPath)); });
app.MapPost("/gateway/manage/deployment/check", () => { lock(admission) { operations.RequestCheck(); return Results.Json(new {requested=true}); } });
app.MapPost("/gateway/manage/windows-update/check", () => { lock(admission) { if(!settings.WindowsAutomaticUpdatesEnabled) return Results.Conflict(new {error="Windows automatic updates disabled."}); operations.RequestWindowsCheck(); return Results.Json(new {requested=true}); } });
app.MapPost("/gateway/manage/deployment/poll", () => { lock(admission) return Results.Json(new {check=operations.ClaimCheck(settings)}); });
app.MapPost("/gateway/manage/deployment/prepare", () => {
    lock(admission) {
        var id=operations.BeginDeployment(settings.MaintenanceLeaseSeconds,PowerBusy() || power.Pending);
        return id is Guid lease ? Results.Json(new {leaseId=lease}) : Results.Conflict(new {error="Gateway busy or deployment already reserved."});
    }
});
app.MapPost("/gateway/manage/deployment/release/{id:guid}", (Guid id) => { lock(admission) return Results.Json(new {released=operations.EndDeployment(id)}); });
app.MapGet("/gateway/manage/history", (int? limit,int? offset,string? conversation,string? source,string? route,string? outcome) => {
    var cfg=CurrentSettings();
    if(limit is <1 or >200 || offset is <0 or >100000 || new[]{conversation,source,route,outcome}.Any(v=>v is {Length:>128})) return Results.BadRequest(new {error="Invalid history filter."});
    try { return Results.Json(history.List(limit??50,offset??0,conversation,source,route,outcome,cfg.HistoryRetentionDays,cfg.HistoryMaxRows)); }
    catch (Exception ex) when (ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException or JsonException) { return Results.Json(new {error="History unavailable."},statusCode:503); }
});
app.MapGet("/gateway/manage/history/{id:guid}/content", (Guid id) => {
    try { var cfg=CurrentSettings(); var content=history.Content(id,cfg.HistoryRetentionDays,cfg.HistoryMaxRows); return content is null ? Results.NotFound(new {error="History record not found."}) : Results.Json(content); }
    catch (Exception ex) when(ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException or JsonException) { return Results.Json(new {error="History unavailable."},statusCode:503); }
});
app.MapDelete("/gateway/manage/history/{id:guid}", (Guid id) => {
    try { return Results.Json(new {deleted=history.Delete(id)}); }
    catch (Exception ex) when(ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException) { return Results.Json(new {error="History unavailable."},statusCode:503); }
});
app.MapDelete("/gateway/manage/history", (bool? confirm) => {
    if(confirm!=true) return Results.BadRequest(new {error="Explicit confirmation required."});
    try { conversations.Clear(); return Results.Json(new {deleted=history.Delete(null)}); }
    catch (Exception ex) when(ex is Microsoft.Data.Sqlite.SqliteException or IOException or UnauthorizedAccessException) { return Results.Json(new {error="History unavailable."},statusCode:503); }
});
app.MapGet("/gateway/manage/pricing", () => Results.Json(pricing.Status(CurrentSettings())));
app.MapPost("/gateway/manage/metadata/revalidate", () => {
    lock(admission) {
        if(admitted!=0 || operations.DeploymentActive || operations.WindowsUpdateActive) return Results.Conflict(new {error="Gateway busy; retry when idle."});
        Interlocked.Exchange(ref metadataRevalidateTicks,DateTime.UtcNow.Ticks);
        return Results.Json(new {requested=true});
    }
});
app.MapPost("/gateway/manage/pricing/refresh", (Func<HttpContext,Task<IResult>>)(async ctx => {
    await pricing.RefreshAsync(CurrentSettings(),true,ctx.RequestAborted);
    return Results.Json(pricing.Status(CurrentSettings()));
}));
// Deferred payloads/results are accessible only to authenticated management clients.
app.MapGet("/gateway/manage/deferred", () => { lock(admission) return Results.Json(deferred.Status(settings)); });
app.MapPost("/gateway/manage/deferred", (Func<HttpContext,Task<IResult>>)(async ctx => {
    if (!ctx.Request.HasJsonContentType()) return Results.Json(new {error="JSON submission required."},statusCode:415);
    var size=ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if(size is { IsReadOnly:false }) size.MaxRequestBodySize=65536;
    if(ctx.Request.ContentLength is >65536) return Results.Json(new {error="Submission too large."},statusCode:413);
    DeferredSubmission? submission;
    try { submission=await ctx.Request.ReadFromJsonAsync<DeferredSubmission>(SettingsStore.Json,ctx.RequestAborted); }
    catch(JsonException) { return Results.BadRequest(new {error="Invalid submission."}); }
    catch(BadHttpRequestException ex) { return Results.Json(new {error="Invalid submission."},statusCode:ex.StatusCode); }
    if(submission is null) return Results.BadRequest(new {error="Submission required."});
    lock(admission) {
        if(operations.Blocked) return Results.Conflict(new {error="Gateway in maintenance."});
        try { return Results.Json(DeferredStore.Public(deferred.Submit(settings,submission))); }
        catch(SettingsException ex) { return Results.BadRequest(new {error=ex.Message}); }
    }
}));
app.MapGet("/gateway/manage/deferred/{id:guid}", (Guid id) => {
    lock(admission) {
        var j=deferred.Find(id);
        return j is null ? Results.NotFound(new {error="Job not found."}) : Results.Json(new {job=DeferredStore.Public(j),result=j.Result});
    }
});
app.MapPost("/gateway/manage/deferred/{id:guid}/cancel", (Guid id) => {
    lock(admission) {
        try { return deferred.Cancel(id) ? Results.Json(new {cancelled=true}) : Results.Conflict(new {error="Job no longer waiting."}); }
        catch(SettingsException ex) { return Results.Conflict(new {error=ex.Message}); }
    }
});
app.MapDelete("/gateway/manage/deferred/{id:guid}", (Guid id) => {
    lock(admission) {
        try { return deferred.Delete(id) ? Results.Json(new {deleted=true}) : Results.Conflict(new {error="Only terminal jobs can be deleted."}); }
        catch(SettingsException ex) { return Results.Conflict(new {error=ex.Message}); }
    }
});
// The agent credential grants only a narrowly scoped Windows update reservation,
// never general management access. All admissions and the reservation share one lock.
app.MapPost("/gateway/agent/update/check", (WindowsUpdateReport report) => {
    if(!Operations.ValidRelease(report.InstalledVersion) || (report.TargetVersion is not null && !Operations.ValidRelease(report.TargetVersion)) ||
       report.State is not ("checking" or "up_to_date" or "disabled" or "downloading" or "deferred" or "installing" or "installed" or "failed" or "recovery_required" or "signature_failed" or "updater_refresh_failed"))
        return Results.BadRequest(new {error="Invalid Windows update report."});
    lock(admission) {
        operations.ReportWindowsUpdate(report.InstalledVersion,report.TargetVersion,report.State,report.VerifiedVersion,report.CertificateFingerprint,report.CertificateExpiry,report.RuntimeVersion,report.FailureStage);
        return Results.Json(new {enabled=settings.WindowsAutomaticUpdatesEnabled, gatewayVersion=installedVersion, localModel=settings.LocalModel, reservationActive=operations.WindowsUpdateActive});
    }
});
app.MapPost("/gateway/agent/update/prepare", (WindowsUpdateRequest request) => {
    if(request.Id==Guid.Empty || !Operations.ValidRelease(request.TargetVersion)) return Results.BadRequest(new {error="Invalid update request."});
    lock(admission) {
        if(operations.WindowsLease==request.Id) return Results.Json(new {reserved=true,localModel=settings.LocalModel});
        if(!settings.WindowsAutomaticUpdatesEnabled || request.TargetVersion!=installedVersion || string.IsNullOrWhiteSpace(settings.LocalModel) ||
           !operations.BeginWindowsUpdate(request.Id,PowerBusy() || power.Pending || admitted!=0))
            return Results.Conflict(new {error="Windows update disabled, gateway version changed or gateway busy."});
        return Results.Json(new {reserved=true,localModel=settings.LocalModel});
    }
});
app.MapPost("/gateway/agent/update/release/{id:guid}", (Guid id) => {
    lock(admission) return Results.Json(new {released=operations.EndWindowsUpdate(id), reservationActive=operations.WindowsUpdateActive});
});
app.MapGet("/gateway/manage/windows-update", () => { lock(admission) return Results.Json(new {reservationId=operations.WindowsLease}); });
app.MapPost("/gateway/manage/windows-update/release/{id:guid}", (Guid id) => { lock(admission) return Results.Json(new {released=operations.EndWindowsUpdate(id)}); });
app.MapPost("/gateway/agent/hardware", (AgentHardware sample) => models.ReportHardware(sample)?Results.Json(new {received=true}):Results.BadRequest(new {error="Invalid hardware sample."}));
app.MapPost("/gateway/agent/heartbeat",
    (Func<HttpContext, Task<IResult>>)(ctx => AgentEndpoint(ctx, false)));

app.MapPost("/gateway/agent/restore",
    (Func<HttpContext, Task<IResult>>)(ctx => AgentEndpoint(ctx, true)));
app.MapGet("/", () => Results.Text("Ollama is running"));
app.MapGet("/health", () => Results.Json(new { status = "ok", service = "local-first-ai-gateway" }));
app.MapGet("/gateway/status", async (CancellationToken ct) => {
    var reachable = await Probe(ct);
    await models.RefreshInventory(reachable,ct);
    var snapshot = scheduler.Snapshot();
    object powerStatus, deploymentStatus, deferredStatus; bool powerPending, workActive; RuntimeSettings observed;
    lock (admission) { observed=settings; powerStatus = power.Status(settings,PowerBusy() || operations.Blocked,operations.DelayForWindowsUpdate(settings,installedVersion)); powerPending = power.Pending; workActive=PowerBusy(); deploymentStatus=operations.Status(installedVersion,updaterStatusPath); deferredStatus=deferred.Status(settings); }
    return Results.Json(new { ollamaReachable = reachable, queue = snapshot.Queue,
        active = workActive || powerPending,
        localModelReady = router.Ready, warmupStage = router.WarmupStage,
        cloudActive = router.CloudActive, cloudEnabled = router.CloudEnabled, inferenceAuthRequired = inferenceHash is not null, power = powerStatus, usage = usage.Snapshot(observed), pricing=pricing.Status(observed), deployment=deploymentStatus, deferred=deferredStatus, modelHealth=models.Health(observed.LocalModel) });
});
// Metadata only; do not expose prompts, model request bodies or client addresses.
app.MapGet("/gateway/queue", (HttpContext ctx) => {
    ctx.Response.Headers.CacheControl = "no-store";
    lock (admission) {
        var snap = scheduler.Snapshot();
        // Match the deployment/power admission guard: the scheduler may release its
        // lease before request-history persistence and detached cleanup finish.
        return Results.Json(new { snap.Queue, active = PowerBusy() || power.Pending || models.Jobs.FirstOrDefault()?.State=="running",
            snap.QueueLimit, snap.ActiveRequest, snap.Waiting, cloudActive = router.CloudActive,
            cloudRequests = router.CloudRequests, localModelReady = router.Ready, warmupStage = router.WarmupStage });
    }
});
app.MapGet("/gateway/statistics", () => Results.Json(usage.Snapshot(settings)));
app.MapGet("/gateway/profiles", () => Results.Json(router.Profiles.Select(p => new {
    model = p.Key, profile = p.Value.Name, priority = p.Value.Priority.ToString().ToLowerInvariant(),
    localWaitSeconds = p.Value.LocalWaitSeconds, allowCloud = p.Value.AllowCloud,
    cloudEnabled = router.CloudEnabled, localModel = router.LocalModel
})));
app.MapFallback("{**path}", async ctx => {
    var path = ctx.Request.Path.Value ?? "";
    var method = ctx.Request.Method;
    var ct = ctx.RequestAborted;
    var isInference = HttpMethods.IsPost(method) && inference.Contains(path);
    var isShow = HttpMethods.IsPost(method) && path == "/api/show";
    var isDiscovery = isShow || (HttpMethods.IsGet(method) && (discovery.Contains(path) || path.StartsWith("/v1/models/", StringComparison.Ordinal)));
    var isPs = HttpMethods.IsGet(method) && path == "/api/ps";
    // A logical alias is configured, not downloadable. Advertise it even with no local inventory.
    if (HttpMethods.IsGet(method) && path.StartsWith("/v1/models/",StringComparison.Ordinal) && router.Resolve(path[11..]) is not null) {
        await ctx.Response.WriteAsJsonAsync(new {id=path[11..],@object="model",owned_by="local-first-ai-gateway",created=0},ct); return;
    }
    if (!isInference && !isDiscovery && !isPs) { await Error(ctx, 404, "Endpoint not enabled by gateway."); return; }
    if (isInference && !settings.InferenceEnabled) { await Error(ctx, 503, "Inference is disabled by the administrator."); return; }
    // Never wake the desktop for cached metadata or /api/ps polling.
    try {
        byte[]? body = null;
        string? metadataAlias = null;
        if (isShow) {
            using var ms = new MemoryStream();
            var buf = new byte[4096];
            int n;
            while ((n = await ctx.Request.Body.ReadAsync(buf.AsMemory(), ct)) != 0) {
                if (ms.Length + n > 65536) { await Error(ctx, 413, "Model metadata request too large."); return; }
                await ms.WriteAsync(buf.AsMemory(0, n), ct);
            }
            body = ms.ToArray();
            if (router.Enabled && !ctx.Request.Headers.ContainsKey("Content-Encoding")) {
                try {
                    var metadata = JsonNode.Parse(body) as JsonObject;
                    if (metadata is not null) {
                        var field = metadata.ContainsKey("model") ? "model" : "name";
                        var model = metadata[field]?.GetValue<string>();
                        if (router.Resolve(model) is not null) {
                            metadataAlias = model; metadata[field] = router.LocalModel;
                        }
                        // HA/Ollama clients vary in property order, legacy name vs model,
                        // and whether verbose=false is explicit. Share cache entries for
                        // equivalent modern show requests, not for unknown parameters.
                        if (!string.IsNullOrWhiteSpace(model) &&
                            !(metadata.ContainsKey("model") && metadata.ContainsKey("name")) &&
                            metadata.All(p => p.Key is "model" or "name" or "verbose") &&
                            (!metadata.ContainsKey("verbose") || metadata["verbose"] is JsonValue verbose && verbose.TryGetValue<bool>(out _))) {
                            var canonical = new JsonObject { ["model"] = metadataAlias is null ? model : router.LocalModel };
                            if (metadata["verbose"]?.GetValue<bool>() == true) canonical["verbose"] = true;
                            body = JsonSerializer.SerializeToUtf8Bytes(canonical);
                        } else if (metadataAlias is not null) {
                            body = JsonSerializer.SerializeToUtf8Bytes(metadata);
                        }
                    }
                } catch (Exception ex) when (ex is JsonException or InvalidOperationException) {
                    await Error(ctx, 400, "Invalid model metadata request."); return;
                }
            }
        }
        if (isDiscovery) {
            var key = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(method + " " + path + ctx.Request.QueryString + " " + Convert.ToHexString(SHA256.HashData(body ?? Array.Empty<byte>())))));
            var file = Path.Combine(cacheDir, key + ".json");
            if (File.Exists(file) && File.GetLastWriteTimeUtc(file).Ticks >= Interlocked.Read(ref metadataRevalidateTicks) && DateTime.UtcNow - File.GetLastWriteTimeUtc(file) < TimeSpan.FromSeconds(settings.MetadataCacheSeconds)) {
                await Cached(ctx, file, "HIT", ct, path, metadataAlias); return;
            }
            using var fast = CancellationTokenSource.CreateLinkedTokenSource(ct);
            fast.CancelAfter(TimeSpan.FromSeconds(settings.MetadataTimeoutSeconds));
            HttpResponseMessage? response = null;
            byte[]? payload = null;
            try {
                using var req = MakeRequest(ctx, body);
                response = await client.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, fast.Token);
                payload = await response.Content.ReadAsByteArrayAsync(fast.Token);
            } catch (Exception ex) when (!ct.IsCancellationRequested && (ex is HttpRequestException or OperationCanceledException or IOException)) {
                response?.Dispose(); response = null;
            }
            if (response is not null) {
                using (response) {
                    if (response.IsSuccessStatusCode && payload!.Length <= 4 * 1024 * 1024) {
                        try {
                            var temp = file + "." + Guid.NewGuid().ToString("N") + ".tmp";
                            try { await File.WriteAllBytesAsync(temp, payload!, ct); File.Move(temp, file, true); }
                            finally { File.Delete(temp); }
                        } catch (IOException ex) { log.LogWarning(ex, "Metadata cache write failed"); }
                    }
                    if (!response.IsSuccessStatusCode && await AliasInventoryFallback(ctx,path,ct)) return;
                    ctx.Response.StatusCode = (int)response.StatusCode;
                    ctx.Response.ContentType = response.Content.Headers.ContentType?.ToString() ?? "application/json";
                    ctx.Response.Headers["X-Gateway-Cache"] = "MISS";
                    await ctx.Response.Body.WriteAsync(response.IsSuccessStatusCode ? DecorateMetadata(payload!, path, metadataAlias) : payload!, ct);
                }
                return;
            }
            if (File.Exists(file)) { await Cached(ctx, file, "STALE", ct, path, metadataAlias); return; }
            if (await AliasInventoryFallback(ctx,path,ct)) return;
            await Error(ctx, 503, "Desktop unavailable and metadata not cached. Wake the desktop once to populate the cache.");
            return;
        }
        if (isPs) {
            using var fast = CancellationTokenSource.CreateLinkedTokenSource(ct);
            fast.CancelAfter(TimeSpan.FromSeconds(settings.MetadataTimeoutSeconds));
            await Forward(ctx, null, fast.Token); return;
        }
        var priority = defaultPriority;
        if (ctx.Request.Headers.TryGetValue("X-Gateway-Priority", out var requestedPriority)
            && (requestedPriority.Count != 1 || !TryPriority(requestedPriority.ToString(), out priority))) {
            await Error(ctx, 400, "X-Gateway-Priority must be background, normal or interactive."); return;
        }
        RoutingProfile? profile = null;
        JsonObject? input = null;
        string? alias = null;
        if (router.Enabled) {
            // Buffer only when routing aliases are configured. Never infer cloud consent from priority or body contents.
            if (ctx.Request.Headers.ContainsKey("Content-Encoding")) { await Error(ctx, 415, "Compressed inference bodies are not supported with routing aliases enabled."); return; }
            try {
                using var ms = new MemoryStream();
                await ctx.Request.Body.CopyToAsync(ms, ct);
                body = ms.ToArray();
                input = JsonNode.Parse(body) as JsonObject;
                alias = input?["model"]?.GetValue<string>();
                profile = router.Resolve(alias);
            } catch (Exception ex) when (ex is JsonException or InvalidOperationException) {
                await Error(ctx, 400, "Invalid inference JSON."); return;
            }
        }
        if (ctx.Request.Headers.TryGetValue("X-Gateway-Privacy", out var privacy)) {
            if (privacy.Count != 1 || privacy.ToString() != "local-only") { await Error(ctx, 400, "X-Gateway-Privacy only accepts local-only."); return; }
            if (profile is not null) profile = profile with { AllowCloud = false };
        }
        var observation = RequestObservation.Get(ctx);
        if (!ctx.Request.Headers.ContainsKey("X-Gateway-Priority") && profile is not null) priority=profile.Priority;
        if (observation is not null) {
            observation.RequestedModel=alias is {Length:>0 and <=256} && !alias.Any(char.IsControl) ? alias : null;
            observation.Profile=profile?.Name ?? "local"; observation.Priority=priority.ToString().ToLowerInvariant(); observation.CloudAllowed=profile?.AllowCloud ?? false;
            if(input is not null) observation.ObserveInput(input);
            if(input is not null && (settings.HistoryInferConversations || settings.SpeculativeHandoverEnabled && settings.ConversationAffinityEnabled))
                observation.Correlate(conversations,input,$"{ctx.Connection.RemoteIpAddress}|{observation.Source}|{alias}",
                    settings.SpeculativeHandoverEnabled && settings.ConversationAffinityEnabled && profile?.AllowCloud==true,
                    settings.ConversationAffinityMinutes,settings.HistoryInferConversations);
        }
        if (profile is null) {
            var queueStart=System.Diagnostics.Stopwatch.GetTimestamp();
            InferenceScheduler.Lease? acquired;
            try { acquired=await scheduler.AcquireAsync(path, priority, ct, id:observation?.Id); }
            finally { if(observation is not null) observation.QueueWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(queueStart).TotalSeconds; }
            using var lease=acquired;
            if (lease is null) { await Error(ctx, 429, "Inference queue is full."); return; }
            ctx.Response.Headers["X-Gateway-Request-Id"] = lease.Id.ToString();
            ctx.Response.Headers["X-Gateway-Route"] = "local";
            await localGate.WaitAsync(ct);
            try {
                var wakeStart=System.Diagnostics.Stopwatch.GetTimestamp();
                bool awake;
                try { awake=await EnsureAwake(ct,lease); } finally { if(observation is not null) observation.UpstreamWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(wakeStart).TotalSeconds; }
                if (!awake) { await Error(ctx, 503, "Ollama did not become available within the wake timeout."); return; }
                lease.SetStage("forwarding");
                await ForwardLocal(ctx, body, ct);
            } finally { localGate.Release(); }
            return;
        }
        if (path is not ("/api/chat" or "/api/generate" or "/v1/chat/completions")) {
            await Error(ctx, 400, "Routing aliases currently support chat and generation endpoints only."); return;
        }
        // Priority may be overridden, never the captured cloud permission.
        if (!ctx.Request.Headers.ContainsKey("X-Gateway-Priority")) priority = profile.Priority;
        var id = observation?.Id ?? Guid.NewGuid();
        ctx.Response.Headers["X-Gateway-Request-Id"] = id.ToString();
        var local = (JsonObject)input!.DeepClone(); local["model"] = router.LocalModel;
        var localBody = JsonSerializer.SerializeToUtf8Bytes(local);
        var reason = "local_wait_timeout";
        // A shared warm-up is deliberately independent of the client and the scheduler lease.
        bool powerTransition; lock (admission) powerTransition = power.Pending;
        // An established conversation gets one bounded live recheck if the cached
        // readiness observation is stale. Never wake merely because a request is slow.
        if(observation?.LocalAffinity==true && !router.Ready && !router.ConfirmedUnavailable && !powerTransition)
            await router.RefreshReadiness(ct);
        // Local-only callers should actively validate a recently failed probe before
        // forwarding, rather than relying solely on the foreground hysteresis window.
        var warm = router.StartWarmup(powerTransition || ((!profile.AllowCloud || !router.CloudEnabled) && router.ReadinessUncertain),observation);
        // Only cloud-consenting native chat foreground profiles participate. Deferred,
        // private, raw model and background routing retain their original admission rules.
        if (settings.SpeculativeHandoverEnabled && profile.AllowCloud && router.CloudEnabled &&
            (profile.Name is "instant" or "balanced") && CanSpeculateChat(path,input!) && router.Ready && !powerTransition) {
            await SpeculateChat(ctx,input!,localBody,alias!,profile,priority,id,observation,ct);
            return;
        }
        using (var budget = CancellationTokenSource.CreateLinkedTokenSource(ct)) {
            bool held = false;
            InferenceScheduler.Lease? lease = null;
            bool forward = false;
            long? queueStart=null, readyStart=null;
            void EndQueue() { if(queueStart is long t && observation is not null) observation.QueueWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(t).TotalSeconds; queueStart=null; }
            void EndReady() { if(readyStart is long t && observation is not null) observation.LocalReadyWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(t).TotalSeconds; readyStart=null; }
            try {
                if (profile.LocalWaitSeconds == 0) {
                    if (powerTransition) reason = "power_transition";
                    else if (!router.Ready) reason = "model_not_ready";
                    else {
                        queueStart=System.Diagnostics.Stopwatch.GetTimestamp();
                        var pending = scheduler.AcquireAsync(path, priority, budget.Token, profile.Name, profile.AllowCloud, profile.LocalWaitSeconds, id);
                        if (!pending.IsCompleted) budget.Cancel();
                        lease = await pending; EndQueue();
                        if (lease is not null && await localGate.WaitAsync(0, ct)) {
                            held = true; forward = router.Ready;
                        }
                        if (!forward) reason = "local_busy";
                    }
                } else {
                    budget.CancelAfter(TimeSpan.FromSeconds(profile.LocalWaitSeconds));
                    queueStart=System.Diagnostics.Stopwatch.GetTimestamp();
                    lease = await scheduler.AcquireAsync(path, priority, budget.Token, profile.Name, profile.AllowCloud, profile.LocalWaitSeconds, id); EndQueue();
                    if (lease is null) reason = "queue_full";
                    else {
                        lease.SetStage("waiting_for_model"); readyStart=System.Diagnostics.Stopwatch.GetTimestamp();
                        // Warm-up never acquires the scheduler lease, so this cannot deadlock.
                        while (await warm.WaitAsync(budget.Token)) {
                            await localGate.WaitAsync(budget.Token); held = true;
                            if (router.Ready) { forward = true; break; }
                            localGate.Release(); held = false;
                            warm = router.StartWarmup(observer:observation);
                            await Task.Delay(50, budget.Token);
                        }
                        if (!forward) reason = "warmup_failed";
                    }
                }
            } catch (OperationCanceledException) when (!ct.IsCancellationRequested) { reason = profile.LocalWaitSeconds == 0 ? "local_busy" : "local_wait_timeout"; }
            catch { if (held) localGate.Release(); lease?.Dispose(); throw; }
            finally { EndQueue(); EndReady(); }
            try {
                if (forward) {
                    ct.ThrowIfCancellationRequested();
                    lease!.SetStage("forwarding");
                    ctx.Response.Headers["X-Gateway-Route"] = "local";
                    // Do not replay an inference POST in the cloud after dispatch (even on failure).
                    await ForwardLocal(ctx, localBody, ct);
                    return;
                }
            } finally { if (held) localGate.Release(); lease?.Dispose(); }
        }
        ct.ThrowIfCancellationRequested();
        if (observation is not null) {
            observation.Reason=reason;
            if(observation.LocalAffinity) {
                bool keep=settings.RetainAffinityOnCloudWin && !router.ConfirmedUnavailable && !powerTransition;
                observation.AffinityAfter=keep; observation.AffinityFailuresAfter=keep?observation.LocalAffinityFailures:0;
                observation.AffinityDecision=powerTransition?"power_transition":router.ConfirmedUnloaded?"model_unloaded":router.ConfirmedUnavailable?"readiness_failures":keep?"retained_after_cloud_win":"retention_disabled";
            }
        }
        await router.CloudAsync(ctx, input!, alias!, profile, id, reason, ct);
        if(observation?.LocalAffinity==true) observation.Handover=new HandoverMetrics("local_affinity",null,observation.ExecutionSeconds,settings.CloudPenaltyPercent,true,
            observation.AffinityAfter==true && observation.DispatchSucceeded==true,false,observation.Attempts>0,observation.EstimatedApiCostUsd,
            observation.DispatchSucceeded==true?"valid":"invalid_or_failed",FallbackTrigger:reason,AffinityDecision:observation.AffinityDecision,ConsecutiveLocalFailures:observation.AffinityFailuresAfter);
    } catch (QueueCancelledException) {
        // Explicit cancellation is never interpreted as a cloud-eligible timeout.
        if (!ct.IsCancellationRequested && !ctx.Response.HasStarted) await Error(ctx,409,"Request cancelled by gateway administrator.");
    } catch (OperationCanceledException) when (ct.IsCancellationRequested) {
        // Client disconnected. Disposing upstream response/request cancels proxy work.
    } catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException or SocketException) {
        log.LogWarning(ex, "Upstream request failed for {Path}", path);
        if (!ctx.Response.HasStarted) { ctx.Response.Clear(); await Error(ctx, 502, "Ollama upstream unavailable."); }
        else ctx.Abort();
    }
});
var deferredPoll=DeferredLoopAsync(app.Lifetime.ApplicationStopping);
var historyPoll=HistoryLoopAsync(app.Lifetime.ApplicationStopping);
await app.RunAsync();
Task[] remainingWarmups; lock(admission) remainingWarmups=detachedWarmups.ToArray();
await Task.WhenAll(remainingWarmups);
if(modelWork is not null) await modelWork;
await deferredPoll;
await historyPoll;
await readinessPoll;
await pricingPoll;
pollLifetime.Dispose();

async Task HistoryLoopAsync(CancellationToken stopping) {
    try { while(!stopping.IsCancellationRequested) {
        var cfg=CurrentSettings(); history.Sweep(cfg.HistoryRetentionDays,cfg.HistoryMaxRows);
        await Task.Delay(TimeSpan.FromMinutes(15),stopping);
    } } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
}
// All calls to PowerBusy are made under the admission lock, including the final power authorization.
bool PowerBusy() => inferenceAdmitted != 0 || router.Warming || router.CloudActive != 0 || scheduler.Snapshot().Active;
// Deferred jobs never use cloud adapters. Reserve the same scheduler/local slot and admission lease
// atomically, only between foreground requests. No preemption of an already-dispatched inference.
async Task DeferredLoopAsync(CancellationToken stopping) {
    try {
        while (!stopping.IsCancellationRequested) {
            await Task.Delay(TimeSpan.FromSeconds(CurrentSettings().DeferredPollSeconds),stopping);
            DeferredJob? job=null; InferenceScheduler.Lease? lease=null; RuntimeSettings? cfg=null;
            lock(admission) {
                try {
                    deferred.Sweep(settings);
                    if(!deferred.Healthy || !settings.DeferredEnabled || !settings.InferenceEnabled || operations.Blocked || power.Pending || PowerBusy()) continue;
                    var candidate=deferred.Candidate();
                    if(candidate is null) continue;
                    if(candidate.Model!=settings.LocalModel) { deferred.Finish(candidate,"failed",null,"local_model_changed"); continue; }
                    if(!router.Ready) {
                        if(settings.DeferredWakeAtDeadline && settings.WakeEnabled && candidate.ExpiresAt>candidate.Deadline && DateTimeOffset.UtcNow>=candidate.Deadline)
                            _=router.StartWarmup();
                        continue;
                    }
                    if(!localGate.Wait(0)) continue;
                    try {
                        job=deferred.Start(candidate);
                        // PowerBusy was false and admission is locked: the scheduler is empty.
                        lease=scheduler.AcquireAsync("/api/generate",InferencePriority.Background,CancellationToken.None,"deferred",false,null,job.Id).GetAwaiter().GetResult()
                            ?? throw new InvalidOperationException("Unable to reserve deferred inference slot.");
                        cfg=settings; admitted++; inferenceAdmitted++; power.ObserveWork(true);
                    } catch { lease?.Dispose(); localGate.Release(); throw; }
                } catch(SettingsException) { continue; } // Store marks itself unhealthy and stops execution.
            }
            if(job is null || lease is null || cfg is null) continue;
            string state="failed", error="local_inference_failed"; string? result=null;
            var started=System.Diagnostics.Stopwatch.GetTimestamp(); bool dispatched=false;
            long? inputTokens=null, outputTokens=null; double? reportedLoad=null; int? responseStatus=null;
            var startedAt=DateTimeOffset.UtcNow;
            try {
                lease.SetStage("forwarding");
                using var timeout=CancellationTokenSource.CreateLinkedTokenSource(stopping);
                timeout.CancelAfter(TimeSpan.FromSeconds(cfg.DeferredExecutionTimeoutSeconds));
                var ct=timeout.Token;
                using var req=new HttpRequestMessage(HttpMethod.Post,new Uri(upstream,"api/generate")) {
                    Content=new StringContent(JsonSerializer.Serialize(new { model=job.Model, prompt=job.Prompt, system=job.System ?? "", stream=false, keep_alive=$"{cfg.KeepAliveSeconds}s", options=new {num_predict=cfg.DeferredMaxOutputTokens} }),Encoding.UTF8,"application/json")
                };
                dispatched=true;
                using var response=await client.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct); responseStatus=(int)response.StatusCode;
                if(response.IsSuccessStatusCode) {
                    using var buffer=new MemoryStream(); await using var stream=await response.Content.ReadAsStreamAsync(ct);
                    var bytes=new byte[8192]; int n;
                    while((n=await stream.ReadAsync(bytes.AsMemory(),ct))!=0) {
                        if(buffer.Length+n>DeferredStore.MaxResultBytes) throw new IOException("Deferred response too large.");
                        buffer.Write(bytes,0,n);
                    }
                    var doc=JsonNode.Parse(buffer.ToArray());
                    if(doc?["prompt_eval_count"] is JsonValue promptCount && promptCount.TryGetValue<long>(out var input) && input>=0) inputTokens=input;
                    if(doc?["eval_count"] is JsonValue evalCount && evalCount.TryGetValue<long>(out var output) && output>=0) outputTokens=output;
                    if(doc?["load_duration"] is JsonValue loadDuration && loadDuration.TryGetValue<long>(out var load) && load>=0) reportedLoad=load/1e9;
                    if(doc?["done"]?.GetValue<bool>()==true && doc["response"] is JsonValue text && text.TryGetValue<string>(out var answer) && answer is not null && Encoding.UTF8.GetByteCount(answer)<=65536) {
                        result=answer; state="completed"; error="";
                    } else error="invalid_local_response";
                }
            } catch(OperationCanceledException) { error=stopping.IsCancellationRequested ? "restart" : "execution_timeout"; if(stopping.IsCancellationRequested) state="interrupted"; }
              catch(Exception ex) when(ex is HttpRequestException or IOException or JsonException or InvalidOperationException) { log.LogWarning("Deferred inference failed ({Type})",ex.GetType().Name); }
            finally {
                try {
                    var duration=System.Diagnostics.Stopwatch.GetElapsedTime(started).TotalSeconds;
                    if(dispatched) usage.Local(cfg,state=="completed",duration);
                    if(cfg.HistoryEnabled) {
                        var finishedAt=DateTimeOffset.UtcNow;
                        history.Record(new HistoryRow(job.Id,job.CreatedAt,startedAt,finishedAt,"/api/generate",null,"deferred",job.Model,"deferred","background",false,
                            dispatched?"local":null,null,dispatched?job.Model:null,error.Length==0?"deferred_execution":error,
                            Math.Max(0,(startedAt-job.CreatedAt).TotalSeconds),duration,Math.Max(0,(finishedAt-job.CreatedAt).TotalSeconds),inputTokens,outputTokens,
                            dispatched?0m:null,dispatched?1:0,responseStatus??0,state,ReportedLoadSeconds:reportedLoad),cfg.HistoryRetentionDays,cfg.HistoryMaxRows);
                    }
                }
                finally {
                    lock(admission) {
                        try { deferred.Finish(job,state,result,error.Length==0?null:error); } catch(SettingsException) { }
                        finally { lease.Dispose(); localGate.Release(); admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy()); }
                    }
                }
            }
        }
    } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
}
async Task WaitForPowerTransition(CancellationToken ct) {
    while (true) {
        double seconds; lock (admission) seconds = power.PendingSeconds;
        if (seconds <= 0) return;
        await Task.Delay(TimeSpan.FromMilliseconds(Math.Max(10, seconds*1000)), ct);
    }
}
async Task<IResult> AgentEndpoint(HttpContext ctx, bool authorize) {
    if (!ctx.Request.HasJsonContentType()) return Results.Json(new { error="JSON report required." },statusCode:415);
    AgentReport? report;
    try { report = await ctx.Request.ReadFromJsonAsync<AgentReport>(cancellationToken:ctx.RequestAborted); }
    catch (JsonException) { return Results.BadRequest(new { error="Invalid agent report." }); }
    catch (BadHttpRequestException ex) { return Results.Json(new { error="Invalid agent report." },statusCode:ex.StatusCode); }
    if (report is null) return Results.BadRequest(new { error="Agent report required." });
    lock (admission) {
        try {
            if(!PowerCoordinator.SupportsProtocol(report.ProtocolVersion)) {
                power.ObserveIncompatibleProtocol(report.ProtocolVersion,report.TransitionId);
                operations.ObserveProtocol(false);
                return Results.BadRequest(new {error="Unsupported agent protocol; power commands disabled.",minimumProtocol=1,maximumProtocol=2});
            }
            if (authorize) return Results.Json(new { action=power.Authorize(settings, report, PowerBusy() || operations.Blocked,operations.DelayForWindowsUpdate(settings,installedVersion)) });
            var directive=power.Heartbeat(settings, report, PowerBusy() || operations.Blocked,operations.DelayForWindowsUpdate(settings,installedVersion));
            operations.ObserveProtocol(true);
            var notify=operations.ShouldNotifyWindows(settings,installedVersion,report.AgentVersion,directive.RestoreAction=="none");
            // Do not delay or cancel already authorized power operations for a mere check.
            return Results.Json(directive with { CheckForUpdate=notify && directive.RestoreAction=="none" });
        } catch (SettingsException ex) { return Results.BadRequest(new { error=ex.Message }); }
    }
}
async Task<bool> Probe(CancellationToken ct) {
    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
    timeout.CancelAfter(TimeSpan.FromSeconds(settings.ProbeTimeoutSeconds));
    try {
        using var response = await client.GetAsync(new Uri(upstream, "api/version"), HttpCompletionOption.ResponseHeadersRead, timeout.Token);
        return response.IsSuccessStatusCode;
    } catch (Exception ex) when (!ct.IsCancellationRequested && (ex is HttpRequestException or OperationCanceledException or IOException)) { return false; }
}
async Task SendWakePacket(CancellationToken ct) {
    var packet=new byte[102]; Array.Fill(packet,(byte)0xff,0,6);
    for(int i=0;i<16;i++) Buffer.BlockCopy(mac,0,packet,6+i*6,6);
    using var udp=new UdpClient(AddressFamily.InterNetwork){EnableBroadcast=true};
    await udp.SendAsync(packet.AsMemory(),new IPEndPoint(broadcast,9),ct);
}
async Task<bool> EnsureAwake(CancellationToken ct, InferenceScheduler.Lease? lease) {
    await WaitForPowerTransition(ct);
    if (await Probe(ct)) return true;
    if (!settings.WakeEnabled) return false;
    lease?.SetStage("waiting_for_upstream");
    await wakeLock.WaitAsync(ct);
    try {
        if (await Probe(ct)) return true;
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(settings.WakeTimeoutSeconds));
        var token = timeout.Token;
        var nextWake = DateTimeOffset.MinValue;
        bool wakeIntentNoted=false;
        try {
            while (true) {
                token.ThrowIfCancellationRequested();
                if (DateTimeOffset.UtcNow >= nextWake) {
                    if(!wakeIntentNoted) { lock(admission) power.NoteWake(settings); wakeIntentNoted=true; }
                    try { await SendWakePacket(token); }
                    catch { lock(admission) power.WakeSendFailed(); throw; }
                    log.LogInformation("Wake-on-LAN packet sent to {Broadcast}", broadcast);
                    nextWake = DateTimeOffset.UtcNow.AddSeconds(settings.WakeRetrySeconds);
                }
                if (await Probe(token)) { log.LogInformation("Ollama is available"); return true; }
                await Task.Delay(TimeSpan.FromSeconds(settings.WakePollSeconds), token);
            }
        } catch (OperationCanceledException) when (!ct.IsCancellationRequested) { return false; }
    } finally { wakeLock.Release(); }
}
HttpRequestMessage MakeRequest(HttpContext ctx, byte[]? body) {
    // Fixed destination; only explicitly allowed paths reach this method.
    var url = new Uri(upstream, ctx.Request.Path.ToUriComponent() + ctx.Request.QueryString.ToUriComponent());
    var request = new HttpRequestMessage(new HttpMethod(ctx.Request.Method), url);
    if (HttpMethods.IsPost(ctx.Request.Method)) {
        request.Content = body is null ? new StreamContent(ctx.Request.Body) : new ByteArrayContent(body);
        request.Content.Headers.TryAddWithoutValidation("Content-Type", ctx.Request.ContentType ?? "application/json");
        if (body is null && ctx.Request.ContentLength is long length) request.Content.Headers.ContentLength = length;
        if (ctx.Request.Headers.TryGetValue("Content-Encoding", out var encoding)) request.Content.Headers.TryAddWithoutValidation("Content-Encoding", encoding.ToArray());
    }
    if (ctx.Request.Headers.TryGetValue("Accept", out var accept)) request.Headers.TryAddWithoutValidation("Accept", accept.ToArray());
    return request;
}
bool CanSpeculateChat(string path,JsonObject input) {
    if(path is not ("/api/chat" or "/v1/chat/completions") || input["messages"] is not JsonArray) return false;
    if(input["stream"] is JsonNode stream && (stream is not JsonValue sv || !sv.TryGetValue<bool>(out _))) return false;
    if(input["tools"] is JsonNode tools && (tools is not JsonArray array || array.Any(t=>t is not JsonObject obj || obj["type"]?.ToString()!="function"))) return false;
    if(path=="/v1/chat/completions") {
        if(input["n"] is JsonNode n && (n is not JsonValue nv || !nv.TryGetValue<int>(out var choices) || choices!=1)) return false;
        if(input["store"] is JsonNode store && (store is not JsonValue st || !st.TryGetValue<bool>(out var enabled) || enabled)) return false;
        if(input["previous_response_id"] is not null || input["conversation"] is not null || input["functions"] is not null || input["function_call"] is not null || input["modalities"] is not null || input["audio"] is not null) return false;
    }
    return true;
}
async Task SpeculateChat(HttpContext ctx,JsonObject input,byte[] localBody,string alias,RoutingProfile profile,InferencePriority priority,Guid id,RequestObservation? observed,CancellationToken ct) {
    // The logical request remains admitted until both transports have terminated.
    // Each adapter owns its observation and cannot write to the real HTTP response.
    var cfg=settings;
    var race=new SpeculativeHandover();
    var policy=new HandoverPolicy(cfg.CloudPenaltyPercent,cfg.MaxCloudGraceMilliseconds,cfg.LocalFallbackMilliseconds,cfg.LocalGenerationStallSeconds,cfg.HandoverQueueWaitMilliseconds);
    var affinity=observed?.LocalAffinity==true;
    var localCancellation=CancellationTokenSource.CreateLinkedTokenSource(app.Lifetime.ApplicationStopping);
    using var clientRegistration=ct.Register(()=>{ try { localCancellation.Cancel(); } catch(ObjectDisposedException) { } });
    using var cloudCancellation=CancellationTokenSource.CreateLinkedTokenSource(ct,app.Lifetime.ApplicationStopping);
    var localAttempt=new IsolatedChatAttempt(ctx,input,true,app.Services);
    using var cloudAttempt=new IsolatedChatAttempt(ctx,input,ctx.Request.Path=="/v1/chat/completions",app.Services);
    var endpoint=ctx.Request.Path.Value!;
    Task<HandoverCandidate<IsolatedChatAttempt>?>? cloudReady=null;
    HandoverCandidate<IsolatedChatAttempt>? winner=null;
    bool accepted=false, backgroundWarmup=false, detached=false;
    string? fallbackTrigger=null;
    // Native Ollama supports streaming with tools and JSON. Keep the client's
    // contract unchanged: isolated adapter assembles a complete JSON response.
    if(endpoint=="/api/chat" && input["stream"]?.GetValue<bool>()==false) {
        var streamed=JsonNode.Parse(localBody)!.AsObject(); streamed["stream"]=true;
        localBody=JsonSerializer.SerializeToUtf8Bytes(streamed);
    }
    async Task RunLocal(HttpContext isolated,CancellationToken token) {
        InferenceScheduler.Lease? lease=null; bool held=false, recover=false;
        var start=System.Diagnostics.Stopwatch.GetTimestamp();
        using var queueBudget=CancellationTokenSource.CreateLinkedTokenSource(token);
        try {
            if(cfg.HandoverQueueWaitMilliseconds==0) {
                var pending=scheduler.AcquireAsync(endpoint,priority,queueBudget.Token,profile.Name,true,0,id);
                if(!pending.IsCompleted) queueBudget.Cancel();
                lease=await pending;
                if(lease is null || !await localGate.WaitAsync(0,token)) return;
            } else {
                queueBudget.CancelAfter(TimeSpan.FromMilliseconds(cfg.HandoverQueueWaitMilliseconds));
                lease=await scheduler.AcquireAsync(endpoint,priority,queueBudget.Token,profile.Name,true,(cfg.HandoverQueueWaitMilliseconds+999)/1000,id);
                if(lease is null) return;
                await localGate.WaitAsync(queueBudget.Token);
            }
            held=true; localAttempt.Observation.QueueWaitSeconds=System.Diagnostics.Stopwatch.GetElapsedTime(start).TotalSeconds;
            if(!router.Ready) { recover=true; return; }
            lease.SetStage("forwarding");
            localAttempt.Observation.Profile=profile.Name;
            using var execution=CancellationTokenSource.CreateLinkedTokenSource(token);
            execution.CancelAfter(TimeSpan.FromSeconds(cfg.LocalMaximumExecutionSeconds));
            try {
                localAttempt.MarkDispatchStarted();
                await ForwardLocal(isolated,localBody,execution.Token);
                if(isolated.Response.StatusCode is 404 or 503) recover=true;
            } catch(HttpRequestException) when(!token.IsCancellationRequested) { isolated.Response.StatusCode=502; recover=true; }
              catch(SocketException) when(!token.IsCancellationRequested) { isolated.Response.StatusCode=502; recover=true; }
              catch(OperationCanceledException) when(!token.IsCancellationRequested) {
                isolated.Response.StatusCode=504;
                // A slow generation is not proof of offline status. Poll/recheck instead.
                recover=!await Probe(token);
              } catch(Exception e) when(e is IOException or JsonException or InvalidOperationException or FormatException) {
                if(token.IsCancellationRequested) token.ThrowIfCancellationRequested();
                isolated.Response.StatusCode=502;
                // Invalid/oversized response is not a valid candidate; if bytes were
                // already exposed, DeliverAsync rejects the incomplete winning stream.
                if(!await Probe(token)) recover=true;
              }
        } catch(OperationCanceledException) when(!token.IsCancellationRequested) { /* admission budget elapsed */ }
        finally {
            if(held) localGate.Release(); lease?.Dispose();
            if(recover && !token.IsCancellationRequested && !app.Lifetime.ApplicationStopping.IsCancellationRequested) { router.InvalidateReadiness(); _=router.StartWarmup(force:true); }
        }
    }
    var localReady=race.AttemptAsync(HandoverRoute.Local,t=>localAttempt.StartAsync(RunLocal,t),localCancellation.Token);
    async Task Drain(Task? task) {
        if(task is null) return;
        try { await task; } catch(OperationCanceledException) { } catch(QueueCancelledException) { }
        catch(Exception e) { log.LogWarning("Speculative transport cleanup: {Type}",e.GetType().Name); }
    }
    try {
        winner=await race.SelectAsync(localReady,()=>cloudReady=race.AttemptAsync(HandoverRoute.Cloud,t=>cloudAttempt.StartAsync((isolated,token)=>router.CloudAsync(isolated,input,alias,profile,id,affinity?"local_affinity_timeout":"speculative_handover",token),t),cloudCancellation.Token),affinity,policy,ct,()=>localAttempt.LastProgress,why=>fallbackTrigger=localAttempt.Status==504?"local_execution_deadline":why=="local_candidate_unavailable" && localAttempt.Observation.Attempts==0?"local_admission_or_readiness":why,()=>localAttempt.DispatchStarted);
        ct.ThrowIfCancellationRequested();
        if(winner is null) {
            var status=cloudAttempt.Status is >=400 and <=599?cloudAttempt.Status:502;
            await Error(ctx,status,"No valid speculative inference response; inspect request history and provider usage.");
            return;
        }
        if(winner.Route==HandoverRoute.Local) cloudCancellation.Cancel();
        else {
            // Return the cloud answer immediately. An already-running local loser
            // may process the real prefix until first usable content (or completion
            // for buffered tools/JSON), but never writes to the selected response.
            lock(admission) {
                if(cfg.HandoverLoserWarmupMilliseconds>0 && inferenceAdmitted==1 && !localReady.IsCompleted && losingLocalWarmup is null) {
                    losingLocalWarmup=localCancellation; backgroundWarmup=true;
                    localCancellation.CancelAfter(TimeSpan.FromMilliseconds(cfg.HandoverLoserWarmupMilliseconds));
                }
            }
            if(!backgroundWarmup) localCancellation.Cancel();
        }
        await winner.Value.DeliverAsync(ctx,ct,answer=>{
            // Commit the fully validated selected response before its terminal frame
            // is exposed. Subsequent requests must contain this exact accepted prefix.
            observed?.AdoptWinner(winner.Value.Observation,affinity?(winner.Route==HandoverRoute.Local?"local_affinity":"local_affinity_fallback"):"speculative_handover",localAttempt.Observation.Attempts+cloudAttempt.Observation.Attempts);
            if(observed is not null) {
                var localWon=winner.Route==HandoverRoute.Local;
                // Only a completed failed inference counts against affinity. A busy
                // slot, pending slow response or valid loser is not a failure.
                var failed=localReady.IsCompletedSuccessfully && localReady.Result is null && localAttempt.Observation.Attempts>0;
                bool localSucceeded=localWon || (localReady.IsCompletedSuccessfully && localReady.Result is not null && localAttempt.Answer is not null);
                var failures=localSucceeded?0:observed.LocalAffinityFailures+(failed?1:0);
                bool keep=localWon || (affinity && cfg.RetainAffinityOnCloudWin && !router.ConfirmedUnavailable && failures<cfg.LocalAffinityFailureTolerance);
                observed.AffinityAfter=keep; observed.AffinityFailuresAfter=failures;
                observed.AffinityDecision=localWon?(observed.CanTrackAffinity?"local_success":"untrackable_conversation"):!affinity?"not_pinned":router.ConfirmedUnloaded?"model_unloaded":router.ConfirmedUnavailable?"readiness_failures":!cfg.RetainAffinityOnCloudWin?"retention_disabled":!keep?"failure_limit":failed?"transient_failure":"retained_after_cloud_win";
            }
            observed?.ObserveAnswer(answer.Assistant);
            accepted=true;
        });
        await ctx.Response.CompleteAsync();
        observed?.MarkDelivered();
        // Transfer admission to independent supervised cleanup. Never keep the
        // HTTP request open to warm a discarded local candidate: that would also
        // block subsequent requests on the same persistent HTTP connection.
        if(backgroundWarmup && !localReady.IsCompleted && !localCancellation.IsCancellationRequested) lock(admission) {
            if(ReferenceEquals(losingLocalWarmup,localCancellation)) { admitted++; inferenceAdmitted++; detached=true; }
        }
    } catch(IOException) when(ctx.Response.HasStarted) { accepted=false; ctx.Abort(); }
    finally {
        cloudCancellation.Cancel();
        if(!detached) {
            lock(admission) { if(ReferenceEquals(losingLocalWarmup,localCancellation)) losingLocalWarmup=null; }
            localCancellation.Cancel();
            await Drain(localReady); await Drain(localAttempt.Completion);
        }
        await Drain(cloudReady); await Drain(cloudAttempt.Completion);
        double? Elapsed(Task<HandoverCandidate<IsolatedChatAttempt>?>? task) => task is {IsCompletedSuccessfully:true} && task.Result is {} candidate ? System.Diagnostics.Stopwatch.GetElapsedTime(candidate.Started,candidate.Completed).TotalSeconds : null;
        string LocalOutcome() => winner?.Route==HandoverRoute.Cloud && localReady.IsCompletedSuccessfully && localReady.Result is {} discarded
            ? (discarded.Value.Early?"discarded_after_first_content":"discarded_valid") : localAttempt.Outcome;
        var metrics=new HandoverMetrics(affinity?"local_affinity":"speculative",Elapsed(localReady),Elapsed(cloudReady),cfg.CloudPenaltyPercent,affinity,accepted && observed?.AffinityAfter==true && observed.CanTrackAffinity,localAttempt.Observation.Attempts>0,cloudAttempt.Observation.Attempts>0,cloudAttempt.Observation.EstimatedApiCostUsd,cloudAttempt.Outcome,backgroundWarmup,detached?"background_warming":LocalOutcome(),fallbackTrigger,observed?.AffinityDecision,observed?.AffinityFailuresAfter,localAttempt.FirstProgressSeconds,localAttempt.Observation.ReportedPromptEvalSeconds,localAttempt.Observation.ReportedEvalSeconds,localAttempt.Observation.OutputTokens,cloudAttempt.FirstProgressSeconds,
            localAttempt.Observation.QueueWaitSeconds,localAttempt.Observation.ReportedLoadSeconds,localAttempt.Observation.FirstByteSeconds,localAttempt.Observation.UpstreamStatus,
            cloudAttempt.Observation.FirstByteSeconds,cloudAttempt.Observation.OutputTokens);
        observed?.AccountHandover(metrics,localAttempt.Observation,cloudAttempt.Observation);
        if(detached) {
            // No real response or accepted conversation state is accessed by this
            // task. It owns the isolated transport, admission hold and cancellation.
            // Complete the audit row later, without recreating a deleted row.
            var persisted=observed?.HistoryPersisted??Task.CompletedTask;
            var historyId=observed?.Id;
            int cloudAttempts=cloudAttempt.Observation.Attempts;
            var task=Task.Run(async()=>{
                HandoverMetrics final=metrics; int attempts=cloudAttempts;
                try {
                    await Drain(localReady);
                    localCancellation.Cancel();
                    await Drain(localAttempt.Completion);
                    final=metrics with {LocalSeconds=Elapsed(localReady),LocalAttempted=localAttempt.Observation.Attempts>0,LocalOutcome=LocalOutcome(),LocalFirstProgressSeconds=localAttempt.FirstProgressSeconds,LocalPromptSeconds=localAttempt.Observation.ReportedPromptEvalSeconds,LocalGenerationSeconds=localAttempt.Observation.ReportedEvalSeconds,LocalOutputTokens=localAttempt.Observation.OutputTokens,LocalQueueSeconds=localAttempt.Observation.QueueWaitSeconds,LocalLoadSeconds=localAttempt.Observation.ReportedLoadSeconds,LocalFirstByteSeconds=localAttempt.Observation.FirstByteSeconds,LocalHttpStatus=localAttempt.Observation.UpstreamStatus};
                    attempts+=localAttempt.Observation.Attempts;
                } finally {
                    lock(admission) {
                        if(ReferenceEquals(losingLocalWarmup,localCancellation)) losingLocalWarmup=null;
                        if(inferenceAdmitted==1 && !router.Ready && !app.Lifetime.ApplicationStopping.IsCancellationRequested) _=router.StartWarmup(force:true);
                        admitted--; inferenceAdmitted--; power.ObserveWork(PowerBusy());
                    }
                    localAttempt.Dispose(); localCancellation.Dispose();
                }
                if(cfg.HistoryEnabled && historyId is Guid rowId) {
                    await persisted;
                    history.UpdateHandover(rowId,final,attempts);
                }
            });
            lock(admission) { detachedWarmups.RemoveAll(t=>t.IsCompletedSuccessfully); detachedWarmups.Add(task); }
        } else {
            bool noNewWork; lock(admission) noNewWork=inferenceAdmitted==1;
            if(winner?.Route==HandoverRoute.Cloud && !router.Ready && !ct.IsCancellationRequested && noNewWork)
                _=router.StartWarmup(force:true,observer:observed);
            localAttempt.Dispose(); localCancellation.Dispose();
        }
    }
}

async Task ForwardLocal(HttpContext ctx, byte[]? body, CancellationToken ct) {
    var started = System.Diagnostics.Stopwatch.GetTimestamp(); bool success = false;
    var observation=RequestObservation.Get(ctx);
    observation?.Dispatch("local",null,observation.Profile=="local" ? observation.RequestedModel : router.LocalModel,"local_dispatch");
    try { await Forward(ctx, body, ct); success = ctx.Response.StatusCode is >= 200 and < 300; }
    finally { observation?.FinishDispatch(success,observation.InputTokens,observation.OutputTokens,0m); usage.Local(settings, success, System.Diagnostics.Stopwatch.GetElapsedTime(started).TotalSeconds); }
}
async Task Forward(HttpContext ctx, byte[]? body, CancellationToken ct) {
    using var request = MakeRequest(ctx, body);
    using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, ct);
    ctx.Response.StatusCode = (int)response.StatusCode;
    var ignored = new HashSet<string>(hop, StringComparer.OrdinalIgnoreCase);
    if (response.Headers.TryGetValues("Connection", out var connection)) {
        foreach (var value in connection) foreach (var h in value.Split(',')) ignored.Add(h.Trim());
    }
    foreach (var header in response.Headers.Concat(response.Content.Headers)) {
        if (!ignored.Contains(header.Key)) ctx.Response.Headers[header.Key] = header.Value.ToArray();
    }
    ctx.Features.Get<IHttpResponseBodyFeature>()?.DisableBuffering();
    await ctx.Response.StartAsync(ct);
    await using var stream = await response.Content.ReadAsStreamAsync(ct);
    var buffer = new byte[16384];
    var observation=RequestObservation.Get(ctx);
    if(observation is not null) observation.UpstreamStatus=(int)response.StatusCode;
    using var sample=observation?.Route=="local" ? new MemoryStream() : null;
    bool overflow=false;
    int read;
    while ((read = await stream.ReadAsync(buffer.AsMemory(), ct)) != 0) {
        if(sample is not null && !overflow) {
            if(sample.Length+read<=4*1024*1024) sample.Write(buffer,0,read);
            else { overflow=true; sample.SetLength(0); }
        }
        observation?.FirstByte();
        await ctx.Response.Body.WriteAsync(buffer.AsMemory(0, read), ct);
        await ctx.Response.Body.FlushAsync(ct);
    }
    if(sample is not null && !overflow && response.IsSuccessStatusCode) {
        // Metadata only; keep no response text. Unknown counts stay null for oversized/unsupported streams.
        try {
            var text=Encoding.UTF8.GetString(sample.ToArray());
            (long? Input,long? Output) tokens=(null,null);
            var answer=new StringBuilder(); var toolCalls=new JsonArray(); bool supported=true, complete=false;
            void ReadCounts(JsonNode? node) {
                if(node?["load_duration"] is JsonValue duration && duration.TryGetValue<long>(out var nanos) && nanos>=0) observation!.ReportedLoadSeconds=nanos/1e9;
                if(node?["prompt_eval_duration"] is JsonValue pe && pe.TryGetValue<long>(out var pn) && pn>=0) observation!.ReportedPromptEvalSeconds=pn/1e9;
                if(node?["eval_duration"] is JsonValue ev && ev.TryGetValue<long>(out var en) && en>=0) observation!.ReportedEvalSeconds=en/1e9;
                if(ctx.Request.Path=="/api/chat") {
                    if(node?["message"] is JsonObject msg) {
                        if(msg["tool_calls"] is JsonArray calls && toolCalls.Count+calls.Count<=32) {
                            foreach(var call in calls) toolCalls.Add(call?.DeepClone());
                        } else if(msg["tool_calls"] is not null) supported=false;
                        if(msg["content"] is JsonValue val && val.TryGetValue<string>(out var content) && content is not null && answer.Length+content.Length<=256*1024) answer.Append(content);
                        else if(msg["content"] is not null) supported=false;
                    }
                    if(node?["done"]?.GetValue<bool>()==true) complete=true;
                    if(node?["error"] is not null) supported=false;
                }
                if(ctx.Request.Path=="/api/generate" && node?["response"] is JsonValue part && part.TryGetValue<string>(out var generated) && generated is not null && answer.Length+generated.Length<=256*1024) answer.Append(generated);
                if(ctx.Request.Path=="/api/generate" && node?["done"]?.GetValue<bool>()==true) complete=true;
                var found=UsageLedger.ReadUsage(node);
                if(found.Input is not null) { tokens=found; return; }
                var i=node?["prompt_eval_count"]?.GetValue<long>(); var o=node?["eval_count"]?.GetValue<long>();
                if(i is >=0 and <=1000000000 && o is >=0 and <=1000000000) tokens=(i,o);
            }
            var media=response.Content.Headers.ContentType?.MediaType;
            if(media is "application/x-ndjson" or "text/event-stream") {
                using var reader=new StringReader(text);
                while(reader.ReadLine() is string line) {
                    if(media=="text/event-stream") { if(!line.StartsWith("data:",StringComparison.Ordinal)) continue; line=line[5..].Trim(); }
                    if(string.IsNullOrWhiteSpace(line) || line=="[DONE]") continue;
                    ReadCounts(JsonNode.Parse(line));
                }
            } else ReadCounts(JsonNode.Parse(text));
            observation!.LocalUsage(tokens.Input,tokens.Output);
            if(ctx.Request.Path=="/v1/chat/completions" && OpenAiChatCandidate.Parse(sample.ToArray(),media=="text/event-stream") is {} openAi) observation.ObserveAnswer(openAi.Assistant);
            if(supported && complete) observation.ObserveAnswer(new JsonObject { ["role"]="assistant",["content"]=answer.ToString(),["tool_calls"]=toolCalls });
        } catch(Exception ex) when(ex is JsonException or InvalidOperationException or FormatException or OverflowException) { }
    }
}
byte[] DecorateMetadata(byte[] bytes, string path, string? alias) {
    if (!router.Enabled) return bytes;
    try {
        var root = JsonNode.Parse(bytes) as JsonObject;
        if (root is null) return bytes;
        if (path == "/api/tags" && root["models"] is JsonArray models) {
            var real = models.FirstOrDefault(m => router.Matches(m?["name"]?.GetValue<string>()) || router.Matches(m?["model"]?.GetValue<string>()));
            foreach (var name in router.Profiles.Keys) {
                if (models.Any(m => m?["name"]?.GetValue<string>() == name)) continue;
                var copy = real is JsonObject entry ? (JsonObject)entry.DeepClone() : new JsonObject { ["size"]=0,["digest"]="",["modified_at"]=DateTimeOffset.UnixEpoch.ToString("O"),["details"]=new JsonObject() }; copy["name"] = name; copy["model"] = name; models.Add(copy);
            }
        } else if (path == "/v1/models" && root["data"] is JsonArray data) {
            var real = data.FirstOrDefault(m => router.Matches(m?["id"]?.GetValue<string>()));
            foreach (var name in router.Profiles.Keys) {
                if (data.Any(m => m?["id"]?.GetValue<string>() == name)) continue;
                var copy = real is JsonObject entry ? (JsonObject)entry.DeepClone() : new JsonObject { ["object"]="model",["owned_by"]="local-first-ai-gateway",["created"]=0 }; copy["id"] = name; data.Add(copy);
            }
        } else if (path == "/api/show" && alias is not null) {
            if (root.ContainsKey("name")) root["name"] = alias;
            if (root.ContainsKey("model")) root["model"] = alias;
        } else return bytes;
        return JsonSerializer.SerializeToUtf8Bytes(root);
    } catch (Exception ex) when (ex is JsonException or InvalidOperationException) { return bytes; }
}
async Task<bool> AliasInventoryFallback(HttpContext ctx,string path,CancellationToken ct) {
    if(!router.Enabled || path is not ("/api/tags" or "/v1/models")) return false;
    ctx.Response.StatusCode=200; ctx.Response.ContentType="application/json"; ctx.Response.Headers["X-Gateway-Cache"]="VIRTUAL";
    var empty=Encoding.UTF8.GetBytes(path=="/api/tags" ? "{\"models\":[]}" : "{\"object\":\"list\",\"data\":[]}");
    await ctx.Response.Body.WriteAsync(DecorateMetadata(empty,path,null),ct); return true;
}
async Task Cached(HttpContext ctx, string file, string state, CancellationToken ct, string path, string? alias) {
    ctx.Response.ContentType = "application/json";
    ctx.Response.Headers["X-Gateway-Cache"] = state;
    await ctx.Response.Body.WriteAsync(DecorateMetadata(await File.ReadAllBytesAsync(file, ct), path, alias), ct);
}
static Task Error(HttpContext ctx, int status, string message) {
    if(RequestObservation.Get(ctx) is {} observed) observed.FailureDetail=message;
    ctx.Response.StatusCode = status;
    return ctx.Response.WriteAsJsonAsync(new { error = message }, ctx.RequestAborted);
}

static bool TryPriority(string value, out InferencePriority priority) {
    switch (value.Trim().ToLowerInvariant()) {
        case "background": priority = InferencePriority.Background; return true;
        case "normal": priority = InferencePriority.Normal; return true;
        case "interactive": priority = InferencePriority.Interactive; return true;
        default: priority = default; return false;
    }
}
