using System.Globalization;
using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Routing;

// Only the local inference client gets this handler. Never send the desktop
// credential to a provider, a registry, or even the Ollama listener.
internal sealed class NativeDesktopTransport(Uri upstream, string? token, Func<RuntimeSettings> settings) : DelegatingHandler
{
    volatile Task release = Task.CompletedTask;
    readonly string? key = string.IsNullOrEmpty(token) ? null :
        Convert.ToBase64String(SHA256.HashData(Encoding.UTF8.GetBytes("lfag-native-v1|" + token)));

    void Target(HttpRequestMessage request, string path) {
        if (key is null) throw new HttpRequestException("Native inference requires a paired desktop agent.");
        request.RequestUri = new UriBuilder("http", upstream.Host, 11437, path).Uri;
        request.Headers.Host = null;
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", key);
    }

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct) {
        var uri = request.RequestUri!;
        if (uri.Scheme != upstream.Scheme || uri.Host != upstream.Host || uri.Port != upstream.Port)
            return await base.SendAsync(request, ct);
        // Keep a rapid toggle or a new Ollama request from racing the previous
        // worker's shutdown. No network wait under the admission lock.
        await release.WaitAsync(ct);
        var cfg = settings();
        if (cfg.NativeLlamaEnabled) {
            var path = uri.AbsolutePath.TrimEnd('/');
            if (path is "/api/chat" or "/api/generate" or "/api/ps" or "/api/version" or "/v1/chat/completions" or "/v1/completions"
                or "/api/tags" or "/api/show" or "/api/pull" or "/api/delete" or "/v1/models"
                or "/api/embed" or "/api/embeddings" or "/v1/embeddings" || path.StartsWith("/v1/models/",StringComparison.Ordinal)) {
                Target(request, path);
                void Set(string name, int value) {
                    request.Headers.Remove(name);
                    request.Headers.Add(name, value.ToString(CultureInfo.InvariantCulture));
                }
                Set("X-Native-Layers", cfg.NativeLlamaGpuLayers);
                Set("X-Native-Threads", cfg.NativeLlamaThreads);
                Set("X-Native-Context", cfg.WarmupContextTokens > 0 ? cfg.WarmupContextTokens : cfg.NativeLlamaContextTokens);
                Set("X-Native-Keep", cfg.KeepAliveSeconds);
            } else if (path == "/v1/responses") {
                return new HttpResponseMessage(System.Net.HttpStatusCode.NotImplemented) {
                    Content = JsonContent.Create(new {error="Use chat completions with native llama.cpp."})
                };
            }
        }
        return await base.SendAsync(request, ct);
    }

    public Task UnloadAsync(ILogger log) => release = ReleaseWorkerAsync(log);

    async Task ReleaseWorkerAsync(ILogger log) {
        try {
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(5));
            using var request = new HttpRequestMessage(HttpMethod.Post, (Uri?)null);
            Target(request, "/native/unload");
            using var response = await base.SendAsync(request, timeout.Token);
            response.EnsureSuccessStatusCode();
        } catch (Exception ex) when (ex is HttpRequestException or OperationCanceledException or ObjectDisposedException) {
            log.LogWarning("Native desktop unload unavailable. The worker will expire on its idle timer.");
        }
    }
}
