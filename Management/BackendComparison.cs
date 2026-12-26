using System.Diagnostics;
using System.Net;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Scheduling;

namespace LocalFirstAiGateway.Management;

public sealed partial class ModelLibrary
{
    public sealed record EngineMetrics(double ColdFirstMs, double WarmFirstMs, double RepeatFirstMs,
        double? TokensPerSecond, double? FreshPromptMs, double? RepeatPromptMs, double? CachedPercent,
        long? ResidentVramDeltaBytes, int ToolPasses, int ToolTrials, bool ToolsRejected);
    public sealed record BackendComparison(int Context, string Phase, EngineMetrics? Ollama=null, EngineMetrics? Native=null, VoiceResults? Voice=null);
    public static readonly HttpRequestOptionsKey<bool> BenchmarkBackend=new("Gateway.BenchmarkBackend");

    // The model job owns the gateway's local slot. Target each test request
    // explicitly so normal routing, discovery, HA settings and heartbeat never change.
    public async Task<Job> CompareBackends(Job job,RuntimeSettings cfg,DesktopProtection protection,
                                           Func<bool> allowed,CancellationToken ct,VoiceInput? voice=null,VoiceAudio? audio=null,
                                           Action<string>? onCancelReason=null,Func<string?>? blockReason=null) {
        if (job.Kind!=(voice==null ? "compare" : "voice") || !ValidModel(job.Model) || (upstream.Port==11437 && voice==null))
            throw new SettingsException("A paired dual desktop and a local model are required.");
        int context=voice?.Context ?? (cfg.WarmupContextTokens>0 ? cfg.WarmupContextTokens : cfg.NativeLlamaContextTokens);
        if (context<1024) throw new SettingsException("Set the warmup or native context to at least 1024 tokens for comparison.");
        using var limit=CancellationTokenSource.CreateLinkedTokenSource(ct);
        limit.CancelAfter(TimeSpan.FromMinutes(10));
        var comparison=new BackendComparison(context,"Checking shared weights");
        void Report(string phase) {
            comparison=comparison with {Phase=phase};
            Save(job with {Comparison=comparison});
        }
        try {
            Report(comparison.Phase);
            var run=new ComparisonRun(this,job.Model,context,protection,cfg.GpuAttributionMaxAgeSeconds,
                cfg.DesktopProtectionEnabled,cfg.ExternalGpuThresholdPercent,allowed,Report,onCancelReason,blockReason);
            if (voice!=null) {
                var engines=upstream.Port==11437 ? new[]{true} : new[]{!cfg.NativeLlamaEnabled,cfg.NativeLlamaEnabled};
                void Update(VoiceResults result,string phase) {
                    comparison=comparison with {Voice=result};
                    Report(phase);
                }
                await run.Voice(voice,cfg.VoiceResponseTargetWords,engines,audio,Update,limit.Token);
            }
            // Test the inactive backend first and finish on the configured one.
            else foreach (bool native in new[]{!cfg.NativeLlamaEnabled,cfg.NativeLlamaEnabled}) {
                var metrics=await run.Measure(native,limit.Token);
                comparison=native ? comparison with {Native=metrics} : comparison with {Ollama=metrics};
            }
            return job with {State="completed",Comparison=comparison with {Phase="Complete"}};
        } catch (OperationCanceledException) when (ct.IsCancellationRequested || limit.IsCancellationRequested) {
            return job with {State="cancelled",Error="Comparison cancelled or timed out.",Comparison=comparison};
        } catch (SettingsException e) {
            return job with {State="failed",Error=e.Message,Comparison=comparison};
        } catch (Exception e) when (e is IOException or HttpRequestException or JsonException or InvalidOperationException or OperationCanceledException) {
            return job with {State="failed",Error="Invalid or unavailable desktop response during comparison.",Comparison=comparison};
        }
    }

    sealed partial class ComparisonRun(ModelLibrary library,string model,int context,DesktopProtection protection,
                               int maxAge,bool protectionEnabled,int externalThreshold,Func<bool> allowed,Action<string> report,
                               Action<string>? onCancelReason=null,Func<string?>? blockReason=null)
    {
        string? manifest;
        sealed record Sample(double FirstMs,long? PromptNs,long? Cached,long? PromptTokens,long? Count,long? EvalNs);
        HttpRequestMessage Request(bool native,string path,object? body=null) {
            var req=new HttpRequestMessage(body==null ? HttpMethod.Get : HttpMethod.Post,new Uri(library.Endpoint,path));
            req.Options.Set(BenchmarkBackend,native);
            if (body!=null) req.Content=JsonContent.Create(body);
            return req;
        }
        Task<JsonNode> NativeState(CancellationToken ct) =>
            library.Read(Request(true,"native/benchmark",new {model}),ct);
        async Task<JsonArray> OllamaRunners(CancellationToken ct) =>
            (await library.Read(Request(false,"api/ps"),ct))["models"] as JsonArray ??
            throw new SettingsException("Missing Ollama runner inventory.");

        async Task CheckIdle(CancellationToken ct) {
            JsonNode state;
            try { state=await NativeState(ct); }
            catch (SettingsException) {
                throw new SettingsException("Cannot inspect the GGUF. Check the model and update the paired desktop agent.");
            }
            bool standalone=library.Endpoint.Port==11437;
            var tags=await library.Tags(standalone,ct);
            var tag=tags.SingleOrDefault(m=>Canonical(Str(m["name"]??m["model"])!)==model);
            var digest=Str(tag?["digest"])?.Replace("sha256:","",StringComparison.Ordinal);
            var expected=standalone ? digest : Str(state["digest"]);
            var accepted=new HashSet<string>(StringComparer.Ordinal);
            if (expected is {Length:64}) accepted.Add(expected);
            if (!standalone && state["digests"] is JsonArray list)
                foreach (var item in list)
                    if (Str(item)?.Replace("sha256:","",StringComparison.Ordinal) is {Length:64} alt) accepted.Add(alt);
            if (digest is not {Length:64} || !accepted.Contains(digest) || (manifest!=null && manifest!=digest))
                throw new SettingsException(standalone ? "Local GGUF missing or changed." : "Both engines must have the same verified local GGUF. Check the sharing status.");
            manifest=digest;
            if (state["loaded"]!=null || (!standalone && (await OllamaRunners(ct)).Count!=0))
                throw new SettingsException("Unload all desktop models before comparing. No existing runner was stopped.");
        }

        // Capture the first non-empty model output, including reasoning. Ignore
        // HTTP headers, empty role frames and the final statistics frame.
        async Task<Sample> Generate(bool native,string prompt,CancellationToken ct) {
            using var request=Request(native,"api/chat",new {model,stream=true,keep_alive="60s",
                messages=new[]{new {role="user",content=prompt}},
                options=new {temperature=0,num_ctx=context,num_predict=48}});
            long start=Stopwatch.GetTimestamp();
            using var response=await library.Transport.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,ct);
            if (!response.IsSuccessStatusCode) throw new SettingsException("Streaming benchmark request rejected by the desktop.");
            await using var input=await response.Content.ReadAsStreamAsync(ct);
            using var reader=new StreamReader(input,Encoding.UTF8);
            double? first=null;
            int bytes=0;
            while (await reader.ReadLineAsync(ct) is string line) {
                if ((bytes+=line.Length)>1024*1024) throw new SettingsException("Benchmark response too large.");
                if (line.Length==0) continue;
                var frame=JsonNode.Parse(line) ?? throw new JsonException();
                var message=frame["message"];
                if (message?["content"]?.ToString().Length>0 || message?["thinking"]?.ToString().Length>0)
                    first??=Stopwatch.GetElapsedTime(start).TotalMilliseconds;
                if (frame["done"]?.GetValue<bool>()==true && first.HasValue)
                    return new(first.Value,Long(frame["prompt_eval_duration"]),Long(frame["prompt_eval_cached_count"]),
                        Long(frame["prompt_eval_count"]),Long(frame["eval_count"]),Long(frame["eval_duration"]));
            }
            throw new SettingsException("Incomplete benchmark stream or no model output.");
        }

        async Task<bool?> Tool(bool native,string key,CancellationToken ct) {
            using var req=Request(native,"api/chat",new {model,stream=false,keep_alive="60s",
                messages=new[]{new {role="user",content=$"Call get_number exactly once with key {key}. Do not guess its result."}},
                tools=new[]{new {type="function",function=new {name="get_number",description="Read a number by key",
                    parameters=new {type="object",properties=new {key=new {type="string"}},required=new[]{"key"}}}}},
                options=new {temperature=0,num_ctx=context,num_predict=256}});
            using var response=await library.Transport.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct);
            if (response.StatusCode is HttpStatusCode.BadRequest or HttpStatusCode.UnprocessableEntity) return null;
            response.EnsureSuccessStatusCode();
            await response.Content.LoadIntoBufferAsync(1024*1024,ct);
            var doc=await response.Content.ReadFromJsonAsync<JsonObject>(ct);
            if (doc?["done"]?.GetValue<bool>()!=true) throw new SettingsException("Incomplete tool benchmark response.");
            if (doc["message"]?["tool_calls"] is not JsonArray {Count:1} calls ||
                calls[0]?["function"] is not JsonObject call || Str(call["name"])!="get_number") return false;
            return call["arguments"] is JsonObject {Count:1} args && Str(args["key"])==key;
        }

        async Task<long?> MemoryAfter(long boundary,CancellationToken ct) {
            // Wait for a complete telemetry window after the load or unload.
            if (protection.Memory(maxAge)==null) return null;
            while (Stopwatch.GetElapsedTime(boundary).TotalSeconds<7) {
                if (protection.Memory(maxAge,boundary) is {} sample) return sample.Used;
                await Task.Delay(150,ct);
            }
            return null;
        }

        async Task Cleanup(bool native) {
            // Never use the cancelled job token for cleanup, never unload all.
            using var timeout=new CancellationTokenSource(TimeSpan.FromSeconds(15));
            var ct=timeout.Token;
            try {
                var reply=await library.Read(Request(native,"api/generate",new {model,prompt="",stream=false,keep_alive=0}),ct);
                if (reply["done"]?.GetValue<bool>()!=true) throw new InvalidDataException();
                while (native ? (await NativeState(ct))["loaded"]!=null : (await OllamaRunners(ct)).Count!=0)
                    await Task.Delay(150,ct);
            } catch (Exception e) when (e is IOException or HttpRequestException or InvalidDataException or OperationCanceledException
                                       or SettingsException or JsonException or InvalidOperationException) {
                throw new SettingsException("Could not verify benchmark unload. Check desktop runners before retrying.");
            }
        }

        async Task Guard(CancellationTokenSource work) {
            long lastUnidentifiedStamp=0;
            int unidentifiedStreak=0;
            try {
                while (true) {
                    await Task.Delay(200,work.Token);
                    if (!allowed()) {
                        onCancelReason?.Invoke(blockReason?.Invoke() ?? "not_allowed");
                        work.Cancel();
                        return;
                    }
                    if (protectionEnabled && protection.CalibrationMemory(maxAge) is {} sample) {
                        if (sample.External>=externalThreshold && sample.ConfirmedExternal<externalThreshold) {
                            if (sample.Stamp!=lastUnidentifiedStamp) {
                                lastUnidentifiedStamp=sample.Stamp;
                                unidentifiedStreak++;
                            }
                            // A freshly spawned Ollama or llama.cpp runner is classified Unidentified for its first
                            // PDH observation window (born > windowStart). Allow up to 2 distinct samples to settle.
                            if (unidentifiedStreak>2) {
                                onCancelReason?.Invoke($"persistent_unidentified_gpu:{sample.Unidentified:0.#}%_streak_{unidentifiedStreak}");
                                work.Cancel();
                                return;
                            }
                        } else if (sample.Stamp!=lastUnidentifiedStamp) {
                            unidentifiedStreak=0;
                        }
                    }
                }
            } catch (OperationCanceledException) when (work.IsCancellationRequested) {}
        }

        async Task ConfirmResident(bool native,CancellationToken token) {
            var runner=native ? await NativeState(token) : (await OllamaRunners(token)).SingleOrDefault();
            if (runner is null || (native ? Str(runner["loaded"]) : Str(runner["name"]??runner["model"]))!=model ||
                Long(runner[native ? "context" : "context_length"])!=context)
                throw new SettingsException("Could not confirm the same resident model and context on both engines.");
        }

        async Task<T> WithIdle<T>(bool native,Func<CancellationToken,Task<T>> measure,CancellationToken ct,
                                  Func<CancellationToken,Task>? prepare=null) {
            using var work=CancellationTokenSource.CreateLinkedTokenSource(ct);
            var token=work.Token;
            var monitor=Guard(work);
            bool started=false;
            try {
                if(prepare!=null) await prepare(token);
                await CheckIdle(token);
                if (!allowed()) {
                    onCancelReason?.Invoke(blockReason?.Invoke() ?? "not_allowed_before_start");
                    throw new SettingsException("Desktop busy or protected.");
                }
                started=true;
                return await measure(token);
            } catch(OperationCanceledException) when (!ct.IsCancellationRequested && work.IsCancellationRequested) {
                throw new SettingsException("Comparison stopped for incoming work or desktop protection.");
            } finally {
                work.Cancel();
                try { await monitor; }
                finally { if (started) await Cleanup(native); }
            }
        }

        public async Task<EngineMetrics> Measure(bool native,CancellationToken ct) {
            void progress(string phase)=>report((native ? "llama.cpp" : "Ollama")+" · "+phase);
            progress("Checking idle desktop");
            long? baseline=null;
            return await WithIdle<EngineMetrics>(native,async token=>{
                progress("Cold start");
                var cold=await Generate(native,"List the first ten positive integers in order.",token);
                var loadedAt=Stopwatch.GetTimestamp();
                await ConfirmResident(native,token);
                progress("Testing prompt reuse");
                List<Sample> fresh=[],repeat=[];
                foreach (string topic in new[]{"forests","rivers","mountains"}) {
                    string prompt=$"Topic: {topic}. Read the entries and list the first ten numbers in order.\n"+
                        string.Concat(Enumerable.Range(1,12).Select(i=>$"Entry {i} describes {topic} in a field guide.\n"));
                    fresh.Add(await Generate(native,prompt,token));
                    repeat.Add(await Generate(native,prompt,token));
                }
                progress("Checking tool calls");
                int passes=0,trials=0; bool rejected=false;
                foreach(string key in new[]{"alpha","bravo","charlie"}) {
                    if (await Tool(native,key,token) is not bool ok) { rejected=true; break; }
                    trials++;
                    if (ok) passes++;
                }
                long? after=baseline==null ? null : await MemoryAfter(loadedAt,token);
                var warm=fresh.Concat(repeat).ToArray();
                double? speed=warm.All(s=>s.EvalNs>0 && s.Count>0) ? warm.Sum(s=>(double)s.Count!.Value)*1e9/warm.Sum(s=>(double)s.EvalNs!.Value) : null;
                double? cached=repeat.All(s=>s.PromptTokens>0 && s.Cached>=0 && s.Cached<=s.PromptTokens)
                    ? 100d*repeat.Sum(s=>s.Cached)/repeat.Sum(s=>s.PromptTokens) : null;
                static double Median(List<Sample> samples)=>samples.Select(s=>s.FirstMs).Order().ElementAt(1);
                static double? Prompt(List<Sample> samples)=>samples.All(s=>s.PromptNs!=null)
                    ? samples.Select(s=>s.PromptNs).Order().ElementAt(1)/1e6 : null;
                return new(cold.FirstMs,Median(fresh),Median(repeat),speed,Prompt(fresh),Prompt(repeat),
                    cached,after>=baseline ? after-baseline : null,passes,trials,rejected);
            },ct,async token=>{baseline=await MemoryAfter(Stopwatch.GetTimestamp(),token);});
        }
    }

    private HttpClient Transport=>client;
    private Uri Endpoint=>upstream;
}
