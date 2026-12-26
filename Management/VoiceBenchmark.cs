using System.Diagnostics;
using System.Text.Json.Nodes;
using System.Threading.Channels;
using LocalFirstAiGateway.Routing;
using LocalFirstAiGateway.Statistics;

namespace LocalFirstAiGateway.Management;

// Request-only data. Never put these objects, generated text or audio into a Job.
public sealed record VoiceProbe(string Prompt,string Tool,JsonObject Arguments);
public sealed record VoiceInput(string SystemPrompt,JsonArray Tools,VoiceProbe[] Probes,int Context,
    int OverlapMs,bool Synthesize,bool? Think=null)
{
    public bool Valid() => SystemPrompt is {Length: >0 and <=262144} && Context is >=1024 and <=65536 &&
        OverlapMs is >=0 and <=5000 && Tools is {Count: <=256} && Tools.ToJsonString().Length<=524288 &&
        Tools.All(t=>t is JsonObject && t["type"]?.ToString()=="function" &&
            t["function"] is JsonObject f && f["name"] is JsonValue name && name.TryGetValue<string>(out _)) &&
        Probes is {Length: <=3} && Probes.All(p=>p?.Prompt is {Length: >0 and <=256} &&
            p.Tool is {Length: >0 and <=128} && p.Arguments?.ToJsonString().Length<=1024 &&
            Tools.Any(t=>t!["function"]!["name"]!.ToString()==p.Tool));
}

public sealed record VoiceAck(Guid Job,int Sequence,bool Ready);

// The HA integration long-polls with its previous result. Only one utterance can
// be outstanding. Measure through the acknowledgement on the gateway's clock.
public sealed class VoiceAudio(Guid job)
{
    public Guid Job => job;
    readonly Channel<(int Sequence,string Text)> pending=Channel.CreateBounded<(int,string)>(1);
    readonly object gate=new();
    int sequence;
    TaskCompletionSource<bool>? completion;

    public async Task Speak(string text,CancellationToken ct) {
        var signal=new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        lock(gate) {
            completion=signal;
            if(!pending.Writer.TryWrite((++sequence,text))) throw new SettingsException("Speech worker unavailable.");
        }
        try {
            if(await signal.Task.WaitAsync(TimeSpan.FromSeconds(30),ct)) return;
        } catch(TimeoutException) {}
        throw new SettingsException("Home Assistant did not return speech audio. Check the Wyoming TTS entity.");
    }

    public async Task<object> Exchange(VoiceAck ack,CancellationToken ct) {
        lock(gate) {
            if(ack.Job!=Job || (ack.Sequence!=sequence && ack.Sequence!=0)) return new {finished=true};
            if(ack.Sequence!=0) completion?.TrySetResult(ack.Ready);
        }
        using var poll=CancellationTokenSource.CreateLinkedTokenSource(ct);
        poll.CancelAfter(TimeSpan.FromSeconds(12));
        try {
            if(await pending.Reader.WaitToReadAsync(poll.Token) && pending.Reader.TryRead(out var item))
                return new {item.Sequence,item.Text};
        } catch(OperationCanceledException) when(!ct.IsCancellationRequested) { return new {waiting=true}; }
        return new {finished=true};
    }
    public void Finish() { pending.Writer.TryComplete(); }
}

public sealed partial class ModelLibrary
{
    public static readonly HttpRequestOptionsKey<bool> NativePrefill=new("Gateway.NativePrefill");
    public sealed record PrefillResult(bool Ok,int Tokens,int StatusCode,string? Reason=null,string? Detail=null);

    public async Task<PrefillResult> PrefillDetailed(JsonObject body,bool benchmark,CancellationToken ct) {
        using var request=new HttpRequestMessage(HttpMethod.Post,new Uri(upstream,"native/prefill")) {Content=JsonContent.Create(body)};
        request.Options.Set(NativePrefill,benchmark);
        using var response=await client.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,ct);
        int status=(int)response.StatusCode;
        await using var source=await response.Content.ReadAsStreamAsync(ct);
        using var buffer=new MemoryStream();
        var chunk=new byte[4096];
        int n;
        while((n=await source.ReadAsync(chunk,ct))>0) {
            if(buffer.Length+n>65536) throw new SettingsException("Prefill response too large.");
            buffer.Write(chunk,0,n);
        }
        JsonNode? doc=null;
        if(buffer.Length>0) {
            try { doc=JsonNode.Parse(buffer.ToArray()); }
            catch(System.Text.Json.JsonException) { if(response.IsSuccessStatusCode) throw new SettingsException("Invalid prefill response."); }
        }
        if(!response.IsSuccessStatusCode) {
            var reason=Str(doc?["reason"]) ?? $"http_{status}";
            var expected=Str(doc?["expected"]);
            var requested=Str(doc?["requested"]);
            string? detail=expected!=null || requested!=null ? $"expected={expected ?? "?"} requested={requested ?? "?"}" : null;
            return new(false,0,status,reason,detail);
        }
        if(doc is null) throw new SettingsException("Invalid prefill response.");
        return new(true,(int)(Long(doc["tokens"])??0),status);
    }

    public async Task<int> Prefill(JsonObject body,bool benchmark,CancellationToken ct) {
        var result=await PrefillDetailed(body,benchmark,ct);
        if(!result.Ok) throw new SettingsException($"Model endpoint returned HTTP {result.StatusCode}");
        return result.Tokens;
    }

    public sealed record Timing(int Count,double? P50,double? P95);
    public sealed record VoiceMode(Timing ReplyMs,Timing AudioMs,Timing FirstReplyMs,Timing PrimeMs,
        double? FirstCachedPercent,double? LaterCachedPercent,int ToolPasses,int ToolTrials,int SpeechTrials);
    public sealed record VoiceEngine(VoiceMode Baseline,VoiceMode Early,Timing FirstReplySavedMs,Timing FirstAudioSavedMs);
    public sealed record VoiceResults(int OverlapMs,int Tools,bool Synthesize,VoiceEngine? Ollama=null,VoiceEngine? Native=null);

    sealed partial class ComparisonRun
    {
        sealed record Turn(double? Reply,double? Audio,long? Cached,long? Tokens,bool? Correct);
        sealed record Pass(double? Prime,List<Turn> Turns);

        static Timing Stats(IEnumerable<double?> values) {
            var sorted=values.OfType<double>().Order().ToArray();
            int n=sorted.Length;
            return n==0 ? new(0,null,null) : new(n,(sorted[(n-1)/2]+sorted[n/2])/2,sorted[(int)Math.Ceiling(n*.95)-1]);
        }
        static double? Hit(Turn[] turns) =>
            turns.Length>0 && turns.All(t=>t.Tokens>0 && t.Cached>=0 && t.Cached<=t.Tokens)
                ? 100d*turns.Sum(t=>t.Cached)/turns.Sum(t=>t.Tokens) : null;

        static VoiceMode Summarize(List<Pass> passes) {
            var all=passes.SelectMany(p=>p.Turns).ToArray();
            var first=passes.Select(p=>p.Turns[0]).ToArray();
            return new(Stats(all.Select(t=>t.Reply)),Stats(all.Select(t=>t.Audio)),Stats(first.Select(t=>t.Reply)),
                Stats(passes.Select(p=>p.Prime)),Hit(first),Hit(passes.SelectMany(p=>p.Turns.Skip(1)).ToArray()),
                all.Count(t=>t.Correct==true),all.Count(t=>t.Correct!=null),all.Count(t=>t.Correct==null));
        }

        public async Task Voice(VoiceInput input,int words,bool[] engines,VoiceAudio? audio,
                                Action<VoiceResults,string> update,CancellationToken ct) {
            if(!input.Valid() || input.Synthesize!=(audio!=null)) throw new SettingsException("Invalid voice benchmark.");
            var result=new VoiceResults(input.OverlapMs,input.Tools.Count,input.Synthesize);
            foreach(bool native in engines) {
                List<Pass> baseline=[],early=[];
                // Reverse the order for the second pair. Reset the runner between
                // passes so a prior pass cannot silently prime the next baseline.
                foreach(bool prime in new[]{false,true,true,false}) {
                    string phase=(native?"llama.cpp":"Ollama")+(prime?" · Early prompt":" · Model only")+
                        $" · {baseline.Count+early.Count+1}/4";
                    update(result,phase);
                    var pass=await WithIdle(native,token=>Replay(native,input,words,prime,audio,token),ct);
                    (prime?early:baseline).Add(pass);
                    var pairs=baseline.Zip(early).Select(p=>(Before:p.First.Turns[0],After:p.Second.Turns[0])).ToArray();
                    var metrics=new VoiceEngine(Summarize(baseline),Summarize(early),
                        Stats(pairs.Select(p=>p.Before.Reply-p.After.Reply)),Stats(pairs.Select(p=>p.Before.Audio-p.After.Audio)));
                    result=native ? result with {Native=metrics} : result with {Ollama=metrics};
                    update(result,phase);
                }
            }
        }

        async Task<Pass> Replay(bool native,VoiceInput input,int words,bool prime,VoiceAudio? audio,CancellationToken ct) {
            var load=await library.Read(Request(native,"api/generate",new {model,prompt="",stream=false,
                keep_alive="120s",options=new {num_ctx=context}}),ct);
            if(load["done"]?.GetValue<bool>()!=true) throw new SettingsException("Model warmup failed.");
            await ConfirmResident(native,ct);
            JsonObject Body(string prompt,int cap,JsonArray? previous=null) {
                var messages=previous?.DeepClone().AsArray() ?? new JsonArray(new JsonObject {
                    ["role"]="system",["content"]=input.SystemPrompt});
                messages.Add(new JsonObject {["role"]="user",["content"]=prompt});
                var body=new JsonObject {["model"]=model,["stream"]=false,["keep_alive"]="120s",
                    ["messages"]=messages,["options"]=new JsonObject {["num_ctx"]=context,["temperature"]=0,["num_predict"]=cap}};
                if(input.Tools.Count>0) body["tools"]=input.Tools.DeepClone();
                if(input.Think.HasValue) body["think"]=input.Think.Value;
                if(previous==null) {
                    AssistContext.Extract(body);
                    VoiceResponsePolicy.Apply(body,words);
                    PromptCacheNormalizer.StabilizeSystemTimestamp(body);
                }
                return body;
            }
            async Task<JsonNode> Chat(JsonObject body) {
                var reply=await library.Read(Request(native,"api/chat",body),ct);
                if(reply["done"]?.GetValue<bool>()!=true || reply["message"] is not JsonObject)
                    throw new SettingsException("Incomplete voice benchmark response.");
                if(Long(reply["prompt_eval_count"])>=context)
                    throw new SettingsException("Voice prompt reached the context limit. Increase the agent context.");
                return reply;
            }

            // Both start from loaded weights. A one-token dummy request can
            // overrun the simulated STT deadline. Charge that delay to turn one.
            var start=Stopwatch.GetTimestamp();
            double? primeMs=null;
            if(prime) {
                if(native) {
                    var prefix=Body("Wait.",1);
                    prefix["messages"]![1]!["content"]="";
                    if(await library.Prefill(prefix,true,ct)==0) throw new SettingsException("No reusable prefix. Check the context and native agent.");
                } else await Chat(Body("Wait.",1));
                primeMs=Stopwatch.GetElapsedTime(start).TotalMilliseconds;
            }
            var left=input.OverlapMs-Stopwatch.GetElapsedTime(start).TotalMilliseconds;
            if(left>0) await Task.Delay(TimeSpan.FromMilliseconds(left),ct);
            var turns=new List<Turn>();
            async Task<JsonArray?> Run(string prompt,JsonArray? history=null,VoiceProbe? probe=null) {
                var from=turns.Count==0 ? start : Stopwatch.GetTimestamp();
                double SinceFinal()=>Math.Max(0,Stopwatch.GetElapsedTime(from).TotalMilliseconds-(turns.Count==0?input.OverlapMs:0));
                var body=Body(prompt,probe==null?96:256,history);
                var response=await Chat(body);
                double elapsed=SinceFinal();
                var message=response["message"]!;
                var calls=message["tool_calls"] as JsonArray;
                bool? correct=null;
                double? replyMs=null,audioMs=null;
                JsonArray? next=null;
                if(probe!=null) {
                    correct=calls is {Count:1} && calls[0] is JsonObject call && call["function"] is JsonObject fn &&
                        Str(fn["name"])==probe.Tool && JsonNode.DeepEquals(fn["arguments"],probe.Arguments);
                } else if(calls is not {Count:>0} && message["content"] is JsonValue content &&
                          content.TryGetValue<string>(out var text) && text is {Length: <=512} &&
                          !string.IsNullOrWhiteSpace(text) && Str(response["done_reason"])!="length") {
                    replyMs=elapsed;
                    if(audio!=null) {
                        await audio.Speak(text,ct);
                        audioMs=SinceFinal();
                    }
                    next=body["messages"]!.AsArray();
                    next.Add(new JsonObject {["role"]="assistant",["content"]=text});
                }
                turns.Add(new(replyMs,audioMs,Long(response["prompt_eval_cached_count"]),Long(response["prompt_eval_count"]),correct));
                return next;
            }
            await Run("How many minutes are in two hours? Answer in one short sentence.");
            var history=await Run("What is the capital of Italy? Say only the city name.");
            if(history!=null) await Run("And what about Spain? Say only the city name.",history);
            await Run("What is the opposite of cold? Say just one word.");
            await Run("How many sides does a triangle have? Give a short spoken answer.");
            foreach(var probe in input.Probes) await Run(probe.Prompt,probe:probe);
            await ConfirmResident(native,ct);
            return new(primeMs,turns);
        }
    }
}
