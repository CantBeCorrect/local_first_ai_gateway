using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Text.RegularExpressions;

// WDDM English-language PDH counters. Separate engine utilization is never
// summed across physical engines. No process names/command lines leave Windows.
internal sealed class GpuEngineSampler : IDisposable
{
    private IntPtr query, counter, memCounter;
    private bool primed;
    private long lastCollect;
    private long lastCollectFileTime;
    private DateTime cachedConfigWriteUtc;
    private string? cachedExecutable;

    internal sealed record StackMemoryBreakdown(long LlmRamBytes, long LlmVramBytes, long AudioRamBytes, long AudioVramBytes, long AgentRamBytes, long AgentVramBytes);
    internal sealed record Attribution(bool Reliable, double? ExternalPercent, double? ManagedOllamaPercent,long? VramTotalBytes=null,long? VramUsedBytes=null,int CollectionMilliseconds=0,int ObservationWindowMilliseconds=0,double? UnidentifiedPercent=null,double? ProtectedPercent=null,int AttributionVersion=2,double? ConfirmedExternalPercent=null,int? GpuPowerMilliwatts=null,long? RamTotalBytes=null,long? RamUsedBytes=null,StackMemoryBreakdown? MemoryBreakdown=null);
    [StructLayout(LayoutKind.Sequential)] private struct CounterValue { public uint Status; public double Value; }
    [StructLayout(LayoutKind.Sequential)] private struct CounterItem { public IntPtr Name; public CounterValue Value; }
    [DllImport("pdh.dll", CharSet=CharSet.Unicode, ExactSpelling=true, EntryPoint="PdhOpenQueryW")] private static extern uint Open(string? source, IntPtr user, out IntPtr query);
    [DllImport("pdh.dll", CharSet=CharSet.Unicode, ExactSpelling=true, EntryPoint="PdhAddEnglishCounterW")] private static extern uint Add(IntPtr query,string path,IntPtr user,out IntPtr counter);
    [DllImport("pdh.dll", EntryPoint="PdhCollectQueryData")] private static extern uint Collect(IntPtr query);
    [DllImport("pdh.dll", EntryPoint="PdhGetFormattedCounterArrayW")] private static extern uint ArrayValues(IntPtr counter,uint format,ref uint bytes,out uint count,IntPtr buffer);
    [DllImport("pdh.dll", EntryPoint="PdhCloseQuery")] private static extern uint Close(IntPtr query);
    private static readonly Regex Instance=new(@"^pid_(\d+)_(luid_.*_engtype_.*)$",RegexOptions.IgnoreCase|RegexOptions.CultureInvariant,TimeSpan.FromMilliseconds(50));
    private static readonly Regex MemInstance=new(@"^pid_(\d+)_luid_",RegexOptions.IgnoreCase|RegexOptions.CultureInvariant,TimeSpan.FromMilliseconds(50));

    // PDH per-instance status codes emitted when a process spawns or exits between Collect and Format.
    private const uint PdhCstatusValidData = 0x00000000;
    private const uint PdhCstatusNewData = 0x00000001;
    private const uint PdhCstatusNoObject = 0x800007D0;
    private const uint PdhCstatusNoInstance = 0x800007D1;
    private const uint PdhCstatusItemNotValidated = 0x800007D3;
    private const uint PdhRetry = 0x800007D4;
    private const uint PdhNoData = 0x800007D5;
    private const uint PdhCalcNegativeDenominator = 0x800007D6;
    private const uint PdhCalcNegativeTimebase = 0x800007D7;
    private const uint PdhCalcNegativeValue = 0x800007D8;
    private const uint PdhCstatusInvalidDataCode = 0xC0000BBA;
    private const uint PdhInvalidData = 0xC0000BC6;

    internal string? LastFailureReason { get; private set; }

    internal enum CounterParseOutcome { Valid, SkipTransient, FatalInvalid }

    internal static CounterParseOutcome TryParseCounterItem(uint status, double value, string? instanceName, out int pid, out string engine)
    {
        pid = 0;
        engine = "";
        if (status is PdhCstatusNoInstance or PdhCstatusNoObject or PdhInvalidData or PdhCstatusInvalidDataCode
            or PdhCstatusItemNotValidated or PdhRetry or PdhNoData
            or PdhCalcNegativeDenominator or PdhCalcNegativeTimebase or PdhCalcNegativeValue)
            return CounterParseOutcome.SkipTransient;
        if (status is not (PdhCstatusValidData or PdhCstatusNewData) || !double.IsFinite(value) || value < 0)
            return CounterParseOutcome.FatalInvalid;
        var match = Instance.Match(instanceName ?? "");
        if (!match.Success || !int.TryParse(match.Groups[1].Value, out pid))
            return CounterParseOutcome.FatalInvalid;
        engine = match.Groups[2].Value;
        return CounterParseOutcome.Valid;
    }

    internal static bool TryParseMemoryCounterItem(uint status, double value, string? instanceName, out int pid, out long bytes)
    {
        pid = 0;
        bytes = 0;
        // WDDM occasionally emits unsigned 64-bit underflow values (~1.84e19) when a process frees VRAM mid-sample.
        if (status is not (PdhCstatusValidData or PdhCstatusNewData) || !double.IsFinite(value) || value <= 0 || value > 1_000_000_000_000d)
            return false;
        var match = MemInstance.Match(instanceName ?? "");
        if (!match.Success || !int.TryParse(match.Groups[1].Value, out pid) || pid <= 0)
            return false;
        bytes = (long)value;
        return true;
    }

    internal static StackMemoryBreakdown AggregateStackMemory(
        IReadOnlyDictionary<int, (string? Image, long RamBytes)> treeProcesses,
        IReadOnlyDictionary<int, long> pidVramBytes,
        int servicePid, int agentServicePid,
        string? supervisorImage, string? ollamaImage, string? runnerImage, string? nativeImage, string? audioTseImage)
    {
        static bool Same(string? a, string? b) => a is not null && b is not null && string.Equals(a, b, StringComparison.OrdinalIgnoreCase);
        long llmRam = 0, llmVram = 0, audioRam = 0, audioVram = 0, agentRam = 0, agentVram = 0;
        foreach (var (pid, (image, ram)) in treeProcesses)
        {
            long safeRam = Math.Max(0, ram);
            long safeVram = Math.Max(0, pidVramBytes.GetValueOrDefault(pid));
            if (Same(image, nativeImage) || Same(image, ollamaImage) || Same(image, runnerImage))
            {
                llmRam += safeRam;
                llmVram += safeVram;
            }
            else if (Same(image, audioTseImage))
            {
                audioRam += safeRam;
                audioVram += safeVram;
            }
            else if ((pid == servicePid || pid == agentServicePid) && Same(image, supervisorImage))
            {
                agentRam += safeRam;
                agentVram += safeVram;
            }
        }
        return new(llmRam, llmVram, audioRam, audioVram, agentRam, agentVram);
    }

    private Dictionary<int, long> SamplePerProcessVram()
    {
        var result = new Dictionary<int, long>();
        if (memCounter == IntPtr.Zero) return result;
        const uint moreData = 0x800007D2, formatDouble = 0x00000200;
        uint bytes = 0;
        uint probeRc = ArrayValues(memCounter, formatDouble, ref bytes, out _, IntPtr.Zero);
        if (probeRc != moreData || bytes == 0 || bytes > 16 * 1024 * 1024) return result;
        IntPtr buffer = IntPtr.Zero;
        uint count = 0;
        try
        {
            uint readRc = moreData;
            for (int attempt = 0; attempt < 3; attempt++)
            {
                if (bytes == 0 || bytes > 16 * 1024 * 1024) return result;
                uint allocBytes = (uint)Math.Min(16 * 1024 * 1024, (long)bytes + 4096);
                buffer = Marshal.AllocHGlobal((int)allocBytes);
                bytes = allocBytes;
                readRc = ArrayValues(memCounter, formatDouble, ref bytes, out count, buffer);
                if (readRc == 0)
                {
                    if (count == 0 || count > 100000 || (ulong)count * (uint)Marshal.SizeOf<CounterItem>() > allocBytes)
                        return result;
                    break;
                }
                Marshal.FreeHGlobal(buffer);
                buffer = IntPtr.Zero;
                if (readRc != moreData) return result;
            }
            if (readRc != 0 || buffer == IntPtr.Zero) return result;
            for (int i = 0; i < count; i++)
            {
                var item = Marshal.PtrToStructure<CounterItem>(IntPtr.Add(buffer, i * Marshal.SizeOf<CounterItem>()));
                var name = Marshal.PtrToStringUni(item.Name);
                if (TryParseMemoryCounterItem(item.Value.Status, item.Value.Value, name, out var pid, out var vram))
                    result[pid] = result.GetValueOrDefault(pid) + vram;
            }
        }
        catch { }
        finally { if (buffer != IntPtr.Zero) Marshal.FreeHGlobal(buffer); }
        return result;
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
        LastFailureReason=null;
        Attribution Fail(string reason) { LastFailureReason=reason; return new(false,null,null); }
        if(!OperatingSystem.IsWindows()) return Fail("not_windows");
        try {
            if(query==IntPtr.Zero) {
                uint openRc=Open(null,IntPtr.Zero,out query);
                if(openRc!=0) { Dispose(); return Fail($"pdh_open_0x{openRc:X8}"); }
                uint addRc=Add(query,@"\GPU Engine(*)\Utilization Percentage",IntPtr.Zero,out counter);
                if(addRc!=0) { Dispose(); return Fail($"pdh_add_0x{addRc:X8}"); }
                if(Add(query,@"\GPU Process Memory(*)\Dedicated Usage",IntPtr.Zero,out memCounter)!=0) memCounter=IntPtr.Zero;
            }
            uint collectRc=Collect(query);
            if(collectRc!=0) { Dispose(); return Fail($"pdh_collect_0x{collectRc:X8}"); }
            var now=Stopwatch.GetTimestamp();
            var window=primed?(int)Math.Min(15001,Stopwatch.GetElapsedTime(lastCollect,now).TotalMilliseconds):0;
            var windowStart=lastCollectFileTime;
            lastCollectFileTime=DateTime.UtcNow.ToFileTimeUtc();
            lastCollect=now;
            if(!primed) { primed=true; return Fail("priming"); }
            if(window>15000) return Fail($"window_too_large_{window}ms");
            uint bytes=0;
            const uint moreData=0x800007D2, formatDouble=0x00000200;
            uint probeRc=ArrayValues(counter,formatDouble,ref bytes,out _,IntPtr.Zero);
            if(probeRc!=moreData || bytes==0 || bytes>16*1024*1024) return Fail($"pdh_probe_0x{probeRc:X8}_bytes_{bytes}");
            IntPtr buffer=IntPtr.Zero;
            uint count=0;
            try {
                // Retry up to 3 times if new GPU engine instances (e.g., freshly spawned llama-server.exe)
                // expand the PDH buffer between the size probe and the formatted array read.
                uint readRc=moreData;
                for(int attempt=0;attempt<3;attempt++) {
                    if(bytes==0 || bytes>16*1024*1024) return Fail($"pdh_size_invalid_{bytes}");
                    // Add small headroom so a few newly created GPU engine instances fit on the first read.
                    uint allocBytes=(uint)Math.Min(16*1024*1024,(long)bytes+4096);
                    buffer=Marshal.AllocHGlobal((int)allocBytes);
                    bytes=allocBytes;
                    readRc=ArrayValues(counter,formatDouble,ref bytes,out count,buffer);
                    if(readRc==0) {
                        if(count==0 || count>100000 || (ulong)count*(uint)Marshal.SizeOf<CounterItem>()>allocBytes)
                            return Fail($"pdh_count_invalid_{count}_alloc_{allocBytes}");
                        break;
                    }
                    Marshal.FreeHGlobal(buffer);
                    buffer=IntPtr.Zero;
                    if(readRc!=moreData) return Fail($"pdh_read_0x{readRc:X8}");
                }
                if(readRc!=0 || buffer==IntPtr.Zero) return Fail($"pdh_read_exhausted_0x{readRc:X8}");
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
                    var name=Marshal.PtrToStringUni(item.Name);
                    var parsed=TryParseCounterItem(item.Value.Status,item.Value.Value,name,out var pid,out var engine);
                    if(parsed==CounterParseOutcome.FatalInvalid) return Fail($"pdh_item_fatal_0x{item.Value.Status:X8}_val_{item.Value.Value}");
                    if(parsed==CounterParseOutcome.SkipTransient) continue;
                    validCount++;
                    if(item.Value.Value>0) items.Add((pid,engine,item.Value.Value));
                }
                if(validCount==0) return Fail($"pdh_zero_valid_of_{count}");
                var servicePid=GpuProcessSnapshot.ServicePid();
                var agentServicePid=GpuProcessSnapshot.AgentServicePid();
                var audioTseExe=ProcessTseSidecarRuntime.ResolveExecutablePath();
                var identities=GpuProcessSnapshot.Read(items.Select(i=>i.Pid),servicePid,agentServicePid);
                // SCM must still report the same service instances after snapshot.
                if(servicePid!=GpuProcessSnapshot.ServicePid()) servicePid=0;
                if(agentServicePid!=GpuProcessSnapshot.AgentServicePid()) agentServicePid=0;
                var processes=new Dictionary<int,GpuProcessKind>();
                static void AddValue(Dictionary<string,double> target,string engine,double value)=>target[engine]=Math.Min(100,target.GetValueOrDefault(engine)+value);
                var nativeExe=Path.Combine(AppContext.BaseDirectory,"native","lfag-native.exe");
                foreach(var item in items) {
                    if(!processes.TryGetValue(item.Pid,out var kind))
                        processes[item.Pid]=kind=GpuProcessClassifier.Classify(item.Pid,servicePid,Environment.ProcessPath,executable,runner,identities,windowStart,agentServicePid,Environment.ProcessPath,audioTseExe,nativeExe);
                    AddValue(kind==GpuProcessKind.Managed?own:kind==GpuProcessKind.External?external:unidentified,item.Engine,item.Value);
                    if(kind!=GpuProcessKind.Managed) AddValue(protectedEngines,item.Engine,item.Value);
                }
                StackMemoryBreakdown? breakdown=null;
                try {
                    var treeProcesses=GpuProcessSnapshot.ReadServiceTrees(servicePid,agentServicePid);
                    if(treeProcesses.Count>0) {
                        var pidVram=SamplePerProcessVram();
                        breakdown=AggregateStackMemory(treeProcesses,pidVram,servicePid,agentServicePid,Environment.ProcessPath,executable,runner,nativeExe,audioTseExe);
                    }
                } catch { }
                // Retain the conservative v1 external field for older gateways during an update.
                var protectedPercent=protectedEngines.Values.DefaultIfEmpty(0).Max();
                return new(true,protectedPercent,own.Values.DefaultIfEmpty(0).Max(),ObservationWindowMilliseconds:window,
                    UnidentifiedPercent:unidentified.Values.DefaultIfEmpty(0).Max(),ProtectedPercent:protectedPercent,
                    ConfirmedExternalPercent:external.Values.DefaultIfEmpty(0).Max(),MemoryBreakdown:breakdown);
            } finally { if(buffer!=IntPtr.Zero) Marshal.FreeHGlobal(buffer); }
        } catch(Exception e) when(e is DllNotFoundException or EntryPointNotFoundException or InvalidOperationException or ArgumentException or RegexMatchTimeoutException) { Dispose(); return Fail($"pdh_exception_{e.GetType().Name}"); }
    }
    public void Dispose() { if(query!=IntPtr.Zero) Close(query); query=counter=memCounter=IntPtr.Zero; primed=false; }
}
