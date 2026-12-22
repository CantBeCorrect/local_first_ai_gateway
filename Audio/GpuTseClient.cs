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
    string? Provider = null);

public interface IGpuTseClient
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
}

/// <summary>
/// HTTP client talking to the Windows Agent's authenticated Stage 4 GPU Target Speaker Extraction proxy.
/// Always fail-open: every call is strictly bounded by AudioGpuTseTimeoutMs and never triggers PC wake.
/// </summary>
public sealed class HttpGpuTseClient(HttpClient http) : IGpuTseClient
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
            req.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", Math.Clamp((int)timeout.TotalMilliseconds, 30, 1000).ToString());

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
            req.Headers.TryAddWithoutValidation("X-Tse-Timeout-Ms", Math.Clamp((int)timeout.TotalMilliseconds, 30, 1000).ToString());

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

    public async Task<TseModelDownloadResult?> DownloadModelAsync(
        string endpointUrl,
        string? bearerToken,
        TimeSpan timeout,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);
        try
        {
            using var req = new HttpRequestMessage(HttpMethod.Post, endpointUrl.TrimEnd('/') + "/models/download")
            {
                Content = new StringContent("{}", Encoding.UTF8, "application/json")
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
            return new TseModelDownloadResult(ready, verified, size, sha, err, loaded, prov);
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
