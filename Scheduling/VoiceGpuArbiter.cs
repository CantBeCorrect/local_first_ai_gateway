using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Audio;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Scheduling;

// All model loads already own localGate. The separate Windows lease serializes
// them with the last STT stage, which can run outside that gate.
public sealed class VoiceGpuArbiter(HttpClient client,string? token,ModelLibrary models,
    Func<(bool Online,string? EndpointUrl,AgentAudioTseReport? Report)> agent)
{
    volatile bool reserved;
    public bool Active=>reserved;

    public bool Supported(RuntimeSettings cfg) => cfg.VoiceGpuMode!="legacy" && token!=null &&
        agent() is (true,not null,{GpuArbitration:true});

    public async Task<IAsyncDisposable?> Reserve(string model,int? context,bool native,RuntimeSettings cfg,CancellationToken ct) {
        if(reserved || !Supported(cfg) || (native && cfg.NativeLlamaGpuLayers==0)) return null;
        var endpoint=agent().EndpointUrl ?? throw new HttpRequestException("Audio agent offline.");
        int budget=0;
        if(cfg.VoiceGpuMode=="auto") {
            budget=cfg.VoiceLlmReserveMiB;
            if(ColdLoadPlan.Parse(cfg.LocalPoolColdLoadPlans).TryGetValue(ModelLibrary.Canonical(model),out var plan)
                && plan.Context==context && cfg.NativeLlamaEnabled==native) {
                var current=(await models.Local(ct,true)).FirstOrDefault(m=>ModelLibrary.Canonical(m.Id)==plan.Model);
                // Never transfer calibration to a replaced model.
                if(plan.Matches(current?.Digest)) budget=Math.Max(budget,checked((int)(plan.PeakBytes/1048576)));
            }
        }
        var id=Guid.NewGuid();
        async Task Send(bool release,CancellationToken cancel) {
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(cancel);
            timeout.CancelAfter(TimeSpan.FromMilliseconds(release?1000:cfg.AudioDesktopSttTimeoutMs+1000));
            using var request=new HttpRequestMessage(HttpMethod.Post,endpoint.TrimEnd('/')+"/gpu/llm") {
                Content=new StringContent(JsonSerializer.Serialize(new {id,release,peakMiB=budget,
                    headroomMiB=cfg.LocalPoolHeadroomMiB,leaseSeconds=cfg.WarmupTimeoutSeconds,
                    allowConcurrentWhisper=cfg.VoiceGpuConcurrentWhisper}),Encoding.UTF8,"application/json")
            };
            request.Headers.Authorization=new AuthenticationHeaderValue("Bearer",token);
            using var response=await client.SendAsync(request,timeout.Token);
            response.EnsureSuccessStatusCode();
            if(!release) {
                var result=await response.Content.ReadFromJsonAsync<JsonObject>(timeout.Token);
                if(result?["reserved"]?.GetValue<bool>()!=true) throw new HttpRequestException("GPU reservation not confirmed.");
            }
        }
        var lease=new Lease(async ()=>{
            try { await Send(true,CancellationToken.None); }
            catch(Exception e) when(e is OperationCanceledException or HttpRequestException or IOException) { } // Expires on Windows.
            finally { reserved=false; }
        });
        try {
            await Send(false,ct);
            reserved=true;
            return lease;
        } catch { await lease.DisposeAsync(); throw; }
    }

    // Catch implicit loads too (raw model calls, embeddings, benchmark jobs).
    // Only inspect local requests. No caller-supplied headers control leases.
    public async Task<IAsyncDisposable?> ForRequest(HttpRequestMessage req,bool native,RuntimeSettings cfg,CancellationToken ct) {
        if(reserved || !Supported(cfg) || (native && cfg.NativeLlamaGpuLayers==0) || req.Content==null) return null;
        using var doc=JsonDocument.Parse(await req.Content.ReadAsByteArrayAsync(ct));
        var body=doc.RootElement;
        if(body.ValueKind!=JsonValueKind.Object || !body.TryGetProperty("model",out var tag) ||
           tag.ValueKind!=JsonValueKind.String || tag.GetString() is not string model) return null;
        var path=req.RequestUri!.AbsolutePath;
        if(path=="/api/generate" && body.TryGetProperty("keep_alive",out var keep) && keep.ToString() is "0" or "0s" &&
           body.TryGetProperty("prompt",out var prompt) && prompt.ToString()=="") return null;
        int? context=body.TryGetProperty("options",out var opt) && opt.ValueKind==JsonValueKind.Object &&
            opt.TryGetProperty("num_ctx",out var num) && num.ValueKind==JsonValueKind.Number && num.TryGetInt32(out int n)
            ? n : native ? (cfg.WarmupContextTokens>0?cfg.WarmupContextTokens:cfg.NativeLlamaContextTokens) : null;
        if(path is "/api/chat" or "/api/generate" or "/v1/chat/completions" or "/v1/completions") {
            var running=await models.RunningWithContext(model,context,native,ct);
            if(running) return null;
        }
        return await Reserve(model,context,native,cfg,ct);
    }

    sealed class Lease(Func<Task> release):IAsyncDisposable {
        public ValueTask DisposeAsync()=>new(release());
    }
}
