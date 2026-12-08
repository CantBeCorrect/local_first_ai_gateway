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
    internal sealed record Attribution(bool Reliable, double? ExternalPercent, double? ManagedOllamaPercent,long? VramTotalBytes=null,long? VramUsedBytes=null,int CollectionMilliseconds=0,int ObservationWindowMilliseconds=0);
    [StructLayout(LayoutKind.Sequential)] private struct CounterValue { public uint Status; public double Value; }
    [StructLayout(LayoutKind.Sequential)] private struct CounterItem { public IntPtr Name; public CounterValue Value; }
    [DllImport("pdh.dll", CharSet=CharSet.Unicode, ExactSpelling=true, EntryPoint="PdhOpenQueryW")] private static extern uint Open(string? source, IntPtr user, out IntPtr query);
    [DllImport("pdh.dll", CharSet=CharSet.Unicode, ExactSpelling=true, EntryPoint="PdhAddEnglishCounterW")] private static extern uint Add(IntPtr query,string path,IntPtr user,out IntPtr counter);
    [DllImport("pdh.dll", EntryPoint="PdhCollectQueryData")] private static extern uint Collect(IntPtr query);
    [DllImport("pdh.dll", EntryPoint="PdhGetFormattedCounterArrayW")] private static extern uint ArrayValues(IntPtr counter,uint format,ref uint bytes,out uint count,IntPtr buffer);
    [DllImport("pdh.dll", EntryPoint="PdhCloseQuery")] private static extern uint Close(IntPtr query);
    private static readonly Regex Instance=new(@"^pid_(\d+)_(luid_.*_engtype_.*)$",RegexOptions.IgnoreCase|RegexOptions.CultureInvariant,TimeSpan.FromMilliseconds(50));
    private static string? ManagedExecutable() {
        try {
            var config=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),"LocalFirstAiGatewayOllama","ollama.json");
            using var doc=JsonDocument.Parse(File.ReadAllText(config));
            var path=doc.RootElement.GetProperty("ollamaExecutable").GetString();
            return path is not null && Path.IsPathFullyQualified(path)?Path.GetFullPath(path):null;
        } catch { return null; }
    }
    private static bool Managed(int pid,string? executable) {
        if(executable is null || pid<=0) return false;
        try { using var p=Process.GetProcessById(pid); return string.Equals(p.MainModule?.FileName,executable,StringComparison.OrdinalIgnoreCase); }
        catch { return false; } // inaccessible/unidentified workload is external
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
                var own=new Dictionary<string,double>(StringComparer.OrdinalIgnoreCase);
                var external=new Dictionary<string,double>(StringComparer.OrdinalIgnoreCase);
                var processes=new Dictionary<int,bool>();
                for(int i=0;i<count;i++) {
                    var item=Marshal.PtrToStructure<CounterItem>(IntPtr.Add(buffer,i*Marshal.SizeOf<CounterItem>()));
                    if(item.Value.Status is not (0 or 1) || !double.IsFinite(item.Value.Value) || item.Value.Value<0) return new(false,null,null);
                    var match=Instance.Match(Marshal.PtrToStringUni(item.Name)??"");
                    if(!match.Success || !int.TryParse(match.Groups[1].Value,out var pid)) return new(false,null,null);
                    if(item.Value.Value==0) continue;
                    if(!processes.TryGetValue(pid,out bool managed)) processes[pid]=managed=Managed(pid,executable);
                    var engine=match.Groups[2].Value; var target=managed?own:external;
                    target[engine]=Math.Min(100,target.GetValueOrDefault(engine)+item.Value.Value);
                }
                return new(true,external.Values.DefaultIfEmpty(0).Max(),own.Values.DefaultIfEmpty(0).Max(),ObservationWindowMilliseconds:window);
            } finally { Marshal.FreeHGlobal(buffer); }
        } catch(Exception e) when(e is DllNotFoundException or EntryPointNotFoundException or InvalidOperationException or ArgumentException or RegexMatchTimeoutException) { Dispose(); return new(false,null,null); }
    }
    public void Dispose() { if(query!=IntPtr.Zero) Close(query); query=counter=IntPtr.Zero; primed=false; }
}
