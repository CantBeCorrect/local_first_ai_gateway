using System.Diagnostics;
using System.Globalization;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Runtime.InteropServices;
using System.Text.Json;

// A separate best-effort telemetry worker: never participates in power leases,
// never delays heartbeat/restore authorization, never runs a PATH executable.
static class HardwareReporter
{
    private sealed record Gpu(string Name,long? VramTotalBytes,long? VramUsedBytes,int? TemperatureC,int? UtilizationPercent);
    private sealed record Sample(long? RamTotalBytes,long? RamFreeBytes,long? DiskTotalBytes,long? DiskFreeBytes,Gpu[] Gpus);
    [StructLayout(LayoutKind.Sequential)]
    private struct MemoryStatus {
        public uint Length, MemoryLoad;
        public ulong TotalPhysical,AvailablePhysical,TotalPageFile,AvailablePageFile,TotalVirtual,AvailableVirtual,AvailableExtendedVirtual;
    }
    [DllImport("kernel32.dll", SetLastError=true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GlobalMemoryStatusEx(ref MemoryStatus status);
    public static async Task Run(AgentConfig cfg,CancellationToken stopping) {
        using var http=new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false,UseProxy=false,UseCookies=false }) {Timeout=TimeSpan.FromSeconds(4)};
        try {
            while(!stopping.IsCancellationRequested) {
                try {
                    var sample=await Collect(stopping);
                    using var request=new HttpRequestMessage(HttpMethod.Post,cfg.GatewayUrl.TrimEnd('/')+"/gateway/agent/hardware") {Content=JsonContent.Create(sample)};
                    request.Headers.Authorization=new AuthenticationHeaderValue("Bearer",cfg.Token);
                    using var response=await http.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,stopping);
                    // Older gateways may return 404. Hardware telemetry is optional.
                } catch(Exception e) when(e is not OperationCanceledException || !stopping.IsCancellationRequested) { }
                await Task.Delay(TimeSpan.FromSeconds(60),stopping);
            }
        } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
    }
    public static async Task RunAttribution(AgentConfig cfg,CancellationToken stopping) {
        using var sampler=new GpuEngineSampler();
        using var http=new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false,UseProxy=false,UseCookies=false }) {Timeout=TimeSpan.FromSeconds(2)};
        try { while(!stopping.IsCancellationRequested) {
            try {
                var observedAt=Stopwatch.GetTimestamp();
                var sample=sampler.Sample();
                var gpus=await Nvidia(stopping);
                if(gpus is [{VramTotalBytes:long total,VramUsedBytes:long used}] && total>0 && used>=0 && used<=total) sample=sample with {VramTotalBytes=total,VramUsedBytes=used};
                sample=sample with {CollectionMilliseconds=(int)Math.Min(10001,Stopwatch.GetElapsedTime(observedAt).TotalMilliseconds)};
                using var request=new HttpRequestMessage(HttpMethod.Post,cfg.GatewayUrl.TrimEnd('/')+"/gateway/agent/gpu-attribution") {Content=JsonContent.Create(sample)};
                request.Headers.Authorization=new AuthenticationHeaderValue("Bearer",cfg.Token);
                using var response=await http.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,stopping);
            } catch(Exception e) when(e is not OperationCanceledException || !stopping.IsCancellationRequested) { }
            await Task.Delay(TimeSpan.FromSeconds(2),stopping);
        } } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
    }
    private static async Task<Sample> Collect(CancellationToken ct) {
        long? totalRam=null,freeRam=null,totalDisk=null,freeDisk=null;
        var mem=new MemoryStatus {Length=(uint)Marshal.SizeOf<MemoryStatus>()};
        if(GlobalMemoryStatusEx(ref mem)) {totalRam=(long)mem.TotalPhysical;freeRam=(long)mem.AvailablePhysical;}
        try {
            var config=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),"LocalFirstAiGatewayOllama","ollama.json");
            using var doc=JsonDocument.Parse(File.ReadAllText(config));
            var path=doc.RootElement.GetProperty("modelsDirectory").GetString();
            if(path is not null && Path.IsPathFullyQualified(path) && !path.StartsWith("\\\\",StringComparison.Ordinal)) {
                var root=Path.GetPathRoot(path); if(root is not null) {
                    var drive=new DriveInfo(root); if(drive.DriveType==DriveType.Fixed && drive.IsReady) {totalDisk=drive.TotalSize;freeDisk=drive.AvailableFreeSpace;}
                }
            }
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException or JsonException or ArgumentException or KeyNotFoundException or InvalidOperationException) { }
        return new(totalRam,freeRam,totalDisk,freeDisk,await Nvidia(ct));
    }
    private static async Task<Gpu[]> Nvidia(CancellationToken ct) {
        var exe=new[]{Path.Combine(Environment.SystemDirectory,"nvidia-smi.exe"),Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),"NVIDIA Corporation","NVSMI","nvidia-smi.exe")}.FirstOrDefault(File.Exists);
        if(exe is null) return [];
        using var deadline=CancellationTokenSource.CreateLinkedTokenSource(ct); deadline.CancelAfter(TimeSpan.FromSeconds(4));
        using var p=new Process {StartInfo=new ProcessStartInfo(exe) {UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true}};
        p.StartInfo.ArgumentList.Add("--query-gpu=name,memory.total,memory.used,temperature.gpu,utilization.gpu");
        p.StartInfo.ArgumentList.Add("--format=csv,noheader,nounits");
        try {
            if(!p.Start()) return [];
            var read=p.StandardOutput.ReadToEndAsync(deadline.Token);
            await p.WaitForExitAsync(deadline.Token);
            var output=await read;
            if(p.ExitCode!=0 || output.Length>8192) return [];
            static int? Number(string v)=>int.TryParse(v.Trim(),NumberStyles.Integer,CultureInfo.InvariantCulture,out var n)&&n>=0?n:null;
            var gpus=new List<Gpu>();
            foreach(var row in output.Split('\n',StringSplitOptions.RemoveEmptyEntries).Take(8)) {
                var fields=row.Split(',').Select(s=>s.Trim()).ToArray();
                if(fields.Length!=5 || fields[0].Length is <1 or >128 || fields[0].Any(char.IsControl)) continue;
                gpus.Add(new(fields[0],Number(fields[1])*1048576L,Number(fields[2])*1048576L,Number(fields[3]),Number(fields[4])));
            }
            return gpus.ToArray();
        } catch(Exception e) when(e is IOException or InvalidOperationException or OperationCanceledException or System.ComponentModel.Win32Exception) {
            try { if(!p.HasExited) p.Kill(true); } catch { }
            ct.ThrowIfCancellationRequested(); return [];
        }
    }
}
