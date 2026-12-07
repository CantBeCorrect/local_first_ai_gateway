using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Power;

static void Check(bool value,string label) { if(!value) throw new Exception(label); }
var cfg=new RuntimeSettings { PowerRestorePolicy="restore_previous",PowerIdleSeconds=10,PowerMinimumAwakeSeconds=0,PowerTransitionSeconds=30 };
RuntimeSettings.Validate(cfg);
var clock=new FakeClock(); var power=new PowerCoordinator(true,clock);
var boot=new AgentReport(Guid.NewGuid(),"shutdown",0,true,false,true);
Check(power.Heartbeat(cfg,boot,false).RestoreAction=="none","Manual boot cannot claim");
clock.Advance(20); power.NoteWake(cfg); clock.Advance(5);
var resumed=new AgentReport(Guid.NewGuid(),"sleep",1,true,false,true);
Check(power.Heartbeat(cfg,resumed,true).KeepAwake,"Keep awake during inference");
clock.Advance(5); Check(power.Heartbeat(cfg,resumed with {TransitionAgeSeconds=6},false).RestoreAction=="none","Idle not yet long enough");
clock.Advance(11); var recent=resumed with {TransitionAgeSeconds=17};
Check(power.Heartbeat(cfg,recent,false).RestoreAction=="sleep","Restore sleep after idle");
Check(power.Authorize(cfg,recent,true)=="none","New request revokes power action");
clock.Advance(11); power.Heartbeat(cfg,recent with {TransitionAgeSeconds=28},false); clock.Advance(11);
Check(power.Authorize(cfg,recent with {TransitionAgeSeconds=39},false)=="sleep","Final authorization");
Check(power.Pending && power.Authorize(cfg,recent,false)=="none","Pending guard and at most one action");
clock.Advance(31); Check(!power.Pending,"Transition guard expires");
// Unknown/manual transition or user interaction never becomes eligible, even if later locked again.
clock.Advance(20); power.NoteWake(cfg); clock.Advance(3); var b2=new AgentReport(Guid.NewGuid(),"shutdown",1,false,false,true);
power.Heartbeat(cfg,b2,true); clock.Advance(20); power.Heartbeat(cfg,b2 with {SafeToRestore=true,TransitionAgeSeconds=21},false);clock.Advance(20);
Check(power.Authorize(cfg,b2 with {SafeToRestore=true,TransitionAgeSeconds=41},false)=="none","User intervention is sticky");
// Agent already online: WOL retry while Ollama is unavailable cannot claim desktop.
var otherClock=new FakeClock();var other=new PowerCoordinator(true,otherClock);other.Heartbeat(cfg,boot,false);other.NoteWake(cfg);otherClock.Advance(20);
Check(other.Authorize(cfg,new AgentReport(Guid.NewGuid(),"sleep",1,true,false,true),false)=="none","No claim while desktop is online");
var c3=new FakeClock();var p3=new PowerCoordinator(true,c3);p3.NoteWake(cfg);c3.Advance(2);var b3=boot with {TransitionId=Guid.NewGuid(),TransitionAgeSeconds=1};p3.Heartbeat(cfg,b3,false);c3.Advance(12);
Check(p3.Authorize(cfg with {PowerRestorePolicy="restore_sleep_only"},b3 with {TransitionAgeSeconds=13},false)=="none","Sleep-only policy never shuts down");
Check(p3.Authorize(cfg with {PowerRestorePolicy="never"},b3 with {TransitionAgeSeconds=13},false)=="none","Never policy");
Check(p3.Authorize(cfg,b3 with {TransitionAgeSeconds=13},false)=="shutdown","Explicit previous-state policy can restore clean shutdown");
var c4=new FakeClock();var p4=new PowerCoordinator(true,c4);p4.NoteWake(cfg);c4.Advance(3);p4.Heartbeat(cfg,b3 with {TransitionAgeSeconds=1000},false);c4.Advance(30);
Check(p4.Authorize(cfg,b3 with {TransitionAgeSeconds=1030},false)=="none","Old boot cannot claim wake");
var c5=new FakeClock();var p5=new PowerCoordinator(false,c5);p5.NoteWake(cfg);c5.Advance(20);
Check(!p5.Heartbeat(cfg,b3,true).KeepAwake,"Unconfigured agent cannot receive lease");
Check(p5.Authorize(cfg,b3,false)=="none","Unconfigured agent cannot authorize");
// Manual restore is not a forced shutdown: requires ownership, policy and current local safety.
var c6=new FakeClock(); var p6=new PowerCoordinator(true,c6);
Check(!p6.RequestRestore(cfg,"shutdown",false),"No manual shutdown on unknown boot");
p6.NoteWake(cfg); c6.Advance(3); var b6=boot with {TransitionId=Guid.NewGuid(),TransitionAgeSeconds=1};
p6.Heartbeat(cfg,b6,false);
Check(!p6.RequestRestore(cfg,"sleep",false),"Cannot substitute another previous state");
Check(!p6.RequestRestore(cfg,"shutdown",true),"Busy manual restore rejected");
Check(p6.RequestRestore(cfg,"shutdown",false),"Safe manual restore accepted");
Check(p6.Authorize(cfg,b6,true)=="none","New request revokes manual restore");
Check(p6.Heartbeat(cfg,b6,false).RestoreAction=="none","Revoked manual action not replayed");
Check(p6.RequestRestore(cfg,"shutdown",false),"Re-request safe manual restore");
Check(p6.Authorize(cfg,b6,false)=="shutdown","Manual restore uses normal authorization");
var c7=new FakeClock(); var p7=new PowerCoordinator(true,c7);
p7.NoteManualWake(); c7.Advance(2); p7.NoteWake(cfg); c7.Advance(2);
p7.Heartbeat(cfg,b6,false); Check(!p7.RequestRestore(cfg,"shutdown",false),"Manual wake never claims recent inference retry");
Console.WriteLine("Power coordinator regression tests passed.");
sealed class FakeClock : TimeProvider {
    private long timestamp;
    public override long TimestampFrequency=>1000;
    public override long GetTimestamp()=>timestamp;
    public override DateTimeOffset GetUtcNow()=>DateTimeOffset.UnixEpoch.AddMilliseconds(timestamp);
    public void Advance(int seconds)=>timestamp+=seconds*1000L;
}
