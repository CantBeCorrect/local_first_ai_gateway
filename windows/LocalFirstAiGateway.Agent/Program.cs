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
    bool SafeToRestore, bool InhibitionActive, bool OllamaReachable);
sealed record AgentDirective(bool KeepAwake, int PollSeconds, int LeaseSeconds, string RestoreAction);
sealed record RestoreReply(string Action);
sealed record ShutdownMarker(DateTimeOffset BootAt);

sealed class DesktopService : ServiceBase
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private readonly string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "LocalFirstAiGatewayAgent");
    private readonly object sync = new();
    private readonly HashSet<int> locked = new();
    private readonly ManualResetEventSlim stop = new(false);
    private readonly CancellationTokenSource cancellation = new();
    private readonly DateTimeOffset bootAt = DateTimeOffset.UtcNow - TimeSpan.FromMilliseconds(Environment.TickCount64);
    private Guid transition = Guid.NewGuid();
    private string previous = "unknown";
    private long transitionAt = Stopwatch.GetTimestamp();
    private double initialAge;
    private bool disarmed = true, suspended, inhibition, ollamaReachable;
    private Thread? worker;
    private AgentConfig cfg = null!;
    private string Marker => Path.Combine(data, "shutdown.json");

    public DesktopService() {
        ServiceName = "LocalFirstAiGatewayAgent"; CanStop = true; CanShutdown = true;
        CanHandlePowerEvent = true; CanHandleSessionChangeEvent = true; AutoLog = false;
    }
    protected override void OnStart(string[] args) {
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
                    previous = "shutdown"; initialAge = Math.Max(0, Environment.TickCount64 / 1000d); disarmed = false;
                }
            }
        } catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException) { disarmed = true; }
        worker = new Thread(Loop) { IsBackground = true, Name = "Gateway power lease" }; worker.Start();
    }
    protected override void OnStop() => StopWorker();
    protected override void OnShutdown() {
        try { File.WriteAllText(Marker,JsonSerializer.Serialize(new ShutdownMarker(bootAt),Json)); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Log("Could not record shutdown."); }
        StopWorker();
    }
    private void StopWorker() {
        stop.Set(); cancellation.Cancel(); worker?.Join(TimeSpan.FromSeconds(10));
    }
    protected override bool OnPowerEvent(PowerBroadcastStatus status) {
        lock (sync) {
            if (status == PowerBroadcastStatus.Suspend) { suspended = true; disarmed = true; }
            else if (status is PowerBroadcastStatus.ResumeAutomatic or PowerBroadcastStatus.ResumeSuspend or PowerBroadcastStatus.ResumeCritical) {
                if (suspended) {
                    transition = Guid.NewGuid(); previous = "sleep"; transitionAt = Stopwatch.GetTimestamp(); initialAge = 0;
                    disarmed = status != PowerBroadcastStatus.ResumeAutomatic; suspended = false;
                } else if (status != PowerBroadcastStatus.ResumeAutomatic) disarmed = true;
            }
        }
        return true;
    }
    protected override void OnSessionChange(SessionChangeDescription change) {
        lock (sync) {
            switch (change.Reason) {
                case SessionChangeReason.SessionLock: locked.Add(change.SessionId); break;
                case SessionChangeReason.SessionLogoff: locked.Remove(change.SessionId); break;
                case SessionChangeReason.SessionUnlock:
                case SessionChangeReason.SessionLogon:
                case SessionChangeReason.ConsoleConnect:
                case SessionChangeReason.RemoteConnect:
                    locked.Remove(change.SessionId); disarmed = true; break;
                default: break;
            }
        }
    }
    // Unknown or newly logged-in sessions are deliberately unsafe, including disconnected/RDP sessions.
    private bool SafeLocked() {
        if (disarmed || suspended || previous == "unknown") return false;
        var sessions = WindowsPower.UserSessions();
        if (sessions is null || (previous == "shutdown" ? sessions.Count != 0 : sessions.Any(id => !locked.Contains(id)))) {
            disarmed = true; return false;
        }
        return true;
    }
    private AgentReport Report() {
        lock (sync) return new(transition,previous,Math.Min(604800,initialAge + Stopwatch.GetElapsedTime(transitionAt).TotalSeconds),SafeLocked(),inhibition,ollamaReachable);
    }
    private void Loop() {
        using var http = new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false, UseCookies=false, UseProxy=false }) { Timeout=TimeSpan.FromSeconds(3) };
        var gateway = cfg.GatewayUrl.TrimEnd('/');
        var probe = $"http://{cfg.ListenAddress}:11434/api/version";
        long leaseStart = 0; int leaseSeconds = 0, pollSeconds = 2;
        try {
            while (!stop.IsSet) {
                try {
                    ollamaReachable = Probe(http,probe);
                    var reply = Post<AgentDirective>(http,gateway+"/gateway/agent/heartbeat",Report());
                    if (reply.PollSeconds is <1 or >10 || reply.LeaseSeconds is <15 or >300 || reply.LeaseSeconds < 3*reply.PollSeconds+5 || reply.RestoreAction is not ("none" or "sleep" or "shutdown")) throw new InvalidDataException();
                    pollSeconds = reply.PollSeconds;
                    if (reply.KeepAwake) { leaseStart=Stopwatch.GetTimestamp(); leaseSeconds=reply.LeaseSeconds; }
                    else leaseStart=0;
                    SetInhibition(leaseStart != 0);
                    if (reply.RestoreAction != "none" && !reply.KeepAwake && Report().SafeToRestore) {
                        // Recheck local user state and broker busy state immediately before action.
                        var candidate = Report();
                        var authorized = Post<RestoreReply>(http,gateway+"/gateway/agent/restore",candidate);
                        if (authorized.Action == reply.RestoreAction) {
                            lock (sync) {
                                if (transition != candidate.TransitionId || !SafeLocked()) continue;
                                disarmed=true; // At most one attempt; never retry an OS-rejected power action.
                            }
                            SetInhibition(false); leaseStart=0;
                            Log("Broker authorized automatic " + authorized.Action + ".");
                            if (authorized.Action == "sleep") {
                                if (!WindowsPower.TrySleep()) Log("Windows refused sleep.");
                            } else if (authorized.Action == "shutdown") {
                                using var process=Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,"shutdown.exe"),"/s /t 0") { UseShellExecute=false,CreateNoWindow=true });
                                if (process is null) Log("Windows shutdown could not be started.");
                            }
                        }
                    }
                } catch (OperationCanceledException) when (stop.IsSet) { break; }
                catch (Exception ex) {
                    // No power restoration on network/authentication/protocol failure. Existing inhibition expires.
                    if (leaseStart != 0 && Stopwatch.GetElapsedTime(leaseStart).TotalSeconds >= leaseSeconds) leaseStart=0;
                    SetInhibition(leaseStart != 0);
                    if (ex is not (HttpRequestException or OperationCanceledException)) Log("Agent cycle error: " + ex.GetType().Name);
                }
                stop.Wait(TimeSpan.FromSeconds(pollSeconds));
            }
        } finally { SetInhibition(false); }
    }
    private bool Probe(HttpClient http,string url) {
        try { using var r=http.GetAsync(url,HttpCompletionOption.ResponseHeadersRead,cancellation.Token).GetAwaiter().GetResult(); return r.IsSuccessStatusCode; }
        catch (Exception ex) when (ex is HttpRequestException or OperationCanceledException) { return false; }
    }
    private T Post<T>(HttpClient http,string url,AgentReport report) where T : class {
        using var req=new HttpRequestMessage(HttpMethod.Post,url) { Content=JsonContent.Create(report,options:Json) };
        req.Headers.Authorization=new AuthenticationHeaderValue("Bearer",cfg.Token);
        using var response=http.SendAsync(req,cancellation.Token).GetAwaiter().GetResult(); response.EnsureSuccessStatusCode();
        return response.Content.ReadFromJsonAsync<T>(Json,cancellation.Token).GetAwaiter().GetResult() ?? throw new InvalidDataException();
    }
    private void SetInhibition(bool active) {
        // Must be invoked and cleared from the same dedicated worker thread.
        if (active == inhibition) return;
        inhibition = active && WindowsPower.SetThreadExecutionState(0x80000001u) != 0;
        if (!active) WindowsPower.SetThreadExecutionState(0x80000000u);
    }
    private void Log(string message) {
        try { var file=Path.Combine(data,"agent.log"); if (File.Exists(file) && new FileInfo(file).Length>262144) File.Delete(file); File.AppendAllText(file,$"{DateTimeOffset.UtcNow:O} {message}\n"); }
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
    internal static List<int>? UserSessions() {
        if (!WTSEnumerateSessions(IntPtr.Zero,0,1,out var sessions,out int count)) return null;
        try {
            var result=new List<int>(); int size=Marshal.SizeOf<Session>();
            for(int i=0;i<count;i++) {
                var s=Marshal.PtrToStructure<Session>(IntPtr.Add(sessions,i*size));
                if(s.Id==0 || s.State is 6 or 7 or 8 or 9) continue; // listeners/reset/down/init have no user session
                if(!WTSQuerySessionInformation(IntPtr.Zero,s.Id,5,out var name,out _)) return null;
                try { if(!string.IsNullOrWhiteSpace(Marshal.PtrToStringUni(name))) result.Add(s.Id); }
                finally { WTSFreeMemory(name); }
            }
            return result;
        } finally { WTSFreeMemory(sessions); }
    }
}
