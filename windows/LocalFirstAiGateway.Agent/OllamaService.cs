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
    private readonly object logGate = new();
    public OllamaService() { ServiceName="LocalFirstAiGatewayOllama"; CanStop=true; CanShutdown=true; AutoLog=false; }
    protected override void OnStart(string[] args) {
        cfg=JsonSerializer.Deserialize<OllamaConfig>(File.ReadAllText(Path.Combine(data,"ollama.json")),new JsonSerializerOptions(JsonSerializerDefaults.Web)) ?? throw new InvalidOperationException("Missing Ollama service configuration.");
        if(!Path.IsPathFullyQualified(cfg.OllamaExecutable) || !File.Exists(cfg.OllamaExecutable) ||
            !Path.IsPathFullyQualified(cfg.ModelsDirectory) || !Directory.Exists(cfg.ModelsDirectory) ||
            !IPAddress.TryParse(cfg.ListenAddress,out var ip) || ip.AddressFamily!=System.Net.Sockets.AddressFamily.InterNetwork || IPAddress.Any.Equals(ip))
            throw new InvalidOperationException("Invalid Ollama service configuration.");
        worker=new Thread(Run) { IsBackground=true,Name="Ollama service supervisor" }; worker.Start();
    }
    protected override void OnStop() => StopChild();
    protected override void OnShutdown() => StopChild();
    private void StopChild() { stop.Set(); worker?.Join(TimeSpan.FromSeconds(10)); }
    private void Run() {
        using var http=new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false,UseProxy=false,UseCookies=false }) { Timeout=TimeSpan.FromSeconds(2) };
        string probe=$"http://{cfg.ListenAddress}:11434/api/version";
        try {
            while(!stop.IsSet) {
                try {
                    if(child is null || child.HasExited) {
                        if(child is not null) { Log("Ollama exited with code "+child.ExitCode); child.Dispose(); child=null; }
                        // Never kill or replace an unrelated existing Ollama process.
                        bool existing=false;
                        try { using var response=http.GetAsync(probe,HttpCompletionOption.ResponseHeadersRead).GetAwaiter().GetResult(); existing=response.IsSuccessStatusCode; }
                        catch(Exception ex) when(ex is HttpRequestException or OperationCanceledException) { }
                        if(!existing && !stop.IsSet) Launch();
                        else if(existing) Log("Another Ollama instance is listening; not launching a duplicate.");
                    }
                } catch(Exception ex) { Log("Ollama supervisor error: "+ex.GetType().Name); }
                stop.Wait(TimeSpan.FromSeconds(10));
            }
        } finally {
            try { if(child is { HasExited:false }) { child.Kill(entireProcessTree:true); child.WaitForExit(3000); } } catch(Exception) { }
            child?.Dispose();
        }
    }
    private void Launch() {
        var start=new ProcessStartInfo(cfg.OllamaExecutable,"serve") { WorkingDirectory=Path.GetDirectoryName(cfg.OllamaExecutable)!,UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true };
        start.Environment["OLLAMA_HOST"]=cfg.ListenAddress+":11434";
        start.Environment["OLLAMA_MODELS"]=cfg.ModelsDirectory;
        // Never allow an Ollama cloud model through a request marked local-only by the gateway.
        start.Environment["OLLAMA_NO_CLOUD"]="1";
        child=Process.Start(start);
        if(child is not null) { child.OutputDataReceived+=(_,e)=>{ if(e.Data is string line) LogLine("ollama.stdout.log",line); }; child.ErrorDataReceived+=(_,e)=>{ if(e.Data is string line) LogLine("ollama.stderr.log",line); }; child.BeginOutputReadLine(); child.BeginErrorReadLine(); Log("Started Ollama service process."); }
    }
    private void Log(string text) => LogLine("service.log",text);
    private void LogLine(string name,string text) {
        // Three independent logs, 1 MiB current + one previous file each. Restricted existing service log directory.
        lock(logGate) try {
            var file=Path.Combine(data,"logs",name);
            if(File.Exists(file) && new FileInfo(file).Length>=1024*1024) File.Move(file,file+".previous",true);
            if(text.Length>16384) text=text[..16384]+" [truncated]";
            File.AppendAllText(file,$"{DateTimeOffset.UtcNow:O} {text}\n");
        } catch(Exception ex) when(ex is IOException or UnauthorizedAccessException) { }
    }
}
