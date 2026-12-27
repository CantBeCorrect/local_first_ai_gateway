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

    public Scheduling.VoiceGpuArbiter? Gpu { get; set; }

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
        var cfg = settings();
        // Backend overrides are in-process options, never client-supplied headers.
        bool native = request.Method == HttpMethod.Get && uri.AbsolutePath == "/api/tags" &&
            request.Options.TryGetValue(ModelLibrary.InventoryBackend, out bool target) ? target : cfg.NativeLlamaEnabled;
        if (request.Options.TryGetValue(ModelLibrary.BenchmarkBackend,out bool engine)) {
            if (uri.AbsolutePath is not ("/api/chat" or "/api/generate" or "/api/ps" or "/api/tags" or "/native/benchmark") ||
                (!engine && uri.AbsolutePath=="/native/benchmark"))
                throw new HttpRequestException("Invalid benchmark endpoint.");
            if (uri.AbsolutePath=="/native/benchmark") {
                Target(request,uri.AbsolutePath);
                return await base.SendAsync(request,ct);
            }
            native=engine;
        }
        await using var reservation = Gpu!=null && request.Method==HttpMethod.Post &&
            uri.AbsolutePath.TrimEnd('/') is "/api/chat" or "/api/generate" or "/v1/chat/completions" or "/v1/completions"
                or "/api/embed" or "/api/embeddings" or "/v1/embeddings"
            ? await Gpu.ForRequest(request,native,cfg,ct) : null;
        void SetHeader(string name, string value) {
            request.Headers.Remove(name);
            request.Headers.Add(name, value);
        }
        void SetInt(string name, int value) => SetHeader(name, value.ToString(CultureInfo.InvariantCulture));
        void SetMoeHeaders() {
            int baseReserve = cfg.NativeLlamaMoeVramReserveMiB > 0
                ? cfg.NativeLlamaMoeVramReserveMiB
                : Math.Max(1536, cfg.LocalPoolHeadroomMiB);
            int whisperCushion = cfg.VoiceGpuConcurrentWhisper && cfg.AudioDesktopSttEnabled && cfg.AudioDesktopSttGpuEnabled
                ? cfg.AudioDesktopSttMinFreeVramMiB : 0;
            int effectiveReserve = Math.Clamp(baseReserve + whisperCushion, 1024, 131072);
            SetHeader("X-Native-Moe-Mode", cfg.NativeLlamaMoeCacheMode);
            SetInt("X-Native-Moe-Cache-MiB", cfg.NativeLlamaMoeCacheMiB);
            SetInt("X-Native-Moe-Cpu-Layers", cfg.NativeLlamaMoeCpuLayers);
            SetInt("X-Native-Moe-Cpu-Share", cfg.NativeLlamaMoeCacheCpuSharePercent);
            SetInt("X-Native-Moe-Reserve-MiB", effectiveReserve);
            SetInt("X-Native-Moe-Warmup", cfg.NativeLlamaMoeCacheWarmup ? 1 : 0);
            SetHeader("X-Native-Moe-Direct-Io", cfg.NativeLlamaMoeDirectIo);
        }
        if (uri.AbsolutePath=="/native/prefill" && request.Method==HttpMethod.Post &&
            request.Options.TryGetValue(ModelLibrary.NativePrefill,out bool benchmark)) {
            if(!benchmark && (!cfg.NativeLlamaEnabled || !cfg.VoicePrefillEnabled)) throw new HttpRequestException("Native prefill disabled.");
            Target(request,uri.AbsolutePath);
            SetInt("X-Native-Threads",cfg.NativeLlamaThreads);
            SetInt("X-Native-Layers",cfg.NativeLlamaGpuLayers);
            SetInt("X-Native-Limit",cfg.VoicePrefillMaxTokens);
            SetInt("X-Native-Batch",cfg.VoicePrefillBatchTokens);
            SetInt("X-Native-Fresh",!benchmark && cfg.VoicePrefillColdOnly ? 1 : 0);
            SetMoeHeaders();
            return await base.SendAsync(request,ct);
        }
        if (native) {
            var path = uri.AbsolutePath.TrimEnd('/');
            if (path is "/api/chat" or "/api/generate" or "/api/ps" or "/api/version" or "/v1/chat/completions" or "/v1/completions"
                or "/api/tags" or "/api/show" or "/api/pull" or "/api/delete" or "/v1/models"
                or "/api/embed" or "/api/embeddings" or "/v1/embeddings" || path.StartsWith("/v1/models/",StringComparison.Ordinal)) {
                Target(request, path);
                SetInt("X-Native-Layers", cfg.NativeLlamaGpuLayers);
                SetInt("X-Native-Threads", cfg.NativeLlamaThreads);
                SetInt("X-Native-Context", cfg.WarmupContextTokens > 0 ? cfg.WarmupContextTokens : cfg.NativeLlamaContextTokens);
                SetInt("X-Native-Keep", cfg.KeepAliveSeconds);
                SetMoeHeaders();
            } else if (path == "/v1/responses") {
                return new HttpResponseMessage(System.Net.HttpStatusCode.NotImplemented) {
                    Content = JsonContent.Create(new {error="Use chat completions with native llama.cpp."})
                };
            }
        }
        return await base.SendAsync(request, ct);
    }

    public async Task DrainAsync(CancellationToken ct) {
        using var request=new HttpRequestMessage(HttpMethod.Post,(Uri?)null);
        Target(request,"/native/drain");
        using var response=await base.SendAsync(request,ct);
        response.EnsureSuccessStatusCode();
    }

    public async Task ShareAsync(CancellationToken ct) {
        using var request = new HttpRequestMessage(HttpMethod.Post, (Uri?)null);
        Target(request, "/native/share");
        using var response = await base.SendAsync(request, ct);
        // Older dual-service agents have no registration endpoint.
        if (response.StatusCode != System.Net.HttpStatusCode.NotFound) response.EnsureSuccessStatusCode();
    }

    public async Task UnloadAsync(CancellationToken ct) {
        using var request = new HttpRequestMessage(HttpMethod.Post, (Uri?)null);
        Target(request, "/native/unload");
        using var response = await base.SendAsync(request, ct);
        response.EnsureSuccessStatusCode();
    }
}
