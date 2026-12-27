using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.Logging;
using System.Diagnostics;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

internal sealed class NativeDesktop : IAsyncDisposable
{
    readonly WebApplication app;
    readonly string binary, verifierPath;
    readonly HttpClient hub;
    readonly NativeLibraryStore library;
    readonly OllamaSharing? sharing;
    readonly Func<string?>? cudaDir;
    readonly Action<string>? log;
    readonly SemaphoreSlim mutations=new(1,1);
    readonly SemaphoreSlim gate = new(1,1);
    readonly Timer expiry;
    readonly CancellationTokenSource stopping = new();
    sealed class NativeRequestRejectedException(string message) : Exception(message);
    sealed record MoeConfig(string Mode,int CacheMiB,int CpuLayers,int CpuSharePercent,int ReserveMiB,bool Warmup,string DirectIo);
    static readonly MoeConfig MoeInactive=new("off",0,-1,0,0,true,"auto");
    sealed record Load(NativeModel Model,int Context,int Layers,int Threads,string Mode="chat",string? CudaDir=null,MoeConfig? Moe=null);
    volatile Load? resident;
    Process? worker;
    bool supportsTools,generated;
    string? lastPrefixHash;
    long activeMoeCacheMiB;
    long idleUntil;

    NativeDesktop(IPAddress address,int port,string root,string binary,string verifierPath,HttpMessageHandler? downloadHandler=null,OllamaSharing? sharing=null,Func<string?>? cudaDir=null,Action<string>? log=null) {
        hub=new HttpClient(downloadHandler ?? new SocketsHttpHandler {AllowAutoRedirect=false,UseProxy=false,UseCookies=false,
            ConnectTimeout=TimeSpan.FromSeconds(15)}) {Timeout=Timeout.InfiniteTimeSpan};
        this.sharing=sharing;
        this.cudaDir=cudaDir;
        this.log=log;
        library=new NativeLibraryStore(root,binary,hub);
        this.binary=binary; this.verifierPath=verifierPath;
        var builder=WebApplication.CreateSlimBuilder();
        builder.Logging.ClearProviders();
        builder.WebHost.ConfigureKestrel(server => {
            server.AddServerHeader=false;
            server.Limits.MaxRequestBodySize=64*1024*1024;
            server.Listen(address,port);
        });
        app=builder.Build();
        app.Run(Handle);
        expiry=new Timer(_ => {
            if (!gate.Wait(0)) return;
            try { if (worker != null && (worker.HasExited || Environment.TickCount64 >= idleUntil)) Stop(); }
            finally { gate.Release(); }
        },null,1000,1000);
    }

    public static async Task<NativeDesktop> StartAsync(IPAddress address,int port,string root,string binary,string verifierPath,HttpMessageHandler? downloadHandler=null,OllamaSharing? sharing=null,Func<string?>? cudaDir=null,Action<string>? log=null) {
        var host=new NativeDesktop(address,port,root,binary,verifierPath,downloadHandler,sharing,cudaDir,log);
        try { await host.app.StartAsync(); return host; }
        catch { await host.DisposeAsync(); throw; }
    }

    // Backfill older native downloads after the managed Ollama listener starts.
    // Hashing old files never occupies the generation slot.
    public async Task ShareExisting() {
        if (sharing is null) return;
        var ct=stopping.Token;
        await mutations.WaitAsync(ct);
        try {
            foreach (var model in library.List().Where(m=>m.Source=="huggingface")) {
                ct.ThrowIfCancellationRequested();
                await sharing.Register(model,false,ct);
            }
        } finally { mutations.Release(); }
    }

    public async ValueTask DisposeAsync() {
        stopping.Cancel();
        await expiry.DisposeAsync();
        await gate.WaitAsync();
        try { Stop(); } finally { gate.Release(); }
        await app.StopAsync();
        await app.DisposeAsync();
        await mutations.WaitAsync();
        try { sharing?.Dispose(); } finally { mutations.Release(); }
        stopping.Dispose();
        hub.Dispose();
    }

    bool Stop() {
        resident=null;
        activeMoeCacheMiB=0;
        generated=false;
        lastPrefixHash=null;
        if (worker is null) return true;
        try {
            if (!worker.HasExited) {
                worker.Kill();
                if (!worker.WaitForExit(3000)) return false;
            }
        } catch (System.ComponentModel.Win32Exception) { return false; }
        catch (InvalidOperationException) { }
        worker.Dispose(); worker=null;
        return true;
    }

    bool Authorized(HttpRequest req) {
        string header=req.Headers.Authorization.ToString();
        Span<byte> token=stackalloc byte[32];
        return header.StartsWith("Bearer ",StringComparison.Ordinal) &&
            Convert.TryFromBase64Chars(header.AsSpan(7),token,out int length) && length==32 &&
            CryptographicOperations.FixedTimeEquals(SHA256.HashData(token),File.ReadAllBytes(verifierPath));
    }

    static int Number(HttpRequest req,string key,int min,int max) =>
        int.TryParse(req.Headers["X-Native-"+key],out var n) && n>=min && n<=max ? n : throw new InvalidDataException();

    static int OptionalNumber(HttpRequest req,string key,int fallback,int min,int max) {
        var raw=req.Headers["X-Native-"+key].ToString();
        if (string.IsNullOrEmpty(raw)) return fallback;
        return int.TryParse(raw,out var n) && n>=min && n<=max ? n : throw new InvalidDataException();
    }

    static string OptionalChoice(HttpRequest req,string key,string fallback,params string[] choices) {
        var raw=req.Headers["X-Native-"+key].ToString();
        if (string.IsNullOrEmpty(raw)) return fallback;
        return choices.Contains(raw,StringComparer.Ordinal) ? raw : throw new InvalidDataException();
    }

    static MoeConfig ParseMoe(HttpRequest req,string mode,int layers) {
        if (mode!="chat" || layers==0) return MoeInactive;
        var cacheMode=OptionalChoice(req,"Moe-Mode","off","auto","cuda_only","manual","off");
        var cacheMiB=OptionalNumber(req,"Moe-Cache-MiB",0,0,131072);
        var cpuLayers=OptionalNumber(req,"Moe-Cpu-Layers",-1,-1,1024);
        var cpuShare=OptionalNumber(req,"Moe-Cpu-Share",0,0,100);
        var reserveMiB=OptionalNumber(req,"Moe-Reserve-MiB",0,0,131072);
        var warmup=OptionalNumber(req,"Moe-Warmup",1,0,1)==1;
        var directIo=OptionalChoice(req,"Moe-Direct-Io","auto","auto","on","off");
        return new(cacheMode,cacheMiB,cpuLayers,cpuShare,reserveMiB,warmup,directIo);
    }

    static int Context(HttpRequest req,JsonObject body) {
        if (body["options"]?["num_ctx"] is not JsonValue val) return Number(req,"Context",1,2097152);
        var n=val.GetValue<double>();
        return n is >=1 and <=2097152 && n==Math.Truncate(n) ? (int)n : throw new InvalidDataException();
    }

    static int Keep(HttpRequest req,JsonObject body) {
        var value=body["keep_alive"]?.ToString();
        if (value is "0" or "0s") return 0;
        if (value != null && value.EndsWith('s') && int.TryParse(value[..^1],out var seconds) && seconds is >=1 and <=3600)
            return seconds;
        return Number(req,"Keep",1,3600);
    }

    internal static string PrefixHash(JsonObject body) {
        using var hash=IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        void Add(string value) {
            hash.AppendData(Encoding.UTF8.GetBytes(value));
            hash.AppendData([0]);
        }
        if (body["messages"] is JsonArray messages) {
            foreach (var message in messages) {
                if (message is not JsonObject obj || obj["role"]?.ToString()!="system") break;
                Add(obj["content"]?.ToString() ?? "");
            }
        } else if (body["system"] is JsonValue sys) {
            Add(sys.ToString());
        }
        Add(body["tools"]?.ToJsonString() ?? "");
        Add(body["think"]?.ToJsonString() ?? "");
        return Convert.ToHexString(hash.GetHashAndReset());
    }

    // Work only on the already selected chat context. Never start, replace or
    // extend a worker because of speculation. A cancelled client must leave
    // stdio aligned for the next (authoritative) request.
    volatile bool yielding;
    async Task Prefill(HttpRequest req,HttpResponse res,CancellationToken ct) {
        var body=await JsonNode.ParseAsync(req.Body,cancellationToken:ct) as JsonObject ?? throw new InvalidDataException();
        if(body["messages"] is not JsonArray {Count:2} messages || messages[0]?["role"]?.ToString()!="system" ||
           messages[1]?["role"]?.ToString()!="user" || messages[1]?["content"]?.ToString()!="") throw new InvalidDataException();
        var chat=new NativeChat("/api/chat",body);
        var layers=Number(req,"Layers",-1,1024);
        var activeCuda=layers==0 ? null : cudaDir?.Invoke();
        var moe=ParseMoe(req,"chat",layers);
        var target=new Load(library.Find(chat.Model),Context(req,body),layers,Number(req,"Threads",0,256),"chat",activeCuda,moe);
        var command="P"+JsonSerializer.Serialize(new {chat=JsonNode.Parse(chat.Command()[1..]),
            limit=Number(req,"Limit",64,65536),batch=Number(req,"Batch",32,2048)});
        bool freshOnly=Number(req,"Fresh",0,1)==1;
        async Task Reject(int code,string reason,string? expected=null,string? requested=null) {
            res.StatusCode=code;
            if(expected!=null || requested!=null)
                await res.WriteAsJsonAsync(new {reason,expected,requested},ct);
            else
                await res.WriteAsJsonAsync(new {reason},ct);
        }
        if(!await gate.WaitAsync(0,ct)) {await Reject(409,"worker_busy");return;}
        yielding=false;
        int count=0;
        try {
            if(worker is not {HasExited:false} proc) {await Reject(409,"worker_not_loaded");return;}
            if(target!=resident) {
                var exp=resident is null ? "none" : $"{resident.Model.Tag}@{resident.Context}/L{resident.Layers}/T{resident.Threads}/{resident.Mode}";
                var reqSpec=$"{target.Model.Tag}@{target.Context}/L{target.Layers}/T{target.Threads}/{target.Mode}";
                await Reject(409,"worker_mismatch",exp,reqSpec);
                return;
            }
            var prefixHash=PrefixHash(body);
            if(freshOnly && generated && string.Equals(lastPrefixHash,prefixHash,StringComparison.Ordinal)) {await Reject(409,"already_warm");return;}
            if(chat.RequiresTools && !supportsTools) {await Reject(409,"tools_unsupported");return;}
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(stopping.Token);
            timeout.CancelAfter(TimeSpan.FromSeconds(60));
            using var interrupt=Interrupt(proc,timeout.Token);
            var io=timeout.Token;
            await proc.StandardInput.WriteLineAsync(command.AsMemory(),io);
            while(true) {
                var response=await proc.StandardOutput.ReadLineAsync(io) ?? throw new IOException();
                if(response=="STEP") {
                    await proc.StandardInput.WriteLineAsync((ct.IsCancellationRequested || yielding?"-":"+").AsMemory(),io);
                    continue;
                }
                if(response.Length==0) continue;
                if(response=="ERROR") {await Reject(422,"native_error");return;}
                if(!response.StartsWith("PREFILLED ",StringComparison.Ordinal) ||
                   !int.TryParse(response.AsSpan(10),out count) || count<0) throw new IOException();
                break;
            }
            if(count>0) {
                lastPrefixHash=prefixHash;
                generated=false;
            }
        } catch {Stop();throw;}
        finally {gate.Release();}
        await res.WriteAsJsonAsync(new {tokens=count},ct);
    }

    async Task Handle(HttpContext http) {
        var req=http.Request;
        var res=http.Response;
        using var cancel=CancellationTokenSource.CreateLinkedTokenSource(http.RequestAborted,stopping.Token);
        var ct=cancel.Token;
        try {
            if (!Authorized(req)) { res.StatusCode=401; return; }
            var path=req.Path.Value!;
            if (HttpMethods.IsGet(req.Method)) {
                if (path=="/api/version") { await res.WriteAsJsonAsync(new {version="llama.cpp-b13731"},ct); return; }
                if (path=="/api/tags") {
                    await res.WriteAsJsonAsync(new {models=library.List().Select(m=>new {
                        name=m.Tag,model=m.Tag,size=m.Size,digest=m.Digest,source=m.Source,ollamaShare=sharing?.Status(m),
                        modified_at=File.GetLastWriteTimeUtc(m.FileName),details=NativeLibraryStore.Details(m)})},ct);
                    return;
                }
                if (path=="/v1/models" || path.StartsWith("/v1/models/",StringComparison.Ordinal)) {
                    static object Entry(NativeModel m) => new {id=m.Tag,@object="model",owned_by="local",created=0};
                    if (path=="/v1/models") await res.WriteAsJsonAsync(new {@object="list",data=library.List().Select(Entry)},ct);
                    else await res.WriteAsJsonAsync(Entry(library.Find(Uri.UnescapeDataString(path[11..]))),ct);
                    return;
                }
                if (path!="/api/ps") { res.StatusCode=404; return; }
                var item=resident;
                var psLayers=Number(req,"Layers",-1,1024);
                var psThreads=Number(req,"Threads",0,256);
                var reqMoe=ParseMoe(req,"chat",psLayers);
                // Do not queue readiness polls behind generation.
                object[] models=item is null || item.Layers!=psLayers || item.Threads!=psThreads ||
                    (item.Mode=="chat" && item.Layers!=0 && item.Moe!=reqMoe) ? [] :
                    [new {name=item.Model.Tag,model=item.Model.Tag,digest=item.Model.Digest,size=item.Model.Size,context_length=item.Context,moe_cache_mib=activeMoeCacheMiB}];
                await res.WriteAsJsonAsync(new {models},ct);
                return;
            }
            if ((HttpMethods.IsPost(req.Method) && path is "/api/show" or "/api/pull") ||
                (HttpMethods.IsDelete(req.Method) && path=="/api/delete")) {
                var query=await JsonNode.ParseAsync(req.Body,cancellationToken:ct);
                string name=(query?["model"] ?? query?["name"])?.GetValue<string>() ?? throw new InvalidDataException();
                if (path=="/api/show") { await res.WriteAsJsonAsync(await library.Show(name,ct),ct); return; }
                await mutations.WaitAsync(ct);
                try {
                    await gate.WaitAsync(ct);
                    try {
                        if (path=="/api/delete") {
                            if (resident?.Model.Tag==name) { res.StatusCode=409; return; }
                            library.Delete(name);
                            await res.WriteAsJsonAsync(new {status="success"},ct);
                        } else {
                            res.ContentType="application/x-ndjson";
                            bool fresh=await library.Pull(name,(completed,total)=>res.WriteAsync(
                                JsonSerializer.Serialize(new {status="downloading",completed,total})+"\n",ct),ct);
                            if (sharing is not null) await sharing.Register(library.Find(name),fresh,ct);
                            await res.WriteAsync("{\"status\":\"success\"}\n",ct);
                        }
                    } finally { gate.Release(); }
                } finally { mutations.Release(); }
                return;
            }
            if (!HttpMethods.IsPost(req.Method)) { res.StatusCode=405; return; }
            if (path=="/native/prefill") { await Prefill(req,res,ct); return; }
            if (path=="/native/drain") {
                yielding=true;
                await gate.WaitAsync(ct);
                gate.Release();
                res.StatusCode=204;
                return;
            }
            if (path=="/native/benchmark") {
                // Inspect without loading or sharing anything. Include a worker
                // with different GPU/thread settings that /api/ps would hide.
                var query=await JsonNode.ParseAsync(req.Body,cancellationToken:ct);
                var name=query?["model"]?.GetValue<string>() ?? throw new InvalidDataException();
                var found=library.Find(name);
                var digest=sharing?.BenchmarkManifest(found);
                var digests=sharing?.BenchmarkManifests(found) ?? [];
                Load? current;
                await gate.WaitAsync(ct);
                try {
                    current=resident;
                    if (current==null && worker!=null) { res.StatusCode=503; return; }
                } finally { gate.Release(); }
                await res.WriteAsJsonAsync(new {digest,digests,loaded=current?.Model.Tag,context=current?.Context},ct);
                return;
            }
            if (path=="/native/share") {
                await ShareExisting();
                res.StatusCode=204;
                return;
            }
            if (path=="/native/unload") {
                await gate.WaitAsync(ct);
                try { res.StatusCode=Stop() ? 204 : 503; } finally { gate.Release(); }
                return;
            }
            bool embed=path is "/api/embed" or "/api/embeddings" or "/v1/embeddings";
            if (!embed && path is not ("/api/chat" or "/api/generate" or "/v1/chat/completions" or "/v1/completions")) { res.StatusCode=404; return; }
            var body=await JsonNode.ParseAsync(req.Body,cancellationToken:ct) as JsonObject ?? throw new InvalidDataException();
            var chat=new NativeChat(path,body);
            int keep=Keep(req,body);
            var model=library.Find(chat.Model);
            string mode=embed ? ((await library.Inspect(model,ct))["pooled"]!.GetValue<bool>() ? "pooled" : "embed") : "chat";
            var layers=Number(req,"Layers",-1,1024);
            var activeCuda=layers==0 ? null : cudaDir?.Invoke();
            var moe=ParseMoe(req,mode,layers);
            var target=new Load(model,Context(req,body),layers,Number(req,"Threads",0,256),mode,activeCuda,moe);
            var command=embed ? EmbeddingRequest(body,path) : chat.Residency ? null : chat.Command();
            await gate.WaitAsync(ct);
            try {
                if (command is null && keep==0) {
                    if (resident?.Model.Tag==target.Model.Tag && !Stop()) { res.StatusCode=503; return; }
                } else {
                    if (target!=resident || worker is not {HasExited:false}) await StartWorker(target,ct);
                    idleUntil=Environment.TickCount64+keep*1000L;
                }
                if (command is null) {
                    await res.WriteAsJsonAsync(new {model=chat.Model,created_at=DateTime.UtcNow,done=true,response="",done_reason=keep==0?"unload":"load"},ct);
                } else {
                    if (chat.RequiresTools && !supportsTools) {
                        res.StatusCode=400;
                        await res.WriteAsJsonAsync(new {error="The GGUF chat template does not support tool definitions and calls."},ct);
                        return;
                    }
                    if (embed) await Embed(path,chat.Model,command,res,ct);
                    else { generated=true; lastPrefixHash=PrefixHash(body); await Generate(chat,command,res,ct); }
                    if (keep==0) Stop();
                    else idleUntil=Environment.TickCount64+keep*1000L;
                }
            } catch (NativeRequestRejectedException) {
                throw; // Clean pre-stream worker ERROR: stdio remains aligned, keep the resident worker alive.
            } catch (Exception ex) {
                log?.Invoke($"Native llama.cpp worker stopped after {ex.GetType().Name} during {path}.");
                Stop();
                throw; // A partial frame must never reach the next client.
            } finally { gate.Release(); }
        } catch (OperationCanceledException) when (ct.IsCancellationRequested) { http.Abort(); }
        catch (Exception ex) {
            if (res.HasStarted) { http.Abort(); return; }
            bool clientError = ex is NativeRequestRejectedException or InvalidDataException or JsonException or InvalidOperationException or FileNotFoundException or DirectoryNotFoundException;
            res.StatusCode = clientError ? 400 : 502;
            if (ex is NativeRequestRejectedException)
                log?.Invoke($"Native llama.cpp rejected {req.Path.Value} (HTTP 400, worker preserved): {ex.Message}");
            await res.WriteAsJsonAsync(new {error=clientError ?
                "Unsupported native request or model. Use a local text GGUF and compatible chat template." :
                "Native llama.cpp worker failed to load or generate."});
        }
    }

    // Redirected anonymous pipes on Windows may still block in a synchronous
    // read when the request is cancelled. Close the exact child owning the pipe.
    static CancellationTokenRegistration Interrupt(Process child,CancellationToken ct) =>
        ct.Register(() => {
            try { if (!child.HasExited) child.Kill(); }
            catch (Exception ex) when (ex is InvalidOperationException or System.ComponentModel.Win32Exception) {}
        });

    async Task StartWorker(Load target,CancellationToken ct) {
        if (!Stop()) throw new IOException("Previous native worker is still running.");
        var psi=new ProcessStartInfo(binary) {
            UseShellExecute=false, CreateNoWindow=true, WorkingDirectory=Path.GetDirectoryName(binary)!,
            RedirectStandardInput=true, RedirectStandardOutput=true, RedirectStandardError=true,
            StandardInputEncoding=new UTF8Encoding(false), StandardOutputEncoding=Encoding.UTF8,
            ArgumentList={target.Model.FileName,target.Context.ToString(),target.Layers.ToString(),target.Threads.ToString()}
        };
        if (target.Mode!="chat") psi.ArgumentList.Add(target.Mode);
        if (!string.IsNullOrEmpty(target.CudaDir)) psi.Environment["LFAG_CUDA_DIR"]=target.CudaDir;
        bool useDraft=target.Mode=="chat" && !string.IsNullOrEmpty(target.Model.DraftFileName) && File.Exists(target.Model.DraftFileName);
        if (useDraft) psi.Environment["LFAG_DRAFT_MODEL"]=target.Model.DraftFileName!;
        if (target.Mode=="chat" && target.Layers!=0 && target.Moe is {} moe) {
            psi.Environment["LFAG_MOE_CACHE_MODE"]=moe.Mode;
            psi.Environment["LFAG_MOE_CACHE_MIB"]=moe.CacheMiB.ToString();
            psi.Environment["LFAG_MOE_CPU_LAYERS"]=moe.CpuLayers.ToString();
            psi.Environment["LFAG_MOE_CPU_SHARE_PCT"]=moe.CpuSharePercent.ToString();
            if (moe.ReserveMiB>0) psi.Environment["LFAG_MOE_VRAM_RESERVE_MIB"]=moe.ReserveMiB.ToString();
            psi.Environment["LLAMA_MOE_CACHE_WARMUP"]=moe.Warmup ? "1" : "0";
            if (moe.DirectIo!="auto") psi.Environment["LLAMA_MOE_CACHE_DIRECT_IO"]=moe.DirectIo=="on" ? "1" : "0";
        }
        worker=Process.Start(psi) ?? throw new IOException();
        // Native diagnostics can contain prompts. Drain without recording them.
        worker.BeginErrorReadLine();
        using var interrupt=Interrupt(worker,ct);
        var ready=await worker.StandardOutput.ReadLineAsync(ct);
        var fields=ready?.Split(' ');
        if (fields is not ["READY",_,"tools" or "text",..] || fields.Length>5 || !int.TryParse(fields[1],out var actual) || actual<target.Context)
            throw new IOException();
        supportsTools=fields[2]=="tools";
        var mtp=fields.Length>=4 ? fields[3] : (useDraft ? "external" : "none");
        activeMoeCacheMiB=fields.Length>=5 && long.TryParse(fields[4],out var moeMiB) && moeMiB>=0 ? moeMiB : 0;
        generated=false;
        lastPrefixHash=null;
        resident=target;
        log?.Invoke($"Native llama.cpp worker ready (model={target.Model.Tag}, ctx={target.Context}, backend={(string.IsNullOrEmpty(target.CudaDir) ? "Vulkan" : "CUDA")}, mtp={mtp}, moe_cache_mib={activeMoeCacheMiB}).");
    }

    static string EmbeddingRequest(JsonObject body,string path) {
        var input=body[path=="/api/embeddings" ? "prompt" : "input"];
        if (input is JsonArray texts) {
            if (texts.Count==0 || texts.Any(t=>t?.GetValueKind()!=JsonValueKind.String)) throw new InvalidDataException();
        } else if (input?.GetValueKind()!=JsonValueKind.String) throw new InvalidDataException();
        if (body["dimensions"]!=null || body["encoding_format"]?.ToString() is not (null or "float"))
            throw new InvalidDataException();
        return "E"+JsonSerializer.Serialize(new {model=body["model"],input});
    }

    async Task Embed(string path,string model,string command,HttpResponse res,CancellationToken ct) {
        var proc=worker!;
        using var interrupt=Interrupt(proc,ct);
        await proc.StandardInput.WriteLineAsync(command.AsMemory(),ct);
        var line=await proc.StandardOutput.ReadLineAsync(ct);
        if (line is null) throw new IOException("Native worker closed stdout during embedding.");
        if (line=="ERROR") throw new NativeRequestRejectedException("Worker returned ERROR for embedding request.");
        var result=JsonNode.Parse(line);
        if (result?["data"] is not JsonArray {Count:>0} data) throw new InvalidDataException();
        string? end;
        do { end=await proc.StandardOutput.ReadLineAsync(ct); } while (end=="");
        if (end!="END") throw new InvalidDataException();
        if (path=="/v1/embeddings") await res.WriteAsJsonAsync(result,ct);
        else if (path=="/api/embeddings") await res.WriteAsJsonAsync(new {embedding=data[0]!["embedding"]},ct);
        else await res.WriteAsJsonAsync(new {model,embeddings=data.Select(d=>d!["embedding"]),
            prompt_eval_count=result["usage"]?["prompt_tokens"]},ct);
    }

    async Task Generate(NativeChat chat,string command,HttpResponse res,CancellationToken ct) {
        var proc=worker!;
        using var interrupt=Interrupt(proc,ct);
        await proc.StandardInput.WriteLineAsync(command.AsMemory(),ct);
        res.ContentType=!chat.Stream ? "application/json" : chat.Ollama ? "application/x-ndjson" : "text/event-stream";
        bool done=false, emitted=false;
        while (true) {
            var line=await proc.StandardOutput.ReadLineAsync(ct) ?? throw new IOException();
            if (line.Length==0) continue;
            if (line=="END") break;
            if (line=="ERROR") {
                if (!emitted && !res.HasStarted)
                    throw new NativeRequestRejectedException("Worker returned ERROR before generating output.");
                throw new IOException("Native worker returned ERROR mid-stream.");
            }
            if (line=="data: [DONE]") { done=true; continue; }
            var data=line.StartsWith("data: ",StringComparison.Ordinal) ? line[6..] : line;
            var chunk=JsonNode.Parse(data) ?? throw new InvalidDataException();
            if (chunk["error"]!=null) throw new InvalidDataException();
            emitted=true;
            if (chat.Ollama) {
                if (chat.Accept(chunk) is {} frame) await res.WriteAsync(frame.ToJsonString()+"\n",ct);
            } else {
                await res.WriteAsync(chat.Stream ? "data: "+data+"\n\n" : data,ct);
            }
        }
        if (chat.Ollama) {
            foreach (var frame in chat.Finish()) await res.WriteAsync(frame.ToJsonString()+"\n",ct);
        } else if (chat.Stream) {
            if (!done) throw new IOException();
            await res.WriteAsync("data: [DONE]\n\n",ct);
        }
    }
}
