using System.Diagnostics;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Text.Json;

// Runs as a Windows Service. No listening socket; outbound authenticated requests only.
if (!OperatingSystem.IsWindows()) return;
if (args.Contains("--ollama-service",StringComparer.Ordinal)) ServiceBase.Run(new OllamaService());
else ServiceBase.Run(new DesktopService());

sealed record AgentConfig(string GatewayUrl, string Token, string ListenAddress);
sealed record OllamaConfig(string OllamaExecutable, string ModelsDirectory, string ListenAddress);
sealed record AgentReport(Guid TransitionId, string PreviousState, double TransitionAgeSeconds,
    bool SafeToRestore, bool InhibitionActive, bool OllamaReachable, string SafetyState, string SafetyReason, int ProtocolVersion, long ActivityRevision, string? AgentVersion = null, bool ProbedNative = false);
sealed record AgentDirective(bool KeepAwake, int PollSeconds, int LeaseSeconds, string RestoreAction, bool CheckForUpdate = false, int MinimumProtocol = 1, int MaximumProtocol = 2, bool NativeLlamaEnabled = false);
sealed record RestoreReply(string Action);
sealed record ShutdownMarker(DateTimeOffset BootAt);

sealed class DesktopService : ServiceBase
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private readonly string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "LocalFirstAiGatewayAgent");
    private readonly object sync = new();
    private readonly ManualResetEventSlim stop = new(false);
    private readonly AutoResetEvent heartbeatWake = new(false);
    private readonly SemaphoreSlim attributionWake = new(0, 1);
    private long resumeBurstUntil;
    private readonly CancellationTokenSource cancellation = new();
    private readonly DateTimeOffset bootAt = DateTimeOffset.UtcNow - TimeSpan.FromMilliseconds(Environment.TickCount64);
    private Guid transition = Guid.NewGuid();
    private string previous = "unknown";
    private long transitionAt = Stopwatch.GetTimestamp();
    private double initialAge;
    private bool disarmed = true, suspended, inhibition, ollamaReachable, probedNative;
    private long activityRevision;
    private bool automaticResumeObserved;
    private double? resumeAdvisoryAtSeconds;
    private string unsafeReason="service_started", lastSafety="";
    private readonly object logSync=new();
    private Thread? worker;
    private Task? hardwareWorker;
    private AudioTseManager? audioTse;
    private AgentConfig cfg = null!;
    private string? releaseVersion;
    private long? lastUpdateTrigger;
    private void TriggerUpdater() {
        if(lastUpdateTrigger is long last && Stopwatch.GetElapsedTime(last).TotalSeconds<60) return;
        lastUpdateTrigger=Stopwatch.GetTimestamp();
        try {
            using var p=Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,"schtasks.exe"),"/Run /TN LocalFirstAiGatewayUpdater") {UseShellExecute=false,CreateNoWindow=true});
            if(p is null) { Log("Could not start updater scheduled task."); return; }
            if(p.WaitForExit(5000) && p.ExitCode!=0) Log($"Updater scheduled task trigger exited with code {p.ExitCode}.");
            else Log("Gateway requested scheduled update check.");
        } catch(Exception ex) { Log("Could not trigger updater: "+ex.GetType().Name); }
    }
    private string Marker => Path.Combine(data, "shutdown.json");

    public DesktopService() {
        ServiceName = "LocalFirstAiGatewayAgent"; CanStop = true; CanShutdown = true;
        CanHandlePowerEvent = true; CanHandleSessionChangeEvent = true; AutoLog = false;
    }
    protected override void OnStart(string[] args) {
        var markerPath=Path.Combine(AppContext.BaseDirectory,"release-version.txt");
        if(File.Exists(markerPath)) { var v=File.ReadAllText(markerPath).Trim(); if(System.Text.RegularExpressions.Regex.IsMatch(v,@"\Av(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\z")) releaseVersion=v; }
        cfg = JsonSerializer.Deserialize<AgentConfig>(File.ReadAllText(Path.Combine(data, "agent.json")),Json) ?? throw new InvalidOperationException("Agent configuration missing.");
        if (!Uri.TryCreate(cfg.GatewayUrl, UriKind.Absolute, out var u) || u.Scheme is not ("http" or "https") ||
            u.UserInfo.Length != 0 || u.Query.Length != 0 || u.Fragment.Length != 0 || u.AbsolutePath != "/" || cfg.Token.Length < 32 ||
            !IPAddress.TryParse(cfg.ListenAddress,out var ip) || ip.AddressFamily != System.Net.Sockets.AddressFamily.InterNetwork || IPAddress.Any.Equals(ip))
            throw new InvalidOperationException("Invalid agent configuration.");
        try {
            if (File.Exists(Marker)) {
                var marker = JsonSerializer.Deserialize<ShutdownMarker>(File.ReadAllText(Marker),Json);
                File.Delete(Marker); // A service restart is never a new boot claim.
                if (marker is not null && bootAt > marker.BootAt.AddSeconds(30)) {
                    previous = "shutdown"; initialAge = Math.Max(0, Environment.TickCount64 / 1000d); disarmed = false; unsafeReason="none";
                }
            }
        } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException) { disarmed = true; }
        Log($"Agent started; previous={previous}; transition={transition}");
        worker = new Thread(Loop) { IsBackground = true, Name = "Gateway power lease" }; worker.Start();
        try {
            audioTse = new AudioTseManager(
                ip,
                AudioTseManager.DefaultProxyPort,
                cfg.Token,
                new NvmlVramHeadroomProvider(),
                new ProcessTseSidecarRuntime(log: Log),
                isDesktopProtected: () => suspended,
                log: Log,
                requireGpuVram: false);
            audioTse.Start();
        } catch (Exception ex) {
            Log("AudioTse proxy startup skipped: " + ex.GetType().Name);
            audioTse?.Dispose();
            audioTse = null;
        }
        hardwareWorker=Task.WhenAll(
            Task.Run(()=>NativeProvisioning.Ensure(cfg,Log)),
            Task.Run(()=>HardwareReporter.Run(cfg,cancellation.Token,Log)),
            Task.Run(()=>HardwareReporter.RunAttribution(cfg,cancellation.Token,Log,attributionWake,()=>IsInResumeBurst())),
            Task.Run(()=>LogShipper.Run(cfg,cancellation.Token,Log)),
            audioTse is not null ? Task.Run(()=>audioTse.ReportLoopAsync(cfg,cancellation.Token)) : Task.CompletedTask);
    }
    protected override void OnStop() => StopWorker();
    protected override void OnShutdown() {
        try { File.WriteAllText(Marker,JsonSerializer.Serialize(new ShutdownMarker(bootAt),Json)); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Log("Could not record shutdown."); }
        StopWorker();
    }
    private void StopWorker() {
        stop.Set(); cancellation.Cancel(); worker?.Join(TimeSpan.FromSeconds(10));
        try { hardwareWorker?.Wait(TimeSpan.FromSeconds(5)); } catch(AggregateException) { }
        try { audioTse?.Dispose(); audioTse = null; } catch { }
        cancellation.Dispose();
        heartbeatWake.Dispose();
        attributionWake.Dispose();
        stop.Dispose();
    }
    private bool IsInResumeBurst() => Stopwatch.GetTimestamp() < Interlocked.Read(ref resumeBurstUntil);
    private void SignalResumeWake() {
        Interlocked.Exchange(ref resumeBurstUntil, Stopwatch.GetTimestamp() + Stopwatch.Frequency * 8L);
        try { heartbeatWake.Set(); } catch (ObjectDisposedException) { }
        try { if (attributionWake.CurrentCount == 0) attributionWake.Release(); } catch (ObjectDisposedException) { } catch (SemaphoreFullException) { }
        audioTse?.NotifyResume();
    }
    private void Disarm(string reason) {
        if(!disarmed || unsafeReason!=reason) Log($"Automatic restore disarmed: {reason}; transition={transition}");
        disarmed=true; unsafeReason=reason;
    }
    protected override bool OnPowerEvent(PowerBroadcastStatus status) {
        lock(sync) {
            Log($"Windows power event: {status}; transition={transition}");
            if(status==PowerBroadcastStatus.Suspend) { activityRevision++; suspended=true; Disarm("suspended"); _ = audioTse?.UnloadWhisperGpuNowAsync("windows_suspend"); }
            else if(status is PowerBroadcastStatus.ResumeAutomatic or PowerBroadcastStatus.ResumeSuspend or PowerBroadcastStatus.ResumeCritical) {
                bool wokeFromSleep = false;
                if(suspended) {
                    activityRevision++; transition=Guid.NewGuid(); previous="sleep"; transitionAt=Stopwatch.GetTimestamp(); initialAge=0;
                    disarmed=false; unsafeReason="none"; suspended=false;
                    automaticResumeObserved=status==PowerBroadcastStatus.ResumeAutomatic;
                    resumeAdvisoryAtSeconds=null;
                    wokeFromSleep = true;
                    Log($"New sleep transition: {transition}");
                }
                if (wokeFromSleep) SignalResumeWake();
                // Some firmware emits ResumeSuspend immediately after an automatic WOL resume,
                // even while the user session remains locked. Only that bounded paired sequence
                // is advisory. Real session activity and late/unpaired events still disarm.
                if(status==PowerBroadcastStatus.ResumeCritical) { activityRevision++; Disarm("critical_resume_event"); }
                else if(status==PowerBroadcastStatus.ResumeSuspend) {
                    activityRevision++;
                    var age=Stopwatch.GetElapsedTime(transitionAt).TotalSeconds;
                    if(!disarmed && previous=="sleep" && ResumeEventPolicy.IsPairedAdvisory(automaticResumeObserved,age)) {
                        resumeAdvisoryAtSeconds=age;
                        Log($"Paired ResumeSuspend advisory; age={age:F3}s; transition={transition}; checking actual session locks");
                    } else if(!disarmed) Disarm("user_resume_event");
                }
            }
        }
        return true;
    }
    protected override void OnSessionChange(SessionChangeDescription change) {
        lock(sync) {
            Log($"Windows session event: {change.Reason}; session={change.SessionId}");
            switch(change.Reason) {
                case SessionChangeReason.SessionUnlock:
                case SessionChangeReason.SessionLogon:
                case SessionChangeReason.RemoteConnect:
                    activityRevision++; Disarm("session_"+change.Reason.ToString().ToLowerInvariant()); break;
                case SessionChangeReason.ConsoleConnect:
                case SessionChangeReason.SessionLock:
                case SessionChangeReason.SessionLogoff:
                case SessionChangeReason.ConsoleDisconnect:
                case SessionChangeReason.RemoteDisconnect:
                    activityRevision++; break;
            }
        }
    }
    private (string State,string Reason) SafetyLocked() {
        if(suspended) return ("unsafe","suspended");
        var sessions=WindowsPower.UserSessionLocks();
        if(sessions is null) {
            if(!disarmed && Stopwatch.GetElapsedTime(transitionAt).TotalSeconds<=30) return ("settling","session_query_failed");
            if(!disarmed) Disarm("session_query_failed");
            return ("unsafe","session_query_failed");
        }
        if(disarmed || previous=="unknown") return ("unsafe",unsafeReason=="session_query_failed"?"prior_session_query_failed":unsafeReason);
        if(previous=="shutdown" ? sessions.Count!=0 : sessions.Any(x=>!x)) {
            Disarm(previous=="shutdown"?"user_session_present":"unlocked_session"); return ("unsafe",unsafeReason);
        }
        var grace=ResumeEventPolicy.GraceReason(Stopwatch.GetElapsedTime(transitionAt).TotalSeconds,resumeAdvisoryAtSeconds);
        if(grace is not null) return ("settling",grace);
        return ("safe","locked_or_no_session");
    }
    private AgentReport Report() {
        lock(sync) {
            var safety=SafetyLocked(); var diagnostic=safety.State+":"+safety.Reason;
            if(diagnostic!=lastSafety) { Log($"Agent safety: {diagnostic}; transition={transition}"); lastSafety=diagnostic; }
            return new(transition,previous,Math.Min(604800,initialAge+Stopwatch.GetElapsedTime(transitionAt).TotalSeconds),safety.State=="safe",inhibition,ollamaReachable,safety.State,safety.Reason,2,activityRevision,releaseVersion,probedNative);
        }
    }
    private void Loop() {
        using var http = new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false, UseCookies=false, UseProxy=false }) { Timeout=TimeSpan.FromSeconds(3) };
        using var probeHttp = new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false, UseCookies=false, UseProxy=false }) { Timeout=TimeSpan.FromMilliseconds(1500) };
        var errors = new RateLimitedErrorLogger(Log);
        var gateway = cfg.GatewayUrl.TrimEnd('/');
        // Preserve the heartbeat field for older gateways. Standalone installs
        // report authenticated readiness of the native service on the same host.
        var configPath=Path.Combine(Path.GetDirectoryName(NativeProvisioning.KeyFile)!,"ollama.json");
        bool standalone=false;
        try {
            var desktop=JsonSerializer.Deserialize<OllamaConfig>(File.ReadAllText(configPath),Json);
            standalone=desktop is not null && string.IsNullOrEmpty(desktop.OllamaExecutable);
        } catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException) { Log("Desktop configuration unavailable."); }
        var probe = new BackendProbe(cfg.ListenAddress,cfg.Token,standalone);
        long leaseStart = 0; int leaseSeconds = 0, pollSeconds = 2;
        var waitHandles = new WaitHandle[] { stop.WaitHandle, heartbeatWake };
        try {
            while (!stop.IsSet) {
                bool heartbeatOk = false;
                try {
                    probedNative = probe.Native;
                    using var request = probe.Request();
                    ollamaReachable = Probe(probeHttp,request);
                    var reply = Post<AgentDirective>(http,gateway+"/gateway/agent/heartbeat",Report());
                    if (reply.PollSeconds is <1 or >10 || reply.LeaseSeconds is <15 or >300 || reply.LeaseSeconds < 3*reply.PollSeconds+5 || reply.RestoreAction is not ("none" or "sleep" or "shutdown" or "manual_sleep" or "manual_shutdown")) throw new InvalidDataException();
                    heartbeatOk = true;
                    errors.RecordSuccess("heartbeat","Gateway heartbeat restored.");
                    if(reply.CheckForUpdate || reply.MinimumProtocol>2 || reply.MaximumProtocol<2) TriggerUpdater();
                    if(reply.MinimumProtocol>2 || reply.MaximumProtocol<2) throw new InvalidDataException("Incompatible gateway protocol.");
                    probe.Select(reply.NativeLlamaEnabled);
                    pollSeconds = reply.PollSeconds;
                    if (reply.KeepAwake) { leaseStart=Stopwatch.GetTimestamp(); leaseSeconds=reply.LeaseSeconds; }
                    else leaseStart=0;
                    SetInhibition(leaseStart != 0);
                    if(reply.RestoreAction!="none" && !reply.KeepAwake) {
                        var candidate=Report(); var manual=reply.RestoreAction.StartsWith("manual_",StringComparison.Ordinal);
                        if(manual ? candidate.SafetyState=="settling" || candidate.SafetyReason is "session_query_failed" or "suspended" : !candidate.SafeToRestore) { stop.Wait(TimeSpan.FromSeconds(pollSeconds)); continue; }
                        var authorized=Post<RestoreReply>(http,gateway+"/gateway/agent/restore",candidate);
                        if(authorized.Action==reply.RestoreAction) {
                            lock(sync) {
                                if(transition!=candidate.TransitionId || activityRevision!=candidate.ActivityRevision || suspended ||
                                    (manual ? WindowsPower.UserSessionLocks() is null : SafetyLocked().State!="safe")) { Log("Final local safety check rejected authorized action."); continue; }
                                activityRevision++; Disarm("action_authorized");
                            }
                            SetInhibition(false); leaseStart=0;
                            try {
                                if (authorized.Action is "sleep" or "manual_sleep")
                                    audioTse?.UnloadWhisperGpuNowAsync("power_restore_" + authorized.Action).GetAwaiter().GetResult();
                                else
                                    audioTse?.UnloadNowAsync("power_restore_" + authorized.Action).GetAwaiter().GetResult();
                            } catch { }
                            Log("Broker authorized "+authorized.Action+".");
                            if(authorized.Action is "sleep" or "manual_sleep") {
                                if(!WindowsPower.TrySleep()) Log("Windows refused sleep.");
                            } else if(authorized.Action is "shutdown" or "manual_shutdown") {
                                using var process=Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,"shutdown.exe"),"/s /t 0") { UseShellExecute=false,CreateNoWindow=true });
                                if(process is null) Log("Windows shutdown could not be started.");
                            }
                        }
                    }
                } catch (OperationCanceledException) when (stop.IsSet) { break; }
                catch (Exception ex) {
                    // No power restoration on network/authentication/protocol failure. Existing inhibition expires.
                    if (leaseStart != 0 && Stopwatch.GetElapsedTime(leaseStart).TotalSeconds >= leaseSeconds) leaseStart=0;
                    SetInhibition(leaseStart != 0);
                    var key = ex is HttpRequestException hre && hre.StatusCode is { } status ? $"http_{(int)status}" : ex.GetType().Name;
                    var detail = ex is HttpRequestException hre2 && hre2.StatusCode is { } st ? $"HTTP {(int)st}" : ex.GetType().Name;
                    errors.RecordError("heartbeat", key, "Agent heartbeat error: " + detail);
                }
                var waitDuration = !heartbeatOk && IsInResumeBurst()
                    ? TimeSpan.FromMilliseconds(250)
                    : TimeSpan.FromSeconds(pollSeconds);
                WaitHandle.WaitAny(waitHandles, waitDuration);
            }
        } finally { SetInhibition(false); }
    }
    private bool Probe(HttpClient http,HttpRequestMessage request) {
        try { using var r=http.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,cancellation.Token).GetAwaiter().GetResult(); return r.IsSuccessStatusCode; }
        catch (Exception ex) when (ex is HttpRequestException or OperationCanceledException) { return false; }
    }
    private T Post<T>(HttpClient http,string url,AgentReport report) where T : class {
        using var req=new HttpRequestMessage(HttpMethod.Post,url) { Content=JsonContent.Create(report,options:Json) };
        req.Headers.Authorization=new AuthenticationHeaderValue("Bearer",cfg.Token);
        using var response=http.SendAsync(req,cancellation.Token).GetAwaiter().GetResult();
        if(response.StatusCode==HttpStatusCode.BadRequest) {
            try {
                using var body=JsonDocument.Parse(response.Content.ReadAsStream(cancellation.Token));
                if(body.RootElement.TryGetProperty("minimumProtocol",out var min) && min.TryGetInt32(out int minimum) &&
                    body.RootElement.TryGetProperty("maximumProtocol",out var max) && max.TryGetInt32(out int maximum) &&
                    (minimum>2 || maximum<2)) TriggerUpdater();
            } catch(JsonException) { }
        }
        response.EnsureSuccessStatusCode();
        return response.Content.ReadFromJsonAsync<T>(Json,cancellation.Token).GetAwaiter().GetResult() ?? throw new InvalidDataException();
    }
    private void SetInhibition(bool active) {
        // Must be invoked and cleared from the same dedicated worker thread.
        if (active == inhibition) return;
        inhibition = active && WindowsPower.SetThreadExecutionState(0x80000001u) != 0;
        if (!active) WindowsPower.SetThreadExecutionState(0x80000000u);
    }
    private void Log(string message) {
        try { lock(logSync) { var file=Path.Combine(data,"agent.log"); if(File.Exists(file) && new FileInfo(file).Length>262144) File.Move(file,file+".1",true); File.AppendAllText(file,$"{DateTimeOffset.UtcNow:O} {message}\n"); } }
        catch (Exception) { }
    }
}

static class WindowsPower
{
    [DllImport("kernel32.dll", SetLastError=true)] internal static extern uint SetThreadExecutionState(uint flags);
    [DllImport("powrprof.dll", SetLastError=true)] [return: MarshalAs(UnmanagedType.U1)] private static extern bool SetSuspendState([MarshalAs(UnmanagedType.U1)] bool hibernate,[MarshalAs(UnmanagedType.U1)] bool force,[MarshalAs(UnmanagedType.U1)] bool disableWakeEvent);
    [DllImport("kernel32.dll")] private static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("advapi32.dll",SetLastError=true)] private static extern bool OpenProcessToken(IntPtr process,uint access,out IntPtr token);
    [StructLayout(LayoutKind.Sequential)] private struct Luid { public uint Low; public int High; }
    [StructLayout(LayoutKind.Sequential)] private struct Privileges { public uint Count; public Luid Luid; public uint Attributes; }
    [DllImport("advapi32.dll",CharSet=CharSet.Unicode,SetLastError=true)] private static extern bool LookupPrivilegeValue(string? system,string name,out Luid luid);
    [DllImport("advapi32.dll",SetLastError=true)] private static extern bool AdjustTokenPrivileges(IntPtr token,bool disableAll,ref Privileges state,uint size,IntPtr oldState,IntPtr returned);
    internal static bool TrySleep() {
        if (!OpenProcessToken(GetCurrentProcess(),0x20|0x8,out var token)) return false;
        try {
            if (!LookupPrivilegeValue(null,"SeShutdownPrivilege",out var luid)) return false;
            var p=new Privileges { Count=1,Luid=luid,Attributes=2 };
            if (!AdjustTokenPrivileges(token,false,ref p,0,IntPtr.Zero,IntPtr.Zero) || Marshal.GetLastWin32Error()!=0) return false;
            try { return SetSuspendState(false,false,false); }
            finally { p.Attributes=0; AdjustTokenPrivileges(token,false,ref p,0,IntPtr.Zero,IntPtr.Zero); }
        } finally { CloseHandle(token); }
    }
    [StructLayout(LayoutKind.Sequential)] private struct Session { public int Id; public IntPtr Station; public int State; }
    [DllImport("wtsapi32.dll",CharSet=CharSet.Unicode,SetLastError=true)] private static extern bool WTSEnumerateSessions(IntPtr server,int reserved,int version,out IntPtr sessions,out int count);
    [DllImport("wtsapi32.dll",CharSet=CharSet.Unicode,SetLastError=true)] private static extern bool WTSQuerySessionInformation(IntPtr server,int session,int field,out IntPtr buffer,out int bytes);
    [DllImport("wtsapi32.dll")] private static extern void WTSFreeMemory(IntPtr memory);
    // WTSInfoEx (25), WTSINFOEXW.Level=1; the x64 ABI aligns the union at offset 8.
    // WTSINFOEX_LEVEL1_W begins with SessionId, SessionState and SessionFlags (0 locked, 1 unlocked).
    // The distributed Windows agent is win-x64; fail closed on unknown layout or flags.
    internal static List<bool>? UserSessionLocks() {
        if(IntPtr.Size!=8 || !WTSEnumerateSessions(IntPtr.Zero,0,1,out var sessions,out int count)) return null;
        try {
            var result=new List<bool>(); int size=Marshal.SizeOf<Session>();
            for(int i=0;i<count;i++) {
                var s=Marshal.PtrToStructure<Session>(IntPtr.Add(sessions,i*size));
                if(s.Id==0 || s.State is 6 or 7 or 8 or 9) continue;
                if(!WTSQuerySessionInformation(IntPtr.Zero,s.Id,5,out var name,out _)) return null;
                bool hasUser;
                try { hasUser=!string.IsNullOrWhiteSpace(Marshal.PtrToStringUni(name)); }
                finally { WTSFreeMemory(name); }
                if(!hasUser) continue;
                if(!WTSQuerySessionInformation(IntPtr.Zero,s.Id,25,out var info,out int bytes)) return null;
                try {
                    if(bytes<20 || Marshal.ReadInt32(info)!=1 || Marshal.ReadInt32(info,8)!=s.Id) return null;
                    int flags=Marshal.ReadInt32(info,16);
                    if(flags is not (0 or 1)) return null;
                    result.Add(flags==0);
                } finally { WTSFreeMemory(info); }
            }
            return result;
        } finally { WTSFreeMemory(sessions); }
    }
}
