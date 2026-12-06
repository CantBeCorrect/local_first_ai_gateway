using System.Net;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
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
    return Results.Json(new { ollamaReachable = reachable, queue = snapshot.Queue, active = snapshot.Active });
});
// Metadata only; do not expose prompts, model request bodies or client addresses.
app.MapGet("/gateway/queue", (HttpContext ctx) => {
    ctx.Response.Headers.CacheControl = "no-store";
    return Results.Json(scheduler.Snapshot());
});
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
        if (isShow) {
            using var ms = new MemoryStream();
            var buf = new byte[4096];
            int n;
            while ((n = await ctx.Request.Body.ReadAsync(buf.AsMemory(), ct)) != 0) {
                if (ms.Length + n > 65536) { await Error(ctx, 413, "Model metadata request too large."); return; }
                await ms.WriteAsync(buf.AsMemory(0, n), ct);
            }
            body = ms.ToArray();
        }
        if (isDiscovery) {
            var key = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(method + " " + path + ctx.Request.QueryString + " " + Convert.ToHexString(SHA256.HashData(body ?? Array.Empty<byte>())))));
            var file = Path.Combine(cacheDir, key + ".json");
            if (File.Exists(file) && DateTime.UtcNow - File.GetLastWriteTimeUtc(file) < TimeSpan.FromSeconds(60)) {
                await Cached(ctx, file, "HIT", ct); return;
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
                    await ctx.Response.Body.WriteAsync(payload!, ct);
                }
                return;
            }
            if (File.Exists(file)) { await Cached(ctx, file, "STALE", ct); return; }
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
        using var lease = await scheduler.AcquireAsync(path, priority, ct);
        if (lease is null) { await Error(ctx, 429, "Inference queue is full."); return; }
        ctx.Response.Headers["X-Gateway-Request-Id"] = lease.Id.ToString();
        ct.ThrowIfCancellationRequested();
        if (!await EnsureAwake(ct, lease)) { await Error(ctx, 503, "Ollama did not become available within the wake timeout."); return; }
        lease.SetStage("forwarding");
        await Forward(ctx, null, ct);
    } catch (OperationCanceledException) when (ct.IsCancellationRequested) {
        // Client disconnected. Disposing upstream response/request cancels proxy work.
    } catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException or SocketException) {
        log.LogWarning(ex, "Upstream request failed for {Path}", path);
        if (!ctx.Response.HasStarted) { ctx.Response.Clear(); await Error(ctx, 502, "Ollama upstream unavailable."); }
        else ctx.Abort();
    }
});
await app.RunAsync();

async Task<bool> Probe(CancellationToken ct) {
    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
    timeout.CancelAfter(TimeSpan.FromSeconds(2));
    try {
        using var response = await client.GetAsync(new Uri(upstream, "api/version"), HttpCompletionOption.ResponseHeadersRead, timeout.Token);
        return response.IsSuccessStatusCode;
    } catch (Exception ex) when (!ct.IsCancellationRequested && (ex is HttpRequestException or OperationCanceledException or IOException)) { return false; }
}
async Task<bool> EnsureAwake(CancellationToken ct, InferenceScheduler.Lease lease) {
    if (await Probe(ct)) return true;
    lease.SetStage("waiting_for_upstream");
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
static async Task Cached(HttpContext ctx, string file, string state, CancellationToken ct) {
    ctx.Response.ContentType = "application/json";
    ctx.Response.Headers["X-Gateway-Cache"] = state;
    await ctx.Response.Body.WriteAsync(await File.ReadAllBytesAsync(file, ct), ct);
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
