using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Scheduling;
using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Nodes;

internal static class ComparisonTests
{
    const string Model="pair:latest";
    static void Check(bool value,string label) { if(!value) throw new Exception(label); }

    sealed class Engines : HttpMessageHandler {
        public readonly List<bool> Released=[];
        public readonly List<string>[] Prompts=[[],[]];
        public bool WrongDigest, AltDigestMatch, ReplaceTag, Preempt, Busy, RejectTools, BreakStream, FailUnload;
        public volatile bool Resident;
        public Action? OnGenerate;
        public int Calls,Loads,Followups,Primes;
        bool primed;
        static HttpResponseMessage Reply(object value)=>new(HttpStatusCode.OK) {Content=JsonContent.Create(value)};
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage req,CancellationToken ct) {
            var uri=req.RequestUri!;
            Check(uri.Host=="127.0.0.1" && req.Headers.Authorization==null,"Unexpected remote or credentials");
            if(req.Options.TryGetValue(ModelLibrary.NativePrefill,out bool test)) {
                var prime=await req.Content!.ReadFromJsonAsync<JsonObject>(ct);
                Check(test && uri.AbsolutePath=="/native/prefill" && (string?)prime!["messages"]![1]!["content"]=="","Only prefill the prefix");
                Primes++; primed=true;
                await Task.Delay(20,ct);
                return Reply(new {tokens=80});
            }
            req.Options.TryGetValue(ModelLibrary.InventoryBackend,out bool target);
            if(!req.Options.TryGetValue(ModelLibrary.BenchmarkBackend,out bool native))
                Check(uri.AbsolutePath=="/api/tags" && !target,"Missing benchmark target");
            var digest=new string(ReplaceTag && Released.Count>0 ? 'c' : 'a',64);
            if(uri.AbsolutePath=="/api/tags") return Reply(new {models=new[]{new {name=Model,digest,size=512000}}});
            if(uri.AbsolutePath=="/native/benchmark") {
                Check(native,"Native inspection sent to Ollama");
                if(AltDigestMatch)
                    return Reply(new {digest=new string('b',64),digests=new[]{new string('b',64),digest},loaded=Resident ? Model : null,context=2048});
                return Reply(new {digest=WrongDigest ? new string('b',64) : digest,loaded=Resident ? Model : null,context=2048});
            }
            if(uri.AbsolutePath=="/api/ps")
                return Reply(new {models=Busy || Resident ? new[]{new {name=Busy?"other":Model,context_length=2048}} : []});
            var body=await req.Content!.ReadFromJsonAsync<JsonObject>(ct);
            Check((string?)body!["model"]==Model,"Wrong benchmark model");
            if(uri.AbsolutePath=="/api/generate") {
                if(body["keep_alive"]?.ToString()=="120s") {
                    Check(!Resident && (int)body["options"]!["num_ctx"]! ==2048,"Start voice pass from idle");
                    Loads++; Resident=true; primed=false;
                    return Reply(new {done=true});
                }
                Check(!ct.IsCancellationRequested && (int)body["keep_alive"]! == 0 && (string?)body["prompt"]=="","Incorrect cleanup");
                Released.Add(native); Resident=false;
                return Reply(new {done=!FailUnload});
            }
            Check(uri.AbsolutePath=="/api/chat" && (int)body["options"]!["num_ctx"]! == 2048,"Incorrect benchmark context");
            if(Loads>0) {
                var messages=body["messages"]!.AsArray();
                var user=(string)messages[^1]!["content"]!;
                Check(Resident && (string?)messages[0]!["content"]=="private-system-fixture" &&
                    (string?)body["tools"]![0]!["function"]!["name"]=="search_entities","Replay actual stable prefix");
                if(user=="Wait.") {
                    Check(!primed && (int)body["options"]!["num_predict"]! ==1,"Bounded early processing");
                    Primes++;
                    await Task.Delay(20,ct);
                }
                if(user.StartsWith("And what")) {
                    Check(messages.Count==4 && (string?)messages[2]!["role"]=="assistant","Missing conversation history");
                    Followups++;
                }
                var cached=primed?80:0;
                primed=true;
                if(user=="Find Lamp") return Reply(new {done=true,prompt_eval_count=100,prompt_eval_cached_count=cached,
                    message=new {tool_calls=new[]{new {function=new {name="search_entities",arguments=new {query=native?"Lamp":"Wrong"}}}}}});
                return Reply(new {done=true,prompt_eval_count=100,prompt_eval_cached_count=cached,message=new {content="private-reply-fixture"}});
            }
            Calls++; Resident=true;
            OnGenerate?.Invoke();
            if(Preempt) await Task.Delay(TimeSpan.FromSeconds(3),ct);
            ct.ThrowIfCancellationRequested();
            var prompt=(string)body["messages"]![0]!["content"]!;
            var prompts=Prompts[native?1:0];
            bool repeated=prompts.LastOrDefault()==prompt;
            prompts.Add(prompt);
            if(body["tools"]!=null) {
                if(RejectTools) return new(HttpStatusCode.BadRequest);
                var key=prompt.Contains("alpha")?"alpha":prompt.Contains("bravo")?"bravo":"invalid";
                return Reply(new {done=true,message=new {tool_calls=new[]{new {function=new {name="get_number",arguments=new {key}}}}}});
            }
            string line=JsonSerializer.Serialize(new {message=new {content="private-reply-fixture"},done=false});
            if(!BreakStream) line+="\n"+JsonSerializer.Serialize(new {done=true,eval_count=20,eval_duration=500000000,
                prompt_eval_count=100,prompt_eval_cached_count=native ? (int?)(repeated ? 90 : 0) : null,
                prompt_eval_duration=repeated ? 1000000 : 8000000});
            return new(HttpStatusCode.OK){Content=new StringContent(line+"\n")};
        }
    }

    static async Task Voice(string root,bool failAudio) {
        var engines=new Engines();
        using var http=new HttpClient(engines);
        var path=Path.Combine(root,"voice"+failAudio+".json");
        var lib=new ModelLibrary(http,new Uri("http://127.0.0.1:11434/"),path);
        var cfg=new RuntimeSettings {NativeLlamaEnabled=true};
        var job=lib.Running(lib.Begin(Model,"voice","simple",default,out var token));
        var input=new VoiceInput("private-system-fixture",JsonNode.Parse("""[{"type":"function","function":{"name":"search_entities"}}]""")!.AsArray(),
            [new("Find Lamp","search_entities",new JsonObject {["query"]="Lamp"})],2048,0,true);
        Check(input.Valid() && !(input with {OverlapMs=-1}).Valid() && !(input with {Tools=[]}).Valid(),"Voice validation");
        var audio=new VoiceAudio(job.Id);
        async Task Consume() {
            int seq=0;
            while(true) {
                var value=JsonSerializer.SerializeToNode(await audio.Exchange(new(job.Id,seq,!failAudio),token))!;
                if(value["finished"]!=null) return;
                Check((int)value["Sequence"]! ==++seq && (string?)value["Text"]=="private-reply-fixture","Only synthesize speech");
                await Task.Delay(2);
            }
        }
        var worker=Consume();
        var result=await lib.CompareBackends(job,cfg,new DesktopProtection(),()=>true,token,input,audio);
        audio.Finish();
        await worker;
        lib.Finish(result);
        if(failAudio) {
            Check(result.State=="failed" && engines.Released.Count==1 && !engines.Resident,"Failed speech releases runner");
            return;
        }
        var voice=result.Comparison?.Voice;
        Check(result.State=="completed" && engines.Loads==8 && engines.Released.Count==8 && engines.Primes==4 && engines.Followups==8,"Fresh paired runs");
        Check(voice?.Native?.Early is { ToolTrials:2,ToolPasses:2,FirstCachedPercent:80,LaterCachedPercent:80,AudioMs.Count:10 } &&
            voice.Ollama?.Baseline is {ToolPasses:0,FirstCachedPercent:0,LaterCachedPercent:80,ReplyMs.Count:10},"Cache and exact tool arguments");
        Check(voice!.Native!.FirstReplySavedMs is {Count:2,P50:<0} && voice.Native.Early.AudioMs.P95>=voice.Native.Early.ReplyMs.P95,"Overrun and first audio timing");
        Check(!File.ReadAllText(path).Contains("private-") && !File.ReadAllText(path).Contains("search_entities"),"No voice content persisted");
    }

    sealed class Clock:TimeProvider {
        public long Now;
        public override long GetTimestamp()=>Now;
    }

    static async Task Listening() {
        var clock=new Clock();
        var gate=new VoicePrefill(clock);
        var cfg=new RuntimeSettings {NativeLlamaEnabled=true,VoicePrefillEnabled=true,VoicePreparationMode="awake_only"};
        Check(gate.Offer("a","b",cfg with {NativeLlamaEnabled=false})==null,"Native only");
        var input=new PrefillInput(gate.Offer("a","b",cfg)!.Value,"a","b","gateway-voice",2048,"system",[]);
        Check(gate.Start(input with {Satellite="other"},cfg,default)==null,"Satellite binding");
        Check(gate.Start(input,cfg with {},default)==null,"Settings binding");
        clock.Now+=clock.TimestampFrequency*4;
        Check(gate.Start(input,cfg,default)==null,"Expired ticket");
        input=input with {Ticket=gate.Offer("a","b",cfg)!.Value};
        Check(input.Prepare(Model,false,cfg)!["messages"]![1]!["content"]!.ToString()=="","No transcript");
        var work=gate.Start(input,cfg,default)!;
        var ready=gate.YieldToWhisper(2000,default);
        Check(work.IsCancellationRequested && !ready.IsCompleted,"Wait for native stop");
        gate.Finish("yielded",0,true);
        Check(await ready && gate.Offer("a","b",cfg)==null,"Whisper priority");
        gate.EndWhisper();
        Check(gate.Start(input,cfg,default)==null,"No replay");
        input=input with {Ticket=gate.Offer("a","b",cfg)!.Value};
        gate.Start(input,cfg,default);
        Check(!await gate.YieldToWhisper(1,default),"CPU fallback on late drain");
        gate.EndWhisper();
        gate.Finish("yielded",0,false);
        foreach (bool released in new[]{true,false}) {
            input=input with {Ticket=gate.Offer("a","b",cfg)!.Value};
            work=gate.Start(input,cfg,default)!;
            var drain=gate.BeginDrain();
            Check(work.IsCancellationRequested && drain!=null,"Start draining at pause");
            gate.Finish("yielded",0,released);
            Check(await gate.YieldToWhisper(2000,default,drain)==released,"Remember drain outcome");
            gate.EndWhisper();
        }
    }

    public static async Task Run(string root) {
        await Listening();
        await Voice(root,false);
        await Voice(root,true);
        async Task<ModelLibrary.Job> Run(Engines engines,string name,bool telemetry=false,bool cancel=false) {
            using var http=new HttpClient(engines);
            var path=Path.Combine(root,name+".json");
            var lib=new ModelLibrary(http,new Uri("http://127.0.0.1:11434/"),path);
            var cfg=new RuntimeSettings {NativeLlamaEnabled=true,WarmupContextTokens=2048};
            var job=lib.Begin(Model,"compare","simple",default,out var token);
            job=lib.Running(job);
            if(cancel) engines.OnGenerate=()=>lib.Cancel(job.Id);
            var gpu=new DesktopProtection();
            using var stop=new CancellationTokenSource();
            async Task Feed() {
                while(!stop.IsCancellationRequested) {
                    gpu.Report(new(true,0,0,16000000,engines.Resident?5000000:1000000));
                    await Task.Delay(10);
                }
            }
            var feed=telemetry?Feed():Task.CompletedTask;
            try {
                var result=await lib.CompareBackends(job,cfg,gpu,()=>!engines.Preempt || !engines.Resident,token);
                lib.Finish(result);
                var persisted=new ModelLibrary(http,new Uri("http://127.0.0.1:11434/"),path).Jobs.Single();
                Check(persisted.Comparison==result.Comparison && !File.ReadAllText(path).Contains("private-reply-fixture"),"Persist aggregate results only");
                return result;
            } finally { stop.Cancel(); await feed; }
        }

        var both=new Engines();
        var job=await Run(both,"metrics",true);
        Check(job.State=="completed" && both.Released.SequenceEqual([false,true]),"Run and clean up both engines");
        Check(both.Prompts[0].SequenceEqual(both.Prompts[1]) && both.Prompts[0].Count==10,"Identical synthetic workloads");
        Check(job.Comparison?.Native is { ToolPasses:2,ToolTrials:3,TokensPerSecond:40,FreshPromptMs:8,RepeatPromptMs:1,
            CachedPercent:90,ResidentVramDeltaBytes:4000000 } && job.Comparison.Ollama?.CachedPercent==null,"Measured metrics");
        var unknown=await Run(new Engines{RejectTools=true},"no-telemetry");
        Check(unknown.Comparison?.Native is {ToolsRejected:true,ResidentVramDeltaBytes:null},"Rejected tools and missing memory");
        var altDigest=await Run(new Engines{AltDigestMatch=true},"alt-digest");
        Check(altDigest.State=="completed","Accept verified alternate manifest digest from manifests-v2");
        foreach (var refused in new[]{new Engines{WrongDigest=true},new Engines{Busy=true}}) {
            Check((await Run(refused,"refused"+refused.Busy)).State=="failed" && refused.Calls==0 && refused.Released.Count==0,"Reject mismatched or busy devices without unloading");
        }
        foreach(var failed in new[]{new Engines{BreakStream=true},new Engines{FailUnload=true}}) {
            Check((await Run(failed,"failed"+failed.BreakStream)).State=="failed" && failed.Released.SequenceEqual([false]),"Stop after incomplete stream or failed unload");
        }
        var replaced=new Engines{ReplaceTag=true};
        var partial=await Run(replaced,"tag-changed");
        Check(partial.State=="failed" && partial.Comparison?.Ollama!=null && replaced.Released.SequenceEqual([false]),"Reject tag changes between engines");
        var interrupted=new Engines{Preempt=true};
        Check((await Run(interrupted,"incoming")).Error?.Contains("incoming work")==true && interrupted.Released.SequenceEqual([false]),"Yield to incoming work and clean up");
        var cancelled=new Engines();
        Check((await Run(cancelled,"cancel",cancel:true)).State=="cancelled" && cancelled.Released.SequenceEqual([false]),"Cancel still cleans up");

        // Transient unidentified_busy (<= 2 distinct PDH samples while a fresh runner spawns) must NOT abort compare,
        // whereas persistent unidentified_busy (> 2 distinct samples) MUST abort and clean up.
        {
            var transientEngines=new Engines();
            using var tHttp=new HttpClient(transientEngines);
            var tLib=new ModelLibrary(tHttp,new Uri("http://127.0.0.1:11434/"),Path.Combine(root,"transient-unid.json"));
            var tCfg=new RuntimeSettings {NativeLlamaEnabled=true,WarmupContextTokens=2048,DesktopProtectionEnabled=true,ExternalGpuThresholdPercent=70};
            var tJob=tLib.Running(tLib.Begin(Model,"compare","simple",default,out var tTok));
            var tGpu=new DesktopProtection();
            tGpu.Report(new(true,0,0,16000000,1000000,0,500,0,0,2,0),managedWorkActive:true);
            int unidReported=0;
            transientEngines.OnGenerate=() => {
                if(Interlocked.Increment(ref unidReported)<=2)
                    tGpu.Report(new(true,85,0,16000000,5000000,0,500,85,85,2,0),managedWorkActive:true);
                else
                    tGpu.Report(new(true,0,85,16000000,5000000,0,500,0,0,2,0),managedWorkActive:true);
            };
            var tRes=await tLib.CompareBackends(tJob,tCfg,tGpu,() => {
                var st=tGpu.Status(true,70,8,15,true);
                return !st.BlockLocal || st.State=="unidentified_busy";
            },tTok);
            tLib.Finish(tRes);
            Check(tRes.State=="completed",$"Transient unidentified_busy (<=2 samples) should not abort compare, got {tRes.State}: {tRes.Error}");
        }
        {
            var persistEngines=new Engines{Preempt=true};
            using var pHttp=new HttpClient(persistEngines);
            var pLib=new ModelLibrary(pHttp,new Uri("http://127.0.0.1:11434/"),Path.Combine(root,"persist-unid.json"));
            var pCfg=new RuntimeSettings {NativeLlamaEnabled=true,WarmupContextTokens=2048,DesktopProtectionEnabled=true,ExternalGpuThresholdPercent=70};
            var pJob=pLib.Running(pLib.Begin(Model,"compare","simple",default,out var pTok));
            var pGpu=new DesktopProtection();
            using var pStop=new CancellationTokenSource();
            var pFeed=Task.Run(async () => {
                while(!pStop.IsCancellationRequested) {
                    pGpu.Report(new(true,90,0,16000000,5000000,0,500,90,90,2,0),managedWorkActive:true);
                    await Task.Delay(220,pStop.Token);
                }
            });
            string? cancelReason=null;
            try {
                var pRes=await pLib.CompareBackends(pJob,pCfg,pGpu,() => {
                    var st=pGpu.Status(true,70,8,15,true);
                    return !st.BlockLocal || st.State=="unidentified_busy";
                },pTok,onCancelReason:r => cancelReason=r);
                pLib.Finish(pRes);
                Check(pRes.State=="failed" && cancelReason!=null && cancelReason.StartsWith("persistent_unidentified_gpu",StringComparison.Ordinal),
                    $"Persistent unidentified_busy (>2 samples) must abort compare, got {pRes.State} reason={cancelReason}");
            } finally { pStop.Cancel(); try { await pFeed; } catch {} }
        }

        // PrefillDetailed surfaces structured 409 rejection reason (already_warm / worker_mismatch) instead of opaque HTTP code.
        {
            using var handler=new PrefillRejectHandler();
            using var http=new HttpClient(handler);
            var lib=new ModelLibrary(http,new Uri("http://127.0.0.1:11434/"),Path.Combine(root,"prefill-detail.json"));
            handler.Body="""{"reason":"already_warm"}""";
            var warm=await lib.PrefillDetailed(new JsonObject {["model"]=Model},false,default);
            Check(!warm.Ok && warm.StatusCode==409 && warm.Reason=="already_warm",$"Expected already_warm, got {warm}");
            handler.Body="""{"reason":"worker_mismatch","expected":"gemma4:12b@16384","requested":"gemma4:12b@8192"}""";
            var mismatch=await lib.PrefillDetailed(new JsonObject {["model"]=Model},false,default);
            Check(!mismatch.Ok && mismatch.StatusCode==409 && mismatch.Reason=="worker_mismatch" && mismatch.Detail=="expected=gemma4:12b@16384 requested=gemma4:12b@8192",
                $"Expected worker_mismatch detail, got {mismatch}");
        }
        Console.WriteLine("Backend comparison metrics, protection, cleanup, cancellation, unidentified streak, and prefill detail tests passed.");
    }

    sealed class PrefillRejectHandler : HttpMessageHandler {
        public string Body { get; set; } = """{"reason":"already_warm"}""";
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken ct) =>
            Task.FromResult(new HttpResponseMessage(HttpStatusCode.Conflict) {
                Content=new StringContent(Body,System.Text.Encoding.UTF8,"application/json")
            });
    }
}
