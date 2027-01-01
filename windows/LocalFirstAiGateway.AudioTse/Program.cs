using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using LocalFirstAiGateway.Audio;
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
builder.Logging.AddFilter("Microsoft.AspNetCore", LogLevel.Warning);
builder.WebHost.ConfigureKestrel(options =>
{
    options.Limits.MaxRequestBodySize = 4 * 1024 * 1024;
    options.Listen(IPAddress.Loopback, port);
});

var app = builder.Build();
var logger = app.Logger;
var modelManager = new TseModelManager(modelsDir);
using var engine = new TseEngine();
using var smartTurnEngine = new DesktopSmartTurnEngine();
using var whisperEngine = new DesktopWhisperEngine();
using var parakeetEngine = new ParakeetTdtOnnxEngine();
using var canaryEngine = new CanaryOnnxEngine();

string activeWhisperModelKey = modelManager.FindFirstReadyWhisperModelKey() ?? TseModelManager.DefaultWhisperModelKey;

void StartCanaryPreload()
{
    _ = Task.Run(async () =>
    {
        if (await canaryEngine.PreloadAsync(
            modelManager.ParakeetPreprocessorPath,
            modelManager.CanaryEncoderPath,
            modelManager.CanaryDecoderPath,
            modelManager.CanaryVocabPath,
            app.Lifetime.ApplicationStopping))
            logger.LogInformation("AudioTse Canary-1B-v2 preloaded into RAM (0 MiB VRAM).");
    }, app.Lifetime.ApplicationStopping);
}

void StartParakeetPreload()
{
    _ = Task.Run(async () =>
    {
        if (await parakeetEngine.PreloadAsync(
            modelManager.ParakeetPreprocessorPath,
            modelManager.ParakeetEncoderPath,
            modelManager.ParakeetDecoderJointPath,
            modelManager.ParakeetVocabPath,
            app.Lifetime.ApplicationStopping))
            logger.LogInformation("AudioTse Parakeet-TDT-0.6B-v3 preloaded into RAM (0 MiB VRAM).");
    }, app.Lifetime.ApplicationStopping);
}

// Best-effort parallel preload after Kestrel binds so /health responds immediately and
// VoxLock 16 kHz, Smart Turn v3.2, and Whisper-CPU load concurrently on cold start.
// Whisper GPU is loaded lazily on first GPU /stt/finish so idle VRAM remains 0 MiB until needed.
void StartWhisperCpuPreload(string modelKey, string modelPath)
{
    _ = Task.Run(async () =>
    {
        if (await whisperEngine.PreloadCpuAsync(modelPath, app.Lifetime.ApplicationStopping))
            logger.LogInformation("AudioTse Whisper-CPU preloaded into RAM (model={Model}).", modelKey);
    }, app.Lifetime.ApplicationStopping);
}

app.Lifetime.ApplicationStarted.Register(() =>
{
    var ct = app.Lifetime.ApplicationStopping;
    _ = Task.Run(() =>
    {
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
    }, ct);

    _ = Task.Run(() =>
    {
        var initialSmartTurn = modelManager.InspectSmartTurn();
        if (initialSmartTurn.Ready && initialSmartTurn.Verified)
        {
            if (smartTurnEngine.TryLoad(initialSmartTurn.Path))
                logger.LogInformation("AudioTse SmartTurn-CPU preloaded.");
            else
                logger.LogWarning("AudioTse SmartTurn-CPU preload failed.");
        }
    }, ct);

    var initialParakeet = modelManager.InspectParakeet();
    var initialCanary = modelManager.InspectCanary();
    if (initialParakeet.Ready && initialParakeet.Verified)
        StartParakeetPreload();
    else if (initialCanary.Ready && initialCanary.Verified)
        StartCanaryPreload();
    else
    {
        var initialCpuWhisper = modelManager.ResolveCpuFallbackWhisper(activeWhisperModelKey);
        if (initialCpuWhisper.Ready && initialCpuWhisper.Verified)
            StartWhisperCpuPreload(initialCpuWhisper.Key, initialCpuWhisper.Path);
    }
});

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

app.MapGet("/health", (HttpContext ctx) =>
{
    var model = modelManager.Inspect();
    var smartTurn = modelManager.InspectSmartTurn();
    var requestedWhisper = ctx.Request.Query["whisperModel"].ToString().Trim();
    var whisperKey = string.IsNullOrEmpty(requestedWhisper) ? activeWhisperModelKey : TseModelManager.NormalizeWhisperModelKey(requestedWhisper);
    var whisper = modelManager.InspectWhisper(whisperKey);
    if (!whisper.Ready && string.IsNullOrEmpty(requestedWhisper))
    {
        var fallbackKey = modelManager.FindFirstReadyWhisperModelKey();
        if (fallbackKey is not null)
        {
            whisperKey = fallbackKey;
            whisper = modelManager.InspectWhisper(fallbackKey);
        }
    }

    return Results.Json(new
    {
        status = "ok",
        modelLoaded = engine.IsModelLoaded,
        modelReady = model.Ready && model.Verified,
        provider = engine.Provider,
        adapter = engine.AdapterName,
        smartTurnLoaded = smartTurnEngine.IsLoaded,
        smartTurnReady = smartTurn.Ready && smartTurn.Verified,
        whisperReady = whisper.Ready && whisper.Verified,
        whisperModel = whisperKey,
        whisperCpuModel = modelManager.ResolveCpuFallbackWhisper(whisperKey).Key,
        whisperGpuLoaded = whisperEngine.IsGpuLoaded,
        whisperPreview = true,
        whisperCpuLoaded = whisperEngine.IsCpuLoaded,
        whisperGpuDevice = whisperEngine.SelectedGpuDeviceIndex,
        whisperGpuAdapter = whisperEngine.SelectedGpuAdapterName
    });
});

app.MapPost("/models/download", async (HttpContext ctx) =>
{
    string requestedWhisper = activeWhisperModelKey;
    try
    {
        using var reader = new StreamReader(ctx.Request.Body, Encoding.UTF8);
        var rawBody = await reader.ReadToEndAsync(ctx.RequestAborted);
        if (!string.IsNullOrWhiteSpace(rawBody))
        {
            using var doc = JsonDocument.Parse(rawBody);
            if (doc.RootElement.TryGetProperty("whisperModel", out var wm) && wm.ValueKind == JsonValueKind.String)
            {
                var candidate = wm.GetString()?.Trim();
                if (!string.IsNullOrEmpty(candidate))
                    requestedWhisper = candidate;
            }
        }
    }
    catch (JsonException) { }

    logger.LogInformation("AudioTse model download/verification requested (whisperModel={WhisperModel}).", requestedWhisper);
    var all = await modelManager.EnsureAllDownloadedAsync(requestedWhisper, ctx.RequestAborted);
    var status = all.VoxLock;
    if (status.Ready && status.Verified && !engine.IsModelLoaded)
    {
        if (engine.TryLoadVoxLock(status.EnrollPath, status.ChunkPath))
            logger.LogInformation("AudioTse VoxLock 16kHz loaded after download via provider={Provider}, adapter={Adapter}", engine.Provider, engine.AdapterName ?? "unknown");
        else
            logger.LogWarning("AudioTse VoxLock downloaded but load failed (provider={Provider})", engine.Provider);
    }

    if (all.SmartTurn.Ready && all.SmartTurn.Verified && !smartTurnEngine.IsLoaded)
    {
        if (smartTurnEngine.TryLoad(all.SmartTurn.Path))
            logger.LogInformation("AudioTse SmartTurn-CPU loaded after download.");
        else
            logger.LogWarning("AudioTse SmartTurn-CPU downloaded but load failed.");
    }

    if (all.Whisper.Ready && all.Whisper.Verified)
    {
        activeWhisperModelKey = all.Whisper.Key;
        if (TseModelManager.IsParakeetModelKey(all.Whisper.Key))
        {
            StartParakeetPreload();
        }
        else if (TseModelManager.IsCanaryModelKey(all.Whisper.Key))
        {
            StartCanaryPreload();
        }
        else
        {
            var cpuWhisper = modelManager.ResolveCpuFallbackWhisper(all.Whisper.Key);
            if (cpuWhisper.Ready && cpuWhisper.Verified)
                StartWhisperCpuPreload(cpuWhisper.Key, cpuWhisper.Path);
        }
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
        adapter = engine.AdapterName,
        smartTurnReady = all.SmartTurn.Ready && all.SmartTurn.Verified,
        smartTurnLoaded = smartTurnEngine.IsLoaded,
        smartTurnError = all.SmartTurn.Error,
        whisperReady = all.Whisper.Ready && all.Whisper.Verified,
        whisperModel = all.Whisper.Key,
        whisperSizeBytes = all.Whisper.SizeBytes,
        whisperSha256 = all.Whisper.Sha256,
        whisperError = all.Whisper.Error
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

app.MapPost("/audio/smart-turn", async (HttpContext ctx) =>
{
    if (!smartTurnEngine.IsLoaded)
    {
        var stModel = modelManager.InspectSmartTurn();
        if (!stModel.Ready || !stModel.Verified || !smartTurnEngine.TryLoad(stModel.Path))
        {
            return Results.Json(new { error = "smart_turn_unavailable", modelError = stModel.Error }, statusCode: 503);
        }
    }

    var sessionId = ctx.Request.Headers["X-Tse-Session-Id"].ToString().Trim();
    int trimTrailingSamples = int.TryParse(ctx.Request.Headers["X-Smart-Turn-Trim-Samples"].ToString().Trim(), out var parsedTrim)
        ? Math.Max(0, parsedTrim)
        : 0;
    using var ms = new MemoryStream();
    await ctx.Request.Body.CopyToAsync(ms, ctx.RequestAborted);
    if (ctx.RequestAborted.IsCancellationRequested)
        return Results.StatusCode(499);

    float[]? samples = null;
    if (ms.Length >= 2)
    {
        var pcmBytes = ms.ToArray();
        samples = TseEngine.Pcm16ToFloat32(pcmBytes);
        if (trimTrailingSamples > 0 && samples.Length > 512)
        {
            int trim = Math.Min(trimTrailingSamples, samples.Length - 512);
            samples = samples[..^trim];
        }
    }
    else if (!string.IsNullOrEmpty(sessionId))
    {
        samples = engine.GetTrailingCleanedAudio(sessionId, DesktopSmartTurnEngine.MaxWindowSamples, trimTrailingSamples);
    }

    if (samples is null || samples.Length == 0)
        return Results.BadRequest(new { error = "Audio PCM body or valid X-Tse-Session-Id is required." });

    var (prob, elapsedMs) = await Task.Run(() => smartTurnEngine.Evaluate(samples), ctx.RequestAborted);
    if (ctx.RequestAborted.IsCancellationRequested)
        return Results.StatusCode(499);
    if (prob < 0f || !float.IsFinite(prob))
        return Results.Json(new { error = "smart_turn_failed" }, statusCode: 503);

    return Results.Json(new
    {
        probability = prob,
        elapsedMs,
        backend = "desktop_cpu"
    });
});

var previewCache = new WhisperPreviewCache();
using var expiry = new Timer(_ => previewCache.PruneExpired(Environment.TickCount64), null, 1000, 1000);

app.MapPost("/stt/preview", (Func<HttpContext, Task<IResult>>)(ctx => RecognizeAsync(ctx, true)));
app.MapPost("/stt/finish", (Func<HttpContext, Task<IResult>>)(ctx => RecognizeAsync(ctx, false)));

async Task<IResult> RecognizeAsync(HttpContext ctx, bool preview)
{
    bool tagged = Guid.TryParseExact(ctx.Request.Headers["X-Stt-Preview-Id"].ToString(), "N", out var id);
    var sessionId = ctx.Request.Headers["X-Tse-Session-Id"].ToString().Trim();
    var language = ctx.Request.Headers["X-Stt-Language"].ToString().Trim();
    var mode = ctx.Request.Headers["X-Stt-Mode"].ToString().Trim().ToLowerInvariant();
    var requestedModel = ctx.Request.Headers["X-Stt-Model"].ToString().Trim();

    if (string.IsNullOrEmpty(mode)) mode = "gpu_then_cpu";
    bool allowGpu = mode is "gpu_then_cpu" or "gpu";
    string modelKey = string.IsNullOrEmpty(requestedModel) ? activeWhisperModelKey : requestedModel;
    bool isOnnxModel = TseModelManager.IsParakeetModelKey(modelKey) || TseModelManager.IsCanaryModelKey(modelKey);
    if (preview && (!tagged || (!isOnnxModel && !whisperEngine.IsGpuLoaded)))
        return Results.StatusCode(503);

    var whisperModel = modelManager.InspectWhisper(modelKey);
    if (!whisperModel.Ready || !whisperModel.Verified)
    {
        logger.LogWarning("AudioTse /stt/finish rejected: whisper model '{Model}' unavailable (error={Error})", modelKey, whisperModel.Error ?? "missing");
        return Results.Json(new { error = "whisper_model_unavailable", model = modelKey, modelError = whisperModel.Error }, statusCode: 503);
    }
    if (!preview) activeWhisperModelKey = whisperModel.Key;

    using var ms = new MemoryStream();
    await ctx.Request.Body.CopyToAsync(ms, ctx.RequestAborted);
    if (ctx.RequestAborted.IsCancellationRequested)
        return Results.StatusCode(499);

    float[]? audio = null;
    if (ms.Length >= 2)
    {
        audio = TseEngine.Pcm16ToFloat32(ms.ToArray());
    }
    else if (!string.IsNullOrEmpty(sessionId))
    {
        audio = preview ? engine.GetTrailingCleanedAudio(sessionId, int.MaxValue)
                        : engine.FlushAndGetSessionAudio(sessionId);
    }

    if (audio is null || audio.Length == 0)
        return Results.BadRequest(new { error = "Audio PCM body or valid X-Tse-Session-Id is required." });

    try
    {
        if (TseModelManager.IsParakeetModelKey(whisperModel.Key))
        {
            var pkEntry = tagged && !preview && previewCache.TryTake(id, sessionId, out var pkCached) ? pkCached : null;
            var pkEvalId = pkEntry is not null && !string.IsNullOrEmpty(sessionId)
                && string.Equals(pkEntry.Session, sessionId, StringComparison.Ordinal)
                ? pkEntry.Id
                : id;
            var pkCoverage = pkEntry is not null
                ? pkEntry.EvaluateCoverage(pkEvalId, sessionId, language, whisperModel.Key, audio)
                : new PreviewCoverageResult(false, "missing", 0f, 0f);
            if (pkCoverage.Covered && ctx.Request.Headers["X-Stt-Reuse"] == "1")
            {
                logger.LogInformation("Parakeet preview reused after endpoint validation (tailSamples={TailSamples} tailPeak={TailPeak:F4} tailRms={TailRms:F4})",
                    audio.Length - pkEntry!.Samples.Length, pkCoverage.MaxPeak, pkCoverage.MaxRms);
                return Results.Json(new { text = pkEntry!.Text, backend = "desktop_parakeet_cpu", elapsedMs = 0, reused = true, model = whisperModel.Key, previewReason = "ok" });
            }

            var pkRes = await parakeetEngine.TranscribeAsync(
                audio,
                modelManager.ParakeetPreprocessorPath,
                modelManager.ParakeetEncoderPath,
                modelManager.ParakeetDecoderJointPath,
                modelManager.ParakeetVocabPath,
                ctx.RequestAborted);
            if (ctx.RequestAborted.IsCancellationRequested)
                return Results.StatusCode(499);
            if (pkRes is null)
                return Results.Json(new { error = "parakeet_transcription_failed" }, statusCode: 503);

            if (preview)
            {
                if (!string.IsNullOrWhiteSpace(pkRes.Text))
                    previewCache.Store(new WhisperPreview(id, sessionId, language,
                        whisperModel.Key, audio, pkRes.Text, Environment.TickCount64));
                return Results.Json(new { backend = "desktop_parakeet_cpu", elapsedMs = pkRes.ElapsedMs });
            }

            logger.LogInformation("AudioTse /stt/finish completed: backend=desktop_parakeet_cpu model={Model} elapsedMs={ElapsedMs} samples={Samples} textLen={TextLen}",
                whisperModel.Key, pkRes.ElapsedMs, audio.Length, pkRes.Text.Length);
            return Results.Json(new
            {
                text = pkRes.Text,
                backend = "desktop_parakeet_cpu",
                elapsedMs = pkRes.ElapsedMs,
                model = whisperModel.Key,
                previewReason = tagged ? pkCoverage.Reason : null
            });
        }
        if (TseModelManager.IsCanaryModelKey(whisperModel.Key))
        {
            var cnEntry = tagged && !preview && previewCache.TryTake(id, sessionId, out var cnCached) ? cnCached : null;
            var cnEvalId = cnEntry is not null && !string.IsNullOrEmpty(sessionId)
                && string.Equals(cnEntry.Session, sessionId, StringComparison.Ordinal)
                ? cnEntry.Id
                : id;
            var cnCoverage = cnEntry is not null
                ? cnEntry.EvaluateCoverage(cnEvalId, sessionId, language, whisperModel.Key, audio)
                : new PreviewCoverageResult(false, "missing", 0f, 0f);
            if (cnCoverage.Covered && ctx.Request.Headers["X-Stt-Reuse"] == "1")
            {
                logger.LogInformation("Canary preview reused after endpoint validation (tailSamples={TailSamples} tailPeak={TailPeak:F4} tailRms={TailRms:F4})",
                    audio.Length - cnEntry!.Samples.Length, cnCoverage.MaxPeak, cnCoverage.MaxRms);
                return Results.Json(new { text = cnEntry!.Text, backend = "desktop_canary_cpu", elapsedMs = 0, reused = true, model = whisperModel.Key, previewReason = "ok" });
            }

            var cRes = await canaryEngine.TranscribeAsync(
                audio,
                string.IsNullOrEmpty(language) ? null : language,
                modelManager.ParakeetPreprocessorPath,
                modelManager.CanaryEncoderPath,
                modelManager.CanaryDecoderPath,
                modelManager.CanaryVocabPath,
                ctx.RequestAborted);
            if (ctx.RequestAborted.IsCancellationRequested)
                return Results.StatusCode(499);
            if (cRes is null)
                return Results.Json(new { error = "canary_transcription_failed" }, statusCode: 503);

            if (preview)
            {
                if (!string.IsNullOrWhiteSpace(cRes.Text))
                    previewCache.Store(new WhisperPreview(id, sessionId, language,
                        whisperModel.Key, audio, cRes.Text, Environment.TickCount64));
                return Results.Json(new { backend = "desktop_canary_cpu", elapsedMs = cRes.ElapsedMs });
            }

            logger.LogInformation("AudioTse /stt/finish completed: backend=desktop_canary_cpu model={Model} elapsedMs={ElapsedMs} samples={Samples} textLen={TextLen}",
                whisperModel.Key, cRes.ElapsedMs, audio.Length, cRes.Text.Length);
            return Results.Json(new
            {
                text = cRes.Text,
                backend = "desktop_canary_cpu",
                elapsedMs = cRes.ElapsedMs,
                model = whisperModel.Key,
                previewReason = tagged ? cnCoverage.Reason : null
            });
        }

        var entry = tagged && !preview && previewCache.TryTake(id, sessionId, out var cached) ? cached : null;
        var evalId = entry is not null && !string.IsNullOrEmpty(sessionId)
            && string.Equals(entry.Session, sessionId, StringComparison.Ordinal)
            ? entry.Id
            : id;
        var coverage = entry != null && allowGpu
            ? entry.EvaluateCoverage(evalId, sessionId, language, whisperModel.Path, audio)
            : new PreviewCoverageResult(false, entry is null ? "missing" : "gpu_disallowed", 0f, 0f);
        if (coverage.Covered && ctx.Request.Headers["X-Stt-Reuse"] == "1")
        {
            logger.LogInformation("Whisper preview reused after endpoint validation (tailSamples={TailSamples} tailPeak={TailPeak:F4} tailRms={TailRms:F4})",
                audio.Length - entry!.Samples.Length, coverage.MaxPeak, coverage.MaxRms);
            return Results.Json(new { text = entry!.Text, backend = "desktop_gpu", elapsedMs = 0, reused = true, previewReason = "ok" });
        }
        var cpuWhisperModel = !preview ? modelManager.ResolveCpuFallbackWhisper(whisperModel.Key) : null;
        string? cpuFallbackPath = cpuWhisperModel is { Ready: true, Verified: true } ? cpuWhisperModel.Path : null;
        var result = await whisperEngine.TranscribeAsync(
            audio,
            string.IsNullOrEmpty(language) ? null : language,
            whisperModel.Path,
            allowGpu: allowGpu,
            allowCpu: !preview,
            ctx.RequestAborted,
            preview,
            cpuFallbackPath);

        if (ctx.RequestAborted.IsCancellationRequested)
            return Results.StatusCode(499);
        if (result is null)
            return Results.Json(new { error = "whisper_transcription_failed" }, statusCode: 503);

        if (preview)
        {
            if (!string.IsNullOrWhiteSpace(result.Text))
                previewCache.Store(new WhisperPreview(id, sessionId, language,
                    whisperModel.Path, audio, result.Text, Environment.TickCount64));
            // No speculative text crosses the service boundary.
            return Results.Json(new { backend = result.Backend, elapsedMs = result.ElapsedMs });
        }
        if (tagged)
            logger.LogInformation("Whisper preview covered={Covered} agreed={Agreed} reason={Reason} tailSamples={TailSamples} tailPeak={TailPeak:F4} tailRms={TailRms:F4}",
                coverage.Covered,
                entry is not null && string.Equals(entry.Text.Trim(), result.Text.Trim(), StringComparison.OrdinalIgnoreCase),
                coverage.Reason,
                entry is not null ? audio.Length - entry.Samples.Length : -1,
                coverage.MaxPeak,
                coverage.MaxRms);

        string usedModelKey = result.Backend == "desktop_cpu" && cpuWhisperModel is { Ready: true, Verified: true }
            ? cpuWhisperModel.Key
            : whisperModel.Key;
        logger.LogInformation("AudioTse /stt/finish completed: backend={Backend} model={Model} elapsedMs={ElapsedMs} samples={Samples} textLen={TextLen}",
            result.Backend, usedModelKey, result.ElapsedMs, audio.Length, result.Text.Length);

        return Results.Json(new
        {
            text = result.Text,
            backend = result.Backend,
            elapsedMs = result.ElapsedMs,
            model = usedModelKey,
            previewReason = tagged ? coverage.Reason : null
        });
    }
    catch (OperationCanceledException) when (ctx.RequestAborted.IsCancellationRequested)
    {
        return Results.StatusCode(499);
    }
}

app.MapPost("/stt/preload-gpu", async (HttpContext ctx) =>
{
    string requestedModel = ctx.Request.Headers["X-Whisper-Model"].ToString().Trim();
    string modelKey = string.IsNullOrEmpty(requestedModel) ? activeWhisperModelKey : requestedModel;
    var whisperModel = modelManager.InspectWhisper(modelKey);
    if (!whisperModel.Ready || !whisperModel.Verified)
    {
        return Results.Json(new { preloaded = false, whisperGpuLoaded = whisperEngine.IsGpuLoaded, error = whisperModel.Error ?? "whisper_model_unavailable" }, statusCode: 503);
    }
    activeWhisperModelKey = whisperModel.Key;
    bool loaded = await whisperEngine.PreloadGpuAsync(whisperModel.Path, ctx.RequestAborted);
    logger.LogInformation("AudioTse /stt/preload-gpu completed: model={Model} preloaded={Preloaded} whisperGpuLoaded={GpuLoaded}",
        whisperModel.Key, loaded, whisperEngine.IsGpuLoaded);
    return Results.Json(new { preloaded = loaded, whisperGpuLoaded = whisperEngine.IsGpuLoaded, model = whisperModel.Key });
});

app.MapPost("/stt/unload-gpu", async (HttpContext ctx) =>
{
    previewCache.Clear();
    await whisperEngine.UnloadGpuAsync(ctx.RequestAborted);
    return Results.Json(new { unloaded = true, whisperGpuLoaded = whisperEngine.IsGpuLoaded });
});

app.MapPost("/tse/unload", (IHostApplicationLifetime lifetime) =>
{
    logger.LogInformation("AudioTse full unload requested; releasing all models and exiting.");
    previewCache.Clear();
    parakeetEngine.Unload();
    canaryEngine.Unload();
    whisperEngine.UnloadAll();
    smartTurnEngine.Unload();
    engine.Unload();
    _ = Task.Run(async () =>
    {
        await Task.Delay(25);
        lifetime.StopApplication();
    });
    return Results.Json(new { unloaded = true });
});

await app.RunAsync();

sealed record TseSessionRequest(int SampleRate, string AnchorPcmBase64, float[]? AnchorEmbedding, int? MinFreeVramMiB);
