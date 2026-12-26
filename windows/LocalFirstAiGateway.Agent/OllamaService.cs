using System.Diagnostics;
using System.Net;
using System.Net.Http;
using System.ServiceProcess;
using System.Text.Json;

// Runs as its own virtual Windows service account, NOT LocalSystem.
sealed class OllamaService : ServiceBase
{
    private readonly string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),"LocalFirstAiGatewayOllama");
    private readonly ManualResetEventSlim stop = new(false);
    private Thread? worker;
    private Process? child;
    private OllamaConfig cfg = null!;
    private BufferedRotatingLog? serviceLog, stdoutLog, stderrLog;
    private Timer? flushTimer;

    public OllamaService() { ServiceName="LocalFirstAiGatewayOllama"; CanStop=true; CanShutdown=true; AutoLog=false; }
    protected override void OnStart(string[] args) {
        cfg=JsonSerializer.Deserialize<OllamaConfig>(File.ReadAllText(Path.Combine(data,"ollama.json")),new JsonSerializerOptions(JsonSerializerDefaults.Web)) ?? throw new InvalidOperationException("Missing Ollama service configuration.");
        if((string.IsNullOrEmpty(cfg.OllamaExecutable) ? !File.Exists(NativeProvisioning.Binary) :
            !Path.IsPathFullyQualified(cfg.OllamaExecutable) || !File.Exists(cfg.OllamaExecutable)) ||
            !Path.IsPathFullyQualified(cfg.ModelsDirectory) || !Directory.Exists(cfg.ModelsDirectory) ||
            !IPAddress.TryParse(cfg.ListenAddress,out var ip) || ip.AddressFamily!=System.Net.Sockets.AddressFamily.InterNetwork || IPAddress.Any.Equals(ip))
            throw new InvalidOperationException("Invalid Ollama service configuration.");
        var logDir = Path.Combine(data, "logs");
        serviceLog = new BufferedRotatingLog(Path.Combine(logDir, "service.log"));
        stdoutLog = new BufferedRotatingLog(Path.Combine(logDir, "ollama.stdout.log"));
        stderrLog = new BufferedRotatingLog(Path.Combine(logDir, "ollama.stderr.log"));
        flushTimer = new Timer(_ => FlushLogs(), null, TimeSpan.FromSeconds(2), TimeSpan.FromSeconds(2));
        worker=new Thread(Run) { IsBackground=true,Name="Ollama service supervisor" }; worker.Start();
    }
    protected override void OnStop() => StopChild();
    protected override void OnShutdown() => StopChild();
    private void StopChild() {
        stop.Set();
        worker?.Join(TimeSpan.FromSeconds(10));
        flushTimer?.Dispose(); flushTimer = null;
        serviceLog?.Dispose(); stdoutLog?.Dispose(); stderrLog?.Dispose();
        stop.Dispose();
    }
    private void FlushLogs() {
        serviceLog?.Flush();
        stdoutLog?.Flush();
        stderrLog?.Flush();
    }
    private bool ManagedOllamaRunning() {
        try { return child is {HasExited:false}; }
        catch (InvalidOperationException) { return false; }
    }
    private void Run() {
        using var http=new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false,UseProxy=false,UseCookies=false }) { Timeout=TimeSpan.FromSeconds(2) };
        using var stoppingCts=new CancellationTokenSource();
        string probe=$"http://{cfg.ListenAddress}:11434/api/version";
        NativeDesktop? native = null;
        NativeCudaProvisioner? cuda = null;
        bool sharePending=true;
        try {
            while(!stop.IsSet) {
                if (native is null && File.Exists(NativeProvisioning.Binary) && File.Exists(NativeProvisioning.KeyFile)) {
                    try {
                        cuda ??= new NativeCudaProvisioner(cfg.ModelsDirectory, Log);
                        _ = cuda.EnsureInBackgroundAsync(stoppingCts.Token);
                        native = NativeDesktop.StartAsync(IPAddress.Parse(cfg.ListenAddress), 11437, cfg.ModelsDirectory,
                            NativeProvisioning.Binary, NativeProvisioning.KeyFile,
                            sharing:string.IsNullOrEmpty(cfg.OllamaExecutable) ? null :
                                new OllamaSharing(cfg.ModelsDirectory,IPAddress.Parse(cfg.ListenAddress),ManagedOllamaRunning,Log),
                            cudaDir:() => cuda.ReadyDirectory,
                            log:Log).GetAwaiter().GetResult();
                        Log("Native desktop inference available.");
                    } catch (Exception ex) { Log("Native startup failed: " + ex.GetType().Name); }
                }
                if (string.IsNullOrEmpty(cfg.OllamaExecutable)) {
                    stop.Wait(TimeSpan.FromSeconds(native is null ? 1 : 10));
                    continue;
                }
                try {
                    if(child is null || child.HasExited) {
                        if(child is not null) { Log("Ollama exited with code "+child.ExitCode); child.Dispose(); child=null; }
                        // Never kill or replace an unrelated existing Ollama process.
                        bool existing=false;
                        try { using var response=http.GetAsync(probe,HttpCompletionOption.ResponseHeadersRead).GetAwaiter().GetResult(); existing=response.IsSuccessStatusCode; }
                        catch(Exception ex) when(ex is HttpRequestException or OperationCanceledException) { }
                        if(!existing && !stop.IsSet) { Launch(); sharePending=true; }
                        else if(existing) Log("Another Ollama instance is listening; not launching a duplicate.");
                    }
                    else if (sharePending && native is not null) {
                        using var response=http.GetAsync(probe,HttpCompletionOption.ResponseHeadersRead).GetAwaiter().GetResult();
                        if (response.IsSuccessStatusCode) {
                            sharePending=false;
                            _=native.ShareExisting().ContinueWith(task=>Log("Model sharing unavailable: "+task.Exception!.GetBaseException().GetType().Name),
                                TaskContinuationOptions.OnlyOnFaulted);
                        }
                    }
                } catch(Exception ex) { Log("Ollama supervisor error: "+ex.GetType().Name); }
                stop.Wait(TimeSpan.FromSeconds(10));
            }
        } finally {
            stoppingCts.Cancel();
            native?.DisposeAsync().AsTask().GetAwaiter().GetResult();
            try { if(child is { HasExited:false }) { child.Kill(entireProcessTree:true); child.WaitForExit(3000); } } catch(Exception) { }
            child?.Dispose();
            FlushLogs();
        }
    }
    private void Launch() {
        var start=new ProcessStartInfo(cfg.OllamaExecutable,"serve") { WorkingDirectory=Path.GetDirectoryName(cfg.OllamaExecutable)!,UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true };
        start.Environment["OLLAMA_HOST"]=cfg.ListenAddress+":11434";
        start.Environment["OLLAMA_MODELS"]=cfg.ModelsDirectory;
        // Never allow an Ollama cloud model through a request marked local-only by the gateway.
        start.Environment["OLLAMA_NO_CLOUD"]="1";
        child=Process.Start(start);
        if(child is not null) {
            child.OutputDataReceived+=(_,e)=>{ if(e.Data is string line) stdoutLog?.WriteLine(line); };
            child.ErrorDataReceived+=(_,e)=>{ if(e.Data is string line) stderrLog?.WriteLine(line); };
            child.BeginOutputReadLine();
            child.BeginErrorReadLine();
            Log("Started Ollama service process.");
        }
    }
    private void Log(string text) { serviceLog?.WriteLine(text); serviceLog?.Flush(); }
}
