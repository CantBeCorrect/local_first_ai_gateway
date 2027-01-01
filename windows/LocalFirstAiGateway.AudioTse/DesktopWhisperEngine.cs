using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using Whisper.net;
using Whisper.net.LibraryLoader;

namespace LocalFirstAiGateway.AudioTse;

public sealed record VulkanDeviceSelection(
    int DeviceIndex,
    string DeviceName,
    long DedicatedVramMiB,
    bool IsDiscrete);

public sealed record DesktopWhisperResult(
    string Text,
    string Backend,
    double ElapsedMs);

/// <summary>
/// Hardware-agnostic Vulkan physical device selector.
/// Enumerates physical GPU adapters via vulkan-1.dll, skips software/CPU adapters
/// (VK_PHYSICAL_DEVICE_TYPE_CPU), and selects the hardware GPU with the largest
/// dedicated VRAM (DEVICE_LOCAL memory heaps) — never matching by GPU name, vendor ID,
/// or hardcoding device 0 (critical under Windows Session 0 where iGPU is often index 0).
/// </summary>
public static class VulkanDeviceSelector
{
    private const uint VkStructureTypeApplicationInfo = 0;
    private const uint VkStructureTypeInstanceCreateInfo = 1;
    private const uint VkPhysicalDeviceTypeIntegratedGpu = 1;
    private const uint VkPhysicalDeviceTypeDiscreteGpu = 2;
    private const uint VkPhysicalDeviceTypeCpu = 4;
    private const uint VkMemoryHeapDeviceLocalBit = 0x00000001;

    [StructLayout(LayoutKind.Sequential)]
    private struct VkApplicationInfo
    {
        public uint sType;
        public IntPtr pNext;
        public IntPtr pApplicationName;
        public uint applicationVersion;
        public IntPtr pEngineName;
        public uint engineVersion;
        public uint apiVersion;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct VkInstanceCreateInfo
    {
        public uint sType;
        public IntPtr pNext;
        public uint flags;
        public IntPtr pApplicationInfo;
        public uint enabledLayerCount;
        public IntPtr ppEnabledLayerNames;
        public uint enabledExtensionCount;
        public IntPtr ppEnabledExtensionNames;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct VkMemoryType
    {
        public uint propertyFlags;
        public uint heapIndex;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct VkMemoryHeap
    {
        public ulong size;
        public uint flags;
    }

    [StructLayout(LayoutKind.Sequential)]
    private unsafe struct VkPhysicalDeviceMemoryProperties
    {
        public uint memoryTypeCount;         // offset 0 (4 bytes)
        public fixed uint memoryTypesRaw[64]; // offset 4 (32 * 8 = 256 bytes -> ends at 260)
        public uint memoryHeapCount;         // offset 260 (4 bytes -> ends at 264)
        public fixed ulong memoryHeapsRaw[32]; // offset 264 (16 * 16 = 256 bytes, 8-byte aligned)
    }

    [DllImport("vulkan-1.dll", CallingConvention = CallingConvention.StdCall)]
    private static extern int vkCreateInstance(ref VkInstanceCreateInfo pCreateInfo, IntPtr pAllocator, out IntPtr pInstance);

    [DllImport("vulkan-1.dll", CallingConvention = CallingConvention.StdCall)]
    private static extern void vkDestroyInstance(IntPtr instance, IntPtr pAllocator);

    [DllImport("vulkan-1.dll", CallingConvention = CallingConvention.StdCall)]
    private static extern int vkEnumeratePhysicalDevices(IntPtr instance, ref uint pPhysicalDeviceCount, IntPtr[]? pPhysicalDevices);

    [DllImport("vulkan-1.dll", CallingConvention = CallingConvention.StdCall)]
    private static extern void vkGetPhysicalDeviceProperties(IntPtr physicalDevice, IntPtr pProperties);

    [DllImport("vulkan-1.dll", CallingConvention = CallingConvention.StdCall)]
    private static extern void vkGetPhysicalDeviceMemoryProperties(IntPtr physicalDevice, out VkPhysicalDeviceMemoryProperties pMemoryProperties);

    public static VulkanDeviceSelection? SelectBestDevice()
    {
        if (!OperatingSystem.IsWindows()) return null;

        IntPtr instance = IntPtr.Zero;
        IntPtr propsBuf = IntPtr.Zero;
        IntPtr appInfoPtr = IntPtr.Zero;
        try
        {
            var appInfo = new VkApplicationInfo
            {
                sType = VkStructureTypeApplicationInfo,
                apiVersion = (1u << 22) // VK_API_VERSION_1_0
            };
            appInfoPtr = Marshal.AllocHGlobal(Marshal.SizeOf<VkApplicationInfo>());
            Marshal.StructureToPtr(appInfo, appInfoPtr, false);

            var createInfo = new VkInstanceCreateInfo
            {
                sType = VkStructureTypeInstanceCreateInfo,
                pApplicationInfo = appInfoPtr
            };

            if (vkCreateInstance(ref createInfo, IntPtr.Zero, out instance) != 0 || instance == IntPtr.Zero)
                return null;

            uint count = 0;
            if (vkEnumeratePhysicalDevices(instance, ref count, null) != 0 || count == 0)
                return null;

            var devices = new IntPtr[count];
            if (vkEnumeratePhysicalDevices(instance, ref count, devices) != 0 || count == 0)
                return null;

            // VkPhysicalDeviceProperties is ~824 bytes; allocate generously (2048 bytes).
            propsBuf = Marshal.AllocHGlobal(2048);

            VulkanDeviceSelection? best = null;
            int ggmlDeviceIndex = 0;

            for (int i = 0; i < count; i++)
            {
                vkGetPhysicalDeviceProperties(devices[i], propsBuf);
                // Offsets in VkPhysicalDeviceProperties (C ABI on x64):
                // 0: apiVersion (4)
                // 4: driverVersion (4)
                // 8: vendorID (4)
                // 12: deviceID (4)
                // 16: deviceType (4)
                // 20: deviceName[256] (256)
                uint deviceType = (uint)Marshal.ReadInt32(propsBuf, 16);
                string deviceName = ReadNullTerminatedUtf8(propsBuf + 20, 256);

                // ggml-vulkan skips CPU/software physical devices in its device list.
                if (deviceType == VkPhysicalDeviceTypeCpu)
                    continue;

                int currentIndex = ggmlDeviceIndex++;
                vkGetPhysicalDeviceMemoryProperties(devices[i], out var memProps);
                ulong deviceLocalBytes = SumDeviceLocalHeapBytes(memProps);
                long vramMiB = (long)(deviceLocalBytes / (1024UL * 1024UL));
                bool isDiscrete = deviceType == VkPhysicalDeviceTypeDiscreteGpu;
                bool isIntegrated = deviceType == VkPhysicalDeviceTypeIntegratedGpu;

                Console.WriteLine($"AudioTse Vulkan candidate [{currentIndex}]: {deviceName} (type={deviceType}, discrete={isDiscrete}, integrated={isIntegrated}, deviceLocalVram={vramMiB} MiB)");

                var candidate = new VulkanDeviceSelection(currentIndex, deviceName, vramMiB, isDiscrete);
                if (best is null ||
                    (candidate.IsDiscrete && !best.IsDiscrete) ||
                    (candidate.IsDiscrete == best.IsDiscrete && candidate.DedicatedVramMiB > best.DedicatedVramMiB))
                {
                    best = candidate;
                }
            }

            return best;
        }
        catch (Exception ex) when (ex is DllNotFoundException or EntryPointNotFoundException or BadImageFormatException)
        {
            return null;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"AudioTse Vulkan enumeration warning ({ex.GetType().Name}): {ex.Message}");
            return null;
        }
        finally
        {
            if (propsBuf != IntPtr.Zero) Marshal.FreeHGlobal(propsBuf);
            if (appInfoPtr != IntPtr.Zero) Marshal.FreeHGlobal(appInfoPtr);
            if (instance != IntPtr.Zero)
            {
                try { vkDestroyInstance(instance, IntPtr.Zero); } catch { }
            }
        }
    }

    private static unsafe ulong SumDeviceLocalHeapBytes(VkPhysicalDeviceMemoryProperties props)
    {
        ulong total = 0;
        uint heapCount = Math.Min(props.memoryHeapCount, 16u);
        for (int h = 0; h < heapCount; h++)
        {
            ulong size = props.memoryHeapsRaw[h * 2];
            uint flags = (uint)(props.memoryHeapsRaw[h * 2 + 1] & 0xFFFFFFFFUL);
            if ((flags & VkMemoryHeapDeviceLocalBit) != 0)
                total += size;
        }
        return total;
    }

    private static string ReadNullTerminatedUtf8(IntPtr ptr, int maxLen)
    {
        var bytes = new byte[maxLen];
        Marshal.Copy(ptr, bytes, 0, maxLen);
        int len = Array.IndexOf(bytes, (byte)0);
        if (len < 0) len = maxLen;
        return Encoding.UTF8.GetString(bytes, 0, len).Trim();
    }
}

/// <summary>
/// Dual-context Desktop Whisper STT engine backed by Whisper.net (Vulkan GPU + CPU AVX2 fallback).
/// - Loads GPU context lazily on the largest-VRAM hardware Vulkan device (hardware-agnostic).
/// - Supports instant UnloadGpu() to release 100% of Whisper VRAM while leaving VoxLock-CPU
///   and SmartTurn-CPU running untouched.
/// - Automatically falls back to Desktop CPU if GPU is disabled, disallowed, or errors.
/// </summary>
public sealed class DesktopWhisperEngine : IDisposable
{
    static DesktopWhisperEngine()
    {
        RuntimeOptions.RuntimeLibraryOrder =
        [
            RuntimeLibrary.Vulkan,
            RuntimeLibrary.Cpu,
            RuntimeLibrary.CpuNoAvx
        ];
    }

    private readonly SemaphoreSlim runLock = new(1, 1);
    private readonly SemaphoreSlim cpuPreloadLock = new(1, 1);
    private readonly VulkanDeviceSelection? selectedGpu;
    private readonly int cpuThreads;

    private WhisperFactory? gpuFactory;
    private string? gpuModelPath;
    private WhisperFactory? cpuFactory;
    private string? cpuModelPath;
    private bool disposed;

    public bool IsGpuLoaded => Volatile.Read(ref gpuFactory) is not null;
    public bool IsCpuLoaded => Volatile.Read(ref cpuFactory) is not null;
    public int? SelectedGpuDeviceIndex => selectedGpu?.DeviceIndex;
    public string? SelectedGpuAdapterName => selectedGpu?.DeviceName;
    public long? SelectedGpuDedicatedVramMiB => selectedGpu?.DedicatedVramMiB;

    public DesktopWhisperEngine()
    {
        selectedGpu = VulkanDeviceSelector.SelectBestDevice();
        cpuThreads = Math.Clamp(Environment.ProcessorCount / 2, 2, 16);
        if (selectedGpu is not null)
        {
            Console.WriteLine($"AudioTse Whisper Vulkan selected device [{selectedGpu.DeviceIndex}]: {selectedGpu.DeviceName} ({selectedGpu.DedicatedVramMiB} MiB VRAM).");
        }
        else
        {
            Console.WriteLine("AudioTse Whisper Vulkan unavailable; Desktop CPU fallback only.");
        }
    }

    private readonly object previewGate = new();
    private CancellationTokenSource? activePreview;

    public async Task<DesktopWhisperResult?> TranscribeAsync(
        float[] pcm16k,
        string? language,
        string modelPath,
        bool allowGpu,
        bool allowCpu,
        CancellationToken ct,
        bool preview = false,
        string? cpuFallbackModelPath = null)
    {
        string effectiveCpuPath = !string.IsNullOrWhiteSpace(cpuFallbackModelPath) && File.Exists(cpuFallbackModelPath)
            ? cpuFallbackModelPath
            : modelPath;
        if (pcm16k.Length == 0 || (!File.Exists(modelPath) && (!allowCpu || !File.Exists(effectiveCpuPath)))) return null;

        using var cancel = preview ? CancellationTokenSource.CreateLinkedTokenSource(ct) : null;
        if (preview)
        {
            lock (previewGate)
            {
                if (!runLock.Wait(0)) return null;
                activePreview = cancel;
                ct = cancel!.Token;
            }
        }
        else
        {
            lock (previewGate) activePreview?.Cancel();
            await runLock.WaitAsync(ct);
        }
        try
        {
            if (disposed || (preview && (gpuFactory is null || gpuModelPath != modelPath))) return null;

            string? normalizedLang = NormalizeLanguage(language);

            // 1. Try Desktop Vulkan GPU first when permitted and a hardware Vulkan device exists.
            if (allowGpu && selectedGpu is not null)
            {
                try
                {
                    var factory = EnsureGpuFactoryLocked(modelPath);
                    var sw = Stopwatch.StartNew();
                    var text = await RunProcessorAsync(factory, pcm16k, normalizedLang, useGpu: true, ct);
                    sw.Stop();
                    return new DesktopWhisperResult(text, "desktop_gpu", Math.Round(sw.Elapsed.TotalMilliseconds, 2));
                }
                catch (OperationCanceledException) when (ct.IsCancellationRequested)
                {
                    throw;
                }
                catch (Exception) when (ct.IsCancellationRequested)
                {
                    // Whisper.net can surface caller cancellation as WhisperProcessingException;
                    // preserve the loaded GPU context instead of forcing a cold reload.
                    throw new OperationCanceledException(ct);
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine($"AudioTse Whisper GPU failed ({ex.GetType().Name}): {ex.Message}; unloading GPU context.");
                    DisposeGpuFactoryLocked();
                    if (!allowCpu) return null;
                }
            }

            // 2. Desktop CPU fallback (or explicit cpu_only mode).
            if (allowCpu && File.Exists(effectiveCpuPath))
            {
                try
                {
                    var factory = EnsureCpuFactoryLocked(effectiveCpuPath);
                    var sw = Stopwatch.StartNew();
                    var text = await RunProcessorAsync(factory, pcm16k, normalizedLang, useGpu: false, ct);
                    sw.Stop();
                    return new DesktopWhisperResult(text, "desktop_cpu", Math.Round(sw.Elapsed.TotalMilliseconds, 2));
                }
                catch (OperationCanceledException) when (ct.IsCancellationRequested)
                {
                    throw;
                }
                catch (Exception) when (ct.IsCancellationRequested)
                {
                    // Preserve the preloaded CPU context in RAM when aborted by caller timeout/cancellation.
                    throw new OperationCanceledException(ct);
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine($"AudioTse Whisper CPU failed ({ex.GetType().Name}): {ex.Message}");
                    DisposeCpuFactoryLocked();
                    return null;
                }
            }

            return null;
        }
        finally
        {
            if (preview) lock (previewGate) activePreview = null;
            runLock.Release();
        }
    }

    public async Task<bool> PreloadGpuAsync(string modelPath, CancellationToken ct = default)
    {
        if (disposed || selectedGpu is null || string.IsNullOrWhiteSpace(modelPath) || !File.Exists(modelPath))
            return false;
        if (Volatile.Read(ref gpuFactory) is not null &&
            string.Equals(gpuModelPath, modelPath, StringComparison.OrdinalIgnoreCase))
            return true;

        await runLock.WaitAsync(ct);
        try
        {
            if (disposed || selectedGpu is null || !File.Exists(modelPath)) return false;
            if (gpuFactory is not null &&
                string.Equals(gpuModelPath, modelPath, StringComparison.OrdinalIgnoreCase))
                return true;

            await Task.Run(() => EnsureGpuFactoryLocked(modelPath), ct);
            return gpuFactory is not null;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            return false;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"AudioTse Whisper GPU preload failed ({ex.GetType().Name}): {ex.Message}");
            DisposeGpuFactoryLocked();
            return false;
        }
        finally
        {
            runLock.Release();
        }
    }

    public async Task<bool> PreloadCpuAsync(string modelPath, CancellationToken ct = default)
    {
        if (disposed || string.IsNullOrWhiteSpace(modelPath) || !File.Exists(modelPath)) return false;
        if (Volatile.Read(ref cpuFactory) is not null &&
            string.Equals(cpuModelPath, modelPath, StringComparison.OrdinalIgnoreCase))
            return true;

        await cpuPreloadLock.WaitAsync(ct);
        try
        {
            if (disposed || !File.Exists(modelPath)) return false;
            if (Volatile.Read(ref cpuFactory) is not null &&
                string.Equals(cpuModelPath, modelPath, StringComparison.OrdinalIgnoreCase))
                return true;

            // Build and warm up the CPU context off runLock so startup preloading never stalls
            // early GPU transcriptions or /stt/unload-gpu requests.
            WhisperFactory? loaded = null;
            try
            {
                loaded = await Task.Run(() => CreateCpuFactory(modelPath), ct);
                await runLock.WaitAsync(ct);
                try
                {
                    if (disposed || (cpuFactory is not null &&
                        string.Equals(cpuModelPath, modelPath, StringComparison.OrdinalIgnoreCase)))
                    {
                        loaded.Dispose();
                        return !disposed && cpuFactory is not null;
                    }
                    DisposeCpuFactoryLocked();
                    cpuFactory = loaded;
                    cpuModelPath = modelPath;
                    loaded = null;
                    return true;
                }
                finally
                {
                    runLock.Release();
                }
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                loaded?.Dispose();
                return false;
            }
            catch (Exception ex)
            {
                loaded?.Dispose();
                Console.Error.WriteLine($"AudioTse Whisper CPU preload failed ({ex.GetType().Name}): {ex.Message}");
                return false;
            }
        }
        finally
        {
            cpuPreloadLock.Release();
        }
    }

    public async Task UnloadGpuAsync(CancellationToken ct = default)
    {
        await runLock.WaitAsync(ct);
        try
        {
            if (gpuFactory is not null)
            {
                Console.WriteLine("AudioTse Whisper GPU context unloading (VoxLock-CPU and SmartTurn-CPU stay warm).");
                DisposeGpuFactoryLocked();
            }
        }
        finally
        {
            runLock.Release();
        }
    }

    public void UnloadAll()
    {
        runLock.Wait();
        try
        {
            DisposeGpuFactoryLocked();
            DisposeCpuFactoryLocked();
        }
        finally
        {
            runLock.Release();
        }
    }

    private WhisperFactory EnsureGpuFactoryLocked(string modelPath)
    {
        if (gpuFactory is not null && string.Equals(gpuModelPath, modelPath, StringComparison.OrdinalIgnoreCase))
            return gpuFactory;

        DisposeGpuFactoryLocked();
        var sw = Stopwatch.StartNew();
        var opts = new WhisperFactoryOptions
        {
            UseGpu = true,
            GpuDevice = selectedGpu!.DeviceIndex,
            UseFlashAttention = true
        };
        var loaded = WhisperFactory.FromPath(modelPath, opts);
        long loadMs = sw.ElapsedMilliseconds;
        try
        {
            WarmupFactory(loaded, useGpu: true);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"AudioTse Whisper GPU warmup warning ({ex.GetType().Name}): {ex.Message}");
        }
        gpuFactory = loaded;
        gpuModelPath = modelPath;
        sw.Stop();
        Console.WriteLine($"AudioTse Whisper GPU loaded [{selectedGpu.DeviceName}, dev={selectedGpu.DeviceIndex}, runtime={RuntimeOptions.LoadedLibrary}] load={loadMs}ms total={sw.ElapsedMilliseconds}ms info=[{WhisperFactory.GetRuntimeInfo()}].");
        return loaded;
    }

    private WhisperFactory CreateCpuFactory(string modelPath)
    {
        var sw = Stopwatch.StartNew();
        var opts = new WhisperFactoryOptions
        {
            UseGpu = false
        };
        var loaded = WhisperFactory.FromPath(modelPath, opts);
        try
        {
            WarmupFactory(loaded, useGpu: false);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"AudioTse Whisper CPU warmup warning ({ex.GetType().Name}): {ex.Message}");
        }
        sw.Stop();
        Console.WriteLine($"AudioTse Whisper CPU loaded ({cpuThreads} threads, runtime={RuntimeOptions.LoadedLibrary}) in {sw.ElapsedMilliseconds}ms.");
        return loaded;
    }

    private WhisperFactory EnsureCpuFactoryLocked(string modelPath)
    {
        if (cpuFactory is not null && string.Equals(cpuModelPath, modelPath, StringComparison.OrdinalIgnoreCase))
            return cpuFactory;

        DisposeCpuFactoryLocked();
        var loaded = CreateCpuFactory(modelPath);
        cpuFactory = loaded;
        cpuModelPath = modelPath;
        return loaded;
    }

    private void WarmupFactory(WhisperFactory factory, bool useGpu)
    {
        // Tiny 1-second silent warmup so shader pipelines and ggml buffers initialize on load.
        var silent = new float[16_000];
        RunProcessorAsync(factory, silent, "en", useGpu, CancellationToken.None).GetAwaiter().GetResult();
    }

    private async Task<string> RunProcessorAsync(
        WhisperFactory factory,
        float[] pcm16k,
        string? language,
        bool useGpu,
        CancellationToken ct)
    {
        var builder = factory.CreateBuilder()
            .WithThreads(useGpu ? Math.Clamp(cpuThreads, 2, 4) : cpuThreads)
            .WithNoContext()
            .WithTemperature(0f);

        builder.WithGreedySamplingStrategy();

        if (!string.IsNullOrEmpty(language))
            builder.WithLanguage(language);
        else
            builder.WithLanguageDetection();

        await using var processor = builder.Build();
        var sb = new StringBuilder();
        await foreach (var segment in processor.ProcessAsync(pcm16k, ct))
        {
            if (string.IsNullOrWhiteSpace(segment.Text)) continue;
            var piece = segment.Text.Trim();
            if (string.Equals(piece, "[BLANK_AUDIO]", StringComparison.OrdinalIgnoreCase))
                continue;
            if (sb.Length > 0) sb.Append(' ');
            sb.Append(piece);
        }
        return sb.ToString().Trim();
    }

    private void DisposeGpuFactoryLocked()
    {
        var f = Interlocked.Exchange(ref gpuFactory, null);
        gpuModelPath = null;
        if (f is not null)
        {
            try { f.Dispose(); } catch { }
        }
    }

    private void DisposeCpuFactoryLocked()
    {
        var f = Interlocked.Exchange(ref cpuFactory, null);
        cpuModelPath = null;
        if (f is not null)
        {
            try { f.Dispose(); } catch { }
        }
    }

    private static string? NormalizeLanguage(string? language)
    {
        if (string.IsNullOrWhiteSpace(language)) return null;
        var clean = language.Trim().ToLowerInvariant();
        if (clean == "auto") return null;
        int sep = clean.IndexOfAny(['-', '_']);
        if (sep > 0) clean = clean[..sep];
        return clean.Length is >= 2 and <= 8 ? clean : null;
    }

    public void Dispose()
    {
        disposed = true;
        UnloadAll();
        cpuPreloadLock.Dispose();
        runLock.Dispose();
    }
}
