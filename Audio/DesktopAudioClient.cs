using System.Net;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;

namespace LocalFirstAiGateway.Audio;

public sealed record TseModelDownloadResult(
    bool Ready,
    bool Verified,
    long SizeBytes,
    string? Sha256,
    string? Error,
    bool ModelLoaded = false,
    string? Provider = null,
    bool SmartTurnReady = false,
    string? SmartTurnError = null,
    bool WhisperReady = false,
    string? WhisperModel = null,
    string? WhisperError = null);

public sealed record DesktopSmartTurnResponse(
    float Probability,
    double ElapsedMs,
    string Backend);

public sealed record EarlyDecode(Guid Id, bool Preview, bool Reuse = false);

public sealed record DesktopSttResult(
    string Text,
    string Backend,
    double ElapsedMs,
    string? Error = null, bool Reused = false, string? PreviewReason = null);

public interface IDesktopAudioClient
{
    Task<string?> StartSessionAsync(
        string endpointUrl,
        string? bearerToken,
        ReadOnlyMemory<byte> anchorPcm16,
        float[]? anchorEmbedding,
        int minFreeVramMiB,
        TimeSpan timeout,
        CancellationToken ct);

    Task<(byte[]? CleanedPcm16, string? FailReason)> ProcessChunkAsync(
        string endpointUrl,
        string? bearerToken,
        string sessionId,
        ReadOnlyMemory<byte> mixedPcm16,
        int minFreeVramMiB,
        TimeSpan timeout,
        CancellationToken ct);

    Task UnloadAsync(
        string endpointUrl,
        string? bearerToken,
        TimeSpan timeout,
        CancellationToken ct);

    Task<TseModelDownloadResult?> DownloadModelAsync(
        string endpointUrl,
        string? bearerToken,
        TimeSpan timeout,
        CancellationToken ct) => Task.FromResult<TseModelDownloadResult?>(null);

    Task<TseModelDownloadResult?> DownloadModelAsync(
        string endpointUrl,
        string? bearerToken,
        string? whisperModel,
        TimeSpan timeout,
        CancellationToken ct) => DownloadModelAsync(endpointUrl, bearerToken, timeout, ct);

    Task<DesktopSmartTurnResponse?> EvaluateDesktopSmartTurnAsync(
        string endpointUrl,
        string? bearerToken,
        string? sessionId,
        ReadOnlyMemory<byte> trailingPcm16,
        TimeSpan timeout,
        CancellationToken ct) => Task.FromResult<DesktopSmartTurnResponse?>(null);

    Task<DesktopSmartTurnResponse?> EvaluateDesktopSmartTurnAsync(
        string endpointUrl,
        string? bearerToken,
        string? sessionId,
        ReadOnlyMemory<byte> trailingPcm16,
        int trimTrailingSamples,
        TimeSpan timeout,
        CancellationToken ct) => EvaluateDesktopSmartTurnAsync(endpointUrl, bearerToken, sessionId, trailingPcm16, timeout, ct);

    Task<DesktopSttResult?> FinishDesktopSttAsync(
        string endpointUrl,
        string? bearerToken,
        string? sessionId,
        ReadOnlyMemory<byte> fallbackPcm16,
        string? language,
        string mode,
        string model,
        int minFreeVramMiB,
        TimeSpan timeout,
        CancellationToken ct, EarlyDecode? early = null) => Task.FromResult<DesktopSttResult?>(null);

    Task<bool> PreloadDesktopWhisperGpuAsync(
        string endpointUrl,
        string? bearerToken,
        string model,
        int minFreeVramMiB,
        TimeSpan timeout,
        CancellationToken ct) => Task.FromResult(false);

    Task UnloadDesktopWhisperGpuAsync(
        string endpointUrl,
        string? bearerToken,
        TimeSpan timeout,
        CancellationToken ct) => Task.CompletedTask;
}

/// <summary>
/// HTTP client talking to the Windows Agent's authenticated AudioTse proxy
/// (Stage 4 VoxLock TSE, Stage 2 Desktop Smart Turn, and Desktop Whisper GPU/CPU STT).
/// Always fail-open: every call is strictly bounded by timeout and never triggers PC wake.
/// </summary>
public sealed class HttpDesktopAudioClient(HttpClient http) : IDesktopAudioClient
{
    public async Task<string?> StartSessionAsync(
        string endpointUrl,
        string? bearerToken,
        ReadOnlyMemory<byte> anchorPcm16,
        float[]? anchorEmbedding,
        int minFreeVramMiB,
        TimeSpan timeout,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);

        try
        {
            var payload = new
            {
                sampleRate = AudioConstants.SampleRate,
                anchorPcmBase64 = Convert.ToBase64String(anchorPcm16.Span),
                anchorEmbedding,
                minFreeVramMiB
            };
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + "/tse/session")
            {
                Content = new StringContent(JsonSerializer.Serialize(payload), Encoding.UTF8, "application/json")
            };
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            req.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", minFreeVramMiB.ToString());
            req.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", Math.Clamp((int)timeout.TotalMilliseconds, 30, 2000).ToString());

            using var resp = await http.SendAsync(req, cts.Token);
            if (!resp.IsSuccessStatusCode) return null;
            using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync(cts.Token));
            return doc.RootElement.TryGetProperty("sessionId", out var sid) && sid.ValueKind == JsonValueKind.String
                ? sid.GetString()
                : null;
        }
        catch (Exception) when (!ct.IsCancellationRequested)
        {
            return null;
        }
    }

    public async Task<(byte[]? CleanedPcm16, string? FailReason)> ProcessChunkAsync(
        string endpointUrl,
        string? bearerToken,
        string sessionId,
        ReadOnlyMemory<byte> mixedPcm16,
        int minFreeVramMiB,
        TimeSpan timeout,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);

        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + "/tse/chunk")
            {
                Content = new ByteArrayContent(mixedPcm16.ToArray())
            };
            req.Content.Headers.ContentType = new MediaTypeHeaderValue("application/octet-stream");
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            req.Headers.TryAddWithoutValidation("X-Tse-Session-Id", sessionId);
            req.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", minFreeVramMiB.ToString());
            req.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", Math.Clamp((int)timeout.TotalMilliseconds, 30, 2000).ToString());

            using var resp = await http.SendAsync(req, cts.Token);
            if (resp.StatusCode == HttpStatusCode.ServiceUnavailable)
            {
                var body = await resp.Content.ReadAsStringAsync(cts.Token);
                if (body.Contains("vram_insufficient", StringComparison.OrdinalIgnoreCase))
                    return (null, "vram_insufficient");
                if (body.Contains("desktop_protected", StringComparison.OrdinalIgnoreCase))
                    return (null, "desktop_protected");
                if (body.Contains("tse_model_unavailable", StringComparison.OrdinalIgnoreCase))
                    return (null, "tse_model_missing");
                if (body.Contains("tse_warming", StringComparison.OrdinalIgnoreCase))
                    return (null, "tse_warming");
                return (null, "tse_unavailable");
            }
            if (!resp.IsSuccessStatusCode)
                return (null, $"http_{(int)resp.StatusCode}");

            var cleaned = await resp.Content.ReadAsByteArrayAsync(cts.Token);
            if (cleaned.Length == 0 || (cleaned.Length % 2) != 0)
                return (null, "invalid_pcm");
            return (cleaned, null);
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            return (null, "timeout");
        }
        catch (Exception) when (!ct.IsCancellationRequested)
        {
            return (null, "error");
        }
    }

    public Task<DesktopSmartTurnResponse?> EvaluateDesktopSmartTurnAsync(
        string endpointUrl,
        string? bearerToken,
        string? sessionId,
        ReadOnlyMemory<byte> trailingPcm16,
        TimeSpan timeout,
        CancellationToken ct) =>
        EvaluateDesktopSmartTurnAsync(endpointUrl, bearerToken, sessionId, trailingPcm16, 0, timeout, ct);

    public async Task<DesktopSmartTurnResponse?> EvaluateDesktopSmartTurnAsync(
        string endpointUrl,
        string? bearerToken,
        string? sessionId,
        ReadOnlyMemory<byte> trailingPcm16,
        int trimTrailingSamples,
        TimeSpan timeout,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);

        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + "/audio/smart-turn")
            {
                Content = new ByteArrayContent(trailingPcm16.IsEmpty ? [] : trailingPcm16.ToArray())
            };
            req.Content.Headers.ContentType = new MediaTypeHeaderValue("application/octet-stream");
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            if (!string.IsNullOrEmpty(sessionId))
                req.Headers.TryAddWithoutValidation("X-Tse-Session-Id", sessionId);
            if (trimTrailingSamples > 0)
                req.Headers.TryAddWithoutValidation("X-Smart-Turn-Trim-Samples", trimTrailingSamples.ToString());
            req.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", Math.Clamp((int)timeout.TotalMilliseconds, 30, 2000).ToString());

            using var resp = await http.SendAsync(req, cts.Token);
            if (!resp.IsSuccessStatusCode) return null;
            using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync(cts.Token));
            var root = doc.RootElement;
            if (!root.TryGetProperty("probability", out var probEl) || !probEl.TryGetSingle(out var prob) || !float.IsFinite(prob))
                return null;
            double elapsedMs = root.TryGetProperty("elapsedMs", out var emEl) && emEl.TryGetDouble(out var em) ? em : 0;
            string backend = root.TryGetProperty("backend", out var bEl) && bEl.ValueKind == JsonValueKind.String
                ? bEl.GetString() ?? "desktop_cpu"
                : "desktop_cpu";
            return new DesktopSmartTurnResponse(prob, elapsedMs, backend);
        }
        catch (Exception) when (!ct.IsCancellationRequested)
        {
            return null;
        }
    }

    public async Task<DesktopSttResult?> FinishDesktopSttAsync(
        string endpointUrl,
        string? bearerToken,
        string? sessionId,
        ReadOnlyMemory<byte> fallbackPcm16,
        string? language,
        string mode,
        string model,
        int minFreeVramMiB,
        TimeSpan timeout,
        CancellationToken ct, EarlyDecode? early = null)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);

        try
        {
            string path = early?.Preview == true ? "/stt/preview" : "/stt/finish";
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + path)
            {
                Content = new ByteArrayContent(fallbackPcm16.IsEmpty ? [] : fallbackPcm16.ToArray())
            };
            req.Content.Headers.ContentType = new MediaTypeHeaderValue("application/octet-stream");
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            if (!string.IsNullOrEmpty(sessionId))
                req.Headers.TryAddWithoutValidation("X-Tse-Session-Id", sessionId);
            if (early is not null)
            {
                req.Headers.TryAddWithoutValidation("X-Stt-Preview-Id", early.Id.ToString("N"));
                if (early.Reuse) req.Headers.TryAddWithoutValidation("X-Stt-Reuse", "1");
            }
            if (!string.IsNullOrEmpty(language))
                req.Headers.TryAddWithoutValidation("X-Stt-Language", language);
            req.Headers.TryAddWithoutValidation("X-Stt-Mode", string.IsNullOrEmpty(mode) ? "gpu_then_cpu" : mode);
            if (!string.IsNullOrEmpty(model))
                req.Headers.TryAddWithoutValidation("X-Stt-Model", model);
            req.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", minFreeVramMiB.ToString());
            req.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", Math.Clamp((int)timeout.TotalMilliseconds, 500, 10000).ToString());

            using var resp = await http.SendAsync(req, cts.Token);
            var raw = await resp.Content.ReadAsStringAsync(cts.Token);
            if (!resp.IsSuccessStatusCode)
                return new DesktopSttResult("", "desktop_error", 0, $"http_{(int)resp.StatusCode}");

            using var doc = JsonDocument.Parse(raw);
            var root = doc.RootElement;
            string text = root.TryGetProperty("text", out var tEl) && tEl.ValueKind == JsonValueKind.String ? tEl.GetString() ?? "" : "";
            string backend = root.TryGetProperty("backend", out var bEl) && bEl.ValueKind == JsonValueKind.String ? bEl.GetString() ?? "desktop_cpu" : "desktop_cpu";
            double elapsedMs = root.TryGetProperty("elapsedMs", out var emEl) && emEl.TryGetDouble(out var em) ? em : 0;
            bool reused = root.TryGetProperty("reused", out var hit) && hit.ValueKind == JsonValueKind.True;
            string? previewReason = root.TryGetProperty("previewReason", out var prEl) && prEl.ValueKind == JsonValueKind.String ? prEl.GetString() : null;
            return new DesktopSttResult(text, backend, elapsedMs, Reused: reused, PreviewReason: previewReason);
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            return new DesktopSttResult("", "desktop_timeout", 0, "timeout");
        }
        catch (Exception ex) when (!ct.IsCancellationRequested)
        {
            return new DesktopSttResult("", "desktop_error", 0, ex.GetType().Name);
        }
    }

    public async Task UnloadDesktopWhisperGpuAsync(
        string endpointUrl,
        string? bearerToken,
        TimeSpan timeout,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);
        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + "/stt/unload-gpu");
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            using var _ = await http.SendAsync(req, cts.Token);
        }
        catch
        {
            // Best-effort VRAM release; never block Ollama model loads or desktop protection.
        }
    }

    public async Task UnloadAsync(
        string endpointUrl,
        string? bearerToken,
        TimeSpan timeout,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);
        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + "/tse/unload");
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            using var resp = await http.SendAsync(req, cts.Token);
        }
        catch
        {
            // Best-effort unload; never block Ollama model swaps.
        }
    }

    public async Task<bool> PreloadDesktopWhisperGpuAsync(
        string endpointUrl,
        string? bearerToken,
        string model,
        int minFreeVramMiB,
        TimeSpan timeout,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);
        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + "/stt/preload-gpu");
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            if (!string.IsNullOrWhiteSpace(model))
                req.Headers.TryAddWithoutValidation("X-Whisper-Model", model);
            req.Headers.TryAddWithoutValidation("X-Tse-Min-Free-Vram-MiB", minFreeVramMiB.ToString());
            using var resp = await http.SendAsync(req, cts.Token);
            if (!resp.IsSuccessStatusCode) return false;
            using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync(cts.Token));
            return doc.RootElement.TryGetProperty("whisperGpuLoaded", out var wg) && wg.ValueKind == JsonValueKind.True;
        }
        catch (Exception) when (!ct.IsCancellationRequested)
        {
            return false;
        }
    }

    public Task<TseModelDownloadResult?> DownloadModelAsync(
        string endpointUrl,
        string? bearerToken,
        TimeSpan timeout,
        CancellationToken ct) => DownloadModelAsync(endpointUrl, bearerToken, whisperModel: null, timeout, ct);

    public async Task<TseModelDownloadResult?> DownloadModelAsync(
        string endpointUrl,
        string? bearerToken,
        string? whisperModel,
        TimeSpan timeout,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);
        try
        {
            var payload = string.IsNullOrWhiteSpace(whisperModel)
                ? "{}"
                : JsonSerializer.Serialize(new { whisperModel });
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + "/models/download")
            {
                Content = new StringContent(payload, Encoding.UTF8, "application/json")
            };
            if (!string.IsNullOrEmpty(bearerToken))
                req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearerToken);
            using var resp = await http.SendAsync(req, cts.Token);
            var text = await resp.Content.ReadAsStringAsync(cts.Token);
            if (!resp.IsSuccessStatusCode)
                return new TseModelDownloadResult(false, false, 0, null, $"http_{(int)resp.StatusCode}");
            using var doc = JsonDocument.Parse(text);
            var root = doc.RootElement;
            bool ready = root.TryGetProperty("ready", out var r) && r.ValueKind == JsonValueKind.True;
            bool verified = root.TryGetProperty("verified", out var v) && v.ValueKind == JsonValueKind.True;
            long size = root.TryGetProperty("sizeBytes", out var s) && s.TryGetInt64(out var sb) ? sb : 0;
            string? sha = root.TryGetProperty("sha256", out var h) && h.ValueKind == JsonValueKind.String ? h.GetString() : null;
            string? err = root.TryGetProperty("error", out var e) && e.ValueKind == JsonValueKind.String ? e.GetString() : null;
            bool loaded = root.TryGetProperty("modelLoaded", out var ml) && ml.ValueKind == JsonValueKind.True;
            string? prov = root.TryGetProperty("provider", out var pv) && pv.ValueKind == JsonValueKind.String ? pv.GetString() : null;
            bool stReady = root.TryGetProperty("smartTurnReady", out var str) && str.ValueKind == JsonValueKind.True;
            string? stErr = root.TryGetProperty("smartTurnError", out var ste) && ste.ValueKind == JsonValueKind.String ? ste.GetString() : null;
            bool wReady = root.TryGetProperty("whisperReady", out var wr) && wr.ValueKind == JsonValueKind.True;
            string? wModel = root.TryGetProperty("whisperModel", out var wm) && wm.ValueKind == JsonValueKind.String ? wm.GetString() : null;
            string? wErr = root.TryGetProperty("whisperError", out var we) && we.ValueKind == JsonValueKind.String ? we.GetString() : null;
            return new TseModelDownloadResult(ready, verified, size, sha, err, loaded, prov, stReady, stErr, wReady, wModel, wErr);
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            return new TseModelDownloadResult(false, false, 0, null, "timeout");
        }
        catch (Exception ex) when (!ct.IsCancellationRequested)
        {
            return new TseModelDownloadResult(false, false, 0, null, ex.GetType().Name);
        }
    }
}
