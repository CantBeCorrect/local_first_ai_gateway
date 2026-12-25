using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Power;

static void Check(bool value,string label) { if(!value) throw new Exception(label); }
var cfg=new RuntimeSettings { PowerRestorePolicy="restore_previous",PowerIdleSeconds=10,PowerMinimumAwakeSeconds=0,PowerTransitionSeconds=30 };
RuntimeSettings.Validate(cfg);
var clock=new FakeClock(); var power=new PowerCoordinator(true,clock);
var boot=new AgentReport(Guid.NewGuid(),"shutdown",0,true,false,true);
var monitor = new PowerCoordinator(true,clock);
var native = cfg with { NativeLlamaEnabled=true };
bool Reachable(RuntimeSettings settings) => System.Text.Json.JsonSerializer.SerializeToElement(monitor.Status(settings)).GetProperty("agentOllamaReachable").GetBoolean();
Check(monitor.Heartbeat(native,boot,false).NativeLlamaEnabled && !Reachable(native),"Ignore stale Ollama report after switch");
monitor.Heartbeat(native,boot with {ProbedNative=true},false);
Check(Reachable(native) && !Reachable(cfg),"Health belongs to the selected backend");
Check(!monitor.Heartbeat(cfg,boot,false).NativeLlamaEnabled && Reachable(cfg),"Return to Ollama health monitoring");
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
// A fresh heartbeat can be stale during a short sleep. The same transition cannot claim a WOL.
var otherClock=new FakeClock();var other=new PowerCoordinator(true,otherClock);other.Heartbeat(cfg,boot,false);other.NoteWake(cfg);otherClock.Advance(20);
Check(other.Authorize(cfg,boot with {TransitionAgeSeconds=20},false)=="none","Existing transition cannot claim wake");
Check(other.RestoreBlockReason(cfg,false)=="waiting_for_new_transition","Old heartbeat does not consume intent");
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
// Protocol 2: short sleep, stale heartbeat, a bounded settling phase, then safe restoration.
var c8=new FakeClock(); var p8=new PowerCoordinator(true,c8);
var old=new AgentReport(Guid.NewGuid(),"unknown",50,false,false,true,"unsafe","service_started",2,0);
p8.Heartbeat(cfg,old,false); c8.Advance(1); p8.NoteWake(cfg); c8.Advance(1);
p8.Heartbeat(cfg,old with {TransitionAgeSeconds=52},true);
var settling=new AgentReport(Guid.NewGuid(),"sleep",1,false,false,true,"settling","resume_grace",2,2);
c8.Advance(2); p8.Heartbeat(cfg,settling,true);
Check(p8.RestoreBlockReason(cfg,false)=="resume_settling","Transient unsafe state retains claim");
Check(p8.Authorize(cfg,settling,false)=="none","No power action during settling");
c8.Advance(5); var ready=settling with {SafeToRestore=true,SafetyState="safe",SafetyReason="locked_or_no_session",TransitionAgeSeconds=6};
p8.Heartbeat(cfg,ready,false); c8.Advance(11);
Check(p8.Authorize(cfg,ready with {TransitionAgeSeconds=17},false)=="sleep","Short sleep wake claim survives settling");
// Confirmed user intervention stays sticky even if Windows locks later.
var c9=new FakeClock(); var p9=new PowerCoordinator(true,c9); p9.NoteWake(cfg); c9.Advance(1);
p9.Heartbeat(cfg,settling,true); c9.Advance(2);
p9.Heartbeat(cfg,settling with {SafetyState="unsafe",SafetyReason="user_resume_event",ActivityRevision=3},false);
c9.Advance(20); Check(p9.Authorize(cfg,ready with {ActivityRevision=3},false)=="none","User resume cannot regain ownership");
Check(p9.RestoreBlockReason(cfg,false)=="agent_user_resume_event","Exact sticky revocation reason");
var c10=new FakeClock(); var p10=new PowerCoordinator(true,c10); p10.NoteWake(cfg); c10.Advance(1);
p10.Heartbeat(cfg,settling,false); c10.Advance(31); p10.Heartbeat(cfg,settling,false);
Check(p10.RestoreBlockReason(cfg,false)=="resume_grace_expired","Unknown state times out");
Check(p10.Authorize(cfg,ready,false)=="none","No late re-claim after grace expires");
// Manual power works on a manually started PC, even with automatic restoration disabled.
var c11=new FakeClock(); var p11=new PowerCoordinator(true,c11); var disabled=cfg with {PowerManagementEnabled=false};
p11.Heartbeat(disabled,old,false); Check(!p11.RequestRestore(disabled,"sleep",false),"Automatic restoration still blocked");
Check(!p11.RequestManual(disabled,"sleep",true),"Manual action blocked while busy");
Check(p11.RequestManual(disabled,"sleep",false),"Manual sleep independent of ownership/policy");
Check(p11.Heartbeat(disabled,old,false).RestoreAction=="manual_sleep","Manual directive distinguished");
Check(!p11.RequestManual(disabled,"shutdown",false),"A second request cannot replace an offered sleep");
Check(p11.ManualBlockReason(disabled,false)=="transition_pending","Pending request blocks further commands");
Check(p11.Authorize(disabled,old with {ActivityRevision=1},false)=="none","Session change cancels manual action");
Check(p11.RequestManual(disabled,"shutdown",false),"Independent shutdown can be requested again");
Check(p11.Authorize(disabled,old with {ActivityRevision=1},true)=="none","New inference cancels manual action");
Check(p11.RequestManual(disabled,"sleep",false),"Manual sleep accepted when idle again");
Check(p11.Authorize(disabled,old with {ActivityRevision=1},false)=="manual_sleep","Manual action receives one authorization");
Check(p11.Authorize(disabled,old with {ActivityRevision=1},false)=="none","No duplicate manual action");
var pendingClock=new FakeClock(); var pendingPower=new PowerCoordinator(true,pendingClock);
pendingPower.NoteWake(cfg); pendingClock.Advance(3);
var locked=old with {PreviousState="sleep",TransitionAgeSeconds=1,SafeToRestore=true,SafetyState="safe",SafetyReason="locked_or_no_session"};
pendingPower.Heartbeat(cfg,locked,false);
Check(pendingPower.RequestManual(cfg,"shutdown",false),"Manual shutdown accepted on claimed wake");
Check(!pendingPower.RequestRestore(cfg,"sleep",false),"Expedited restore cannot replace manual shutdown");
Check(pendingPower.Authorize(cfg,locked,false)=="manual_shutdown","Original shutdown remains authorized");
var expiry=new PowerCoordinator(true,pendingClock);
expiry.Heartbeat(disabled,old,false);
Check(expiry.RequestManual(disabled,"shutdown",false),"Request before expiry");
pendingClock.Advance(16);
Check(expiry.Heartbeat(disabled,old,false).RestoreAction=="none" && expiry.RequestManual(disabled,"sleep",false),"Expired request releases controls");
var c12=new FakeClock(); var p12=new PowerCoordinator(true,c12); p12.Heartbeat(cfg,boot,false);
Check(!p12.RequestManual(cfg,"sleep",false),"Legacy agent cannot accept manual action");
// v1.1.2: observed ResumeAutomatic -> ResumeSuspend after 217 ms on a locked desktop.
const double advisoryAge=0.217;
Check(ResumeEventPolicy.IsPairedAdvisory(true,advisoryAge),"Paired resume notification is advisory");
Check(!ResumeEventPolicy.IsPairedAdvisory(false,advisoryAge),"Unpaired user resume remains unsafe");
Check(!ResumeEventPolicy.IsPairedAdvisory(true,5.001),"Late user resume remains unsafe");
Check(!ResumeEventPolicy.IsPairedAdvisory(true,-1),"Invalid negative transition age rejected");
Check(!ResumeEventPolicy.IsPairedAdvisory(true,double.NaN),"Invalid transition age rejected");
Check(ResumeEventPolicy.GraceReason(0.1,null)=="resume_grace","Ordinary automatic resume grace retained");
Check(ResumeEventPolicy.GraceReason(5.1,advisoryAge)=="resume_advisory_grace","Advisory extends grace past original five seconds");
Check(ResumeEventPolicy.GraceReason(5.3,advisoryAge)==null,"Advisory grace ends");
Check(ResumeEventPolicy.GraceReason(9.9,5)=="resume_advisory_grace" && ResumeEventPolicy.GraceReason(10,5)==null,"Paired-event grace bounded at ten seconds");
// Drive the existing gateway protocol with the same advisory reason that the agent emits.
var advisoryClock=new FakeClock(); var advisoryPower=new PowerCoordinator(true,advisoryClock);
advisoryPower.Heartbeat(cfg,old,false); advisoryPower.NoteWake(cfg); advisoryClock.Advance(6);
var advisoryReport=settling with { TransitionId=Guid.NewGuid(), TransitionAgeSeconds=1, SafetyReason=ResumeEventPolicy.GraceReason(1,advisoryAge)!, ActivityRevision=3 };
advisoryPower.Heartbeat(cfg,advisoryReport,true);
Check(advisoryPower.RestoreBlockReason(cfg,false)=="resume_settling","Paired event does not revoke matched wake");
Check(advisoryPower.Authorize(cfg,advisoryReport,false)=="none","No restoration during advisory grace");
advisoryClock.Advance(6);
var advisorySafe=advisoryReport with {TransitionAgeSeconds=7,SafeToRestore=true,SafetyState="safe",SafetyReason="locked_or_no_session"};
advisoryPower.Heartbeat(cfg,advisorySafe,false); advisoryClock.Advance(11);
advisoryPower.Heartbeat(cfg,advisorySafe with {TransitionAgeSeconds=18},false,true);
var delayed=System.Text.Json.JsonSerializer.SerializeToElement(advisoryPower.Status(cfg,false,true));
Check(delayed.GetProperty("restoreBlockReason").GetString()=="waiting_for_windows_update" &&
      delayed.GetProperty("restoreCountdownSeconds").ValueKind==System.Text.Json.JsonValueKind.Null,"No zero countdown during update delay");
Check(advisoryPower.Authorize(cfg,advisorySafe with {TransitionAgeSeconds=18},false,true)=="none","Pending update delays automatic restoration");
Check(advisoryPower.Authorize(cfg,advisorySafe with {TransitionAgeSeconds=18},false)=="sleep","Locked WOL wake restores after grace and idle");
// Actual user session unlock during grace must still permanently revoke a claimed wake.
var unlockClock=new FakeClock(); var unlockPower=new PowerCoordinator(true,unlockClock);
unlockPower.NoteWake(cfg); unlockClock.Advance(6); unlockPower.Heartbeat(cfg,advisoryReport,true); unlockClock.Advance(1);
unlockPower.Heartbeat(cfg,advisoryReport with {SafetyState="unsafe",SafetyReason="session_sessionunlock",ActivityRevision=4,TransitionAgeSeconds=2},false);
unlockClock.Advance(20);
Check(unlockPower.Authorize(cfg,advisorySafe with {ActivityRevision=4,TransitionAgeSeconds=22},false)=="none","Unlock during advisory grace remains sticky");
Check(unlockPower.RestoreBlockReason(cfg,false)=="agent_session_sessionunlock","Actual unlock reason retained");
// v1.6.1 awake_only voice preparation: user-awake desktop never acquires a wake claim and is never forced to sleep.
var awakeOnlyClock=new FakeClock(); var awakeOnlyPower=new PowerCoordinator(true,awakeOnlyClock);
var userBoot=new AgentReport(Guid.NewGuid(),"sleep",10,false,false,true,"unsafe","user_resume_event",2,1);
awakeOnlyPower.Heartbeat(cfg,userBoot,false); awakeOnlyClock.Advance(5);
awakeOnlyPower.Heartbeat(cfg,userBoot with {SafeToRestore=true,SafetyState="safe",SafetyReason="locked_or_no_session",TransitionAgeSeconds=15},true);
awakeOnlyClock.Advance(20);
Check(awakeOnlyPower.Heartbeat(cfg,userBoot with {SafeToRestore=true,SafetyState="safe",SafetyReason="locked_or_no_session",TransitionAgeSeconds=35},false).RestoreAction=="none","User-awake desktop not forced to sleep after awake_only prep");
Check(awakeOnlyPower.Authorize(cfg,userBoot with {SafeToRestore=true,SafetyState="safe",SafetyReason="locked_or_no_session",TransitionAgeSeconds=35},false)=="none","Authorize never restores sleep on user-awake desktop");
Console.WriteLine("Power coordinator regression tests passed.");
sealed class FakeClock : TimeProvider {
    private long timestamp;
    public override long TimestampFrequency=>1000;
    public override long GetTimestamp()=>timestamp;
    public override DateTimeOffset GetUtcNow()=>DateTimeOffset.UnixEpoch.AddMilliseconds(timestamp);
    public void Advance(int seconds)=>timestamp+=seconds*1000L;
}
