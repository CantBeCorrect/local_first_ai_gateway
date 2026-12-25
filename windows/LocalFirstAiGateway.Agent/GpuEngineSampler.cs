using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Text.RegularExpressions;

// WDDM English-language PDH counters. Separate engine utilization is never
// summed across physical engines. No process names/command lines leave Windows.
internal sealed class GpuEngineSampler : IDisposable
{
    private IntPtr query, counter;
    private bool primed;
    private long lastCollect;
    private long lastCollectFileTime;
    private DateTime cachedConfigWriteUtc;
    private string? cachedExecutable;

    internal sealed record Attribution(bool Reliable, double? ExternalPercent, double? ManagedOllamaPercent,long? VramTotalBytes=null,long? VramUsedBytes=null,int CollectionMilliseconds=0,int ObservationWindowMilliseconds=0,double? UnidentifiedPercent=null,double? ProtectedPercent=null,int AttributionVersion=2,double? ConfirmedExternalPercent=null);
    [StructLayout(LayoutKind.Sequential)] private struct CounterValue { public uint Status; public double Value; }
    [StructLayout(LayoutKind.Sequential)] private struct CounterItem { public IntPtr Name; public CounterValue Value; }
    [DllImport("pdh.dll", CharSet=CharSet.Unicode, ExactSpelling=true, EntryPoint="PdhOpenQueryW")] private static extern uint Open(string? source, IntPtr user, out IntPtr query);
    [DllImport("pdh.dll", CharSet=CharSet.Unicode, ExactSpelling=true, EntryPoint="PdhAddEnglishCounterW")] private static extern uint Add(IntPtr query,string path,IntPtr user,out IntPtr counter);
    [DllImport("pdh.dll", EntryPoint="PdhCollectQueryData")] private static extern uint Collect(IntPtr query);
    [DllImport("pdh.dll", EntryPoint="PdhGetFormattedCounterArrayW")] private static extern uint ArrayValues(IntPtr counter,uint format,ref uint bytes,out uint count,IntPtr buffer);
    [DllImport("pdh.dll", EntryPoint="PdhCloseQuery")] private static extern uint Close(IntPtr query);
    private static readonly Regex Instance=new(@"^pid_(\d+)_(luid_.*_engtype_.*)$",RegexOptions.IgnoreCase|RegexOptions.CultureInvariant,TimeSpan.FromMilliseconds(50));

    // PDH per-instance status codes emitted when a process exits between Collect and Format.
    private const uint PdhCstatusValidData = 0x00000000;
    private const uint PdhCstatusNewData = 0x00000001;
    private const uint PdhCstatusNoObject = 0x800007D0;
    private const uint PdhCstatusNoInstance = 0x800007D1;
    private const uint PdhCstatusItemNotValidated = 0x800007D3;
    private const uint PdhCalcNegativeDenominator = 0x800007D6;
    private const uint PdhCalcNegativeValue = 0x800007D8;
    private const uint PdhCstatusInvalidData = 0xC0000BC6;

    internal enum CounterParseOutcome { Valid, SkipTransient, FatalInvalid }

    internal static CounterParseOutcome TryParseCounterItem(uint status, double value, string? instanceName, out int pid, out string engine)
    {
        pid = 0;
        engine = "";
        if (status is PdhCstatusNoInstance or PdhCstatusNoObject or PdhCstatusInvalidData or PdhCstatusItemNotValidated or PdhCalcNegativeDenominator or PdhCalcNegativeValue)
            return CounterParseOutcome.SkipTransient;
        if (status is not (PdhCstatusValidData or PdhCstatusNewData) || !double.IsFinite(value) || value < 0)
            return CounterParseOutcome.FatalInvalid;
        var match = Instance.Match(instanceName ?? "");
        if (!match.Success || !int.TryParse(match.Groups[1].Value, out pid))
            return CounterParseOutcome.FatalInvalid;
        engine = match.Groups[2].Value;
        return CounterParseOutcome.Valid;
    }

    private string? ManagedExecutable() {
        try {
            var config=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),"LocalFirstAiGatewayOllama","ollama.json");
            var info=new FileInfo(config);
            if(!info.Exists) { cachedConfigWriteUtc=default; cachedExecutable=null; return null; }
            if(info.LastWriteTimeUtc==cachedConfigWriteUtc && cachedExecutable is not null) return cachedExecutable;
            using var doc=JsonDocument.Parse(File.ReadAllText(config));
            var path=doc.RootElement.GetProperty("ollamaExecutable").GetString();
            cachedExecutable=path is not null && Path.IsPathFullyQualified(path)?Path.GetFullPath(path):null;
            cachedConfigWriteUtc=info.LastWriteTimeUtc;
            return cachedExecutable;
        } catch { cachedConfigWriteUtc=default; cachedExecutable=null; return null; }
    }

    public Attribution Sample() {
        if(!OperatingSystem.IsWindows()) return new(false,null,null);
        try {
            if(query==IntPtr.Zero) {
                if(Open(null,IntPtr.Zero,out query)!=0 || Add(query,@"\GPU Engine(*)\Utilization Percentage",IntPtr.Zero,out counter)!=0) { Dispose(); return new(false,null,null); }
            }
            if(Collect(query)!=0) { Dispose(); return new(false,null,null); }
            var now=Stopwatch.GetTimestamp();
            var window=primed?(int)Math.Min(15001,Stopwatch.GetElapsedTime(lastCollect,now).TotalMilliseconds):0;
            var windowStart=lastCollectFileTime;
            lastCollectFileTime=DateTime.UtcNow.ToFileTimeUtc();
            lastCollect=now;
            if(!primed) { primed=true; return new(false,null,null); }
            if(window>15000) return new(false,null,null);
            uint bytes=0;
            const uint moreData=0x800007D2, formatDouble=0x00000200;
            if(ArrayValues(counter,formatDouble,ref bytes,out _,IntPtr.Zero)!=moreData || bytes==0 || bytes>16*1024*1024) return new(false,null,null);
            var buffer=Marshal.AllocHGlobal((int)bytes);
            try {
                uint allocated=bytes;
                if(ArrayValues(counter,formatDouble,ref bytes,out var count,buffer)!=0 || count==0 || count>100000 || (ulong)count*(uint)Marshal.SizeOf<CounterItem>()>allocated) return new(false,null,null);
                var executable=ManagedExecutable();
                var runner=executable is null?null:Path.Combine(Path.GetDirectoryName(executable)!,"lib","ollama","llama-server.exe");
                var own=new Dictionary<string,double>(StringComparer.OrdinalIgnoreCase);
                var external=new Dictionary<string,double>(StringComparer.OrdinalIgnoreCase);
                var unidentified=new Dictionary<string,double>(StringComparer.OrdinalIgnoreCase);
                var protectedEngines=new Dictionary<string,double>(StringComparer.OrdinalIgnoreCase);
                var items=new List<(int Pid,string Engine,double Value)>();
                int validCount = 0;
                for(int i=0;i<count;i++) {
                    var item=Marshal.PtrToStructure<CounterItem>(IntPtr.Add(buffer,i*Marshal.SizeOf<CounterItem>()));
                    var parsed=TryParseCounterItem(item.Value.Status,item.Value.Value,Marshal.PtrToStringUni(item.Name),out var pid,out var engine);
                    if(parsed==CounterParseOutcome.FatalInvalid) return new(false,null,null);
                    if(parsed==CounterParseOutcome.SkipTransient) continue;
                    validCount++;
                    if(item.Value.Value>0) items.Add((pid,engine,item.Value.Value));
                }
                if(validCount==0) return new(false,null,null);
                var servicePid=GpuProcessSnapshot.ServicePid();
                var agentServicePid=GpuProcessSnapshot.AgentServicePid();
                var audioTseExe=ProcessTseSidecarRuntime.ResolveExecutablePath();
                var identities=GpuProcessSnapshot.Read(items.Select(i=>i.Pid),servicePid,agentServicePid);
                // SCM must still report the same service instances after snapshot.
                if(servicePid!=GpuProcessSnapshot.ServicePid()) servicePid=0;
                if(agentServicePid!=GpuProcessSnapshot.AgentServicePid()) agentServicePid=0;
                var processes=new Dictionary<int,GpuProcessKind>();
                static void AddValue(Dictionary<string,double> target,string engine,double value)=>target[engine]=Math.Min(100,target.GetValueOrDefault(engine)+value);
                foreach(var item in items) {
                    if(!processes.TryGetValue(item.Pid,out var kind))
                        processes[item.Pid]=kind=GpuProcessClassifier.Classify(item.Pid,servicePid,Environment.ProcessPath,executable,runner,identities,windowStart,agentServicePid,Environment.ProcessPath,audioTseExe,Path.Combine(AppContext.BaseDirectory,"native","lfag-native.exe"));
                    AddValue(kind==GpuProcessKind.Managed?own:kind==GpuProcessKind.External?external:unidentified,item.Engine,item.Value);
                    if(kind!=GpuProcessKind.Managed) AddValue(protectedEngines,item.Engine,item.Value);
                }
                // Retain the conservative v1 external field for older gateways during an update.
                var protectedPercent=protectedEngines.Values.DefaultIfEmpty(0).Max();
                return new(true,protectedPercent,own.Values.DefaultIfEmpty(0).Max(),ObservationWindowMilliseconds:window,
                    UnidentifiedPercent:unidentified.Values.DefaultIfEmpty(0).Max(),ProtectedPercent:protectedPercent,
                    ConfirmedExternalPercent:external.Values.DefaultIfEmpty(0).Max());
            } finally { Marshal.FreeHGlobal(buffer); }
        } catch(Exception e) when(e is DllNotFoundException or EntryPointNotFoundException or InvalidOperationException or ArgumentException or RegexMatchTimeoutException) { Dispose(); return new(false,null,null); }
    }
    public void Dispose() { if(query!=IntPtr.Zero) Close(query); query=counter=IntPtr.Zero; primed=false; }
}
