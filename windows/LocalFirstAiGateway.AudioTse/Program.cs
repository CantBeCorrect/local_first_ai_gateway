using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using LocalFirstAiGateway.AudioTse;
using Microsoft.AspNetCore.Http.Features;

if (!OperatingSystem.IsWindows()) return;

int port = 11436;
string? modelsDir = null;

for (int i = 0; i < args.Length; i++)
{
    if (args[i] == "--port" && i + 1 < args.Length && int.TryParse(args[i + 1], out var p) && p is >= 1024 and <= 65535)
        port = p;
    else if (args[i] == "--models-dir" && i + 1 < args.Length)
        modelsDir = args[i + 1];
}

var token = Environment.GetEnvironmentVariable("LFAG_TSE_TOKEN");
if (string.IsNullOrEmpty(token) || token.Length < 32)
{
    Console.Error.WriteLine("LFAG_TSE_TOKEN environment variable (minimum 32 chars) is required.");
    Environment.ExitCode = 2;
    return;
}
var tokenHash = SHA256.HashData(Encoding.UTF8.GetBytes(token));

var builder = WebApplication.CreateBuilder();
builder.Logging.ClearProviders();
builder.Logging.AddConsole();
builder.WebHost.ConfigureKestrel(options =>
{
    options.Limits.MaxRequestBodySize = 4 * 1024 * 1024;
    options.Listen(IPAddress.Loopback, port);
});

var app = builder.Build();
var logger = app.Logger;
var modelManager = new TseModelManager(modelsDir);
using var engine = new TseEngine();

// Best-effort preload if VoxLock 16 kHz models are already verified on disk.
var initialStatus = modelManager.Inspect();
if (initialStatus.Ready && initialStatus.Verified)
{
    if (engine.TryLoadVoxLock(initialStatus.EnrollPath, initialStatus.ChunkPath))
        logger.LogInformation("AudioTse VoxLock 16kHz preloaded via provider={Provider}, adapter={Adapter}", engine.Provider, engine.AdapterName ?? "unknown");
    else
        logger.LogWarning("AudioTse VoxLock preload failed (provider={Provider})", engine.Provider);
}
else
{
    logger.LogWarning("AudioTse VoxLock models not ready at startup: error={Error}", initialStatus.Error ?? "missing");
}

// Loopback + fixed-time Bearer auth required on every endpoint.
app.Use(async (ctx, next) =>
{
    ctx.Response.Headers.CacheControl = "no-store";
    var ip = ctx.Connection.RemoteIpAddress;
    if (ip?.IsIPv4MappedToIPv6 == true) ip = ip.MapToIPv4();
    if (ip is null || !IPAddress.IsLoopback(ip))
    {
        ctx.Response.StatusCode = 403;
        return;
    }
    var auth = ctx.Request.Headers.Authorization;
    var val = auth.ToString();
    if (auth.Count != 1 || !val.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase) ||
        !CryptographicOperations.FixedTimeEquals(tokenHash, SHA256.HashData(Encoding.UTF8.GetBytes(val[7..]))))
    {
        ctx.Response.StatusCode = 401;
        await ctx.Response.WriteAsJsonAsync(new { error = "Authentication required." });
        return;
    }
    await next(ctx);
});

app.MapGet("/health", () =>
{
    var model = modelManager.Inspect();
    return Results.Json(new
    {
        status = "ok",
        modelLoaded = engine.IsModelLoaded,
        modelReady = model.Ready && model.Verified,
        provider = engine.Provider,
        adapter = engine.AdapterName
    });
});

app.MapPost("/models/download", async (HttpContext ctx) =>
{
    logger.LogInformation("AudioTse VoxLock 16kHz model download/verification requested.");
    var status = await modelManager.EnsureDownloadedAsync(ctx.RequestAborted);
    if (status.Ready && status.Verified && !engine.IsModelLoaded)
    {
        if (engine.TryLoadVoxLock(status.EnrollPath, status.ChunkPath))
            logger.LogInformation("AudioTse VoxLock 16kHz loaded after download via provider={Provider}, adapter={Adapter}", engine.Provider, engine.AdapterName ?? "unknown");
        else
            logger.LogWarning("AudioTse VoxLock downloaded but load failed (provider={Provider})", engine.Provider);
    }
    return Results.Json(new
    {
        ready = status.Ready,
        verified = status.Verified,
        sizeBytes = status.SizeBytes,
        sha256 = status.Sha256,
        error = status.Error,
        modelLoaded = engine.IsModelLoaded,
        provider = engine.Provider,
        adapter = engine.AdapterName
    });
});

app.MapPost("/tse/session", async (HttpContext ctx) =>
{
    var size = ctx.Features.Get<IHttpMaxRequestBodySizeFeature>();
    if (size is { IsReadOnly: false }) size.MaxRequestBodySize = 2 * 1024 * 1024;

    TseSessionRequest? body;
    try
    {
        body = await ctx.Request.ReadFromJsonAsync<TseSessionRequest>(cancellationToken: ctx.RequestAborted);
    }
    catch (JsonException)
    {
        return Results.BadRequest(new { error = "Invalid session request." });
    }
    if (body is null || string.IsNullOrWhiteSpace(body.AnchorPcmBase64))
        return Results.BadRequest(new { error = "anchorPcmBase64 is required." });

    byte[] anchorBytes;
    try
    {
        anchorBytes = Convert.FromBase64String(body.AnchorPcmBase64);
    }
    catch (FormatException)
    {
        return Results.BadRequest(new { error = "Invalid base64 anchor PCM." });
    }

    if (ctx.RequestAborted.IsCancellationRequested)
        return Results.StatusCode(499);

    if (!engine.IsModelLoaded)
    {
        var model = modelManager.Inspect();
        if (!model.Ready || !model.Verified || !engine.TryLoadVoxLock(model.EnrollPath, model.ChunkPath))
        {
            logger.LogWarning("AudioTse session rejected: model unavailable (error={ModelError}, provider={Provider})", model.Error ?? "load_failed", engine.Provider);
            return Results.Json(new { error = "tse_model_unavailable", modelError = model.Error }, statusCode: 503);
        }
        logger.LogInformation("AudioTse VoxLock 16kHz loaded on demand via provider={Provider}, adapter={Adapter}", engine.Provider, engine.AdapterName ?? "unknown");
    }

    var sessionId = engine.StartSession(anchorBytes, body.AnchorEmbedding, ctx.RequestAborted);
    if (ctx.RequestAborted.IsCancellationRequested)
        return Results.StatusCode(499);
    if (string.IsNullOrEmpty(sessionId))
        return Results.Json(new { error = "tse_unavailable" }, statusCode: 503);
    logger.LogInformation("AudioTse VoxLock session started (provider={Provider}, adapter={Adapter}, anchorBytes={AnchorBytes})", engine.Provider, engine.AdapterName ?? "unknown", anchorBytes.Length);
    return Results.Json(new { sessionId, ready = true, provider = engine.Provider, adapter = engine.AdapterName });
});

app.MapPost("/tse/chunk", async (HttpContext ctx) =>
{
    var sessionId = ctx.Request.Headers["X-Tse-Session-Id"].ToString().Trim();
    if (string.IsNullOrEmpty(sessionId))
        return Results.BadRequest(new { error = "X-Tse-Session-Id header required." });

    bool flush = string.Equals(ctx.Request.Headers["X-Tse-Flush"].ToString().Trim(), "true", StringComparison.OrdinalIgnoreCase);
    using var ms = new MemoryStream();
    await ctx.Request.Body.CopyToAsync(ms, ctx.RequestAborted);
    if (ctx.RequestAborted.IsCancellationRequested)
        return Results.StatusCode(499);
    var cleaned = engine.ProcessChunk(sessionId, ms.ToArray(), ctx.RequestAborted, flush);
    if (ctx.RequestAborted.IsCancellationRequested)
        return Results.StatusCode(499);
    if (cleaned is null)
        return Results.Json(new { error = "tse_unavailable" }, statusCode: 503);

    return Results.Bytes(cleaned, "application/octet-stream");
});

app.MapPost("/tse/unload", (IHostApplicationLifetime lifetime) =>
{
    logger.LogInformation("AudioTse unload requested; releasing DirectML session and exiting.");
    engine.Unload();
    // Schedule immediate graceful exit after HTTP response flushes so D3D12/DirectML releases 100% of VRAM.
    _ = Task.Run(async () =>
    {
        await Task.Delay(25);
        lifetime.StopApplication();
    });
    return Results.Json(new { unloaded = true });
});

await app.RunAsync();

sealed record TseSessionRequest(int SampleRate, string AnchorPcmBase64, float[]? AnchorEmbedding, int? MinFreeVramMiB);
