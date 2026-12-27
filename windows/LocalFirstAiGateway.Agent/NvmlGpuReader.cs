using System.Runtime.InteropServices;
using System.Text;

// Direct in-process NVML reader loaded strictly from trusted system/driver locations.
// Avoids spawning nvidia-smi.exe every 2 seconds (which causes GPU wakeups and gaming micro-stutters).
internal sealed unsafe class NvmlGpuReader : IDisposable
{
    private const int NvmlSuccess = 0;
    private const uint NvmlTemperatureGpu = 0;
    private const int MaxGpus = 8;

    [StructLayout(LayoutKind.Sequential)]
    internal struct NvmlMemory
    {
        public ulong Total;
        public ulong Free;
        public ulong Used;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct NvmlUtilization
    {
        public uint Gpu;
        public uint Memory;
    }

    private IntPtr library;
    private bool initialized;
    private bool unavailable;
    private delegate* unmanaged[Cdecl]<int> initV2;
    private delegate* unmanaged[Cdecl]<int> shutdown;
    private delegate* unmanaged[Cdecl]<uint*, int> getCountV2;
    private delegate* unmanaged[Cdecl]<uint, IntPtr*, int> getHandleByIndexV2;
    private delegate* unmanaged[Cdecl]<IntPtr, byte*, uint, int> getName;
    private delegate* unmanaged[Cdecl]<IntPtr, NvmlMemory*, int> getMemoryInfo;
    private delegate* unmanaged[Cdecl]<IntPtr, uint, uint*, int> getTemperature;
    private delegate* unmanaged[Cdecl]<IntPtr, NvmlUtilization*, int> getUtilization;
    private delegate* unmanaged[Cdecl]<IntPtr, uint*, int> getPowerUsage;

    public bool IsAvailable => !unavailable && (initialized || TryInitialize());

    public bool TryQuery(out HardwareReporter.Gpu[] gpus)
    {
        gpus = [];
        if (!OperatingSystem.IsWindows() || !IsAvailable) return false;
        try
        {
            uint count = 0;
            if (getCountV2(&count) != NvmlSuccess)
            {
                Reset();
                return false;
            }
            var limit = (uint)Math.Min(count, (uint)MaxGpus);
            var list = new List<HardwareReporter.Gpu>((int)limit);
            var nameBuffer = stackalloc byte[128];
            for (uint i = 0; i < limit; i++)
            {
                IntPtr handle = IntPtr.Zero;
                if (getHandleByIndexV2(i, &handle) != NvmlSuccess || handle == IntPtr.Zero) continue;
                string name = "NVIDIA GPU";
                if (getName(handle, nameBuffer, 128) == NvmlSuccess)
                {
                    var decoded = DecodeNullTerminatedAsciiOrUtf8(nameBuffer, 128);
                    if (decoded is { Length: > 0 and <= 128 } && !decoded.Any(char.IsControl)) name = decoded;
                }
                long? vramTotal = null, vramUsed = null;
                NvmlMemory mem = default;
                if (getMemoryInfo(handle, &mem) == NvmlSuccess &&
                    mem.Total > 0 && mem.Total <= long.MaxValue && mem.Used <= mem.Total)
                {
                    vramTotal = (long)mem.Total;
                    vramUsed = (long)mem.Used;
                }
                int? temp = null;
                uint rawTemp = 0;
                if (getTemperature != null && getTemperature(handle, NvmlTemperatureGpu, &rawTemp) == NvmlSuccess && rawTemp <= 150)
                    temp = (int)rawTemp;
                int? util = null;
                NvmlUtilization rawUtil = default;
                if (getUtilization != null && getUtilization(handle, &rawUtil) == NvmlSuccess && rawUtil.Gpu <= 100)
                    util = (int)rawUtil.Gpu;
                int? powerMw = null;
                uint rawPowerMw = 0;
                if (getPowerUsage != null && getPowerUsage(handle, &rawPowerMw) == NvmlSuccess && rawPowerMw <= 2_000_000)
                    powerMw = (int)rawPowerMw;
                list.Add(new(name, vramTotal, vramUsed, temp, util, powerMw));
            }
            gpus = list.ToArray();
            return true;
        }
        catch
        {
            Reset();
            return false;
        }
    }

    internal static string DecodeNullTerminatedAsciiOrUtf8(byte* buffer, int maxLength)
    {
        int len = 0;
        while (len < maxLength && buffer[len] != 0) len++;
        return len == 0 ? "" : Encoding.UTF8.GetString(buffer, len).Trim();
    }

    private bool TryInitialize()
    {
        if (initialized) return true;
        if (unavailable || !OperatingSystem.IsWindows()) return false;
        var candidates = new[]
        {
            Path.Combine(Environment.SystemDirectory, "nvml.dll"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "NVIDIA Corporation", "NVSMI", "nvml.dll"),
        };
        var path = candidates.FirstOrDefault(File.Exists);
        if (path is null || !NativeLibrary.TryLoad(path, out library))
        {
            unavailable = true;
            return false;
        }
        if (!NativeLibrary.TryGetExport(library, "nvmlInit_v2", out var pInit) ||
            !NativeLibrary.TryGetExport(library, "nvmlShutdown", out var pShutdown) ||
            !NativeLibrary.TryGetExport(library, "nvmlDeviceGetCount_v2", out var pCount) ||
            !NativeLibrary.TryGetExport(library, "nvmlDeviceGetHandleByIndex_v2", out var pHandle) ||
            !NativeLibrary.TryGetExport(library, "nvmlDeviceGetName", out var pName) ||
            !NativeLibrary.TryGetExport(library, "nvmlDeviceGetMemoryInfo", out var pMem))
        {
            NativeLibrary.Free(library);
            library = IntPtr.Zero;
            unavailable = true;
            return false;
        }
        NativeLibrary.TryGetExport(library, "nvmlDeviceGetTemperature", out var pTemp);
        NativeLibrary.TryGetExport(library, "nvmlDeviceGetUtilizationRates", out var pUtil);
        NativeLibrary.TryGetExport(library, "nvmlDeviceGetPowerUsage", out var pPower);

        initV2 = (delegate* unmanaged[Cdecl]<int>)pInit;
        shutdown = (delegate* unmanaged[Cdecl]<int>)pShutdown;
        getCountV2 = (delegate* unmanaged[Cdecl]<uint*, int>)pCount;
        getHandleByIndexV2 = (delegate* unmanaged[Cdecl]<uint, IntPtr*, int>)pHandle;
        getName = (delegate* unmanaged[Cdecl]<IntPtr, byte*, uint, int>)pName;
        getMemoryInfo = (delegate* unmanaged[Cdecl]<IntPtr, NvmlMemory*, int>)pMem;
        getTemperature = pTemp != IntPtr.Zero ? (delegate* unmanaged[Cdecl]<IntPtr, uint, uint*, int>)pTemp : null;
        getUtilization = pUtil != IntPtr.Zero ? (delegate* unmanaged[Cdecl]<IntPtr, NvmlUtilization*, int>)pUtil : null;
        getPowerUsage = pPower != IntPtr.Zero ? (delegate* unmanaged[Cdecl]<IntPtr, uint*, int>)pPower : null;

        if (initV2() != NvmlSuccess)
        {
            NativeLibrary.Free(library);
            library = IntPtr.Zero;
            return false;
        }
        initialized = true;
        return true;
    }

    private void Reset()
    {
        if (initialized && shutdown != null)
        {
            try { shutdown(); } catch { }
        }
        initialized = false;
        if (library != IntPtr.Zero)
        {
            try { NativeLibrary.Free(library); } catch { }
            library = IntPtr.Zero;
        }
    }

    public void Dispose() => Reset();
}
