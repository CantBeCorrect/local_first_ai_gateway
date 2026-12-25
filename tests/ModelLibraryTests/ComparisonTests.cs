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
        public bool WrongDigest, ReplaceTag, Preempt, Busy, RejectTools, BreakStream, FailUnload;
        public volatile bool Resident;
        public Action? OnGenerate;
        public int Calls;
        static HttpResponseMessage Reply(object value)=>new(HttpStatusCode.OK) {Content=JsonContent.Create(value)};
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage req,CancellationToken ct) {
            var uri=req.RequestUri!;
            Check(uri.Host=="127.0.0.1" && req.Headers.Authorization==null,"Unexpected remote or credentials");
            req.Options.TryGetValue(ModelLibrary.InventoryBackend,out bool target);
            if(!req.Options.TryGetValue(ModelLibrary.BenchmarkBackend,out bool native))
                Check(uri.AbsolutePath=="/api/tags" && !target,"Missing benchmark target");
            var digest=new string(ReplaceTag && Released.Count>0 ? 'c' : 'a',64);
            if(uri.AbsolutePath=="/api/tags") return Reply(new {models=new[]{new {name=Model,digest,size=512000}}});
            if(uri.AbsolutePath=="/native/benchmark") {
                Check(native,"Native inspection sent to Ollama");
                return Reply(new {digest=WrongDigest ? new string('b',64) : digest,loaded=Resident ? Model : null,context=2048});
            }
            if(uri.AbsolutePath=="/api/ps")
                return Reply(new {models=Busy || Resident ? new[]{new {name=Busy?"other":Model,context_length=2048}} : []});
            var body=await req.Content!.ReadFromJsonAsync<JsonObject>(ct);
            Check((string?)body!["model"]==Model,"Wrong benchmark model");
            if(uri.AbsolutePath=="/api/generate") {
                Check(!ct.IsCancellationRequested && (int)body["keep_alive"]! == 0 && (string?)body["prompt"]=="","Incorrect cleanup");
                Released.Add(native); Resident=false;
                return Reply(new {done=!FailUnload});
            }
            Check(uri.AbsolutePath=="/api/chat" && (int)body["options"]!["num_ctx"]! == 2048,"Incorrect benchmark context");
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

    public static async Task Run(string root) {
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
        Console.WriteLine("Backend comparison metrics, protection, cleanup, cancellation and persistence passed.");
    }
}
