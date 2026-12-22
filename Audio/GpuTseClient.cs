using System.Net;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;

namespace LocalFirstAiGateway.Audio;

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

            using var resp = await http.SendAsync(req, cts.Token);
            if (resp.StatusCode == HttpStatusCode.ServiceUnavailable)
            {
                var body = await resp.Content.ReadAsStringAsync(cts.Token);
                if (body.Contains("vram_insufficient", StringComparison.OrdinalIgnoreCase))
                    return (null, "vram_insufficient");
                if (body.Contains("desktop_protected", StringComparison.OrdinalIgnoreCase))
                    return (null, "desktop_protected");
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
}
