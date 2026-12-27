using LocalFirstAiGateway.Scheduling;
using P = LocalFirstAiGateway.Scheduling.InferencePriority;

await PriorityAndFifo();
await Aging();
await PrivacyAging();
await CapacityAndCancellation();
await ConcurrentCancellation();
await AbsoluteInstant();
await VoiceConversationHold();
await PlaybackSessions();
RunnerCancellationEvidence();
EndpointPolicyChecks();
GamingEvictionChecks();
CalibrationSafety();
ProfileModelOverrideValidation();
ProfileTimeoutOverridesValidation();
VoiceSessionHoldZeroAndPreparationPolicy();
VoicePreferredEvictionPolicy();
await DurableQueueSeat();
DeferredProfileDefaults();
await DeferredPreemption();
await BufferedPreemptionAndReserve();
await SaturatedInstantDisplacement();
await DisplacedCancellationAndReprioritization();
await DisplacedAging();
await DisplacedCancellationRace();
ColdPlanValidation();
ResourcePolicies();
DesktopProtectionPolicies();
ManagedGpuProcessIdentity();
DeferredPersistence();
EventuallyPersistence();
ProfileMigration();
EncryptedV142Migration();
DurableChatPayload();
Console.WriteLine("All scheduler regression tests passed.");

static void Check(bool condition, string message)
{
    if (!condition) throw new Exception(message);
}
static async Task<InferenceScheduler.Lease> Get(Task<InferenceScheduler.Lease?> task) =>
    await task.WaitAsync(TimeSpan.FromSeconds(5)) ?? throw new Exception("Unexpected rejection");
static async Task Canceled(Task task)
{
    try { await task.WaitAsync(TimeSpan.FromSeconds(5)); }
    catch (OperationCanceledException) { return; }
    throw new Exception("Expected cancellation");
}
static async Task PriorityAndFifo()
{
    var s = new InferenceScheduler(4, TimeSpan.FromMinutes(1));
    using var first = await Get(s.AcquireAsync("first", P.Normal, default));
    var low = s.AcquireAsync("low", P.Background, default);
    var high1 = s.AcquireAsync("high1", P.Interactive, default);
    var high2 = s.AcquireAsync("high2", P.Interactive, default);
    var normal = s.AcquireAsync("normal", P.Normal, default);
    first.SetStage("forwarding");
    var snap = s.Snapshot();
    Check(snap.Active && snap.Queue == 4 && snap.ActiveRequest?.Stage == "forwarding", "snapshot");
    Check(snap.Waiting.Select(e => e.Endpoint).SequenceEqual(new[]{"high1","high2","normal","low"}), "dispatch order");
    first.Dispose();
    using var h1 = await Get(high1);
    Check(!high2.IsCompleted && !low.IsCompleted, "single slot");
    first.Dispose(); // A second dispose must not release another request's lease.
    Check(!high2.IsCompleted, "idempotent release");
    h1.Dispose();
    using var h2 = await Get(high2); h2.Dispose();
    using var n = await Get(normal); n.Dispose();
    using var l = await Get(low); l.Dispose();
    Check(!s.Snapshot().Active && s.Snapshot().Queue == 0, "idle");
}
static async Task Aging()
{
    var clock = new TestClock();
    var s = new InferenceScheduler(4, TimeSpan.FromSeconds(30), clock);
    using var active = await Get(s.AcquireAsync("first", P.Normal, default));
    var older = s.AcquireAsync("older", P.Background, default);
    clock.Advance(TimeSpan.FromSeconds(61));
    var newer = s.AcquireAsync("newer", P.Interactive, default);
    Check(s.Snapshot().Waiting[0].Endpoint == "older" && s.Snapshot().Waiting[0].EffectivePriority == "interactive", "aging");
    active.Dispose();
    using var o = await Get(older); o.Dispose();
    using var n = await Get(newer);
}
static async Task PrivacyAging()
{
    var clock = new TestClock();
    var s = new InferenceScheduler(4, TimeSpan.FromSeconds(30), clock);
    using var active = await Get(s.AcquireAsync("first", P.Normal, default));
    var pending = s.AcquireAsync("private", P.Background, default, "private", false, 180);
    clock.Advance(TimeSpan.FromSeconds(61));
    var item = s.Snapshot().Waiting.Single();
    Check(item.EffectivePriority == "interactive" && !item.AllowCloud && item.RemainingLocalWaitSeconds == 119, "privacy must survive aging");
    active.Dispose();
    using var lease = await Get(pending);
    Check(s.Snapshot().ActiveRequest?.AllowCloud == false, "privacy must survive dispatch");
}
static async Task CapacityAndCancellation()
{
    var s = new InferenceScheduler(1, TimeSpan.FromSeconds(30));
    using var active = await Get(s.AcquireAsync("first", P.Normal, default));
    using var cts = new CancellationTokenSource();
    var pending = s.AcquireAsync("pending", P.Normal, cts.Token);
    Check(await s.AcquireAsync("full", P.Interactive, default) is null, "queue full");
    cts.Cancel(); await Canceled(pending);
    Check(s.Snapshot().Queue == 0, "cancel removes waiting entry");
    await Canceled(s.AcquireAsync("already canceled", P.Normal, cts.Token));
    var next = s.AcquireAsync("replacement", P.Normal, default);
    active.Dispose();
    using var replacement = await Get(next);
}
static async Task ConcurrentCancellation()
{
    for (var i = 0; i < 100; i++)
    {
        var s = new InferenceScheduler(2, TimeSpan.FromSeconds(30));
        using var a = await Get(s.AcquireAsync("first", P.Normal, default));
        using var cts = new CancellationTokenSource();
        var p = s.AcquireAsync("racing", P.Normal, cts.Token);
        var next = s.AcquireAsync("next", P.Background, default);
        await Task.WhenAll(Task.Run(a.Dispose), Task.Run(cts.Cancel));
        try { using var granted = await Get(p); }
        catch (OperationCanceledException) { }
        using var n = await Get(next); n.Dispose();
        Check(!s.Snapshot().Active && s.Snapshot().Queue == 0, "race leaked slot");
    }
}
static async Task AbsoluteInstant()
{
    var clock=new TestClock(); var s=new InferenceScheduler(8,TimeSpan.FromSeconds(1),clock);
    using var active=await Get(s.AcquireAsync("first",P.Normal,default));
    var old=s.AcquireAsync("old",P.Background,default,"eventually");
    clock.Advance(TimeSpan.FromHours(2));
    var v1=s.AcquireAsync("voice1",P.Instant,default,"instant",false);
    var v2=s.AcquireAsync("voice2",P.Instant,default,"instant",true);
    Check(s.Snapshot().Waiting.Select(x=>x.Endpoint).SequenceEqual(new[]{"voice1","voice2","old"}),"instant beats all aging; FIFO ties");
    active.Dispose(); using var a=await Get(v1); a.Dispose(); using var b=await Get(v2); b.Dispose(); using var o=await Get(old);
}
static async Task DeferredPreemption()
{
    var s=new InferenceScheduler(4,TimeSpan.FromSeconds(30),preemptDeferredForInstant:true);
    using var active=await Get(s.AcquireAsync("deferred",P.Background,default,"deferred"));
    var voice=s.AcquireAsync("voice",P.Instant,default,"instant");
    Check(active.PreemptionToken.IsCancellationRequested,"preemption signal");
    Check(!voice.IsCompleted && s.Snapshot().ActiveRequest?.Endpoint=="deferred","no overlapping lease before drain");
    active.Dispose(); using var granted=await Get(voice);
    Check(!granted.PreemptionToken.IsCancellationRequested,"voice protected");
    var low=s.AcquireAsync("background",P.Background,default,"deferred");
    Check(!granted.PreemptionToken.IsCancellationRequested,"background never preempts voice");
    granted.Dispose(); using var l=await Get(low);
    var disabled=new InferenceScheduler(4,TimeSpan.FromSeconds(30));
    using var d=await Get(disabled.AcquireAsync("deferred",P.Background,default,"deferred"));
    var wait=disabled.AcquireAsync("voice",P.Instant,default,"instant");
    Check(!d.PreemptionToken.IsCancellationRequested,"preemption opt-in");
    d.Dispose(); using var w=await Get(wait);
}
static async Task BufferedPreemptionAndReserve() {
    var s=new InferenceScheduler(1,TimeSpan.FromSeconds(30),preemptBufferedForInstant:true,instantQueueReserve:2);
    using var active=await Get(s.AcquireAsync("classification",P.Background,default,bufferedPreemptible:true));
    var background=s.AcquireAsync("waiting background",P.Background,default);
    var voice=s.AcquireAsync("voice",P.Instant,default,"instant");
    var voice2=s.AcquireAsync("voice2",P.Instant,default,"instant");
    Check(active.PreemptionToken.IsCancellationRequested,"buffered inference cooperatively preempted");
    Check(!voice.IsCompleted && s.Snapshot().Waiting.Select(x=>x.Endpoint).SequenceEqual(new[]{"voice","voice2","waiting background"}),"instant reserve and FIFO");
    var voice3=s.AcquireAsync("voice3",P.Instant,default,"instant");
    Check(!background.IsCompleted && s.Snapshot().DisplacedQueue==1,"displacement parks rather than rejects");
    Check(await s.AcquireAsync("full",P.Instant,default,"instant") is null,"all Instant seats bounded");
    active.Dispose(); using var v=await Get(voice);
    var retry=s.AcquireAsync("retry classification",P.Background,default,bufferedPreemptible:true,retryPreempted:true);
    Check(!retry.IsCompleted,"preempted request may requeue behind Instant even when normal queue full");
    v.Dispose(); using var v2=await Get(voice2); v2.Dispose(); using var v3=await Get(voice3); v3.Dispose();
    using var restored=await Get(background); restored.Dispose(); using var r=await Get(retry);
    var protectedScheduler=new InferenceScheduler(1,TimeSpan.FromSeconds(30),preemptBufferedForInstant:true);
    using var streaming=await Get(protectedScheduler.AcquireAsync("streaming",P.Normal,default));
    var waiting=protectedScheduler.AcquireAsync("voice",P.Instant,default,"instant");
    Check(!streaming.PreemptionToken.IsCancellationRequested,"non-eligible streaming work is protected");
    streaming.Dispose(); using var next=await Get(waiting);
}
static async Task AdminCancelled(Task task) {
    try { await task.WaitAsync(TimeSpan.FromSeconds(5)); }
    catch(QueueCancelledException) { return; }
    throw new Exception("Expected administrative cancellation");
}
static async Task SaturatedInstantDisplacement() {
    var clock=new TestClock();
    var s=new InferenceScheduler(3,TimeSpan.FromMinutes(1),clock,instantQueueReserve:3);
    using var active=await Get(s.AcquireAsync("active",P.Instant,default,"instant"));
    var b1=s.AcquireAsync("private older",P.Background,default,"private",false,300);
    clock.Advance(TimeSpan.FromSeconds(1));
    var b2id=Guid.NewGuid();
    var b2=s.AcquireAsync("private newer",P.Background,default,"private",false,300,b2id);
    var interactive=s.AcquireAsync("interactive",P.Interactive,default,"interactive",true);
    Check(await s.AcquireAsync("ordinary full",P.Interactive,default) is null,"reserve not usable by Interactive");
    var voices=new List<Task<InferenceScheduler.Lease?>>();
    for(int i=1;i<=3;i++) voices.Add(s.AcquireAsync("voice"+i,P.Instant,default,"instant",true));
    Check(s.Snapshot().ReadyQueue==6 && s.Snapshot().InstantDisplacements==0,"three reserved seats");
    voices.Add(s.AcquireAsync("voice4",P.Instant,default,"instant",true));
    var parked=s.Snapshot().Waiting.Single(x=>x.Stage=="displaced_waiting");
    Check(parked.Id==b2id && !parked.AllowCloud && !b2.IsCompleted,"tail of lowest effective priority parked, never rejected");
    Check(!b1.IsCompleted && !interactive.IsCompleted,"older and higher-priority requests kept");
    voices.Add(s.AcquireAsync("voice5",P.Instant,default,"instant",true));
    voices.Add(s.AcquireAsync("voice6",P.Instant,default,"instant",true));
    Check(await s.AcquireAsync("voice7",P.Instant,default,"instant",true) is null,"all ordinary seats Instant: bounded rejection");
    Check(await s.AcquireAsync("new background",P.Background,default) is null,"parked work cannot be bypassed by fresh ordinary submissions");
    var snapshot=s.Snapshot();
    Check(snapshot.InstantDisplacements==3 && snapshot.InstantRejections==1 && snapshot.Queue==9 && snapshot.ReadyQueue==6 && snapshot.DisplacedQueue==3 && snapshot.InstantQueueReserve==3,"bounded saturation diagnostics");
    Check(!s.Reprioritize(snapshot.Waiting[0].Id,P.Background),"Instant cannot be demoted");
    Check(!active.PreemptionToken.IsCancellationRequested,"active Instant never displaced");
    clock.Advance(TimeSpan.FromSeconds(20));
    active.Dispose();
    for(int i=0;i<voices.Count;i++) {
        using var voice=await Get(voices[i]);
        var state=s.Snapshot();
        Check(state.ActiveRequest?.Endpoint=="voice"+(i+1),"Instant FIFO");
        Check(state.InstantRestorations==Math.Min(i+1,3),"one restoration per available seat");
        if(i==2) {
            var restored=state.Waiting.Single(x=>x.Id==b2id);
            Check(restored.Stage=="queued" && restored.EnqueuedAt==parked.EnqueuedAt && restored.WaitSeconds==20 && restored.RemainingLocalWaitSeconds==280 && !restored.AllowCloud,"restored original ID, age, deadline and privacy");
        }
    }
    using(var i=await Get(interactive)) {}
    using(var older=await Get(b1)) { Check(!b2.IsCompleted,"FIFO retained across displacement"); }
    using(var newer=await Get(b2)) {}
    Check(s.Snapshot().Queue==0 && !s.Snapshot().Active,"all parked work completes without resubmission");
    // Instant can occupy reserved seats before normal traffic arrives without
    // shrinking the ordinary capacity available to lower priorities.
    using var busy=await Get(s.AcquireAsync("busy",P.Normal,default));
    var firstVoice=s.AcquireAsync("voice first",P.Instant,default);
    var ordinary=Enumerable.Range(0,3).Select(i=>s.AcquireAsync("normal"+i,P.Normal,default)).ToArray();
    Check(ordinary.All(t=>!t.IsCompleted) && s.Snapshot().ReadyQueue==4,"unused reserve assigned to Instant independently of order");
    var retry=s.AcquireAsync("interrupted owner",P.Background,default,retryPreempted:true);
    Check(!retry.IsCompleted && await s.AcquireAsync("second overflow",P.Background,default,retryPreempted:true) is null,"one retry overflow only");
    busy.Dispose(); using(var first=await Get(firstVoice)) {}
    foreach(var item in ordinary) { using var next=await Get(item); }
    using var last=await Get(retry);
}
static async Task DisplacedCancellationAndReprioritization() {
    // Equal monotonic timestamps: the sequence number, not reinsertion order,
    // decides ties even after repeated displacement and restoration.
    var clock=new TestClock();
    var s=new InferenceScheduler(2,TimeSpan.FromSeconds(30),clock);
    using var active=await Get(s.AcquireAsync("active",P.Instant,default));
    var oldId=Guid.NewGuid(); var newId=Guid.NewGuid();
    var old=s.AcquireAsync("old",P.Normal,default,id:oldId);
    using var deadline=new CancellationTokenSource();
    var newer=s.AcquireAsync("new",P.Normal,deadline.Token,id:newId);
    using var voiceCt=new CancellationTokenSource();
    var voice=s.AcquireAsync("voice",P.Instant,voiceCt.Token);
    Check(s.Snapshot().Waiting.Single(x=>x.Stage=="displaced_waiting").Id==newId,"equal-clock tail displacement");
    voiceCt.Cancel(); await Canceled(voice);
    Check(s.Snapshot().DisplacedQueue==0 && s.Snapshot().Waiting[0].Id==oldId,"cancellation refills immediately");
    var voice2=s.AcquireAsync("voice2",P.Instant,default);
    Check(s.Snapshot().Waiting.Single(x=>x.Stage=="displaced_waiting").Id==newId,"repeat displacement preserves FIFO");
    Check(s.Reprioritize(newId,P.Interactive),"parked request reprioritization");
    deadline.Cancel(); await Canceled(newer);
    Check(s.Snapshot().DisplacedQueue==0,"parked deadline/disconnect removes entry");
    var pending=s.AcquireAsync("another",P.Instant,default);
    Check(s.Snapshot().DisplacedQueue==1 && s.Cancel(oldId),"administrator can cancel parked work");
    await AdminCancelled(old);
    Check(s.ClearWaiting()==2,"clear ready entries"); await AdminCancelled(voice2); await AdminCancelled(pending);
    var normal=s.AcquireAsync("normal",P.Normal,default);
    var instant1=s.AcquireAsync("instant1",P.Instant,default);
    var instant2=s.AcquireAsync("instant2",P.Instant,default);
    Check(s.Snapshot().DisplacedQueue==1 && s.ClearWaiting()==3,"clear includes displaced work");
    await AdminCancelled(normal); await AdminCancelled(instant1); await AdminCancelled(instant2);
    Check(s.Snapshot().Queue==0 && s.Snapshot().Active,"administrative clear does not touch active");
}
static async Task DisplacedAging() {
    var clock=new TestClock();
    var s=new InferenceScheduler(2,TimeSpan.FromSeconds(10),clock);
    using var active=await Get(s.AcquireAsync("active",P.Instant,default));
    var first=s.AcquireAsync("first background",P.Background,default);
    clock.Advance(TimeSpan.FromSeconds(1));
    var second=s.AcquireAsync("second background",P.Background,default);
    var voice=s.AcquireAsync("instant",P.Instant,default);
    var parked=s.Snapshot().Waiting.Single(x=>x.Stage=="displaced_waiting");
    clock.Advance(TimeSpan.FromSeconds(25));
    Check(s.Snapshot().Waiting.Single(x=>x.Id==parked.Id).EffectivePriority=="interactive","age continues while displaced");
    active.Dispose(); using var instant=await Get(voice);
    var restored=s.Snapshot().Waiting.Single(x=>x.Id==parked.Id);
    Check(restored.Stage=="queued" && restored.EffectivePriority=="interactive" && restored.WaitSeconds==25,"restoration keeps aging credit");
    instant.Dispose(); using(var a=await Get(first)) { Check(!second.IsCompleted,"aged FIFO stays intact"); }
    using var b=await Get(second);
}
static async Task DisplacedCancellationRace() {
    for(int i=0;i<100;i++) {
        var s=new InferenceScheduler(1,TimeSpan.FromSeconds(30));
        using var active=await Get(s.AcquireAsync("active",P.Instant,default));
        using var ct=new CancellationTokenSource();
        var displaced=s.AcquireAsync("parked",P.Background,ct.Token);
        var voice=s.AcquireAsync("voice",P.Instant,default);
        Check(s.Snapshot().DisplacedQueue==1,"race fixture parked");
        await Task.WhenAll(Task.Run(active.Dispose),Task.Run(ct.Cancel));
        await Canceled(displaced);
        using(var lease=await Get(voice)) {}
        Check(s.Snapshot().Queue==0 && !s.Snapshot().Active,"restoration/cancellation race does not leak lease");
    }
}
static async Task VoiceConversationHold() {
    var s=new InferenceScheduler(4,TimeSpan.FromMilliseconds(100),voiceHoldSeconds:1);
    using(var voice=await Get(s.AcquireAsync("voice",P.Instant,default))) {
        var first=s.AcquireAsync("old",P.Background,default);
        var second=s.AcquireAsync("new",P.Background,default);
        voice.HoldAfterLocalTurn(); voice.Dispose();
        Check(!first.IsCompleted && !second.IsCompleted && !s.Snapshot().Active && s.Snapshot().VoiceHoldRemainingSeconds>0,"local Instant holds the idle slot");
        using(var follow=await Get(s.AcquireAsync("follow",P.Instant,default))) {
            Check(!first.IsCompleted && !second.IsCompleted,"follow-up bypasses lower-priority queue");
            follow.HoldAfterLocalTurn();
        }
        using(var old=await Get(first)) Check(!second.IsCompleted,"aged oldest runs first after timer expiry");
        using(var newer=await Get(second)) { }
        Check(s.Snapshot().VoiceHoldRemainingSeconds==0,"hold expires without traffic");
    }
    var zero=new InferenceScheduler(0,TimeSpan.FromSeconds(1),voiceHoldSeconds:1);
    using(var first=await Get(zero.AcquireAsync("voice",P.Instant,default))) first.HoldAfterLocalTurn();
    Check(await zero.AcquireAsync("background",P.Background,default)==null,"hold does not create extra ordinary seats");
    using(var follow=await Get(zero.AcquireAsync("voice",P.Instant,default))) { }
    var disabled=new InferenceScheduler(1,TimeSpan.FromSeconds(1));
    using(var voice=await Get(disabled.AcquireAsync("voice",P.Instant,default))) voice.HoldAfterLocalTurn();
    Check(disabled.Snapshot().VoiceHoldRemainingSeconds==0,"disabled by default");
}
static void CalibrationSafety() {
    const long M=1048576; var digest=new string('a',64); var other=new string('b',64);
    string plan=ColdLoadPlan.Calibrated("model",4096,digest,3000*M,3200*M,4096);
    Check(ColdLoadPlan.Parse(plan)["model:latest"].PeakBytes==4096*M,"sampled peak never shrinks the operator's reservation");
    string merged=ColdLoadPlan.ReplaceCalibration($"other:latest@4096@4096@{other},model:latest@2048@4096@{digest}",plan);
    Check(ColdLoadPlan.Parse(merged).Count==2 && ColdLoadPlan.Parse(merged)["model:latest"].Context==4096,"replace exact model only");
    try { _=ColdLoadPlan.Calibrated("model",4096,digest,3900*M,3900*M,4096); throw new Exception("insufficient margin accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    var clock=new TestClock(); var protection=new DesktopProtection(clock);
    protection.Report(new(false,null,null,16000,6000)); Check(protection.CalibrationMemory(8) is null && protection.Memory(8) is null,"unreliable memory sample rejected");
    protection.Report(new(true,0,0,16000,6000)); var first=protection.CalibrationMemory(8);
    clock.Advance(TimeSpan.FromSeconds(2)); protection.Report(new(true,0,0,16000,9000));
    Check(first.HasValue && protection.CalibrationMemory(8)?.Stamp!=first.Value.Stamp,"distinct telemetry stamp");
    clock.Advance(TimeSpan.FromSeconds(9)); Check(protection.CalibrationMemory(8) is null,"stale calibration sample rejected");
}
static void ColdPlanValidation() {
    var digest=new string('a',64);
    var plans=ColdLoadPlan.Parse($"model:latest@8192@5120@{digest}");
    var plan=plans["model:latest"];
    Check(plan.Context==8192 && plan.PeakBytes==5120L*1048576 && plan.Matches("sha256:"+digest) && !plan.Matches(new string('b',64)),"calibration binds digest and context");
    try { _=ColdLoadPlan.Parse("model@8192@5120@bad"); throw new Exception("invalid digest accepted"); }
    catch(LocalFirstAiGateway.Management.SettingsException) { }
    var clock=new TestClock(); var protection=new DesktopProtection(clock);
    protection.Report(new(true,0,0,16000,6000,100,100));
    var boundary=clock.GetTimestamp();
    Check(protection.Memory(8,boundary) is null,"pre-load telemetry cannot reconcile allocation");
    clock.Advance(TimeSpan.FromMilliseconds(100)); protection.Report(new(true,0,0,16000,8000,100,100));
    Check(protection.Memory(8,boundary) is null,"sample spanning load boundary is not fresh");
    clock.Advance(TimeSpan.FromSeconds(1)); protection.Report(new(true,0,0,16000,8000,100,100));
    Check(protection.Memory(8,boundary)?.Used==8000,"post-load sample reconciles reservation");
}
static void ResourcePolicies()
{
    var now=DateTimeOffset.UtcNow; const long G=1024L*1024*1024;
    var sample=new DesktopSample(now,true,5,false,16*G,10*G);
    Check(LocalResourcePolicy.Classify(sample,now,TimeSpan.FromSeconds(3),70,true)==DesktopCapacity.GatewayBusy,"own work queues");
    Check(LocalResourcePolicy.Classify(sample with {ExternalUtilizationPercent=90},now,TimeSpan.FromSeconds(3),70,true)==DesktopCapacity.ExternalBusy,"external work protects");
    Check(LocalResourcePolicy.Classify(sample,now.AddSeconds(4),TimeSpan.FromSeconds(3),70,false)==DesktopCapacity.Unknown,"stale data not available");
    var residents=new[]{new ResidentModel("voice",6*G,true,false,now.AddMinutes(1),now),new ResidentModel("background",2*G,true,false,now,now.AddMinutes(-1))};
    var model=new ModelRequirement("new",5*G,true,false);
    var plan=LocalResourcePolicy.Plan(sample,model,residents,2*G,0,now,false);
    Check(plan.Decision=="evict_idle" && plan.Evict.SequenceEqual(new[]{"background"}),"evict idle unprotected only");
    Check(LocalResourcePolicy.Plan(sample,model with {AdditionalVramBytes=7*G},residents,2*G,0,now,false).Decision=="wait_or_alternate","voice protection");
    Check(LocalResourcePolicy.Plan(sample,model with {CloudBacked=true},residents,0,0,now,true).Decision=="incompatible","cloud alias not local");
    var reservations=new VramReservations(); var first=Guid.NewGuid();
    Check(reservations.TryReserve(first,6*G,2*G,3*G) && !reservations.TryReserve(Guid.NewGuid(),6*G,2*G,2*G),"outstanding reservation prevents overcommit");
    Check(reservations.Release(first) && reservations.Outstanding==0,"release reservation");
    var eventual=new EventuallyDeadline(now.AddMinutes(10),now.AddMinutes(13),now.AddHours(1),true,true,true);
    Check(EventuallyPolicy.Decide(eventual,now,false,false,false)==EventuallyAction.WaitNaturally,"no early wake");
    Check(EventuallyPolicy.Decide(eventual,now.AddMinutes(10),true,false,false)==EventuallyAction.QueueLocal,"deadline does not preempt active voice");
    Check(EventuallyPolicy.Decide(eventual,now.AddMinutes(10),false,false,false)==EventuallyAction.Wake,"wake after deadline");
    Check(EventuallyPolicy.Decide(eventual,now.AddMinutes(13),true,false,false)==EventuallyAction.RaceCloud,"second deadline permits cloud");
    Check(EventuallyPolicy.Decide(eventual with {AllowCloud=false},now.AddMinutes(13),true,false,false)==EventuallyAction.ContinuePrivate,"private never cloud");
    var capable=new LocalModelCandidate("tools","digest-a",ModelCapabilities.Text|ModelCapabilities.Tools,8192,false,true,true,1*G,2,1);
    var incapable=capable with {Id="text",Capabilities=ModelCapabilities.Text};
    var remote=capable with {Id="remote",CloudBacked=true};
    var unknown=capable with {Id="unknown",IncrementalVramBytes=null};
    var demand=new ModelDemand(ModelCapabilities.Tools,4096,["text","remote","unknown","tools"]);
    Check(LocalModelSelection.Rank([incapable,remote,unknown,capable],demand).Select(m=>m.Id).SequenceEqual(new[]{"tools"}),"capability, cloud-backed and unknown memory filtering");
    var cfg=new LocalFirstAiGateway.Management.RuntimeSettings();
    cfg.Profiles["instant"]=cfg.Profiles["instant"] with {CloudPenaltyPercent=5,MaxCloudGraceMilliseconds=100};
    Check(cfg.HandoverPolicyFor("instant").CloudPenaltyPercent==5 && cfg.HandoverPolicyFor("balanced").CloudPenaltyPercent==10,"per-profile grace with inheritance");
}
static void ProfileMigration() {
    var cfg=new LocalFirstAiGateway.Management.RuntimeSettings {LocalModel="fake:latest",Providers=[new("test","https://api.openai.com/v1/chat/completions","fixture",true,1,[new("m","mock")])]};
    var legacy=new Dictionary<string,LocalFirstAiGateway.Management.ProfileSettings>(cfg.Profiles);
    legacy["balanced"]=legacy["interactive"] with {Priority="normal",LocalWaitSeconds=42,AllowCloud=false,QueueFirst=false,CloudPenaltyPercent=23};
    legacy.Remove("interactive"); legacy.Remove("eventually"); legacy.Remove("voice"); legacy.Remove("voice-private");
    legacy["background"]=legacy["background"] with {ModelOrder=["test/m"],SelectionStrategy="cheapest"};
    var old=cfg with {Profiles=legacy};
    var migrated=old.MigrateProfiles();
    Check(migrated.Profiles.Count==8 && !migrated.Profiles.ContainsKey("balanced"),"canonical profile migration");
    Check(migrated.Profiles["voice"].Priority=="instant" && migrated.Profiles["voice"].AllowCloud,"new Voice profile defaults");
    Check(migrated.Profiles["voice-private"].Priority=="instant" && !migrated.Profiles["voice-private"].AllowCloud && migrated.Profiles["voice-private"].LocalWaitSeconds>0,"new Voice-Private profile prohibits cloud");
    var v155=new Dictionary<string,LocalFirstAiGateway.Management.ProfileSettings>(migrated.Profiles);
    v155.Remove("voice"); v155.Remove("voice-private");
    var migratedFromSix=(cfg with {Profiles=v155}).MigrateProfiles();
    Check(migratedFromSix.Profiles.Count==8 && migratedFromSix.Profiles["voice-private"].AllowCloud==false,"v1.5.x 6-profile migration adds voice profiles");
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {VoiceAdaptiveFirstContentEnabled=true,VoiceFirstContentMilliseconds=2500,VoiceAdaptiveFirstContentMaxMilliseconds=2000}); throw new Exception("Invalid voice adaptive bounds accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {VoiceRoutingMode="invalid"}); throw new Exception("Invalid voice routing mode accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    foreach(var mode in new[]{"speculative","local_when_ready"})
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {VoiceRoutingMode=mode});
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {VoiceDeliveryMode="invalid"}); throw new Exception("Invalid voice delivery mode accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {VoiceProgressExtensionScope="invalid"}); throw new Exception("Invalid voice progress extension scope accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {VoiceActiveProgressMaxMilliseconds=-1}); throw new Exception("Negative voice active progress max accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {VoiceActiveProgressMaxMilliseconds=15001}); throw new Exception("Oversized voice active progress max accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    foreach(var scope in new[]{"off","local_affinity_tools","local_affinity","all_warm"})
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {VoiceProgressExtensionScope=scope,VoiceActiveProgressMaxMilliseconds=4500});
    var badPrivate=new Dictionary<string,LocalFirstAiGateway.Management.ProfileSettings>(cfg.Profiles) { ["voice-private"]=cfg.Profiles["voice-private"] with {AllowCloud=true} };
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {Profiles=badPrivate}); throw new Exception("voice-private allowed cloud"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    Check(migrated.Profiles["interactive"]==legacy["balanced"] && !migrated.Profiles["interactive"].AllowCloud,"Balanced settings/privacy preserved exactly");
    Check(migrated.HandoverPolicyFor("balanced").CloudPenaltyPercent==23,"legacy handover lookup resolves Interactive");
    Check(migrated.Profiles["eventually"].ModelOrder.SequenceEqual(new[]{"test/m"}) && migrated.Profiles["eventually"].SelectionStrategy=="cheapest","new Eventually inherits prior Background cloud restrictions");
    Check(!migrated.Profiles["private"].AllowCloud && !migrated.Profiles["private-interactive"].AllowCloud,"private aliases unchanged");
    LocalFirstAiGateway.Management.RuntimeSettings.Validate(migrated);
    Check(ReferenceEquals(migrated.MigrateProfiles(),migrated),"migration idempotent");
    var dir=Path.Combine(Path.GetTempPath(),"gateway-profile-migration-"+Guid.NewGuid().ToString("N")); Directory.CreateDirectory(dir);
    try {
        var path=Path.Combine(dir,"settings.json");
        File.WriteAllBytes(path,System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(new LocalFirstAiGateway.Management.SettingsDocument(17,old),LocalFirstAiGateway.Management.SettingsStore.Json));
        var store=new LocalFirstAiGateway.Management.SettingsStore(path,new());
        Check(store.Current.Revision==17 && store.Current.Settings.Profiles["interactive"].LocalWaitSeconds==42,"legacy settings loaded without revision change");
        store.Commit(store.Prepare(store.Current));
        var reopened=new LocalFirstAiGateway.Management.SettingsStore(path,new());
        Check(reopened.Current.Revision==18 && reopened.Current.Settings.Profiles["eventually"].ModelOrder.SequenceEqual(new[]{"test/m"}),"canonical settings persist encrypted and reopen");
        try { _=store.Prepare(new(store.Current.Revision,old)); throw new Exception("Legacy full replacement silently erased new profile"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    } finally {Directory.Delete(dir,true);}
}
static void EncryptedV142Migration() {
    // Synthetic fixture uses only fields accepted by the v1.4.2 schema, and its actual AES-GCM envelope.
    const string legacy = """
      {"revision":17,"settings":{"queueLimit":7,"localModel":"fake:latest","cloudEnabled":true,"deferredEnabled":true,"historyContentEnabled":false,"powerRestorePolicy":"restore_sleep_only","providers":[{"id":"fixture","endpoint":"https://api.openai.com/v1/chat/completions","apiKey":"synthetic-only","enabled":true,"concurrency":1,"models":[{"id":"m","model":"mock","supportsStreaming":true}]}],"profiles":{"instant":{"priority":"interactive","localWaitSeconds":0,"allowCloud":true,"modelOrder":["fixture/m"]},"balanced":{"priority":"normal","localWaitSeconds":42,"allowCloud":false,"modelOrder":[]},"background":{"priority":"background","localWaitSeconds":120,"allowCloud":true,"modelOrder":["fixture/m"],"selectionStrategy":"cheapest"},"private":{"priority":"background","localWaitSeconds":180,"allowCloud":false,"modelOrder":[]},"private-interactive":{"priority":"interactive","localWaitSeconds":180,"allowCloud":false,"modelOrder":[]}}}}
      """;
    var dir=Path.Combine(Path.GetTempPath(),"gateway-v142-encrypted-"+Guid.NewGuid().ToString("N")); Directory.CreateDirectory(dir);
    try {
        var path=Path.Combine(dir,"settings.json");
        var key=System.Security.Cryptography.RandomNumberGenerator.GetBytes(32);
        var magic=System.Text.Encoding.ASCII.GetBytes("LFAG-SETTINGS-AESGCM-1\n");
        var plain=System.Text.Encoding.UTF8.GetBytes(legacy);
        var envelope=new byte[magic.Length+28+plain.Length]; magic.CopyTo(envelope,0);
        System.Security.Cryptography.RandomNumberGenerator.Fill(envelope.AsSpan(magic.Length,12));
        using(var aes=new System.Security.Cryptography.AesGcm(key,16))
            aes.Encrypt(envelope.AsSpan(magic.Length,12),plain,envelope.AsSpan(magic.Length+28),envelope.AsSpan(magic.Length+12,16),magic);
        File.WriteAllBytes(path,envelope); File.WriteAllBytes(path+".key",key);
        if(!OperatingSystem.IsWindows()) File.SetUnixFileMode(path+".key",UnixFileMode.UserRead|UnixFileMode.UserWrite);
        var store=new LocalFirstAiGateway.Management.SettingsStore(path,new());
        var cfg=store.Current.Settings;
        Check(store.Current.Revision==17 && cfg.QueueLimit==7 && cfg.PowerRestorePolicy=="restore_sleep_only" && cfg.DeferredEnabled,"encrypted legacy settings preserved");
        Check(cfg.Profiles["instant"].Priority=="instant","legacy Instant value normalized to effective absolute priority");
        Check(cfg.Profiles["interactive"].LocalWaitSeconds==42 && !cfg.Profiles["interactive"].AllowCloud && !cfg.Profiles["private"].AllowCloud,"legacy cloud restrictions preserved");
        Check(cfg.Profiles["eventually"].ModelOrder.SequenceEqual(new[]{"fixture/m"}) && cfg.Profiles["eventually"].SelectionStrategy=="cheapest","Eventually inherits restricted Background provider order");
        Check(!cfg.PreemptBufferedForInstant && !cfg.PreemptDeferredForInstant && !cfg.GamingModelEvictionEnabled && !cfg.ExclusiveOllamaModelManagement && cfg.VoiceConversationHoldSeconds==0 && cfg.LocalPoolColdLoadPlans=="","experimental features remain off on upgrade");
        Check(File.ReadAllBytes(path).SequenceEqual(envelope),"loading legacy state does not rewrite it");
        var publicJson=System.Text.Json.JsonSerializer.Serialize(store.Public());
        Check(!publicJson.Contains("synthetic-only"),"legacy credential not disclosed by management read");
        store.Commit(store.Prepare(new(store.Current.Revision,cfg.Redacted())));
        var reopened=new LocalFirstAiGateway.Management.SettingsStore(path,new());
        Check(reopened.Current.Revision==18 && reopened.Current.Settings.Providers[0].ApiKey=="synthetic-only","redacted update retains encrypted credential");
        // Binary rollback requires the exact original encrypted file and its key.
        File.WriteAllBytes(path,envelope); File.WriteAllBytes(path+".key",key);
        var restored=new LocalFirstAiGateway.Management.SettingsStore(path,new());
        Check(restored.Current.Revision==17 && File.ReadAllBytes(path).SequenceEqual(envelope),"pre-upgrade snapshot restored byte for byte");
        File.Delete(path+".key");
        try { _=new LocalFirstAiGateway.Management.SettingsStore(path,new()); throw new Exception("Missing encryption key accepted"); } catch(IOException) { }
        Check(File.ReadAllBytes(path).SequenceEqual(envelope) && !File.Exists(path+".key"),"missing key fails without overwriting original state");
    } finally {Directory.Delete(dir,true);}
}
static void DurableChatPayload() {
    var dir=Path.Combine(Path.GetTempPath(),"gateway-durable-chat-"+Guid.NewGuid().ToString("N")); Directory.CreateDirectory(dir);
    try {
        var path=Path.Combine(dir,"jobs.json"); var clock=new TestClock(); var now=clock.GetUtcNow();
        var cfg=new LocalFirstAiGateway.Management.RuntimeSettings {LocalModel="fake:latest",DeferredEnabled=true};
        var logger=Microsoft.Extensions.Logging.Abstractions.NullLogger.Instance;
        // CP6 consenting job must still use Background, never silently adopt a different provider policy.
        var oldId=Guid.NewGuid(); File.WriteAllBytes(path,System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(new[]{new {
            id=oldId, model="fake:latest", prompt="old", state="waiting", createdAt=now,notBefore=now,deadline=now.AddSeconds(1),expiresAt=now.AddMinutes(1),policy="eventually",allowCloud=true,wakeAtDeadline=false,cloudEligibleAt=now.AddSeconds(2)
        }}));
        var store=new LocalFirstAiGateway.Deferred.DeferredStore(path,logger,clock);
        var messages=new LocalFirstAiGateway.Deferred.DeferredMessage[]{new("system","context"),new("user","first"),new("assistant","previous"),new("user","next")};
        var job=store.Submit(cfg,new(null,WaitSeconds:1,Policy:"eventually",AllowCloud:true,LocalGraceSeconds:1,HardWaitSeconds:60,Messages:messages));
        Check(job.EffectiveCloudProfile=="eventually" && store.Find(oldId)!.EffectiveCloudProfile=="background","old consent bound to legacy route, new consent bound to Eventually");
        var reopened=new LocalFirstAiGateway.Deferred.DeferredStore(path,logger,clock);
        Check(reopened.Healthy && reopened.Find(job.Id)!.Messages!.SequenceEqual(messages),"chat transcript survives persistence/restart");
        clock.Advance(TimeSpan.FromSeconds(2));
        Check(reopened.CloudCandidate(clock.GetUtcNow(),j=>j.EffectiveCloudProfile=="eventually")?.Id==job.Id,"disabled legacy cloud profile cannot block eligible new policy");
        reopened.StartAttempt(job.Id,"cloud"); reopened.CompleteAttempt(job.Id,"cloud","completed","answer",null,finishReason:"length");
        Check(reopened.Find(job.Id) is {Messages:null,Prompt:null,Result:"answer",FinishReason:"length"},"winner clears persisted chat text and retains actual finish reason");
        try { reopened.Submit(cfg,new("both",Policy:"eventually",Messages:messages)); throw new Exception("Mixed payload accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
        try { reopened.Submit(cfg,new(null,Policy:"eventually",Messages:[new("tool","bad")])); throw new Exception("Tool message accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
        cfg.Profiles["eventually"]=cfg.Profiles["eventually"] with {AllowCloud=false};
        try { reopened.Submit(cfg,new("no cloud",Policy:"eventually",AllowCloud:true)); throw new Exception("Disabled policy accepted cloud consent"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
        Check(reopened.Submit(cfg,new("private",Policy:"eventually")).AllowCloud==false,"private job accepted regardless of cloud switch");
    } finally {Directory.Delete(dir,true);}
}
static void ManagedGpuProcessIdentity() {
    const string supervisor=@"C:\Program Files\LocalFirstAiGateway\agent\LocalFirstAiGateway.Agent.exe";
    const string server=@"C:\Program Files\LocalFirstAiGateway\ollama\ollama.exe";
    const string runner=@"C:\Program Files\LocalFirstAiGateway\ollama\lib\ollama\llama-server.exe";
    var tree=new Dictionary<int,GpuProcessIdentity> { [10]=new(10,1,supervisor,100),[20]=new(20,10,server,200),[30]=new(30,20,runner,300),[40]=new(40,1,@"C:\Other\llama-server.exe",250),[50]=new(50,1,null,null),[60]=new(60,40,runner,350) };
    GpuProcessKind Classify(int pid,int service=10,long windowStart=400)=>GpuProcessClassifier.Classify(pid,service,supervisor,server,runner,tree,windowStart);
    Check(Classify(30)==GpuProcessKind.Managed && Classify(20)==GpuProcessKind.Managed,"verified service descendants are managed");
    Check(Classify(40)==GpuProcessKind.External && Classify(60)==GpuProcessKind.External,"same name or same image without ancestry is not managed");
    Check(Classify(50)==GpuProcessKind.Unidentified && Classify(30,0)==GpuProcessKind.Unidentified,"unreadable identity fails closed");
    Check(Classify(30,windowStart:250)==GpuProcessKind.Unidentified,"new/reused PID cannot be attributed over old interval");
    tree[20]=new(20,10,server,500);
    Check(Classify(30,windowStart:600)==GpuProcessKind.Unidentified,"reused parent PID rejected");
    tree.Remove(30); tree[31]=new(31,20,runner,550);
    Check(Classify(31,windowStart:600)==GpuProcessKind.Managed,"replacement runner verified afresh");
    const string native=@"C:\Program Files\LocalFirstAiGateway\agent\native\lfag-native.exe";
    tree[80]=new(80,10,native,300);
    tree[81]=new(81,40,native,300);
    Check(GpuProcessClassifier.Classify(80,10,supervisor,server,runner,tree,400,nativeImage:native)==GpuProcessKind.Managed,"native worker under managed service");
    Check(GpuProcessClassifier.Classify(81,10,supervisor,server,runner,tree,400,nativeImage:native)==GpuProcessKind.External,"unmanaged worker remains external");
    // Stage 4 AudioTse sidecar must be recognized as Managed ONLY when directly parented
    // by the SCM-verified LocalFirstAiGatewayAgent service with matching image path and creation order.
    const string audioTse=@"C:\Program Files\LocalFirstAiGateway\agent\audio-tse\LocalFirstAiGateway.AudioTse.exe";
    tree[70]=new(70,1,supervisor,110);          // LocalFirstAiGatewayAgent SCM service
    tree[71]=new(71,70,audioTse,220);           // legitimate AudioTse sidecar child
    tree[72]=new(72,40,audioTse,260);           // rogue AudioTse launched outside agent service
    GpuProcessKind ClassifyWithTse(int pid,int agentSvc=70,long windowStart=400)=>
        GpuProcessClassifier.Classify(pid,10,supervisor,server,runner,tree,windowStart,agentSvc,supervisor,audioTse);
    Check(ClassifyWithTse(71)==GpuProcessKind.Managed,"verified AudioTse sidecar is managed and must not trigger desktop protection");
    Check(ClassifyWithTse(72)==GpuProcessKind.External,"unaffiliated AudioTse executable remains external");
    Check(ClassifyWithTse(71,agentSvc:0)==GpuProcessKind.Unidentified,"AudioTse without verified agent service fails closed");
    Check(ClassifyWithTse(71,windowStart:200)==GpuProcessKind.Unidentified,"newly spawned AudioTse PID cannot be attributed over old interval");
    var protection=new DesktopProtection();
    Check(protection.Report(new(true,2,100,UnidentifiedPercent:1,ProtectedPercent:2,AttributionVersion:2,ConfirmedExternalPercent:1),true),"managed runner telemetry accepted");
    Check(!protection.Status(true,70,8,15,true).BlockLocal,"100 percent managed inference is allowed");
    Check(protection.Report(new(true,80,10,UnidentifiedPercent:50,ProtectedPercent:80,AttributionVersion:2,ConfirmedExternalPercent:30),true),"combined unknown/external accepted");
    var status=protection.Status(true,70,8,15,true);
    Check(status.State=="unidentified_busy" && status.BlockLocal && status.ExternalPercent==30 && status.ProtectedPercent==80,"unknown work protected but not confirmed external");
    Check(protection.Report(new(true,0,100,UnidentifiedPercent:0,ProtectedPercent:0,AttributionVersion:2,ConfirmedExternalPercent:0),true),"fresh verified sample");
    Check(protection.Status(true,70,8,15,true).State=="gateway_busy","one unidentified startup sample does not create gaming recovery");
    Check(protection.Report(new(true,95,0,UnidentifiedPercent:0,ProtectedPercent:95,AttributionVersion:2,ConfirmedExternalPercent:95),true),"external gaming sample accepted");
    Check(protection.Status(true,70,8,15,true).State=="external_busy","genuine gaming still protected");
    Check(!protection.Report(new(true,0,100,UnidentifiedPercent:90,ProtectedPercent:0,AttributionVersion:2,ConfirmedExternalPercent:0),true),"inconsistent report rejected");
}
static void DesktopProtectionPolicies() {
    var clock=new TestClock(); var tracker=new GpuWorkTracker(clock); var protection=new DesktopProtection(clock);
    DesktopProtectionStatus Status()=>protection.Status(true,70,8,15,tracker.Active);
    Check(Status().State=="unknown" && Status().BlockLocal,"missing telemetry fails closed");
    Check(!protection.Report(new(true,101,0)),"invalid GPU percentage rejected");
    Check(!protection.Report(new(true,0,0,100,101)),"invalid VRAM report rejected");
    using(var lease=tracker.Enter()) {
        Check(protection.Report(new(true,5,95,16000,9000),tracker.Active),"own utilization report accepted");
        Check(Status().State=="gateway_busy" && !Status().BlockLocal,"own inference is not external load");
        var memory=protection.Memory(8);
        Check(memory.HasValue && memory.Value.Total==16000L && memory.Value.Used==9000L,"fresh memory report");
        Check(protection.Report(new(true,95,80),tracker.Active),"external load sample accepted");
        Check(Status().State=="external_busy" && Status().BlockLocal,"external load blocks even with own inference");
    }
    clock.Advance(TimeSpan.FromSeconds(1));
    Check(tracker.OverlappedRecentWork(TimeSpan.FromSeconds(3)),"late measurement of just-finished inference retains attribution");
    protection.Report(new(true,0,90),tracker.OverlappedRecentWork(TimeSpan.FromSeconds(3)));
    Check(Status().State=="recovering","external recovery grace");
    clock.Advance(TimeSpan.FromSeconds(15));
    Check(Status().State=="unknown" && protection.Memory(8) is null,"stale samples cannot admit work");
    Check(!tracker.OverlappedRecentWork(TimeSpan.FromSeconds(3)),"old own work does not mask direct Ollama usage");
    using(tracker.Enter()) tracker.MarkCancelled();
    clock.Advance(TimeSpan.FromSeconds(4));
    Check(!tracker.OverlappedRecentWork(TimeSpan.FromSeconds(3)),"nonexclusive management never extends cancellation attribution");
    Check(tracker.OverlappedRecentWork(TimeSpan.FromSeconds(3),true),"exclusive managed residual attribution is bounded");
    protection.Report(new(true,90,90),tracker.OverlappedRecentWork(TimeSpan.FromSeconds(3),true));
    Check(Status().State=="external_busy","external GPU utilization still blocks");
    clock.Advance(TimeSpan.FromSeconds(5));
    Check(!tracker.OverlappedRecentWork(TimeSpan.FromSeconds(3),true),"residual attribution expires");
    protection.Report(new(true,0,90),tracker.Active);
    Check(Status().State=="external_busy","direct Ollama activity while idle is protected");
    clock.Advance(TimeSpan.FromSeconds(16)); protection.Report(new(true,0,0));
    Check(Status().State=="recovering","stale gap cannot count as clear time");
    for(int i=0;i<3;i++) { clock.Advance(TimeSpan.FromSeconds(5)); protection.Report(new(true,0,0)); }
    Check(Status().State=="available" && !Status().BlockLocal,"recovery after sustained clear telemetry");
    Check(!protection.Status(false,70,8,15,false).BlockLocal,"disabled preserves old behavior");
}
static async Task DurableQueueSeat()
{
    var clock=new TestClock();
    var s=new InferenceScheduler(1,TimeSpan.FromSeconds(10),clock,instantQueueReserve:1);
    using var active=await Get(s.AcquireAsync("active",P.Background,default));
    var ordinary=s.AcquireAsync("ordinary",P.Interactive,default);
    var durable=s.AcquireAsync("durable",P.Background,default,"deferred",originalTimestamp:clock.GetTimestamp(),originalEnqueuedAt:clock.GetUtcNow(),durableAdmission:true);
    Check(await s.AcquireAsync("duplicate",P.Background,default,"deferred",durableAdmission:true) is null && s.Snapshot().DurableQueue==1,"one durable waiting seat");
    Check(await s.AcquireAsync("extra ordinary",P.Normal,default) is null,"durable does not enlarge ordinary capacity");
    var instant=s.AcquireAsync("instant",P.Instant,default);
    clock.Advance(TimeSpan.FromSeconds(30));
    active.Dispose(); using var voice=await Get(instant);
    Check(!durable.IsCompleted && !ordinary.IsCompleted,"Instant remains absolute");
    voice.Dispose(); using var first=await Get(ordinary); first.Dispose();
    using var batch=await Get(durable);
}
static void DeferredProfileDefaults()
{
    var dir=Path.Combine(Path.GetTempPath(),"gateway-defaults-"+Guid.NewGuid().ToString("N"));
    try {
        var cfg=new LocalFirstAiGateway.Management.RuntimeSettings {DeferredEnabled=true,LocalModel="fake:latest",DeferredPollSeconds=60};
        cfg.Profiles["eventually"]=cfg.Profiles["eventually"] with {EventuallyPassiveSeconds=10,EventuallyGraceSeconds=5,EventuallyCompletionSeconds=20,EventuallyWake="enabled"};
        var clock=new TestClock(); var now=clock.GetUtcNow();
        var store=new LocalFirstAiGateway.Deferred.DeferredStore(Path.Combine(dir,"jobs.json"),Microsoft.Extensions.Logging.Abstractions.NullLogger.Instance,clock);
        var job=store.Submit(cfg,new("default"));
        Check(job is {Policy:"eventually",AllowCloud:false,WakeAtDeadline:true} && job.Deadline==now.AddSeconds(10) && job.CloudEligibleAt==now.AddSeconds(15) && job.ExpiresAt==now.AddSeconds(35),"new default is private Eventually with captured profile timings");
        Check(store.LocalCandidate(now,false)?.Id==job.Id,"default runs on an online cold model");
        Check(store.NextCheckDelay(cfg)==TimeSpan.FromSeconds(10),"earliest deadline bounds fallback polling");
        var legacy=store.Submit(cfg,new("legacy",WaitSeconds:7,Policy:"legacy"));
        Check(legacy.Policy is null && legacy.ExpiresAt==now.AddSeconds(7),"legacy opt-in retains old semantics");
        var custom=store.Submit(cfg,new("override",WaitSeconds:2,LocalGraceSeconds:3,HardWaitSeconds:9,WakeAtDeadline:false));
        Check(custom.Deadline==now.AddSeconds(2) && custom.CloudEligibleAt==now.AddSeconds(5) && custom.ExpiresAt==now.AddSeconds(9) && custom.WakeAtDeadline==false,"per-request override precedence");
        cfg.Profiles["eventually"]=cfg.Profiles["eventually"] with {EventuallyPassiveSeconds=100};
        Check(store.Find(job.Id)?.Deadline==now.AddSeconds(10),"settings do not rewrite stored deadlines");
    } finally { if(Directory.Exists(dir)) Directory.Delete(dir,true); }
}
static void DeferredPersistence()
{
    var dir=Path.Combine(Path.GetTempPath(),"gateway-preemption-test-"+Guid.NewGuid().ToString("N"));
    try {
        var path=Path.Combine(dir,"jobs.json");
        var logger=Microsoft.Extensions.Logging.Abstractions.NullLogger.Instance;
        var cfg=new LocalFirstAiGateway.Management.RuntimeSettings {DeferredEnabled=true,LocalModel="fake:latest"};
        var store=new LocalFirstAiGateway.Deferred.DeferredStore(path,logger);
        var job=store.Submit(cfg,new("classify",WaitSeconds:120));
        store.RequeuePreempted(store.Start(job));
        var reopened=new LocalFirstAiGateway.Deferred.DeferredStore(path,logger);
        var restored=reopened.Find(job.Id)!;
        Check(reopened.Healthy && restored.State=="waiting" && restored.Prompt=="classify" && restored.Preemptions==1 && restored.Deadline==job.Deadline && restored.CreatedAt==job.CreatedAt,"preempted local-only job survives restart with original deadline");
    } finally { if(Directory.Exists(dir)) Directory.Delete(dir,true); }
}
static void EventuallyPersistence()
{
    var dir=Path.Combine(Path.GetTempPath(),"gateway-eventually-test-"+Guid.NewGuid().ToString("N"));
    Directory.CreateDirectory(dir);
    try {
        var path=Path.Combine(dir,"jobs.json");
        var logger=Microsoft.Extensions.Logging.Abstractions.NullLogger.Instance;
        var cfg=new LocalFirstAiGateway.Management.RuntimeSettings {DeferredEnabled=true,LocalModel="fake:latest",DeferredWakeAtDeadline=true};
        var clock=new TestClock(); var now=clock.GetUtcNow();
        // Exact pre-v1.5 record shape: absence of fields must never grant cloud permission.
        var oldId=Guid.NewGuid();
        File.WriteAllBytes(path,System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(new[]{new {
            id=oldId, model="fake:latest", prompt="legacy private", state="waiting", createdAt=now,notBefore=now,deadline=now.AddMinutes(2),expiresAt=now.AddMinutes(3)
        }}));
        var store=new LocalFirstAiGateway.Deferred.DeferredStore(path,logger,clock);
        Check(store.Healthy && store.Find(oldId) is {AllowCloud:false,Policy:null},"legacy migration defaults private");
        var job=store.Submit(cfg,new("classify",WaitSeconds:10,Policy:"eventually",AllowCloud:true,WakeAtDeadline:true,LocalGraceSeconds:5,HardWaitSeconds:30));
        Check(job.Deadline==now.AddSeconds(10) && job.CloudEligibleAt==now.AddSeconds(15) && job.ExpiresAt==now.AddSeconds(30),"captured absolute deadlines");
        Check(store.WakeCandidate(now,true,true) is null && store.CloudCandidate(now) is null,"no passive wake/cloud");
        Check(store.LocalCandidate(now,false)?.Id==job.Id,"online cold eventual can be considered while legacy waits for warm model");
        var reopened=new LocalFirstAiGateway.Deferred.DeferredStore(path,logger,clock);
        Check(reopened.Healthy && reopened.Find(job.Id)==job,"waiting consent/deadlines survive restart");
        store=reopened;
        clock.Advance(TimeSpan.FromSeconds(10));
        Check(store.WakeCandidate(clock.GetUtcNow(),true,true)?.Id==job.Id && store.CloudCandidate(clock.GetUtcNow()) is null,"wake at first deadline; no cloud before grace");
        store.StartAttempt(job.Id,"local");
        clock.Advance(TimeSpan.FromSeconds(5));
        Check(store.CloudCandidate(clock.GetUtcNow())?.Id==job.Id,"cloud candidate despite active local attempt");
        store.StartAttempt(job.Id,"cloud");
        Check(store.Find(job.Id) is {LocalActive:true,CloudActive:true},"both routes admitted durably");
        store.CompleteAttempt(job.Id,"cloud","completed","cloud answer",null);
        store.CompleteAttempt(job.Id,"local","completed","late local answer",null);
        Check(store.Find(job.Id) is {State:"completed",Winner:"cloud",Result:"cloud answer",Prompt:null,LocalActive:false,CloudActive:false},"late local result cannot overwrite cloud winner");
        store=new LocalFirstAiGateway.Deferred.DeferredStore(path,logger,clock);
        Check(store.Healthy && store.Find(job.Id)?.Result=="cloud answer","winner survives restart");
        var privateJob=store.Submit(cfg,new("private",WaitSeconds:2,Policy:"eventually",WakeAtDeadline:false,LocalGraceSeconds:2,HardWaitSeconds:8));
        var race=store.Submit(cfg,new("race",WaitSeconds:2,Policy:"eventually",AllowCloud:true,WakeAtDeadline:false,LocalGraceSeconds:2,HardWaitSeconds:30));
        clock.Advance(TimeSpan.FromSeconds(4));
        Check(store.CloudCandidate(clock.GetUtcNow())?.Id==race.Id,"private eventual cannot enter cloud after deadline");
        store.StartAttempt(race.Id,"cloud");
        store.CompleteAttempt(race.Id,"cloud","busy",null,"rate_limited");
        Check(store.CloudCandidate(clock.GetUtcNow()) is null,"retry cannot spin on provider capacity");
        clock.Advance(TimeSpan.FromSeconds(5));
        store.Sweep(cfg);
        Check(store.Find(privateJob.Id)?.State=="expired","hard deadline on private waiting job");
        Check(store.CloudCandidate(clock.GetUtcNow())?.Id==race.Id,"explicit rejection retry becomes eligible");
        store.StartAttempt(race.Id,"cloud"); store.StartAttempt(race.Id,"local");
        store.RequeuePreempted(store.Find(race.Id)!);
        Check(store.Find(race.Id) is {CloudActive:true,LocalActive:false,Preemptions:1},"preemption preserves other route");
        store.StartAttempt(race.Id,"local");
        store.CompleteAttempt(race.Id,"local","completed","local answer",null);
        store.CompleteAttempt(race.Id,"cloud","failed",null,"late cancellation");
        Check(store.Find(race.Id) is {Winner:"local",Result:"local answer",Preemptions:1},"local winner retained");
        var crash=store.Submit(cfg,new("crash",WaitSeconds:1,Policy:"eventually",AllowCloud:true,LocalGraceSeconds:1,HardWaitSeconds:10));
        clock.Advance(TimeSpan.FromSeconds(2)); store.StartAttempt(crash.Id,"cloud");
        store=new LocalFirstAiGateway.Deferred.DeferredStore(path,logger,clock);
        Check(store.Healthy && store.Find(crash.Id) is {State:"interrupted",Prompt:null,CloudActive:false},"ambiguous paid attempt never replayed after restart");
        Check(store.Find(oldId) is {AllowCloud:false,Policy:null},"legacy permission remains private after every rewrite");
        try { store.Submit(cfg,new("invalid",AllowCloud:true)); throw new Exception("Legacy consent accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
        try { store.Submit(cfg,new("invalid",WaitSeconds:10,Policy:"eventually",LocalGraceSeconds:5,HardWaitSeconds:15)); throw new Exception("Invalid deadlines accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    } finally { Directory.Delete(dir,true); }
}
static async Task PlaybackSessions() {
    var clock=new TestClock(); var voice=new VoiceSessions(clock,TimeSpan.FromSeconds(10),180);
    Check(voice.Report("a","one","processing"),"voice session accepted");
    Check(voice.UniqueProcessing()==("a","one"),"unique processing attribution");
    voice.Estimate("a","one",100);
    clock.Advance(TimeSpan.FromSeconds(20));
    voice.Report("a","one","responding"); voice.Report("b","two","listening");
    clock.Advance(TimeSpan.FromSeconds(10));
    voice.Report("a","one","idle");
    Check(voice.ActiveCount(clock.GetTimestamp())==2,"other satellite remains active");
    voice.Report("b","two","release");
    Check(voice.Remaining(clock.GetTimestamp())==TimeSpan.FromSeconds(10),"actual playback end starts full follow-up");
    voice.Report("a","one","responding"); // late heartbeat must not extend completed turn
    clock.Advance(TimeSpan.FromSeconds(11));
    Check(voice.Remaining(clock.GetTimestamp())==TimeSpan.Zero,"stale heartbeat cannot revive completed turn");
    voice.Report("a","three","processing"); voice.Estimate("a","three",100); voice.Report("a","three","idle_estimated");
    Check(voice.Remaining(clock.GetTimestamp())>=TimeSpan.FromSeconds(60),"estimated duration survives unreliable idle");
    clock.Advance(TimeSpan.FromSeconds(180)); voice.Report("a","three","responding");
    Check(voice.Remaining(clock.GetTimestamp())==TimeSpan.Zero,"absolute session cap");
    var scheduler=new InferenceScheduler(4,TimeSpan.FromSeconds(30),preemptBufferedForInstant:true);
    using var low=await Get(scheduler.AcquireAsync("buffered",P.Background,default,bufferedPreemptible:true));
    Check(low.DisarmPreemption(),"candidate publication atomically disarms preemption");
    var high=scheduler.AcquireAsync("instant",P.Instant,default);
    Check(!low.PreemptionToken.IsCancellationRequested,"offered candidate cannot be interrupted");
    low.Dispose(); using var granted=await Get(high);
}
static void RunnerCancellationEvidence() {
    var clock=new TestClock(); var fence=new RunnerCancellation(clock);
    fence.Begin(); fence.ObserveInventory(false);
    clock.Advance(TimeSpan.FromMilliseconds(100)); fence.ObserveSample(clock.GetTimestamp(),0,200,0);
    Check(fence.Pending && fence.Snapshot().IdleSamples==0,"sample overlapping cancellation rejected");
    clock.Advance(TimeSpan.FromMilliseconds(300)); fence.ObserveSample(clock.GetTimestamp(),0,200,0);
    fence.ObserveSample(clock.GetTimestamp(),0,200,0);
    Check(fence.Pending && fence.Snapshot().IdleSamples==1,"duplicate idle sample rejected");
    clock.Advance(TimeSpan.FromMilliseconds(300)); fence.ObserveSample(clock.GetTimestamp(),90,200,0);
    Check(fence.Pending && fence.Snapshot().IdleSamples==0,"GPU activity resets evidence");
    fence.Timeout(); Check(fence.Pending && fence.Snapshot().State=="unverified","timeout does not release fence");
    clock.Advance(TimeSpan.FromMilliseconds(300)); fence.ObserveSample(clock.GetTimestamp(),0,200,0);
    clock.Advance(TimeSpan.FromMilliseconds(300)); fence.ObserveSample(clock.GetTimestamp(),0,200,0);
    Check(!fence.Pending && fence.Snapshot().State=="gpu_idle_observed","two fresh idle samples permit recovery");
    fence.Begin(); fence.ObserveInventory(true);
    Check(!fence.Pending && fence.Snapshot().State=="inventory_empty","empty inventory is separately classified");
}
static void EndpointPolicyChecks() {
    var profile=new LocalFirstAiGateway.Routing.RoutingProfile("instant",P.Instant,0,true);
    foreach(var path in new[]{"/api/embed","/api/embeddings","/v1/embeddings","/v1/completions","/v1/responses"}) {
        var adapter=LocalFirstAiGateway.Routing.EndpointPolicy.For(path);
        Check(!adapter.Restrict(profile).AllowCloud && !adapter.DurableText && adapter.UsesNativeLocalDispatch(profile),"no incompatible cloud or durable conversion");
        Check(adapter.ResolveAdmission(profile,P.Background,true,false).Profile?.AllowCloud==false,"native adapter must not acquire cloud permission");
    }
    var cfg=new LocalFirstAiGateway.Management.RuntimeSettings();
    Check(!LocalFirstAiGateway.Routing.EndpointPolicy.AllowBoundedQueueWait(cfg,profile,P.Instant,false),"zero-wait when no applicable queue-first condition");
    cfg.Profiles["instant"]=cfg.Profiles["instant"] with {QueueFirst=true};
    Check(LocalFirstAiGateway.Routing.EndpointPolicy.AllowBoundedQueueWait(cfg,profile,P.Instant,true),"queue-first honoured by native and hybrid adapters");
    Check(LocalFirstAiGateway.Routing.EndpointPolicy.QueueWaitMilliseconds(cfg,profile)==cfg.HandoverQueueWaitMilliseconds,"common queue budget");
    foreach(var path in new[]{"/api/chat","/api/generate","/v1/chat/completions"}) {
        var adapter=LocalFirstAiGateway.Routing.EndpointPolicy.For(path);
        Check(adapter.Restrict(profile).AllowCloud && !adapter.Restrict(profile with {AllowCloud=false}).AllowCloud,"privacy remains captured");
        var capture=adapter.ResolveAdmission(profile,P.Background,true,true);
        Check(capture.Priority==P.Instant && capture.Profile?.AllowCloud==false,"Instant stays absolute; privacy cannot be upgraded by priority");
        var taintedWait=adapter.ResolveAdmission(profile,P.Instant,false,true,180);
        Check(taintedWait.Profile?.AllowCloud==false && taintedWait.Profile?.LocalWaitSeconds==180,"local-only downgrade promotes zero-wait profile to private local wait budget");
    }
}
static void GamingEvictionChecks() {
    var cfg=new LocalFirstAiGateway.Management.RuntimeSettings {LocalModel="fake:latest",GamingModelEvictionEnabled=true,DesktopProtectionEnabled=true,ExclusiveOllamaModelManagement=true};
    var status=new DesktopProtectionStatus("external_busy",true,95,0,1,"external_gpu_activity");
    Check(GamingEvictionPolicy.Eligible(cfg,status,false,false),"confirmed external GPU load can evict idle model");
    Check(!GamingEvictionPolicy.Eligible(cfg with {GamingModelEvictionEnabled=false},status,false,false),"opt-in required");
    Check(!GamingEvictionPolicy.Eligible(cfg,status,true,false) && !GamingEvictionPolicy.Eligible(cfg,status,false,true),"active or fenced runner not evicted");
    Check(!GamingEvictionPolicy.Eligible(cfg,status with {AgeSeconds=100},false,false) && !GamingEvictionPolicy.Eligible(cfg,status with {ManagedOllamaPercent=15},false,false),"fresh idle managed telemetry required");
    Check(!GamingEvictionPolicy.Eligible(cfg,status with {ExternalPercent=1},false,false),"external load required");
    var model=new LocalFirstAiGateway.Management.ModelLibrary.Model("fake:latest",VramBytes:100,Digest:"test",LoadedBytes:100,LoadedContext:4096,LoadedDigest:"test",Running:true);
    Check(GamingEvictionPolicy.Candidate(cfg,model,true),"configured local model eligible");
    Check(!GamingEvictionPolicy.Candidate(cfg,model,false),"pre-existing configured model cannot be adopted");
    Check(!GamingEvictionPolicy.Candidate(cfg,model with {Id="unmanaged:latest"},true),"unconfigured model protected");
    Check(!GamingEvictionPolicy.Candidate(cfg,model with {LoadedDigest="other"},true) && !GamingEvictionPolicy.Candidate(cfg,model with {Running=false},true),"inventory identity required");
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with {ExclusiveOllamaModelManagement=false}); throw new Exception("Unsafe eviction enabled"); }
    catch(LocalFirstAiGateway.Management.SettingsException) { }
    var overrideCfg=cfg with { LocalModel="general:latest" };
    overrideCfg.Profiles["instant"]=overrideCfg.Profiles["instant"] with { LocalModelOverride="voice:9b" };
    Check(GamingEvictionPolicy.Configured(overrideCfg,"voice:9b"),"profile override recognized as configured model");
}
static void ProfileModelOverrideValidation() {
    var cfg=new LocalFirstAiGateway.Management.RuntimeSettings { LocalModel="qwen4:latest" };
    cfg.Profiles["instant"]=cfg.Profiles["instant"] with { LocalModelOverride="qwen3.5:9b-mtp-q4_K_M" };
    cfg.Profiles["private-interactive"]=cfg.Profiles["private-interactive"] with { LocalModelOverride="qwen3.5:9b-mtp-q4_K_M" };
    LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg);
    Check(cfg.LocalModelFor("instant")=="qwen3.5:9b-mtp-q4_K_M" && cfg.LocalModelFor("interactive")=="qwen4:latest","profile override resolves per profile");
    try {
        var bad=new LocalFirstAiGateway.Management.RuntimeSettings { LocalModel="qwen4:latest" };
        bad.Profiles["instant"]=bad.Profiles["instant"] with { LocalModelOverride="gateway-voice:latest" };
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(bad);
        throw new Exception("gateway- override accepted");
    } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try {
        var conflict=new LocalFirstAiGateway.Management.RuntimeSettings { LocalModel="qwen4:latest" };
        conflict.Profiles["instant"]=conflict.Profiles["instant"] with { LocalModelOverride="qwen3.5:9b", LocalPool="qwen4:latest,qwen3.5:9b" };
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(conflict);
        throw new Exception("override and pool conflict accepted");
    } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try {
        var eventually=new LocalFirstAiGateway.Management.RuntimeSettings { LocalModel="qwen4:latest" };
        eventually.Profiles["eventually"]=eventually.Profiles["eventually"] with { LocalModelOverride="qwen3.5:9b" };
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(eventually);
        throw new Exception("eventually override accepted");
    } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try {
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with { VoicePreparationMode="always_wake" });
        throw new Exception("invalid prep mode accepted");
    } catch(LocalFirstAiGateway.Management.SettingsException) { }
    Check(new LocalFirstAiGateway.Management.RuntimeSettings().VoicePreparationMode=="off","default voice prep mode is off");
}
static void ProfileTimeoutOverridesValidation() {
    var cfg=new LocalFirstAiGateway.Management.RuntimeSettings { LocalModel="qwen4:latest" };
    LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg);
    Check(cfg.Profiles["background"].LocalMaximumExecutionSeconds==600 && cfg.Profiles["background"].CloudTimeoutSeconds==600,"background defaults to 600s timeouts");
    Check(cfg.Profiles["private"].LocalMaximumExecutionSeconds==600 && cfg.Profiles["private"].CloudTimeoutSeconds==0,"private defaults to 600s local timeout");
    Check(cfg.LocalMaximumExecutionSecondsFor("background")==600 && cfg.CloudTimeoutSecondsFor("background")==600,"background resolves 600s");
    Check(cfg.LocalMaximumExecutionSecondsFor("private")==600,"private resolves 600s");
    Check(cfg.LocalMaximumExecutionSecondsFor("interactive")==180 && cfg.LocalMaximumExecutionSecondsFor("balanced")==180,"interactive/balanced inherit global local max execution");
    Check(cfg.CloudTimeoutSecondsFor("interactive")==90 && cfg.CloudTimeoutSecondsFor("balanced")==90,"interactive/balanced inherit global cloud timeout");
    Check(cfg.LocalMaximumExecutionSecondsFor(null)==180 && cfg.CloudTimeoutSecondsFor(null)==90,"null profile falls back to global");

    var custom=cfg with { LocalMaximumExecutionSeconds=240, CloudTimeoutSeconds=120, Profiles=new(cfg.Profiles,StringComparer.Ordinal) };
    custom.Profiles["interactive"]=custom.Profiles["interactive"] with { LocalMaximumExecutionSeconds=900, CloudTimeoutSeconds=1200 };
    custom.Profiles["eventually"]=custom.Profiles["eventually"] with { CloudTimeoutSeconds=1800 };
    custom.Profiles["background"]=custom.Profiles["background"] with { LocalMaximumExecutionSeconds=3600, CloudTimeoutSeconds=3600 };
    LocalFirstAiGateway.Management.RuntimeSettings.Validate(custom);
    Check(custom.LocalMaximumExecutionSecondsFor("balanced")==900 && custom.CloudTimeoutSecondsFor("balanced")==1200,"balanced alias uses interactive overrides");
    Check(custom.LocalMaximumExecutionSecondsFor("instant")==240 && custom.CloudTimeoutSecondsFor("instant")==120,"instant inherits updated globals");
    Check(custom.CloudTimeoutSecondsFor("eventually")==1800,"eventually cloud timeout override resolves");
    Check(custom.LocalMaximumExecutionSecondsFor("background")==3600 && custom.CloudTimeoutSecondsFor("background")==3600,"3600s max cap accepted");

    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with { LocalMaximumExecutionSeconds=3601 }); throw new Exception("global local max > 3600 accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try { LocalFirstAiGateway.Management.RuntimeSettings.Validate(cfg with { CloudTimeoutSeconds=3601 }); throw new Exception("global cloud timeout > 3600 accepted"); } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try {
        var bad=cfg with { Profiles=new(cfg.Profiles,StringComparer.Ordinal) };
        bad.Profiles["eventually"]=bad.Profiles["eventually"] with { LocalMaximumExecutionSeconds=600 };
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(bad);
        throw new Exception("eventually local max execution accepted");
    } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try {
        var bad=cfg with { Profiles=new(cfg.Profiles,StringComparer.Ordinal) };
        bad.Profiles["private"]=bad.Profiles["private"] with { CloudTimeoutSeconds=300 };
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(bad);
        throw new Exception("private cloud timeout accepted");
    } catch(LocalFirstAiGateway.Management.SettingsException) { }
    try {
        var bad=cfg with { Profiles=new(cfg.Profiles,StringComparer.Ordinal) };
        bad.Profiles["instant"]=bad.Profiles["instant"] with { LocalMaximumExecutionSeconds=-1 };
        LocalFirstAiGateway.Management.RuntimeSettings.Validate(bad);
        throw new Exception("negative local max execution accepted");
    } catch(LocalFirstAiGateway.Management.SettingsException) { }
}
static void VoiceSessionHoldZeroAndPreparationPolicy() {
    var clock=new TestClock();
    var sessions=new VoiceSessions(clock,TimeSpan.Zero,180);
    var first=sessions.ReportDetailed("sat-1","sess-1","listening",sequence:1,runId:"run-1",profile:"instant");
    Check(first.Accepted && !first.Deduplicated && first.TriggerPreparation,"hold=0 still tracks listening and triggers prep");
    Check(sessions.ActiveCount(clock.GetTimestamp())==1 && sessions.Remaining(clock.GetTimestamp())==TimeSpan.Zero,"hold=0 tracks active session without playback hold");
    var dup=sessions.ReportDetailed("sat-1","sess-1","listening",sequence:1,runId:"run-1");
    Check(dup.Accepted && dup.Deduplicated && !dup.TriggerPreparation,"duplicate sequence ignored");
    var heartbeat=sessions.ReportDetailed("sat-1","sess-1","listening",sequence:2,runId:"run-1");
    Check(heartbeat.Accepted && !heartbeat.Deduplicated && !heartbeat.TriggerPreparation,"heartbeat does not retrigger prep");
    var proc=sessions.ReportDetailed("sat-1","sess-1","processing",sequence:3,runId:"run-1");
    Check(proc.Accepted && sessions.UniqueProcessing()==("sat-1","sess-1") && sessions.UniqueActiveForCorrelation()?.RunId=="run-1","hold=0 supports processing correlation");
    var idle=sessions.ReportDetailed("sat-1","sess-1","idle",sequence:4,runId:"run-1");
    Check(idle.Accepted && idle.CancelPreparation && sessions.ActiveCount(clock.GetTimestamp())==0 && sessions.Remaining(clock.GetTimestamp())==TimeSpan.Zero,"idle releases hold=0 session immediately and cancels prep");
    // Multi-satellite duplicate rejection must not cancel proactive warmup while winner is processing.
    var satA=sessions.ReportDetailed("sat-a","s-a","listening",sequence:1,runId:"r-a");
    var satB=sessions.ReportDetailed("sat-b","s-b","listening",sequence:1,runId:"r-b");
    var winnerProc=sessions.ReportDetailed("sat-b","s-b","processing",sequence:2,runId:"r-b");
    var loserRej=sessions.ReportDetailed("sat-a","s-a","rejected",sequence:2,runId:"r-a",arbitrationOutcome:"rejected");
    Check(satA.TriggerPreparation && satB.TriggerPreparation && winnerProc.Accepted && loserRej.Accepted && !loserRej.CancelPreparation,"duplicate rejection does not cancel warmup while winner is processing");
    var winnerIdle=sessions.ReportDetailed("sat-b","s-b","idle",sequence:3,runId:"r-b");
    Check(winnerIdle.CancelPreparation,"idle with hold=0 cancels unused warmup once no satellite is active");
    // Active conversation hold preserves warmup across fast local-intent turns so follow-ups run locally.
    var holdSessions=new VoiceSessions(clock,TimeSpan.FromSeconds(60),180);
    Check(holdSessions.ReportDetailed("sat-1","h1","listening",sequence:1,runId:"rh1").TriggerPreparation,"hold>0 triggers prep");
    Check(holdSessions.ReportDetailed("sat-1","h1","processing",sequence:2,runId:"rh1").Accepted,"hold>0 processing");
    Check(holdSessions.ReportDetailed("sat-1","h1","responding",sequence:3,runId:"rh1").Accepted,"hold>0 responding");
    var holdIdle=holdSessions.ReportDetailed("sat-1","h1","idle",sequence:4,runId:"rh1");
    Check(holdIdle.Accepted && !holdIdle.CancelPreparation,"idle with active conversation hold does not kill in-flight warmup");
    // Lone false wake with no hold still cancels preparation.
    var loneSessions=new VoiceSessions(clock,TimeSpan.FromSeconds(60),180);
    Check(loneSessions.ReportDetailed("sat-lone","l1","listening",sequence:1,runId:"rl1").TriggerPreparation,"lone wake triggers prep");
    var loneReject=loneSessions.ReportDetailed("sat-lone","l1","rejected",sequence:2,runId:"rl1",arbitrationOutcome:"rejected");
    Check(loneReject.Accepted && loneReject.CancelPreparation,"lone false wake cancellation cancels unused warmup");
    var prep=new VoicePreparationCoordinator(clock);
    var cfg=new LocalFirstAiGateway.Management.RuntimeSettings { VoicePreparationMode="off" };
    Check(prep.Evaluate(cfg,"sat-1","s1","listening",false,false,false,false,false,false,false).Outcome=="skipped_off","off never prepares");
    cfg=cfg with { VoicePreparationMode="awake_only", VoicePreparationCooldownSeconds=15 };
    var awake=prep.Evaluate(cfg,"sat-1","s2","listening",false,false,false,false,false,false,false);
    Check(awake.ShouldStart && !awake.AllowWake,"awake_only never wakes");
    Check(prep.Evaluate(cfg,"sat-1","s2","listening",false,false,false,false,false,false,false).Outcome=="coalesced_session","same session coalesced");
    Check(prep.Evaluate(cfg,"sat-2","s3","listening",false,false,false,false,false,false,false).Outcome=="coalesced_cooldown","cooldown prevents duplicate wake/prep");
    clock.Advance(TimeSpan.FromSeconds(16));
    Check(prep.Evaluate(cfg,"sat-2","s4","listening",true,false,false,false,false,false,false).Outcome=="skipped_non_capture","announcement or continuous listening skipped");
    Check(prep.Evaluate(cfg,"sat-2","s5","listening",false,true,false,false,false,false,false).Outcome=="blocked_protection","desktop protection blocks speculative prep");
    Check(prep.Evaluate(cfg,"sat-2","s6","listening",false,false,false,false,false,false,true).Outcome=="skipped_busy","speculative prep never preempts real inference");
    cfg=cfg with { VoicePreparationMode="wake_and_prepare", WakeEnabled=true };
    var wake=prep.Evaluate(cfg,"sat-2","s7","listening",false,false,false,false,false,false,false);
    Check(wake.ShouldStart && wake.AllowWake,"wake_and_prepare allows wake when enabled and idle");
}
static void VoicePreferredEvictionPolicy() {
    var now=DateTimeOffset.UtcNow; const long G=1024L*1024*1024;
    var sample=new DesktopSample(now,true,0,false,16*G,11*G);
    var model=new ModelRequirement("qwen3.5:9b-mtp-q4_K_M",6*G,true,false);
    var ownedGeneral=new[]{new ResidentModel("qwen4:latest",10*G,true,false,now.AddSeconds(30),now.AddMinutes(-1))};
    Check(LocalResourcePolicy.Plan(sample,model,ownedGeneral,2*G,0,now,instant:true) is {Decision:"evict_idle"} plan && plan.Evict.SequenceEqual(new[]{"qwen4:latest"}),"instant voice prefers calibrated model by evicting idle gateway-owned general model");
    Check(LocalResourcePolicy.Plan(sample,model,ownedGeneral,2*G,0,now,instant:false).Decision=="wait_or_alternate","non-instant / speculative prep respects ProtectedUntil");
    var unownedGeneral=new[]{new ResidentModel("qwen4:latest",10*G,false,false,now.AddMinutes(-5),now.AddMinutes(-5))};
    Check(LocalResourcePolicy.Plan(sample,model,unownedGeneral,2*G,0,now,instant:true).Decision=="wait_or_alternate","unowned runner never evicted");
    var activeGeneral=new[]{new ResidentModel("qwen4:latest",10*G,true,true,now.AddMinutes(-5),now.AddMinutes(-5))};
    Check(LocalResourcePolicy.Plan(sample,model,activeGeneral,2*G,0,now,instant:true).Decision=="wait_or_alternate","active runner never evicted");
    var plenty=new DesktopSample(now,true,0,false,24*G,10*G);
    Check(LocalResourcePolicy.Plan(plenty,model,ownedGeneral,2*G,0,now,instant:true) is {Decision:"fits"} && true,"retains both models when VRAM headroom permits");
}
sealed class TestClock : TimeProvider
{
    private long ticks;
    public override long TimestampFrequency => TimeSpan.TicksPerSecond;
    public override long GetTimestamp() => ticks;
    public override DateTimeOffset GetUtcNow() => DateTimeOffset.UnixEpoch.AddTicks(ticks);
    public void Advance(TimeSpan amount) => ticks += amount.Ticks;
}
