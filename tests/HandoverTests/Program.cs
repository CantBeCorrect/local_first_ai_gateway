using System.Text;
using System.Text.Json.Nodes;
using LocalFirstAiGateway.Routing;
using LocalFirstAiGateway.Statistics;

void Check(bool ok,string name) { if (!ok) throw new Exception(name); Console.WriteLine("PASS: "+name); }
var clock=TimeProvider.System;
var race=new SpeculativeHandover(clock);
var policy=new HandoverPolicy(10,500,50);
long origin=clock.GetTimestamp();
long At(int ms)=>origin+(long)(ms/1000.0*clock.TimestampFrequency);
HandoverCandidate<string> Local(int ms)=>new(HandoverRoute.Local,"local",origin,At(ms));
HandoverCandidate<string> Cloud(int ms)=>new(HandoverRoute.Cloud,"cloud",origin,At(ms));
Task<HandoverCandidate<string>?> Done(HandoverCandidate<string>? c)=>Task.FromResult(c);
using var testDeadline=new CancellationTokenSource(TimeSpan.FromSeconds(30));
var ct=testDeadline.Token;
Check(policy.CloudGrace(TimeSpan.FromSeconds(1))==TimeSpan.FromMilliseconds(100),"10% penalty");
Check(policy.CloudGrace(TimeSpan.FromSeconds(20))==TimeSpan.FromMilliseconds(500),"grace capped");
Check(race.LocalWithinGrace(Local(1099),Cloud(1000),policy),"slightly slower local wins");
Check(!race.LocalWithinGrace(Local(1101),Cloud(1000),policy),"outside grace cloud wins");
Check(!race.LocalWithinGrace(Local(1501),new(HandoverRoute.Cloud,"cloud",At(900),At(1400)),policy),"penalty excludes earlier local-only wait");
int dispatches=0;
Task<HandoverCandidate<string>?> StartCloud(){dispatches++; return Done(Cloud(1000));}
Check((await race.SelectAsync(Done(Local(1099)),StartCloud,false,policy,ct))?.Route==HandoverRoute.Local && dispatches==1,"speculative local preference");
Check((await race.SelectAsync(Done(Local(1101)),StartCloud,false,policy,ct))?.Route==HandoverRoute.Cloud,"cloud wins outside grace even if both completed");
var previous=dispatches;
Check((await race.SelectAsync(Done(Local(150)),StartCloud,true,policy,ct))?.Route==HandoverRoute.Local && dispatches==previous,"pinned local skips cloud entirely");
Check((await race.SelectAsync(Done(null),StartCloud,true,policy,ct))?.Route==HandoverRoute.Cloud,"pinned local failure immediately falls back");
var localPending=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
var oldCloud=new HandoverCandidate<string>(HandoverRoute.Cloud,"cloud",At(-2000),At(-1000));
Check((await race.SelectAsync(localPending.Task,()=>Done(oldCloud),true,policy,ct))?.Route==HandoverRoute.Cloud,"pinned local timeout starts cloud");
localPending.TrySetResult(null);
Check(await race.SelectAsync(Done(null),()=>Done(null),false,policy,ct) is null,"no successful candidate");
var cloudPending=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
Check((await race.SelectAsync(Done(Local(100)),()=>cloudPending.Task,false,policy,ct))?.Route==HandoverRoute.Local,"local returns without waiting for cloud completion");
cloudPending.TrySetResult(null);
using(var canceled=new CancellationTokenSource()) {
    canceled.Cancel(); previous=dispatches;
    try { await race.SelectAsync(Done(null),StartCloud,false,policy,canceled.Token); throw new Exception("cancellation ignored"); }
    catch(OperationCanceledException) { Check(dispatches==previous,"cancellation does not dispatch cloud"); }
}

JsonObject Chat(params (string Role,string Text)[] messages)=>new(){["messages"]=new JsonArray(messages.Select(m=>(JsonNode)new JsonObject{["role"]=m.Role,["content"]=m.Text}).ToArray())};
var tracker=new ConversationTracker();
var first=tracker.Begin(Chat(("user","Pick a city")),"scope")!;
// The losing local answer is never passed to Finish, even if it completes later.
tracker.Finish(first,"Berlin",false);
tracker.Finish(first,"Hamburg",true); // accidental late completion must be ignored
var wrong=tracker.Begin(Chat(("user","Pick a city"),("assistant","Hamburg"),("user","What to visit?")),"scope")!;
Check(wrong.Id!=first.Id && !wrong.LocalAffinity,"discarded answer never becomes authoritative");
var second=tracker.Begin(Chat(("user","Pick a city"),("assistant","Berlin"),("user","What to visit?")),"scope")!;
Check(second.Id==first.Id && !second.LocalAffinity,"cloud answer remains canonical");
tracker.Finish(second,"Brandenburg Gate",true);
var next=Chat(("user","Pick a city"),("assistant","Berlin"),("user","What to visit?"),("assistant","Brandenburg Gate"),("user","Anything else?"));
Check(!tracker.Begin(next,"different scope")!.LocalAffinity,"affinity isolated by scope");
var third=tracker.Begin(next,"scope")!;
Check(third.Id==first.Id && third.LocalAffinity,"local winner establishes affinity for actual continuation");
Check(!tracker.Begin(next,"scope")!.LocalAffinity,"replayed continuation cannot inherit affinity");
tracker.Finish(third,"Reichstag",false);
var fourth=tracker.Begin(Chat(("user","Pick a city"),("assistant","Berlin"),("user","What to visit?"),("assistant","Brandenburg Gate"),("user","Anything else?"),("assistant","Reichstag"),("user","Thanks")),"scope")!;
Check(fourth.Id==first.Id && !fourth.LocalAffinity,"cloud fallback clears local affinity");


// A speculative response is validated in isolation; a tool call is data, never execution.
NativeChatCandidate? Parse(string json,bool streaming=false)=>NativeChatCandidate.Parse(System.Text.Encoding.UTF8.GetBytes(json),streaming);
var cloudAnswer=Parse("""{"done":true,"message":{"role":"assistant","content":"Berlin"}}""");
Check(cloudAnswer?.Assistant["content"]?.ToString()=="Berlin","valid complete response");
Check(Parse("""{"done":false,"message":{"role":"assistant","content":"unfinished"}}""") is null,"incomplete response cannot win");
Check(Parse("""{"done":true,"error":"failed"}""") is null,"error response cannot win");
Check(Parse("""{"done":true,"message":{"role":"assistant","content":"","thinking":"hidden"}}""") is null,"reasoning-only response cannot win");
var chunks="""
{"done":false,"message":{"role":"assistant","content":"Ber"}}
{"done":false,"message":{"role":"assistant","content":"lin"}}
{"done":true,"message":{"role":"assistant","content":""}}
""";
Check(Parse(chunks,true)?.Assistant["content"]?.ToString()=="Berlin","native NDJSON full response assembled");
Check(Parse(chunks+"\n"+chunks,true) is null,"multiple terminal frames rejected");
var tool=Parse("""{"done":true,"message":{"role":"assistant","content":"","tool_calls":[{"function":{"name":"turn_on","arguments":{"entity_id":"light.test"}}}]}}""");
Check(tool?.Assistant["tool_calls"] is JsonArray {Count:1},"complete tool call preserved as data");
Check(Parse("""{"done":true,"message":{"role":"assistant","content":"","tool_calls":[{"function":{"name":"turn_on","arguments":"incomplete"}}]}}""") is null,"incomplete tool arguments rejected");
Check(NativeChatCandidate.Parse(new byte[NativeChatCandidate.MaxBytes+1],false) is null,"bounded response validation");
var toolTracker=new ConversationTracker();
var toolStart=toolTracker.Begin(Chat(("user","switch the light")),"scope")!;
// The cloud's accepted response contains no tool request; losing local tool data is discarded.
toolTracker.Finish(toolStart,cloudAnswer!.Assistant,false);
toolTracker.Finish(toolStart,tool!.Assistant,true);
var toolHistory=JsonNode.Parse("""{"messages":[{"role":"user","content":"switch the light"},{"role":"assistant","tool_calls":[{"function":{"name":"turn_on","arguments":{"entity_id":"light.test"}}}]},{"role":"tool","content":"ok"}]}""")!.AsObject();
Check(toolTracker.Begin(toolHistory,"scope")!.Id!=toolStart.Id,"discarded tool call cannot establish affinity");


// Complete lifecycle: the losing request deliberately finishes only after delivery.
var losingLocal=new TaskCompletionSource<string?>(TaskCreationOptions.RunContinuationsAsynchronously);
var delivered=new List<string>();
var accepted=await race.ExecuteAsync<string>(
    _=>losingLocal.Task,_=>Task.FromResult<string?>("Berlin"),false,new(0,0,50),
    (winner,_)=>{ delivered.Add(winner.Value); losingLocal.SetResult("Hamburg"); return Task.CompletedTask; },ct);
Check(accepted?.Route==HandoverRoute.Cloud && delivered.SequenceEqual(new[]{"Berlin"}),"late losing local response is never delivered");
var losingCloud=new TaskCompletionSource<string?>(TaskCreationOptions.RunContinuationsAsynchronously);
delivered.Clear();
accepted=await race.ExecuteAsync<string>(
    _=>Task.FromResult<string?>("Berlin"),_=>losingCloud.Task,false,new(10,500,50),
    (winner,_)=>{ delivered.Add(winner.Value); losingCloud.SetResult("Hamburg"); return Task.CompletedTask; },ct);
Check(accepted?.Route==HandoverRoute.Local && delivered.SequenceEqual(new[]{"Berlin"}),"late losing cloud response is never delivered");
int deliveryCalls=0;
try {
    await race.ExecuteAsync<string>(_=>Task.FromResult<string?>("Berlin"),_=>Task.FromResult<string?>("Hamburg"),false,new(0,0,50),
        (_,_)=>{deliveryCalls++; throw new IOException("client disconnected");},ct);
    throw new Exception("delivery error swallowed");
} catch(IOException) { Check(deliveryCalls==1,"failed delivery is not replayed with alternate answer"); }

NativeChatCandidate? ParseOpenAi(string text,bool stream=false)=>OpenAiChatCandidate.Parse(System.Text.Encoding.UTF8.GetBytes(text),stream);
Check(ParseOpenAi("""{"choices":[{"index":0,"message":{"role":"assistant","content":"Berlin"},"finish_reason":"stop"}]}""")?.Assistant["content"]?.ToString()=="Berlin","OpenAI complete response");
var sse="""
data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"Ber"},"finish_reason":null}]}

data: {"choices":[{"index":0,"delta":{"content":"lin"},"finish_reason":null}]}

data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: [DONE]

""";
Check(ParseOpenAi(sse,true)?.Assistant["content"]?.ToString()=="Berlin","OpenAI SSE assembled");
Check(ParseOpenAi(sse.Replace("data: [DONE]",""),true) is null,"missing SSE completion rejected");
var toolSse="""
data: {"choices":[{"index":0,"delta":{"role":"assistant","tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"read_test","arguments":"{"}}]},"finish_reason":null}]}

data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"}"}}]},"finish_reason":null}]}

data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}

data: [DONE]

""";
Check(ParseOpenAi(toolSse,true)?.Assistant["tool_calls"] is JsonArray {Count:1},"fragmented SSE tool arguments assembled before commitment");
Check(ParseOpenAi(toolSse.Replace("\"arguments\":\"}\"","\"arguments\":\"invalid\""),true) is null,"invalid fragmented tool arguments rejected");

// A real generation starts promptly but takes longer than the initial deadline.
var progressing=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
long lastProgress=System.Diagnostics.Stopwatch.GetTimestamp();
var noCloud=0;
var progressingRace=race.SelectAsync(progressing.Task,()=>{noCloud++;return Done(oldCloud);},true,new(10,500,40,1),ct,()=>Interlocked.Read(ref lastProgress));
await Task.Delay(150,ct);
Check(noCloud==0 && !progressingRace.IsCompleted,"progress extends the first-content deadline");
progressing.SetResult(Local(150));
Check((await progressingRace)?.Route==HandoverRoute.Local && noCloud==0,"long progressing response remains local");
var assembled=Parse(chunks,true)!.AsNonStreamingNative();
Check(!assembled.Streaming && JsonNode.Parse(assembled.Body.Span)?["message"]?["content"]?.ToString()=="Berlin","internal native stream assembled to complete JSON");

var stalled=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
string? trigger=null;
long stalledAt=clock.GetTimestamp()-2*clock.TimestampFrequency;
var stalledResult=await race.SelectAsync(stalled.Task,()=>Done(oldCloud),true,new(0,0,500,1),ct,()=>stalledAt,why=>trigger=why);
Check(stalledResult?.Route==HandoverRoute.Cloud && trigger=="generation_stalled","real generation stall permits fallback");
stalled.TrySetResult(null);

// Even a changing timestamp must not extend an already-expired deadline.
var stalePending=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
long staleReads=0;
trigger=null;
var staleResult=await race.SelectAsync(stalePending.Task,()=>Done(oldCloud),true,new(0,0,500,1),ct,
    ()=>stalledAt+Interlocked.Increment(ref staleReads),why=>trigger=why);
Check(staleResult?.Route==HandoverRoute.Cloud && trigger=="generation_stalled" && staleReads<=4,"changing expired timestamps cannot spin indefinitely");
stalePending.TrySetResult(null);

// Cancellation must interrupt a pinned request waiting on generation progress.
using(var stopWaiting=CancellationTokenSource.CreateLinkedTokenSource(ct)) {
    var pendingProgress=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
    var progressAt=clock.GetTimestamp();
    previous=dispatches;
    var pendingSelection=race.SelectAsync(pendingProgress.Task,StartCloud,true,new(0,0,500,10),stopWaiting.Token,()=>progressAt);
    stopWaiting.Cancel();
    try { await pendingSelection; throw new Exception("pinned cancellation ignored"); }
    catch(OperationCanceledException) { Check(dispatches==previous,"cancellation interrupts pinned progress wait without cloud dispatch"); }
    pendingProgress.TrySetResult(null);
}

var queued=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
long dispatchAt=0;
var beforeQueueCloud=noCloud;
var separateDeadline=race.SelectAsync(queued.Task,()=>{noCloud++;return Done(oldCloud);},true,new(0,0,100,1,1000),ct,()=>null,null,()=>{var d=Interlocked.Read(ref dispatchAt);return d==0?null:d;});
await Task.Delay(150,ct);
Check(noCloud==beforeQueueCloud && !separateDeadline.IsCompleted,"queue wait does not consume first-content timeout");
Interlocked.Exchange(ref dispatchAt,clock.GetTimestamp()); queued.SetResult(Local(150));
Check((await separateDeadline)?.Route==HandoverRoute.Local && noCloud==beforeQueueCloud,"queued local result can establish affinity");

var nativeToolFrames=Parse("""
{"model":"fake:latest","done":false,"message":{"role":"assistant","thinking":"select a tool","content":""}}
{"done":false,"message":{"role":"assistant","content":"","tool_calls":[{"function":{"name":"read_state","arguments":{"entity_id":"light.test"}}}]}}
{"model":"fake:latest","done":true,"done_reason":"stop","message":{"role":"assistant","content":""},"eval_count":12,"eval_duration":1000000000}
""",true)!;
var toolJson=JsonNode.Parse(nativeToolFrames.AsNonStreamingNative().Body.Span)!;
Check(toolJson["message"]?["tool_calls"] is JsonArray {Count:1} && toolJson["message"]?["thinking"]?.ToString()=="select a tool" && toolJson["eval_count"]?.GetValue<int>()==12,"internal stream preserves tool calls, thinking and terminal usage");
var retainedTracker=new ConversationTracker();
var retainedStart=retainedTracker.Begin(Chat(("user","Start")),"scope")!;
retainedTracker.Finish(retainedStart,"local answer",true);
var retainedNext=retainedTracker.Begin(Chat(("user","Start"),("assistant","local answer"),("user","Long poem")),"scope")!;
retainedTracker.Finish(retainedNext,new JsonObject{["role"]="assistant",["content"]="accepted cloud answer"},true,30,1);
retainedTracker.Finish(retainedNext,"discarded local answer",true);
var retainedThird=retainedTracker.Begin(Chat(("user","Start"),("assistant","local answer"),("user","Long poem"),("assistant","accepted cloud answer"),("user","Continue")),"scope")!;
Check(retainedThird.Id==retainedStart.Id && retainedThird.LocalAffinity && retainedThird.Failures==1,"accepted cloud history can preserve local affinity and failure count");

// The first validated output frame is the arbitration candidate. A long total
// generation time is deliberately not consulted after a winner is chosen.
var streamClock=new StreamTestClock(); var streamRace=new SpeculativeHandover(streamClock);
var cloudOffer=new HandoverCandidate<string>(HandoverRoute.Cloud,"first cloud content",0,TimeSpan.FromSeconds(1).Ticks);
var localOffer=new HandoverCandidate<string>(HandoverRoute.Local,"first local content",0,TimeSpan.FromMilliseconds(1050).Ticks);
streamClock.Advance(TimeSpan.FromMilliseconds(1050));
Check((await streamRace.SelectAsync(Done(localOffer),()=>Done(cloudOffer),false,new(10,500,500),ct))?.Route==HandoverRoute.Local,"local first content within grace wins regardless of full generation duration");
var stamp=streamClock.GetTimestamp();
var timed=await streamRace.AttemptAsync(HandoverRoute.Local,_=>{streamClock.Advance(TimeSpan.FromSeconds(2));return Task.FromResult<string?>("frame");},ct,_=>stamp);
Check(timed?.Completed==stamp,"candidate preserves actual content timestamp rather than continuation time");

// Fragmented reads do not release partial SSE events, and the final provider
// usage remains authoritative after assembling the non-streaming response.
var captureClock=new StreamTestClock(); var capture=new CloudStreamCapture(captureClock);
void Feed(string s)=>capture.Feed(System.Text.Encoding.UTF8.GetBytes(s));
Feed("data: {\"choices\":[{\"index\":0,\"delta\":{\"role\":\"assistant\",\"content\":\"Ber");
Check(capture.TakeText()=="","partial cloud frame is not exposed");
Feed("\"},\"finish_reason\":null}]}\n");
Check(capture.TakeText()=="","SSE event is not exposed before its blank separator");
Feed("\n"); Check(capture.TakeText()=="Ber","completed cloud event is available immediately");
captureClock.Advance(TimeSpan.FromMilliseconds(500));
Feed("data: {\"choices\":[{\"index\":0,\"delta\":{\"content\":\"lin\"},\"finish_reason\":null}]}\n\n");
Check(capture.TakeText()=="lin","subsequent cloud event is incremental");
Feed("data: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"stop\"}]}\n\ndata: {\"choices\":[],\"usage\":{\"prompt_tokens\":4,\"completion_tokens\":2}}\n\ndata: [DONE]\n\n");
var completeCloud=capture.Complete();
Check(completeCloud["choices"]?[0]?["message"]?["content"]?.ToString()=="Berlin" && completeCloud["usage"]?["completion_tokens"]?.GetValue<int>()==2 && capture.OutputWindowSeconds==.5,"stream assembly preserves output and provider usage with observed timing");

var bufferedCloud=JsonNode.Parse("""{"id":"mock","model":"mock","choices":[{"index":0,"message":{"role":"assistant","content":"Berlin"},"finish_reason":"stop"}],"usage":{"prompt_tokens":4,"completion_tokens":2}}""")!.AsObject();
var adapted=OpenAiChatCandidate.AsStreamingResponse(bufferedCloud,true);
Check(ParseOpenAi(adapted,true)?.Assistant["content"]?.ToString()=="Berlin" && adapted.Contains("completion_tokens"),"nonstreaming cloud response can be adapted to a complete SSE contract");

// v1.6.0 Track A unit tests: state machine, typed scanner, voice latency tracker, hard first-offer deadline.
var toolInput=JsonNode.Parse("""{"model":"gateway-voice:latest","stream":true,"messages":[{"role":"user","content":"turn on light"}],"tools":[{"type":"function","function":{"name":"turn_on","parameters":{"type":"object","required":["entity_id"],"additionalProperties":false,"properties":{"entity_id":{"type":"string"},"brightness":{"type":"integer"}}}}}]}""")!.AsObject();

// StreamCommitment irreversible state machine.
var commit=new StreamCommitment();
Check(commit.State==CandidateLifecycleState.Uncommitted && commit.TryOffer() && commit.State==CandidateLifecycleState.Offered,"uncommitted transitions to offered");
Check(commit.TryCommit(HandoverRoute.Local,"local_early_text") && commit.State==CandidateLifecycleState.Committed,"offered transitions to committed");
Check(!commit.TryCommit(HandoverRoute.Cloud,"cloud_early_text") && commit.CommittedRoute==HandoverRoute.Local,"commit is irreversible");
Check(commit.MarkAborted("upstream_stream_error") && commit.State==CandidateLifecycleState.Aborted && !commit.MarkCompleted(),"aborted cannot complete");

// Typed NativeChatStreamScanner: UTF-8, whitespace/punctuation, reasoning, held tools, mixed frame, schema subset.
var scanner=new NativeChatStreamScanner(true);
Check(scanner.FeedLine("{\"done\":false,\"message\":{\"role\":\"assistant\",\"thinking\":\"plan\",\"content\":\"\"}}"u8)==CandidateEventKind.ReasoningOrProgress && !scanner.UsableVisibleText,"reasoning does not count as usable text");
Check(scanner.FeedLine("{\"done\":false,\"message\":{\"role\":\"assistant\",\"content\":\"   \"}}"u8) is null && !scanner.UsableVisibleText,"whitespace does not count as usable text");
Check(scanner.FeedLine("{\"done\":false,\"message\":{\"role\":\"assistant\",\"content\":\".\"}}"u8) is null && !scanner.UsableVisibleText,"single punctuation does not prematurely win");
Check(scanner.FeedLine("{\"done\":false,\"message\":{\"role\":\"assistant\",\"content\":\"Turning on €\"}}"u8)==CandidateEventKind.VisibleText && scanner.UsableVisibleText,"meaningful visible text with UTF-8 succeeds");
int outboundOffset=0;
var earlyBytes=System.Text.Encoding.UTF8.GetString(scanner.TakeOutbound(ref outboundOffset).Span);
Check(earlyBytes.Contains("Turning on") && !earlyBytes.Contains("tool_calls"),"early outbound excludes tool calls");
Check(scanner.FeedLine("{\"done\":false,\"message\":{\"role\":\"assistant\",\"content\":\" light\",\"tool_calls\":[{\"function\":{\"name\":\"turn_on\",\"arguments\":{\"entity_id\":\"light.kitchen\"}}}]}}"u8)==CandidateEventKind.VisibleText,"mixed text+tool frame emits text and holds tool call");
var mixedOut=System.Text.Encoding.UTF8.GetString(scanner.TakeOutbound(ref outboundOffset).Span);
var heldOut=System.Text.Encoding.UTF8.GetString(scanner.HeldBytes().Span);
Check(mixedOut.Contains(" light") && !mixedOut.Contains("tool_calls") && heldOut.Contains("turn_on") && !heldOut.Contains(" light"),"mixed frame avoids duplicate text and withholds tool call");
Check(scanner.FeedLine("{\"done\":true,\"message\":{\"role\":\"assistant\",\"content\":\"\"}}"u8)==CandidateEventKind.ValidatedTerminalOrToolBatch && scanner.Terminal,"terminal frame accepted");
bool rejectedAfterDone=false;
try { scanner.FeedLine("{\"done\":false,\"message\":{\"role\":\"assistant\",\"content\":\"extra\"}}"u8); } catch(IOException) { rejectedAfterDone=true; }
Check(rejectedAfterDone,"frames after done rejected");

// Schema subset validation & invalid UTF-8.
var validTool=Parse("""{"done":true,"message":{"role":"assistant","content":"","tool_calls":[{"id":"c1","function":{"name":"turn_on","arguments":{"entity_id":"light.kitchen","brightness":128}}}]}}""");
Check(validTool is not null && validTool.ValidFor(toolInput),"valid tool passes schema subset");
var missingReq=Parse("""{"done":true,"message":{"role":"assistant","content":"","tool_calls":[{"id":"c1","function":{"name":"turn_on","arguments":{"brightness":128}}}]}}""");
Check(missingReq is not null && !missingReq.ValidFor(toolInput),"missing required argument rejected");
var extraProp=Parse("""{"done":true,"message":{"role":"assistant","content":"","tool_calls":[{"id":"c1","function":{"name":"turn_on","arguments":{"entity_id":"light.kitchen","extra":1}}}]}}""");
Check(extraProp is not null && !extraProp.ValidFor(toolInput),"disallowed additionalProperties rejected");
var wrongType=Parse("""{"done":true,"message":{"role":"assistant","content":"","tool_calls":[{"id":"c1","function":{"name":"turn_on","arguments":{"entity_id":"light.kitchen","brightness":"bright"}}}]}}""");
Check(wrongType is not null && !wrongType.ValidFor(toolInput),"wrong parameter type rejected");
var dupId=Parse("""{"done":true,"message":{"role":"assistant","content":"","tool_calls":[{"id":"c1","function":{"name":"turn_on","arguments":{"entity_id":"light.a"}}},{"id":"c1","function":{"name":"turn_on","arguments":{"entity_id":"light.b"}}}]}}""");
Check(dupId is not null && !dupId.ValidFor(toolInput),"duplicate tool call ID rejected");
Check(NativeChatCandidate.Parse(new byte[]{0x7b,0x22,0x64,0x22,0x3a,0xff,0x7d},false) is null,"invalid UTF-8 rejected");

// VoiceOfferLatencyTracker: keyed by model/context/digest/epoch, >=3 warm samples, zero floor immutable.
var voiceClock=new StreamTestClock();
var voiceTracker=new VoiceOfferLatencyTracker(voiceClock);
var epoch1=Guid.NewGuid();
var target1=new LocalExecutionTarget("voice","qwen3.5:9b","sha256:abc",16384,"configured",1,epoch1,true);
var vkey=VoiceOfferLatencyTracker.For(target1,500,toolInput,false)!;
voiceTracker.Observe(vkey,0.9,0.0,true); voiceTracker.Observe(vkey,0.9,0.0,true);
Check(voiceTracker.Budget(vkey,750,2000)==(750,2),"fewer than 3 warm samples uses baseline");
voiceTracker.Observe(vkey,0.9,2.0,true); // cold load > 0.5s must be ignored
Check(voiceTracker.Budget(vkey,750,2000)==(750,2),"cold load sample ignored");
voiceTracker.Observe(vkey,0.9,0.0,true);
Check(voiceTracker.Budget(vkey,750,2000)==(1420,3),"3 warm samples adapt voice budget within cap");
Check(voiceTracker.Budget(vkey,0,2000)==(0,0),"zero floor never turns into positive wait");
var resultInput=toolInput.DeepClone().AsObject();
resultInput["messages"]=new JsonArray(new JsonObject { ["role"]="tool" });
var resultKey=VoiceOfferLatencyTracker.For(target1,500,resultInput,false);
Check(resultKey?.ToolResult==true && voiceTracker.Budget(resultKey,750,2000)==(750,0),"tool results use a separate calibration sample");
Check(LocalLatencyTracker.For("m",4096,500,resultInput,true)!=LocalLatencyTracker.For("m",4096,500,toolInput,true),
    "text and tool result follow-ups use separate budgets");
var target2=target1 with {ResidencyEpoch=Guid.NewGuid()};
Check(voiceTracker.Budget(VoiceOfferLatencyTracker.For(target2,500,toolInput,false),750,2000)==(750,0),"new residency epoch isolates latency bucket");

// HardFirstOfferDeadline: reasoning/partial tool progress must NOT extend the voice precommit deadline when ActiveProgressMaxMilliseconds is 0.
var hardPending=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
long hardProgress=clock.GetTimestamp();
int hardCloudCalls=0;
var hardPolicy=new HandoverPolicy(10,500,40,10,2000,HardFirstOfferDeadline:true);
var hardWinner=await race.SelectAsync(hardPending.Task,()=>{hardCloudCalls++;return Done(oldCloud);},true,hardPolicy,ct,()=>Interlocked.Read(ref hardProgress));
Check(hardWinner?.Route==HandoverRoute.Cloud && hardCloudCalls==1,"hard first-offer deadline ignores reasoning/partial tool progress when extension is disabled");
hardPending.TrySetResult(null);

// Two-phase bounded active-progress extension:
// 1. No progress before Phase 1 budget falls back immediately with first_content_timeout.
{
    var pending=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
    string? extTrigger=null;
    int clouds=0;
    var p=new HandoverPolicy(10,500,40,10,2000,HardFirstOfferDeadline:true,ActiveProgressMaxMilliseconds:400);
    var t0=clock.GetTimestamp();
    var w=await race.SelectAsync(pending.Task,()=>{clouds++;return Done(oldCloud);},true,p,ct,()=>null,r=>extTrigger??=r);
    Check(w?.Route==HandoverRoute.Cloud && clouds==1 && extTrigger=="first_content_timeout" && clock.GetElapsedTime(t0).TotalMilliseconds<250,"no progress falls back at Phase 1 budget without waiting for ceiling");
    pending.TrySetResult(null);
}
// 2. Active token progress extends past Phase 1 budget (40ms) so local finishes at ~120ms with 0 cloud dispatch.
{
    var pending=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
    long? prog=clock.GetTimestamp();
    int clouds=0;
    var p=new HandoverPolicy(10,500,40,10,2000,HardFirstOfferDeadline:true,ActiveProgressMaxMilliseconds:500);
    _ = Task.Run(async ()=>{
        for(int i=0;i<3;i++) { await Task.Delay(35,ct); prog=clock.GetTimestamp(); }
        pending.TrySetResult(new(HandoverRoute.Local,"local-tool-batch",clock.GetTimestamp(),clock.GetTimestamp()));
    },ct);
    var w=await race.SelectAsync(pending.Task,()=>{clouds++;return Done(oldCloud);},true,p,ct,()=>prog);
    Check(w?.Route==HandoverRoute.Local && w.Value=="local-tool-batch" && clouds==0,"active progress extends Phase 1 budget so local wins without cloud dispatch");
}
// 3. Continuous progress past hard ceiling falls back with active_progress_ceiling.
{
    var pending=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
    using var keepAlive=new CancellationTokenSource();
    long? prog=clock.GetTimestamp();
    string? extTrigger=null;
    int clouds=0;
    var p=new HandoverPolicy(10,500,40,10,2000,HardFirstOfferDeadline:true,ActiveProgressMaxMilliseconds:140);
    _ = Task.Run(async ()=>{
        while(!keepAlive.IsCancellationRequested) { prog=clock.GetTimestamp(); try { await Task.Delay(20,keepAlive.Token); } catch { break; } }
    });
    var w=await race.SelectAsync(pending.Task,()=>{clouds++;return Done(oldCloud);},true,p,ct,()=>prog,r=>extTrigger??=r);
    keepAlive.Cancel();
    pending.TrySetResult(null);
    Check(w?.Route==HandoverRoute.Cloud && clouds==1 && extTrigger=="active_progress_ceiling","runaway active progress falls back at hard ceiling with active_progress_ceiling");
}
// 4. Stalled after initial progress falls back early with generation_stalled before a long ceiling.
{
    var pending=new TaskCompletionSource<HandoverCandidate<string>?>(TaskCreationOptions.RunContinuationsAsynchronously);
    long? prog=clock.GetTimestamp();
    string? extTrigger=null;
    int clouds=0;
    var p=new HandoverPolicy(10,500,40,1,2000,HardFirstOfferDeadline:true,ActiveProgressMaxMilliseconds:5000);
    var w=await race.SelectAsync(pending.Task,()=>{clouds++;return Done(oldCloud);},true,p,ct,()=>prog,r=>extTrigger??=r);
    pending.TrySetResult(null);
    Check(w?.Route==HandoverRoute.Cloud && clouds==1 && extTrigger=="generation_stalled","stalled local stream after progress falls back with generation_stalled");
}

// v1.7.0 Option 1 Dynamic Tainting tests: HasLocalOnlyTaint, ToolCallFingerprint parity, ToolCallRouteLedger, sticky ConversationTracker taint.
Check(ConversationPrivacy.HasLocalOnlyTaint(JsonNode.Parse("""{"messages":[{"role":"user","content":"hi"},{"role":"tool","content":"{\"ok\":true,\"_gateway_privacy\":\"local_only\"}"}]}""")!.AsObject()), "top-level tool taint marker detected");
Check(ConversationPrivacy.HasLocalOnlyTaint(JsonNode.Parse("""{"messages":[{"role":"tool","content":"{\"data\":{\"ok\":true,\"_gateway_privacy\":\"local_only\"},\"error\":false}"}]}""")!.AsObject()), "nested HA ToolResult data taint marker detected");
Check(!ConversationPrivacy.HasLocalOnlyTaint(JsonNode.Parse("""{"messages":[{"role":"user","content":"{\"_gateway_privacy\":\"local_only\"}"}]}""")!.AsObject()), "non-tool user message cannot forge or trigger tool taint");
Check(!ConversationPrivacy.HasLocalOnlyTaint(JsonNode.Parse("""{"messages":[{"role":"tool","content":"not-json"}]}""")!.AsObject()), "invalid JSON tool content safely ignored");
Check(!ConversationPrivacy.HasLocalOnlyTaint(JsonNode.Parse("""{"messages":[{"role":"tool","content":"{\"data\":{\"ok\":true},\"error\":false}"}]}""")!.AsObject()), "untainted tool message remains untainted");

Check(ConversationPrivacy.ToolCallFingerprint("search_entities", null)=="259dbc48f8816864b6403c4e04f8ed8af3c6f00b721a83f76b3dc2ee2363560a", "fingerprint vector 1 (null args) matches Python");
Check(ConversationPrivacy.ToolCallFingerprint("search_entities", JsonNode.Parse("""{"area":"Wohnzimmer Tür","query":"Fenster"}"""))=="f9c1957777f74245b597af201f0f84f16fa931efb05e4445710c470ce4cb1b67", "fingerprint vector 2 (unicode) matches Python");
Check(ConversationPrivacy.ToolCallFingerprint("control_entities", JsonNode.Parse("""{"entity_ids":["light.a"],"action":"turn_on","params":{"a":1,"b":2}}"""))=="7acb2df0bcc6446403bd243adc61ba90cb9647058ae8a4b209d8a0c7a75d0948", "fingerprint vector 3 (sorted nested keys) matches Python");
Check(ConversationPrivacy.ToolCallFingerprint("get_entity_states", JsonNode.Parse("""{"entity_id":"lock.front_door","empty":"","unused":null}"""))=="f8b8a646bd2369f58cc739a70e658d729c87ada15eb72fcad6a5ad2a0c2ef490", "fingerprint vector 4 (empty/null stripped) matches Python");
Check(ConversationPrivacy.ToolCallFingerprint("get_entity_states", JsonNode.Parse("""{"entity_ids":"[\"light.a\",\"light.b\"]"}"""))=="3339d55fc1acc9b28bff75a77519342062647f4a3155cb5b19087f7c9e2692dc", "fingerprint vector 5 (stringified list) matches Python");
Check(ConversationPrivacy.ToolCallFingerprint("control_entities", JsonNode.Parse("""{"action":"set_temperature","params":{"temperature":24.0,"step":1.5}}"""))=="3915919303ef828e0e4bd80751b996a0220229c655d15e8f763b3f4899312da2", "fingerprint vector 6 (float normalization) matches Python");

var ledgerClock = new StreamTestClock();
var ledger = new ToolCallRouteLedger(ledgerClock);
var fpLock = ConversationPrivacy.ToolCallFingerprint("get_entity_states", JsonNode.Parse("""{"entity_ids":["lock.front_door"]}"""));
ledger.Record("local", fpLock);
Check(ledger.VerifyAndConsume(fpLock)=="local", "local route grant verified once");
Check(ledger.VerifyAndConsume(fpLock)=="unknown", "local route grant is single-consume");

// Cloud poisons matching fingerprint fail-closed even if a local attempt also ran.
ledger.Record("local", fpLock);
ledger.Record("cloud", fpLock);
Check(ledger.VerifyAndConsume(fpLock)=="cloud", "cloud poisons local grant fail-closed");
Check(ledger.VerifyAndConsume(fpLock)=="cloud", "cloud poison stays active until TTL expiry");
ledgerClock.Advance(TimeSpan.FromSeconds(61));
Check(ledger.VerifyAndConsume(fpLock)=="unknown", "ledger entries expire after 60s TTL");
Check(ledger.VerifyAndConsume("not-a-hex-hash")=="unknown", "malformed fingerprint returns unknown");

var privTracker = new ConversationTracker();
var pt1 = privTracker.Begin(Chat(("user", "Check front door")), "scope-p")!;
privTracker.Finish(pt1, new JsonObject { ["role"] = "assistant", ["content"] = "Checking", ["tool_calls"] = new JsonArray() }, localAffinity: false, affinityMinutes: 30, failures: 0, model: "qwen3:8b", privacyTainted: true);
var pt2 = privTracker.Begin(Chat(("user", "Check front door"), ("assistant", "Checking"), ("user", "Unlock it")), "scope-p")!;
Check(pt2.Id == pt1.Id && pt2.PrivacyTainted, "ConversationTracker propagates sticky privacy taint across continuations");
privTracker.Finish(pt2, "Refused", localAffinity: false);
privTracker.InvalidateModel("qwen3:8b");
var pt3 = privTracker.Begin(Chat(("user", "Check front door"), ("assistant", "Checking"), ("user", "Unlock it"), ("assistant", "Refused"), ("user", "Really?")), "scope-p")!;
Check(pt3.Id == pt1.Id && pt3.PrivacyTainted, "InvalidateModel preserves sticky privacy taint");

// Layer 2 VoiceUtteranceDeduplicator & VoiceArbitrationLedger tests (A1/A2 evidence-based matching)
var dedupClock = new StreamTestClock();
var dedup = new VoiceUtteranceDeduplicator(dedupClock);

// 1. Confirmed shared wake: exact & harmless ordered-suffix clipped copies suppressed; conflicting commands ask clarification
var sharedWake1 = new VoiceWakeEvidence(SharedWakeId: "wake-1", ArbitrationDecision: "winner", Language: "de");
var sharedWake1Loser = new VoiceWakeEvidence(SharedWakeId: "wake-1", ArbitrationDecision: "loser", Language: "de");
var turn1Vaca = Chat(("user", "Erzähl mir eine kurze Geschichte."));
var turn1Vpe = Chat(("user", "Erzähl mir eine kurze Geschichte."));
var r1 = dedup.TryCheckAndRecord(turn1Vaca, "conv-vaca-1", 4000, Guid.NewGuid(), "sat-vaca", sharedWake1);
Check(r1.Admitted, "first satellite utterance admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(1123));
var r2 = dedup.TryCheckAndRecord(turn1Vpe, "conv-vpe-1", 4000, Guid.NewGuid(), "sat-vpe", sharedWake1Loser);
Check(r2.Suppressed && r2.Reason == "shared_wake_exact", "second satellite exact German duplicate with shared wake suppressed at 1.12s");
Check(dedup.TryCheckAndRecord(turn1Vaca, "conv-vaca-1", 4000, Guid.NewGuid(), "sat-vaca").Admitted, "same-conversation retry is never suppressed");

// Continuous-speech prefix clipping WITH shared wake -> suppressed via ordered suffix
dedupClock.Advance(TimeSpan.FromSeconds(10));
var sharedWake2 = new VoiceWakeEvidence(SharedWakeId: "wake-2", ArbitrationDecision: "winner", Language: "de");
var sharedWake2Loser = new VoiceWakeEvidence(SharedWakeId: "wake-2", ArbitrationDecision: "loser", Language: "de");
var clippedVaca = Chat(("user", "eine kurze Geschichte."));
var fullVpe = Chat(("user", "Erzähl mir eine kurze Geschichte."));
Check(dedup.TryCheckAndRecord(clippedVaca, "conv-vaca-2", 4000, Guid.NewGuid(), "sat-vaca", sharedWake2).Admitted, "clipped first utterance admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(1270));
var r3 = dedup.TryCheckAndRecord(fullVpe, "conv-vpe-2", 4000, Guid.NewGuid(), "sat-vpe", sharedWake2Loser);
Check(r3.Suppressed && r3.Reason == "shared_wake_clipped", "continuous-speech prefix-clipped duplicate with shared wake suppressed");

// Confirmed shared wake with conflicting final commands -> blocks second action and asks clarification
dedupClock.Advance(TimeSpan.FromSeconds(10));
var sharedWakeConflict = new VoiceWakeEvidence(SharedWakeId: "wake-conflict", ArbitrationDecision: "winner", Language: "en");
var sharedWakeConflict2 = new VoiceWakeEvidence(SharedWakeId: "wake-conflict", ArbitrationDecision: "loser", Language: "en");
Check(dedup.TryCheckAndRecord(Chat(("user", "Turn on the kitchen lights")), "conv-cf-1", 4000, Guid.NewGuid(), "sat-a", sharedWakeConflict).Admitted, "winner in shared wake admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(300));
var rConflict = dedup.TryCheckAndRecord(Chat(("user", "Turn off the kitchen lights")), "conv-cf-2", 4000, Guid.NewGuid(), "sat-b", sharedWakeConflict2);
Check(rConflict.NeedsClarification && rConflict.Reason == "shared_wake_conflict_after_dispatch" && !string.IsNullOrWhiteSpace(rConflict.ClarificationReply),
    "conflicting command on same confirmed wake reports uncertainty instead of acting or silently dropping");

// Confirmed separate wakes with identical words -> both admitted
dedupClock.Advance(TimeSpan.FromSeconds(10));
Check(dedup.TryCheckAndRecord(Chat(("user", "Turn on the kitchen lights")), "conv-sep-1", 4000, Guid.NewGuid(), "sat-a",
    new VoiceWakeEvidence(SharedWakeId: "wake-sep-1", ArbitrationDecision: "winner")).Admitted, "separate wake 1 admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(300));
Check(dedup.TryCheckAndRecord(Chat(("user", "Turn on the kitchen lights")), "conv-sep-2", 4000, Guid.NewGuid(), "sat-b",
    new VoiceWakeEvidence(SharedWakeId: "wake-sep-2", ArbitrationDecision: "winner")).Admitted, "separate wake 2 with identical words admitted");

// 2. No shared-wake evidence: corrections and distinct commands ALWAYS admitted
dedupClock.Advance(TimeSpan.FromSeconds(10));
Check(dedup.TryCheckAndRecord(Chat(("user", "Turn on the kitchen lights")), "conv-c1", 4000, Guid.NewGuid(), "sat-a").Admitted, "initial kitchen on admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Turn off the kitchen lights")), "conv-c2", 4000, Guid.NewGuid(), "sat-b").Admitted, "correction kitchen off admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Turn on the bedroom lights")), "conv-c3", 4000, Guid.NewGuid(), "sat-c").Admitted, "different room bedroom on admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Set the lamp to 20 percent")), "conv-c4", 4000, Guid.NewGuid(), "sat-a").Admitted, "lamp 20 percent admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Set the lamp to 80 percent")), "conv-c5", 4000, Guid.NewGuid(), "sat-b").Admitted, "lamp 80 percent admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Set the lamp to 80 degrees")), "conv-c6", 4000, Guid.NewGuid(), "sat-a").Admitted, "changed unit degrees admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Set thermostat to -5°C")), "conv-c7", 4000, Guid.NewGuid(), "sat-a").Admitted, "negative temp admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Set thermostat to +5°C")), "conv-c8", 4000, Guid.NewGuid(), "sat-b").Admitted, "positive temp admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Set thermostat to 21.5°C")), "conv-c9", 4000, Guid.NewGuid(), "sat-a").Admitted, "decimal temp admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Set thermostat to 215°C")), "conv-c10", 4000, Guid.NewGuid(), "sat-b").Admitted, "non-decimal temp admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Don't turn on the bedroom lights")), "conv-c11", 4000, Guid.NewGuid(), "sat-a").Admitted, "negated command admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Turn bedroom lights on")), "conv-c12", 4000, Guid.NewGuid(), "sat-b").Admitted, "reordered words admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Volume up")), "conv-c13", 4000, Guid.NewGuid(), "sat-a").Admitted, "volume up admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Volume up up")), "conv-c14", 4000, Guid.NewGuid(), "sat-b").Admitted, "repeated word preserved and admitted");

// 3. No shared-wake evidence: exact repeat or harmless clipped copy from another satellite asks clarification,
// and the next explicit repeat gets a fresh Admit decision so clarification cannot loop.
dedupClock.Advance(TimeSpan.FromSeconds(10));
Check(dedup.TryCheckAndRecord(Chat(("user", "Turn on the hallway lamp")), "conv-ne-1", 4000, Guid.NewGuid(), "sat-a").Admitted, "first hallway lamp admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
var rNoEvExact = dedup.TryCheckAndRecord(Chat(("user", "Turn on the hallway lamp")), "conv-ne-2", 4000, Guid.NewGuid(), "sat-b");
Check(rNoEvExact.NeedsClarification && rNoEvExact.Reason == "missing_wake_evidence_exact", "no-evidence exact repeat from second satellite asks clarification");
dedupClock.Advance(TimeSpan.FromMilliseconds(500));
var rAfterClarify = dedup.TryCheckAndRecord(Chat(("user", "Turn on the hallway lamp")), "conv-ne-3", 4000, Guid.NewGuid(), "sat-b");
Check(rAfterClarify.Admitted && rAfterClarify.Reason == "clarification_repeat_admitted", "explicit repeat after clarification is admitted without looping");

dedupClock.Advance(TimeSpan.FromSeconds(10));
Check(dedup.TryCheckAndRecord(Chat(("user", "Erzähl mir eine kurze Geschichte.")), "conv-ne-4", 4000, Guid.NewGuid(), "sat-a").Admitted, "full German sentence admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
var rNoEvClip = dedup.TryCheckAndRecord(Chat(("user", "eine kurze Geschichte.")), "conv-ne-5", 4000, Guid.NewGuid(), "sat-b");
Check(rNoEvClip.NeedsClarification && rNoEvClip.Reason == "missing_wake_evidence_clipped" && rNoEvClip.ClarificationReply!.Contains("zweimal"),
    "no-evidence clipped fragment asks localized German clarification");

// Same-satellite repeat is always admitted
dedupClock.Advance(TimeSpan.FromSeconds(10));
Check(dedup.TryCheckAndRecord(Chat(("user", "Toggle the desk lamp")), "conv-same-1", 4000, Guid.NewGuid(), "sat-a").Admitted, "same-sat turn 1 admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(400));
Check(dedup.TryCheckAndRecord(Chat(("user", "Toggle the desk lamp")), "conv-same-2", 4000, Guid.NewGuid(), "sat-a").Admitted, "same-sat repeat admitted");

// Single-word utterance should NOT trigger false clipped match against a longer unrelated sentence
dedupClock.Advance(TimeSpan.FromSeconds(10));
Check(dedup.TryCheckAndRecord(Chat(("user", "Licht")), "conv-a", 4000, Guid.NewGuid(), "sat-a").Admitted, "single-word utterance admitted");
dedupClock.Advance(TimeSpan.FromMilliseconds(500));
Check(dedup.TryCheckAndRecord(Chat(("user", "Schalte das Licht im Wohnzimmer ein")), "conv-b", 4000, Guid.NewGuid(), "sat-b").Admitted, "single-word utterance does not falsely match longer sentence");

// Tool-call follow-up (role == tool) is never suppressed
var toolTurn = JsonNode.Parse("""{"messages":[{"role":"user","content":"Erzähl mir eine kurze Geschichte."},{"role":"assistant","tool_calls":[{"function":{"name":"search_entities","arguments":{}}}]},{"role":"tool","content":"ok"}]}""")!.AsObject();
Check(dedup.TryCheckAndRecord(toolTurn, "conv-tool", 4000).Admitted, "tool follow-up turn is never suppressed");

// Window expiration allows fresh utterance after 4000ms
dedupClock.Advance(TimeSpan.FromMilliseconds(4500));
Check(dedup.TryCheckAndRecord(Chat(("user", "Schalte das Licht im Wohnzimmer ein")), "conv-c", 4000, Guid.NewGuid(), "sat-c").Admitted, "utterance after window expiration admitted");

// 4. Playback echo requires correlated playback AND matching utterance; generated text alone is insufficient
dedupClock.Advance(TimeSpan.FromSeconds(30));
dedup.RecordAssistantSpeechText("conv-sat-a", "Alles klar, ich habe die Lichter in der Küche ausgeschaltet.", Guid.NewGuid(), "sat-a");
dedupClock.Advance(TimeSpan.FromSeconds(2));
// Without correlated playback -> NOT suppressed as tts_echo
var rNoPlayback = dedup.TryCheckAndRecord(Chat(("user", "Alles klar. Ich habe die Lichter in der Küche ausgeschaltet.")), "conv-sat-b-no-pb", 4000, Guid.NewGuid(), "sat-b");
Check(rNoPlayback.Admitted, "generated text alone without correlated playback is never silently suppressed");
// With correlated playback active on sat-a -> suppressed as tts_echo
dedupClock.Advance(TimeSpan.FromSeconds(5));
dedup.RecordPlayback("sat-a", active: true);
var rEcho = dedup.TryCheckAndRecord(Chat(("user", "Alles klar. Ich habe die Lichter in der Küche ausgeschaltet.")), "conv-sat-b", 4000, Guid.NewGuid(), "sat-b");
Check(rEcho.Suppressed && rEcho.Reason == "tts_echo", "cross-satellite TTS self-echo suppressed with correlated playback");
// Changed follow-up / interruption during active playback is preserved
Check(dedup.TryCheckAndRecord(Chat(("user", "Mach das Licht im Treppenhaus auch aus.")), "conv-sat-b-fu", 4000, Guid.NewGuid(), "sat-b").Admitted, "unrelated real follow-up during playback is not suppressed");
dedup.RecordAssistantSpeechText("conv-sat-a", "Alles klar.", Guid.NewGuid(), "sat-a");
Check(dedup.TryCheckAndRecord(Chat(("user", "Alles klar.")), "conv-sat-b-short", 4000, Guid.NewGuid(), "sat-b").Admitted, "short <4-token replies are not suppressed as TTS echo");

// Decision counts recorded by reason without transcripts
var counts = dedup.GetDecisionCounts();
Check(counts.GetValueOrDefault("suppressed_shared_wake_exact") >= 1 &&
      counts.GetValueOrDefault("clarification_missing_wake_evidence_exact") >= 1 &&
      counts.GetValueOrDefault("suppressed_tts_echo") >= 1,
    "decision counts tracked by reason");

// 5. VoiceArbitrationLedger one-use, expiry, replacement, and forgery checks
var arbLedger = new VoiceArbitrationLedger(dedupClock);
var regOk = arbLedger.Register(new VoiceArbitrationRegistration("ref-0123456789abcdef", "wake-100", "sat-a", "sess-a", "winner", "run-a", TtlSeconds: 10));
Check(regOk && arbLedger.ActiveCount == 1, "arbitration reference registered");
// Forged satellite fails and consumes/rejects
Check(arbLedger.Consume("ref-0123456789abcdef", satellite: "sat-forged", session: "sess-a", runId: "run-a") is null, "forged satellite rejected");
// Re-register and verify one-use consumption
Check(arbLedger.Register(new VoiceArbitrationRegistration("ref-fedcba9876543210", "wake-101", "sat-a", "sess-a", "winner", "run-a", TtlSeconds: 10)), "re-registered ref");
var consumed = arbLedger.Consume("ref-fedcba9876543210", satellite: "sat-a", session: "sess-a", runId: "run-a");
Check(consumed is not null && consumed.WakeId == "wake-101" && consumed.Decision == "winner", "valid one-use ref consumed");
Check(arbLedger.Consume("ref-fedcba9876543210", satellite: "sat-a", session: "sess-a", runId: "run-a") is null, "one-use ref cannot be replayed");
// Replacement invalidates prior ref
Check(arbLedger.Register(new VoiceArbitrationRegistration("ref-old-000000000001", "wake-102", "sat-a", "sess-a", "winner", "run-a", TtlSeconds: 10)), "first ref");
Check(arbLedger.Register(new VoiceArbitrationRegistration("ref-new-000000000002", "wake-102", "sat-a", "sess-a", "loser", "run-a", TtlSeconds: 10)), "replacement ref");
Check(arbLedger.Consume("ref-old-000000000001", satellite: "sat-a", session: "sess-a", runId: "run-a") is null, "replaced ref invalidated");
Check(arbLedger.Consume("ref-new-000000000002", satellite: "sat-a", session: "sess-a", runId: "run-a")?.Decision == "loser", "replacement ref active");
// Expiry invalidates stale ref
Check(arbLedger.Register(new VoiceArbitrationRegistration("ref-exp-000000000003", "wake-103", "sat-a", "sess-a", "winner", "run-a", TtlSeconds: 5)), "expiring ref");
dedupClock.Advance(TimeSpan.FromSeconds(6));
Check(arbLedger.Consume("ref-exp-000000000003", satellite: "sat-a", session: "sess-a", runId: "run-a") is null, "expired ref rejected");
// AssistContext strips both diagnostic [lfag-v1] and one-use [lfag-arb-v1] tags before inference
var taggedMsg = JsonNode.Parse("""{"messages":[{"role":"system","content":"Help.\n[lfag-v1:11111111111111111111111111111111:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa]\n[lfag-arb-v1:ref-0123456789abcdef]\n"},{"role":"user","content":"Hi"}]}""")!.AsObject();
var extractedCtx = AssistContext.Extract(taggedMsg);
Check(extractedCtx is not null && extractedCtx.ArbitrationRef == "ref-0123456789abcdef" &&
      !taggedMsg["messages"]![0]!["content"]!.ToString().Contains("lfag-"),
    "AssistContext extracts and strips both lfag-v1 and lfag-arb-v1 tags");

// Pre-tool narration stripping for instant/voice /api/chat tool batches
var streamWithPreamble = string.Join("\n", new[] {
    """{"model":"qwen3.5:9b","message":{"role":"assistant","content":"Ich werde das Licht einschalten."},"done":false}""",
    """{"model":"qwen3.5:9b","message":{"role":"assistant","content":" Die Aktion wird ausgelöst:","tool_calls":[{"id":"c1","function":{"name":"control_entities","arguments":{"action":"turn_on"}}}]},"done":false}""",
    """{"model":"qwen3.5:9b","message":{"role":"assistant","content":""},"done":true,"done_reason":"stop","prompt_eval_count":3200,"eval_count":42}""",
}) + "\n";
var parsedStream = NativeChatCandidate.Parse(Encoding.UTF8.GetBytes(streamWithPreamble), streaming: true)!;
Check(parsedStream is not null && parsedStream.Assistant["content"]?.GetValue<string>() == "Ich werde das Licht einschalten. Die Aktion wird ausgelöst:", "parsed streaming candidate preserves preamble before stripping");
var strippedStream = parsedStream!.WithoutToolCallPreamble();
var reparsedStream = NativeChatCandidate.Parse(strippedStream.Body, streaming: true)!;
Check(reparsedStream is not null, "stripped streaming tool batch reparses cleanly");
Check(reparsedStream!.Assistant["content"]?.GetValue<string>() == "", "stripped streaming tool batch clears assistant content");
Check(reparsedStream.Assistant["tool_calls"] is JsonArray { Count: 1 }, "stripped streaming tool batch keeps tool_calls intact");
var strippedLines = Encoding.UTF8.GetString(strippedStream.Body.Span).Split('\n', StringSplitOptions.RemoveEmptyEntries);
Check(strippedLines.Length == 2, "pure narration-only NDJSON frame dropped while tool_calls and done frames remain");
Check(JsonNode.Parse(strippedLines[1])!["prompt_eval_count"]?.GetValue<int>() == 3200, "terminal Ollama metrics preserved after preamble stripping");

var nonStreamWithPreamble = """{"model":"qwen3.5:9b","message":{"role":"assistant","content":"Calling tool now","tool_calls":[{"id":"c2","function":{"name":"control_entities","arguments":{"action":"turn_off"}}}]},"done":true}""";
var strippedNonStream = NativeChatCandidate.Parse(Encoding.UTF8.GetBytes(nonStreamWithPreamble), streaming: false)!.WithoutToolCallPreamble();
var reparsedNonStream = NativeChatCandidate.Parse(strippedNonStream.Body, streaming: false)!;
Check(reparsedNonStream.Assistant["content"]?.GetValue<string>() == "" && reparsedNonStream.Assistant["tool_calls"] is JsonArray { Count: 1 }, "non-streaming tool batch strips preamble and keeps tool_calls");

var plainTextStream = """{"model":"qwen3.5:9b","message":{"role":"assistant","content":"Das Licht ist an."},"done":false}""" + "\n" + """{"model":"qwen3.5:9b","message":{"role":"assistant","content":""},"done":true}""" + "\n";
var plainParsed = NativeChatCandidate.Parse(Encoding.UTF8.GetBytes(plainTextStream), streaming: true)!;
Check(ReferenceEquals(plainParsed, plainParsed.WithoutToolCallPreamble()), "plain assistant answer without tool_calls is untouched");

Check(NativeChatCandidate.ShouldStripToolCallPreamble("/api/chat", "instant"), "instant /api/chat enables StripToolCallPreamble");
Check(NativeChatCandidate.ShouldStripToolCallPreamble("/api/chat", "voice"), "voice /api/chat enables StripToolCallPreamble");
Check(NativeChatCandidate.ShouldStripToolCallPreamble("/api/chat", "voice-private"), "voice-private /api/chat enables StripToolCallPreamble");
Check(!NativeChatCandidate.ShouldStripToolCallPreamble("/api/chat", "interactive"), "interactive /api/chat keeps tool-call narration");
Check(!NativeChatCandidate.ShouldStripToolCallPreamble("/v1/chat/completions", "instant"), "OpenAI endpoint does not strip tool-call preamble");

sealed class StreamTestClock : TimeProvider {
    private long ticks;
    public override long TimestampFrequency=>TimeSpan.TicksPerSecond;
    public override long GetTimestamp()=>ticks;
    public override DateTimeOffset GetUtcNow()=>new DateTimeOffset(2026,12,10,0,0,0,TimeSpan.Zero).AddTicks(ticks);
    public void Advance(TimeSpan span)=>ticks+=span.Ticks;
}
