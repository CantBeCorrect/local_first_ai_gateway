using System.Diagnostics;
using System.Globalization;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Runtime.InteropServices;
using System.Text.Json;

// A separate best-effort telemetry worker: never participates in power leases,
// never delays heartbeat/restore authorization, never runs a PATH executable.
static class HardwareReporter
{
    internal sealed record Gpu(string Name,long? VramTotalBytes,long? VramUsedBytes,int? TemperatureC,int? UtilizationPercent,int? PowerMilliwatts=null);
    private sealed record Sample(long? RamTotalBytes,long? RamFreeBytes,long? DiskTotalBytes,long? DiskFreeBytes,Gpu[] Gpus);
    [StructLayout(LayoutKind.Sequential)]
    private struct MemoryStatus {
        public uint Length, MemoryLoad;
        public ulong TotalPhysical,AvailablePhysical,TotalPageFile,AvailablePageFile,TotalVirtual,AvailableVirtual,AvailableExtendedVirtual;
    }
    [DllImport("kernel32.dll", SetLastError=true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GlobalMemoryStatusEx(ref MemoryStatus status);

    public static async Task Run(AgentConfig cfg,CancellationToken stopping,Action<string>? log=null) {
        using var nvml=new NvmlGpuReader();
        using var http=new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false,UseProxy=false,UseCookies=false }) {Timeout=TimeSpan.FromSeconds(4)};
        var errors=new RateLimitedErrorLogger(log ?? (_=>{}));
        try {
            while(!stopping.IsCancellationRequested) {
                try {
                    var sample=await Collect(nvml,stopping);
                    using var request=new HttpRequestMessage(HttpMethod.Post,cfg.GatewayUrl.TrimEnd('/')+"/gateway/agent/hardware") {Content=JsonContent.Create(sample)};
                    request.Headers.Authorization=new AuthenticationHeaderValue("Bearer",cfg.Token);
                    using var response=await http.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,stopping);
                    if(response.IsSuccessStatusCode) errors.RecordSuccess("hardware","Hardware telemetry restored.");
                    else if(response.StatusCode!=HttpStatusCode.NotFound) errors.RecordError("hardware",$"http_{(int)response.StatusCode}",$"Hardware telemetry rejected: HTTP {(int)response.StatusCode}.");
                } catch(Exception e) when(e is not OperationCanceledException || !stopping.IsCancellationRequested) {
                    errors.RecordError("hardware",e.GetType().Name,$"Hardware telemetry error: {e.GetType().Name}.");
                }
                await Task.Delay(TimeSpan.FromSeconds(60),stopping);
            }
        } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
    }

    public static async Task RunAttribution(AgentConfig cfg,CancellationToken stopping,Action<string>? log=null,SemaphoreSlim? wakeSignal=null,Func<bool>? isInResumeBurst=null) {
        using var sampler=new GpuEngineSampler();
        using var nvml=new NvmlGpuReader();
        using var http=new HttpClient(new SocketsHttpHandler { AllowAutoRedirect=false,UseProxy=false,UseCookies=false }) {Timeout=TimeSpan.FromSeconds(2)};
        var errors=new RateLimitedErrorLogger(log ?? (_=>{}));
        long lastFallbackSmiAt=0;
        Gpu[] cachedFallbackGpus=[];
        bool hadReliable=false;
        int consecutiveUnreliable=0;
        try { while(!stopping.IsCancellationRequested) {
            bool postedOk=false;
            try {
                var observedAt=Stopwatch.GetTimestamp();
                var sample=sampler.Sample();
                if(!sample.Reliable && sampler.LastFailureReason!="priming") {
                    await Task.Delay(120,stopping);
                    observedAt=Stopwatch.GetTimestamp();
                    sample=sampler.Sample();
                }
                if(!sample.Reliable) {
                    var reason=sampler.LastFailureReason ?? "unknown";
                    if(reason!="priming")
                        errors.RecordError("pdh_sample",reason,$"GPU attribution sample unreliable: {reason}.");
                    consecutiveUnreliable++;
                    // Tolerate a single transient PDH hiccup right after a fresh reliable sample without
                    // immediately clobbering DesktopProtection to unknown; still fail closed on >=2 consecutive
                    // unreliable polls (4s, well within maxAge=8s).
                    if(hadReliable && consecutiveUnreliable==1 && reason!="priming") {
                        await Task.Delay(TimeSpan.FromSeconds(1),stopping);
                        continue;
                    }
                } else {
                    hadReliable=true;
                    consecutiveUnreliable=0;
                    errors.RecordSuccess("pdh_sample","GPU attribution PDH sampling restored.");
                }
                Gpu[] gpus;
                if(nvml.TryQuery(out gpus)) {
                    errors.RecordSuccess("nvml","NVML GPU telemetry active.");
                } else {
                    // Never spawn nvidia-smi.exe every 2s if NVML is unavailable; throttle fallback to 15s.
                    if(lastFallbackSmiAt==0 || Stopwatch.GetElapsedTime(lastFallbackSmiAt)>=TimeSpan.FromSeconds(15)) {
                        lastFallbackSmiAt=Stopwatch.GetTimestamp();
                        cachedFallbackGpus=await NvidiaSmi(stopping);
                    }
                    gpus=cachedFallbackGpus;
                }
                if(SelectSingleGpuVram(gpus) is { } vram) sample=sample with {VramTotalBytes=vram.Total,VramUsedBytes=vram.Used};
                if(SumGpuPowerMilliwatts(gpus) is int powerMw) sample=sample with {GpuPowerMilliwatts=powerMw};
                if(TryQueryRam(out var ramTotal, out var ramAvailable)) sample=sample with {RamTotalBytes=ramTotal,RamUsedBytes=Math.Clamp(ramTotal-ramAvailable,0,ramTotal)};
                sample=sample with {CollectionMilliseconds=(int)Math.Min(10001,Stopwatch.GetElapsedTime(observedAt).TotalMilliseconds)};
                using var request=new HttpRequestMessage(HttpMethod.Post,cfg.GatewayUrl.TrimEnd('/')+"/gateway/agent/gpu-attribution") {Content=JsonContent.Create(sample)};
                request.Headers.Authorization=new AuthenticationHeaderValue("Bearer",cfg.Token);
                using var response=await http.SendAsync(request,HttpCompletionOption.ResponseHeadersRead,stopping);
                if(response.IsSuccessStatusCode) { postedOk=true; errors.RecordSuccess("attribution","GPU attribution reporting restored."); }
                else if(response.StatusCode!=HttpStatusCode.NotFound) errors.RecordError("attribution",$"http_{(int)response.StatusCode}",$"GPU attribution rejected: HTTP {(int)response.StatusCode}.");
            } catch(Exception e) when(e is not OperationCanceledException || !stopping.IsCancellationRequested) {
                errors.RecordError("attribution",e.GetType().Name,$"GPU attribution error: {e.GetType().Name}.");
            }
            var delay = !postedOk && isInResumeBurst?.Invoke() == true
                ? TimeSpan.FromMilliseconds(250)
                : TimeSpan.FromSeconds(2);
            if(wakeSignal is not null) await wakeSignal.WaitAsync(delay,stopping);
            else await Task.Delay(delay,stopping);
        } } catch(OperationCanceledException) when(stopping.IsCancellationRequested) { }
    }

    internal static (long Total,long Used)? SelectSingleGpuVram(Gpu[] gpus) =>
        gpus is [{VramTotalBytes:long total,VramUsedBytes:long used}] && total>0 && used>=0 && used<=total
            ? (total,used) : null;

    internal static int? SumGpuPowerMilliwatts(Gpu[] gpus) {
        long sum = 0;
        bool any = false;
        foreach (var gpu in gpus) {
            if (gpu.PowerMilliwatts is int mw && mw is >= 0 and <= 2_000_000) {
                sum += mw;
                any = true;
            }
        }
        return any && sum <= int.MaxValue ? (int)sum : null;
    }

    internal static Gpu[] ParseNvidiaSmiCsv(string output) {
        if(output.Length>8192) return [];
        static int? Number(string v)=>int.TryParse(v.Trim(),NumberStyles.Integer,CultureInfo.InvariantCulture,out var n)&&n>=0?n:null;
        var gpus=new List<Gpu>();
        foreach(var row in output.Split('\n',StringSplitOptions.RemoveEmptyEntries).Take(8)) {
            var fields=row.Split(',').Select(s=>s.Trim()).ToArray();
            if(fields.Length!=5 || fields[0].Length is <1 or >128 || fields[0].Any(char.IsControl)) continue;
            gpus.Add(new(fields[0],Number(fields[1])*1048576L,Number(fields[2])*1048576L,Number(fields[3]),Number(fields[4])));
        }
        return gpus.ToArray();
    }

    internal static bool TryQueryRam(out long totalBytes, out long availableBytes) {
        var mem=new MemoryStatus {Length=(uint)Marshal.SizeOf<MemoryStatus>()};
        if(GlobalMemoryStatusEx(ref mem) && mem.TotalPhysical>0 && mem.TotalPhysical<=(ulong)long.MaxValue && mem.AvailablePhysical<=mem.TotalPhysical) {
            totalBytes=(long)mem.TotalPhysical;
            availableBytes=(long)mem.AvailablePhysical;
            return true;
        }
        totalBytes=0; availableBytes=0;
        return false;
    }

    private static async Task<Sample> Collect(NvmlGpuReader nvml,CancellationToken ct) {
        long? totalRam=null,freeRam=null,totalDisk=null,freeDisk=null;
        if(TryQueryRam(out var ramTotal, out var ramFree)) {totalRam=ramTotal;freeRam=ramFree;}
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
        var gpus=nvml.TryQuery(out var nvmlGpus) ? nvmlGpus : await NvidiaSmi(ct);
        return new(totalRam,freeRam,totalDisk,freeDisk,gpus);
    }

    private static async Task<Gpu[]> NvidiaSmi(CancellationToken ct) {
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
            return p.ExitCode!=0 ? [] : ParseNvidiaSmiCsv(output);
        } catch(Exception e) when(e is IOException or InvalidOperationException or OperationCanceledException or System.ComponentModel.Win32Exception) {
            try { if(!p.HasExited) p.Kill(true); } catch { }
            ct.ThrowIfCancellationRequested(); return [];
        }
    }
}
