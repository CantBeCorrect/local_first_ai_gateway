using System.Net;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Routing;
using LocalFirstAiGateway.Scheduling;
using Microsoft.AspNetCore.Http.Features;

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
var wakeTimeout = TimeSpan.FromSeconds(config.GetValue("WakeTimeoutSeconds", 120));
var cacheDir = config["CacheDirectory"]!;
Directory.CreateDirectory(cacheDir);
using var client = new HttpClient(new SocketsHttpHandler {
    ConnectTimeout = TimeSpan.FromSeconds(2), PooledConnectionIdleTimeout = TimeSpan.FromSeconds(15),
    AllowAutoRedirect = false, UseProxy = false, UseCookies = false
}) { Timeout = Timeout.InfiniteTimeSpan };
var scheduler = new InferenceScheduler(config.GetValue("QueueLimit", 16),
    TimeSpan.FromSeconds(config.GetValue("PriorityAgingSeconds", 30)));
var defaultPriorityText = config["DefaultPriority"] ?? "normal";
if (!TryPriority(defaultPriorityText, out var defaultPriority))
    throw new InvalidOperationException("Gateway:DefaultPriority must be background, normal or interactive.");
using var wakeLock = new SemaphoreSlim(1);
var app = builder.Build();
var log = app.Logger;
using var localGate = new SemaphoreSlim(1);
var router = new HybridRouter(builder.Configuration.GetSection("Routing"), client, upstream, localGate,
    ct => EnsureAwake(ct, null), app.Lifetime.ApplicationStopping, log);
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
app.MapGet("/", () => Results.Text("Ollama is running"));
app.MapGet("/health", () => Results.Json(new { status = "ok", service = "local-first-ai-gateway" }));
app.MapGet("/gateway/status", async (CancellationToken ct) => {
    var reachable = await Probe(ct);
    var snapshot = scheduler.Snapshot();
    return Results.Json(new { ollamaReachable = reachable, queue = snapshot.Queue,
        active = snapshot.Active || router.Warming || router.CloudActive > 0,
        localModelReady = router.Ready, warmupStage = router.WarmupStage,
        cloudActive = router.CloudActive, cloudEnabled = router.CloudEnabled });
});
// Metadata only; do not expose prompts, model request bodies or client addresses.
app.MapGet("/gateway/queue", (HttpContext ctx) => {
    ctx.Response.Headers.CacheControl = "no-store";
    var snap = scheduler.Snapshot();
    return Results.Json(new { snap.Queue, active = snap.Active || router.Warming || router.CloudActive > 0,
        snap.QueueLimit, snap.ActiveRequest, snap.Waiting, cloudActive = router.CloudActive,
        cloudRequests = router.CloudRequests, localModelReady = router.Ready, warmupStage = router.WarmupStage });
});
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
    if (!isInference && !isDiscovery && !isPs) { await Error(ctx, 404, "Endpoint not enabled by gateway."); return; }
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
            if (File.Exists(file) && DateTime.UtcNow - File.GetLastWriteTimeUtc(file) < TimeSpan.FromSeconds(60)) {
                await Cached(ctx, file, "HIT", ct, path, metadataAlias); return;
            }
            using var fast = CancellationTokenSource.CreateLinkedTokenSource(ct);
            fast.CancelAfter(TimeSpan.FromSeconds(3));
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
                    ctx.Response.StatusCode = (int)response.StatusCode;
                    ctx.Response.ContentType = response.Content.Headers.ContentType?.ToString() ?? "application/json";
                    ctx.Response.Headers["X-Gateway-Cache"] = "MISS";
                    await ctx.Response.Body.WriteAsync(response.IsSuccessStatusCode ? DecorateMetadata(payload!, path, metadataAlias) : payload!, ct);
                }
                return;
            }
            if (File.Exists(file)) { await Cached(ctx, file, "STALE", ct, path, metadataAlias); return; }
            await Error(ctx, 503, "Desktop unavailable and metadata not cached. Wake the desktop once to populate the cache.");
            return;
        }
        if (isPs) {
            using var fast = CancellationTokenSource.CreateLinkedTokenSource(ct);
            fast.CancelAfter(TimeSpan.FromSeconds(3));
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
        if (profile is null) {
            using var lease = await scheduler.AcquireAsync(path, priority, ct);
            if (lease is null) { await Error(ctx, 429, "Inference queue is full."); return; }
            ctx.Response.Headers["X-Gateway-Request-Id"] = lease.Id.ToString();
            ctx.Response.Headers["X-Gateway-Route"] = "local";
            await localGate.WaitAsync(ct);
            try {
                if (!await EnsureAwake(ct, lease)) { await Error(ctx, 503, "Ollama did not become available within the wake timeout."); return; }
                lease.SetStage("forwarding");
                await Forward(ctx, body, ct);
            } finally { localGate.Release(); }
            return;
        }
        if (path is not ("/api/chat" or "/api/generate" or "/v1/chat/completions")) {
            await Error(ctx, 400, "Routing aliases currently support chat and generation endpoints only."); return;
        }
        // Priority may be overridden, never the captured cloud permission.
        if (!ctx.Request.Headers.ContainsKey("X-Gateway-Priority")) priority = profile.Priority;
        var id = Guid.NewGuid();
        ctx.Response.Headers["X-Gateway-Request-Id"] = id.ToString();
        var local = (JsonObject)input!.DeepClone(); local["model"] = router.LocalModel;
        var localBody = JsonSerializer.SerializeToUtf8Bytes(local);
        var reason = "local_wait_timeout";
        // A shared warm-up is deliberately independent of the client and the scheduler lease.
        var warm = router.StartWarmup();
        using (var budget = CancellationTokenSource.CreateLinkedTokenSource(ct)) {
            bool held = false;
            InferenceScheduler.Lease? lease = null;
            bool forward = false;
            try {
                if (profile.LocalWaitSeconds == 0) {
                    if (!router.Ready) reason = "model_not_ready";
                    else {
                        var pending = scheduler.AcquireAsync(path, priority, budget.Token, profile.Name, profile.AllowCloud, profile.LocalWaitSeconds, id);
                        if (!pending.IsCompleted) budget.Cancel();
                        lease = await pending;
                        if (lease is not null && await localGate.WaitAsync(0, ct)) {
                            held = true; forward = router.Ready;
                        }
                        if (!forward) reason = "local_busy";
                    }
                } else {
                    budget.CancelAfter(TimeSpan.FromSeconds(profile.LocalWaitSeconds));
                    lease = await scheduler.AcquireAsync(path, priority, budget.Token, profile.Name, profile.AllowCloud, profile.LocalWaitSeconds, id);
                    if (lease is null) reason = "queue_full";
                    else {
                        lease.SetStage("waiting_for_model");
                        // Warm-up never acquires the scheduler lease, so this cannot deadlock.
                        while (await warm.WaitAsync(budget.Token)) {
                            await localGate.WaitAsync(budget.Token); held = true;
                            if (router.Ready) { forward = true; break; }
                            localGate.Release(); held = false;
                            warm = router.StartWarmup();
                            await Task.Delay(50, budget.Token);
                        }
                        if (!forward) reason = "warmup_failed";
                    }
                }
            } catch (OperationCanceledException) when (!ct.IsCancellationRequested) { reason = profile.LocalWaitSeconds == 0 ? "local_busy" : "local_wait_timeout"; }
            catch { if (held) localGate.Release(); lease?.Dispose(); throw; }
            try {
                if (forward) {
                    ct.ThrowIfCancellationRequested();
                    lease!.SetStage("forwarding");
                    ctx.Response.Headers["X-Gateway-Route"] = "local";
                    // Do not replay an inference POST in the cloud after dispatch (even on failure).
                    await Forward(ctx, localBody, ct);
                    return;
                }
            } finally { if (held) localGate.Release(); lease?.Dispose(); }
        }
        ct.ThrowIfCancellationRequested();
        await router.CloudAsync(ctx, input!, alias!, profile, id, reason, ct);
    } catch (OperationCanceledException) when (ct.IsCancellationRequested) {
        // Client disconnected. Disposing upstream response/request cancels proxy work.
    } catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException or SocketException) {
        log.LogWarning(ex, "Upstream request failed for {Path}", path);
        if (!ctx.Response.HasStarted) { ctx.Response.Clear(); await Error(ctx, 502, "Ollama upstream unavailable."); }
        else ctx.Abort();
    }
});
await app.RunAsync();
await readinessPoll;

async Task<bool> Probe(CancellationToken ct) {
    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
    timeout.CancelAfter(TimeSpan.FromSeconds(2));
    try {
        using var response = await client.GetAsync(new Uri(upstream, "api/version"), HttpCompletionOption.ResponseHeadersRead, timeout.Token);
        return response.IsSuccessStatusCode;
    } catch (Exception ex) when (!ct.IsCancellationRequested && (ex is HttpRequestException or OperationCanceledException or IOException)) { return false; }
}
async Task<bool> EnsureAwake(CancellationToken ct, InferenceScheduler.Lease? lease) {
    if (await Probe(ct)) return true;
    lease?.SetStage("waiting_for_upstream");
    await wakeLock.WaitAsync(ct);
    try {
        if (await Probe(ct)) return true;
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(wakeTimeout);
        var token = timeout.Token;
        var nextWake = DateTimeOffset.MinValue;
        try {
            while (true) {
                token.ThrowIfCancellationRequested();
                if (DateTimeOffset.UtcNow >= nextWake) {
                    var packet = new byte[102];
                    Array.Fill(packet, (byte)0xff, 0, 6);
                    for (int i = 0; i < 16; i++) Buffer.BlockCopy(mac, 0, packet, 6 + i * 6, 6);
                    using var udp = new UdpClient(AddressFamily.InterNetwork) { EnableBroadcast = true };
                    await udp.SendAsync(packet.AsMemory(), new IPEndPoint(broadcast, 9), token);
                    log.LogInformation("Wake-on-LAN packet sent to {Broadcast}", broadcast);
                    nextWake = DateTimeOffset.UtcNow.AddSeconds(5);
                }
                if (await Probe(token)) { log.LogInformation("Ollama is available"); return true; }
                await Task.Delay(TimeSpan.FromSeconds(1), token);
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
    int read;
    while ((read = await stream.ReadAsync(buffer.AsMemory(), ct)) != 0) {
        await ctx.Response.Body.WriteAsync(buffer.AsMemory(0, read), ct);
        await ctx.Response.Body.FlushAsync(ct);
    }
}
byte[] DecorateMetadata(byte[] bytes, string path, string? alias) {
    if (!router.Enabled) return bytes;
    try {
        var root = JsonNode.Parse(bytes) as JsonObject;
        if (root is null) return bytes;
        if (path == "/api/tags" && root["models"] is JsonArray models) {
            var real = models.FirstOrDefault(m => router.Matches(m?["name"]?.GetValue<string>()) || router.Matches(m?["model"]?.GetValue<string>()));
            if (real is not null) foreach (var name in router.Profiles.Keys) {
                if (models.Any(m => m?["name"]?.GetValue<string>() == name)) continue;
                var copy = (JsonObject)real.DeepClone(); copy["name"] = name; copy["model"] = name; models.Add(copy);
            }
        } else if (path == "/v1/models" && root["data"] is JsonArray data) {
            var real = data.FirstOrDefault(m => router.Matches(m?["id"]?.GetValue<string>()));
            if (real is not null) foreach (var name in router.Profiles.Keys) {
                if (data.Any(m => m?["id"]?.GetValue<string>() == name)) continue;
                var copy = (JsonObject)real.DeepClone(); copy["id"] = name; data.Add(copy);
            }
        } else if (path == "/api/show" && alias is not null) {
            if (root.ContainsKey("name")) root["name"] = alias;
            if (root.ContainsKey("model")) root["model"] = alias;
        } else return bytes;
        return JsonSerializer.SerializeToUtf8Bytes(root);
    } catch (Exception ex) when (ex is JsonException or InvalidOperationException) { return bytes; }
}
async Task Cached(HttpContext ctx, string file, string state, CancellationToken ct, string path, string? alias) {
    ctx.Response.ContentType = "application/json";
    ctx.Response.Headers["X-Gateway-Cache"] = state;
    await ctx.Response.Body.WriteAsync(DecorateMetadata(await File.ReadAllBytesAsync(file, ct), path, alias), ct);
}
static Task Error(HttpContext ctx, int status, string message) {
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
