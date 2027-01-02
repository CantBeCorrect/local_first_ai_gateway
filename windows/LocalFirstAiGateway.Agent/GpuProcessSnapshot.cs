using System.Runtime.InteropServices;
using System.Text;

// Read-only OS queries; no WMI dependency, debug privilege, process injection or
// trust in process names. QueryFullProcessImageName needs only limited access.
internal static class GpuProcessSnapshot {
    [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]
    private struct Entry {
        public uint Size,Usage,Pid; public UIntPtr Heap; public uint Module,Threads,Parent; public int Priority; public uint Flags;
        [MarshalAs(UnmanagedType.ByValTStr,SizeConst=260)] public string Name;
    }
    [StructLayout(LayoutKind.Sequential)] private struct Status { public uint Type,State,Accepted,Win32Exit,ServiceExit,Checkpoint,WaitHint,Pid,Flags; }
    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessMemoryCountersEx {
        public uint Cb;
        public uint PageFaultCount;
        public UIntPtr PeakWorkingSetSize;
        public UIntPtr WorkingSetSize;
        public UIntPtr QuotaPeakPagedPoolUsage;
        public UIntPtr QuotaPagedPoolUsage;
        public UIntPtr QuotaPeakNonPagedPoolUsage;
        public UIntPtr QuotaNonPagedPoolUsage;
        public UIntPtr PagefileUsage;
        public UIntPtr PeakPagefileUsage;
        public UIntPtr PrivateUsage;
    }
    [DllImport("kernel32.dll",SetLastError=true)] private static extern IntPtr CreateToolhelp32Snapshot(uint flags,uint pid);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true,EntryPoint="Process32FirstW")] [return:MarshalAs(UnmanagedType.Bool)] private static extern bool First(IntPtr snapshot,ref Entry entry);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true,EntryPoint="Process32NextW")] [return:MarshalAs(UnmanagedType.Bool)] private static extern bool Next(IntPtr snapshot,ref Entry entry);
    [DllImport("kernel32.dll",SetLastError=true)] private static extern IntPtr OpenProcess(uint access,[MarshalAs(UnmanagedType.Bool)]bool inherit,uint pid);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true,EntryPoint="QueryFullProcessImageNameW")] [return:MarshalAs(UnmanagedType.Bool)] private static extern bool Image(IntPtr process,uint flags,StringBuilder path,ref uint length);
    [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] private static extern bool GetProcessTimes(IntPtr process,out long creation,out long exit,out long kernel,out long user);
    [DllImport("kernel32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] private static extern bool K32GetProcessMemoryInfo(IntPtr process,out ProcessMemoryCountersEx counters,uint cb);
    [DllImport("kernel32.dll")] [return:MarshalAs(UnmanagedType.Bool)] private static extern bool CloseHandle(IntPtr handle);
    [DllImport("advapi32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true,EntryPoint="OpenSCManagerW")] private static extern IntPtr OpenManager(string? machine,string? database,uint access);
    [DllImport("advapi32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true,EntryPoint="OpenServiceW")] private static extern IntPtr OpenService(IntPtr manager,string name,uint access);
    [DllImport("advapi32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] private static extern bool QueryServiceStatusEx(IntPtr service,int level,out Status status,uint size,out uint needed);
    [DllImport("advapi32.dll")] [return:MarshalAs(UnmanagedType.Bool)] private static extern bool CloseServiceHandle(IntPtr handle);
    internal static int ServicePid() => ServicePid("LocalFirstAiGatewayOllama");
    internal static int AgentServicePid() => ServicePid("LocalFirstAiGatewayAgent");
    internal static int ServicePid(string serviceName) {
        var manager=OpenManager(null,null,1); if(manager==IntPtr.Zero) return 0;
        try { var service=OpenService(manager,serviceName,4); if(service==IntPtr.Zero) return 0;
            try { return QueryServiceStatusEx(service,0,out var status,(uint)Marshal.SizeOf<Status>(),out _) && status.State==4 && status.Pid<=int.MaxValue?(int)status.Pid:0; }
            finally { CloseServiceHandle(service); }
        } finally { CloseServiceHandle(manager); }
    }
    internal static Dictionary<int,GpuProcessIdentity> Read(IEnumerable<int> gpuPids,int servicePid,int agentServicePid=0) {
        var parents=new Dictionary<int,int>(); var snapshot=CreateToolhelp32Snapshot(2,0);
        if(snapshot==new IntPtr(-1)) return [];
        try {
            var entry=new Entry {Size=(uint)Marshal.SizeOf<Entry>(),Name=""};
            if(First(snapshot,ref entry)) do { if(entry.Pid<=int.MaxValue && entry.Parent<=int.MaxValue) parents[(int)entry.Pid]=(int)entry.Parent; } while(Next(snapshot,ref entry));
        } finally { CloseHandle(snapshot); }
        var result=new Dictionary<int,GpuProcessIdentity>();
        foreach(var start in gpuPids.Append(servicePid).Append(agentServicePid).Distinct()) {
            int pid=start;
            for(int depth=0;depth<9 && pid>0 && !result.ContainsKey(pid) && parents.TryGetValue(pid,out var parent);depth++) {
                string? path=null; long? born=null;
                var process=OpenProcess(0x1000,false,(uint)pid);
                if(process!=IntPtr.Zero) try {
                    var buffer=new StringBuilder(32768); uint length=(uint)buffer.Capacity;
                    if(GetProcessTimes(process,out long created,out _,out _,out _) && created>0 && Image(process,0,buffer,ref length)) { born=created; path=buffer.ToString(); }
                } finally { CloseHandle(process); }
                result[pid]=new(pid,parent,path,born); pid=parent;
            }
        }
        return result;
    }

    // Enumerates the two managed service trees (LocalFirstAiGatewayOllama and LocalFirstAiGatewayAgent)
    // and reads each process's verified image path and physical working-set RAM. No external process
    // names or unrelated PIDs are inspected.
    internal static Dictionary<int,(string? Image,long RamBytes)> ReadServiceTrees(int servicePid,int agentServicePid) {
        var result=new Dictionary<int,(string? Image,long RamBytes)>();
        if(servicePid<=0 && agentServicePid<=0) return result;
        var children=new Dictionary<int,List<int>>();
        var snapshot=CreateToolhelp32Snapshot(2,0);
        if(snapshot==new IntPtr(-1)) return result;
        try {
            var entry=new Entry {Size=(uint)Marshal.SizeOf<Entry>(),Name=""};
            if(First(snapshot,ref entry)) do {
                if(entry.Pid<=int.MaxValue && entry.Parent<=int.MaxValue && entry.Pid!=entry.Parent) {
                    int pid=(int)entry.Pid, parent=(int)entry.Parent;
                    if(!children.TryGetValue(parent,out var list)) children[parent]=list=[];
                    list.Add(pid);
                }
            } while(Next(snapshot,ref entry));
        } finally { CloseHandle(snapshot); }
        var queue=new Queue<(int Pid,int Depth)>();
        var visited=new HashSet<int>();
        if(servicePid>0 && visited.Add(servicePid)) queue.Enqueue((servicePid,0));
        if(agentServicePid>0 && visited.Add(agentServicePid)) queue.Enqueue((agentServicePid,0));
        while(queue.Count>0 && visited.Count<128) {
            var (pid,depth)=queue.Dequeue();
            string? path=null; long ram=0;
            var process=OpenProcess(0x1000,false,(uint)pid);
            if(process!=IntPtr.Zero) try {
                var buffer=new StringBuilder(32768); uint length=(uint)buffer.Capacity;
                if(Image(process,0,buffer,ref length)) path=buffer.ToString();
                var counters=new ProcessMemoryCountersEx {Cb=(uint)Marshal.SizeOf<ProcessMemoryCountersEx>()};
                if(K32GetProcessMemoryInfo(process,out counters,counters.Cb)) {
                    ulong ws=counters.WorkingSetSize.ToUInt64();
                    if(ws<=(ulong)long.MaxValue) ram=(long)ws;
                }
            } finally { CloseHandle(process); }
            result[pid]=(path,ram);
            if(depth<8 && children.TryGetValue(pid,out var kids)) {
                foreach(var kid in kids) if(visited.Add(kid)) queue.Enqueue((kid,depth+1));
            }
        }
        return result;
    }
}
