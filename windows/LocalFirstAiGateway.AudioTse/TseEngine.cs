using System.Buffers.Binary;
using System.Diagnostics;
using System.Runtime.InteropServices;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.AudioTse;

public readonly record struct DxgiAdapterInfo(int Index, string Description, ulong DedicatedVideoMemoryBytes, uint VendorId, long AdapterLuid, uint Flags)
{
    public bool IsSoftware => (Flags & 0x2u) != 0;
    public long DedicatedVramMiB => (long)(DedicatedVideoMemoryBytes / 1_048_576UL);
}

public sealed class TseSessionInfo(
    string sessionId,
    float[] anchorAudio16k,
    float[]? anchorEmbedding,
    float[] enrollment8k,
    float[] mixtureWindow8k,
    DateTimeOffset createdUtc)
{
    public string SessionId { get; } = sessionId;
    public float[] AnchorAudio { get; } = anchorAudio16k;
    public float[]? AnchorEmbedding { get; } = anchorEmbedding;
    public float[] Enrollment8k { get; } = enrollment8k;
    public float[] MixtureWindow8k { get; } = mixtureWindow8k;
    public float LastOutput8kSample { get; set; }
    public bool HasOutput8kSample { get; set; }
    public DateTimeOffset CreatedUtc { get; } = createdUtc;
}

/// <summary>
/// DirectML GPU-accelerated Target Speaker Extraction ONNX inference engine.
/// Supports both fixed-window 8 kHz USEF-TFGridNet models ([1, 16000] mixture, [1, 64000] enrollment)
/// via anti-aliased 16 kHz <-> 8 kHz causal rolling-window resampling, and generic dynamic-shape 16 kHz models.
/// Disposing or calling Unload() immediately releases the ONNX DirectML session so VRAM is freed.
/// </summary>
public sealed class TseEngine : IDisposable
{
    private const int UsefMixtureSamples8k = 16000;    // 2.0 s @ 8 kHz
    private const int UsefEnrollmentSamples8k = 64000; // 8.0 s @ 8 kHz

    private readonly object gate = new();
    private InferenceSession? session;
    private bool isFixed8kUsefModel;
    private string provider = "unloaded";
    private string? adapterName;
    private int? deviceId;
    private TseSessionInfo? activeSession;
    private bool disposed;

    public bool IsModelLoaded { get { lock (gate) return session is not null; } }
    public string Provider { get { lock (gate) return provider; } }
    public string? AdapterName { get { lock (gate) return adapterName; } }
    public int? DeviceId { get { lock (gate) return deviceId; } }

    /// <summary>
    /// Selects the highest-VRAM hardware DXGI adapter index so Windows Service (Session 0)
    /// does not accidentally land on a low-power integrated GPU when a discrete GPU is installed.
    /// </summary>
    public static int SelectBestAdapterIndex(IReadOnlyList<DxgiAdapterInfo> adapters)
    {
        int bestIndex = -1;
        ulong bestDedicatedVram = 0;
        for (int i = 0; i < adapters.Count; i++)
        {
            var a = adapters[i];
            if (a.IsSoftware) continue;
            if (bestIndex < 0 || a.DedicatedVideoMemoryBytes > bestDedicatedVram)
            {
                bestIndex = a.Index;
                bestDedicatedVram = a.DedicatedVideoMemoryBytes;
            }
        }
        return bestIndex >= 0 ? bestIndex : 0;
    }

    public static IReadOnlyList<DxgiAdapterInfo> EnumerateDxgiAdapters()
    {
        if (!OperatingSystem.IsWindows()) return [];
        var list = new List<DxgiAdapterInfo>();
        try
        {
            var iid = new Guid("770aae78-f26f-4dba-a829-253c83d1b387");
            if (CreateDXGIFactory1(ref iid, out var factory) != 0 || factory is null)
                return list;
            try
            {
                for (uint i = 0; i < 16; i++)
                {
                    if (factory.EnumAdapters1(i, out var adapter) != 0 || adapter is null)
                        break;
                    try
                    {
                        if (adapter.GetDesc1(out var d) == 0)
                        {
                            list.Add(new DxgiAdapterInfo(
                                (int)i,
                                d.Description?.Trim() ?? "",
                                d.DedicatedVideoMemory.ToUInt64(),
                                d.VendorId,
                                d.AdapterLuid,
                                d.Flags));
                        }
                    }
                    finally
                    {
                        Marshal.ReleaseComObject(adapter);
                    }
                }
            }
            finally
            {
                Marshal.ReleaseComObject(factory);
            }
        }
        catch
        {
            // Fall back to default device index 0 if DXGI enumeration is unavailable.
        }
        return list;
    }

    public bool TryLoad(string modelPath, bool allowCpuFallback = false)
    {
        lock (gate)
        {
            if (disposed) return false;
            if (session is not null) return true;
            if (!File.Exists(modelPath)) return false;

            try
            {
                var adapters = EnumerateDxgiAdapters();
                int selectedIdx = SelectBestAdapterIndex(adapters);
                var selectedAdapter = adapters.FirstOrDefault(a => a.Index == selectedIdx);

                var dmlOpts = new Microsoft.ML.OnnxRuntime.SessionOptions
                {
                    EnableMemoryPattern = false,
                    ExecutionMode = ExecutionMode.ORT_SEQUENTIAL,
                    GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL
                };
                dmlOpts.AppendExecutionProvider_DML(selectedIdx);
                var sw = Stopwatch.StartNew();
                session = new InferenceSession(modelPath, dmlOpts);
                isFixed8kUsefModel = DetectFixed8kUsefModel(session);
                WarmupDirectMlLocked(session, isFixed8kUsefModel);
                sw.Stop();
                provider = "DirectML";
                deviceId = selectedIdx;
                adapterName = string.IsNullOrWhiteSpace(selectedAdapter.Description)
                    ? $"device_{selectedIdx}"
                    : $"{selectedAdapter.Description} ({selectedAdapter.DedicatedVramMiB} MiB)";
                Console.WriteLine($"AudioTse DirectML initialized on adapter #{selectedIdx} [{adapterName}] in {sw.ElapsedMilliseconds}ms.");
                return true;
            }
            catch (Exception dmlEx)
            {
                Console.Error.WriteLine($"AudioTse DirectML load failed ({dmlEx.GetType().Name}): {dmlEx.Message}");
                if (!allowCpuFallback)
                {
                    provider = "directml_unavailable";
                    adapterName = null;
                    deviceId = null;
                    return false;
                }
                try
                {
                    var cpuOpts = new Microsoft.ML.OnnxRuntime.SessionOptions
                    {
                        IntraOpNumThreads = Math.Clamp(Environment.ProcessorCount / 2, 1, 4),
                        GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL
                    };
                    session = new InferenceSession(modelPath, cpuOpts);
                    isFixed8kUsefModel = DetectFixed8kUsefModel(session);
                    provider = "CPU";
                    adapterName = "CPU";
                    deviceId = null;
                    return true;
                }
                catch (Exception cpuEx)
                {
                    Console.Error.WriteLine($"AudioTse CPU fallback load failed ({cpuEx.GetType().Name}): {cpuEx.Message}");
                    provider = "load_failed";
                    adapterName = null;
                    deviceId = null;
                    return false;
                }
            }
        }
    }

    public string StartSession(byte[] anchorPcm16, float[]? anchorEmbedding)
    {
        var id = Guid.NewGuid().ToString("N");
        var floats16k = Pcm16ToFloat32(anchorPcm16);
        var anchor8k = Downsample16kTo8k(floats16k);

        var enrollment8k = new float[UsefEnrollmentSamples8k];
        int copyEnroll = Math.Min(anchor8k.Length, enrollment8k.Length);
        if (copyEnroll > 0)
            Array.Copy(anchor8k, 0, enrollment8k, 0, copyEnroll);

        // Seed the 2.0s causal mixture ring buffer with the trailing anchor audio so the first chunk has full context.
        var mixtureWindow8k = new float[UsefMixtureSamples8k];
        int copyCtx = Math.Min(anchor8k.Length, mixtureWindow8k.Length);
        if (copyCtx > 0)
            Array.Copy(anchor8k, anchor8k.Length - copyCtx, mixtureWindow8k, mixtureWindow8k.Length - copyCtx, copyCtx);

        lock (gate)
        {
            activeSession = new TseSessionInfo(id, floats16k, anchorEmbedding, enrollment8k, mixtureWindow8k, DateTimeOffset.UtcNow);
        }
        return id;
    }

    public byte[]? ProcessChunk(string sessionId, byte[] mixedPcm16, CancellationToken ct = default)
    {
        if (mixedPcm16.Length == 0 || (mixedPcm16.Length % 2) != 0) return null;
        if (ct.IsCancellationRequested) return null;

        lock (gate)
        {
            if (ct.IsCancellationRequested) return null;
            if (disposed || activeSession is null || !string.Equals(activeSession.SessionId, sessionId, StringComparison.Ordinal))
                return null;
            if (session is null)
                return null;

            var mixture16k = Pcm16ToFloat32(mixedPcm16);
            if (isFixed8kUsefModel)
                return ProcessFixed8kUsefChunkLocked(session, activeSession, mixture16k);

            var inputs = BuildInputs(session, mixture16k, activeSession.AnchorAudio, activeSession.AnchorEmbedding);
            using var results = session.Run(inputs);
            var separated = results.First().AsEnumerable<float>().ToArray();
            if (separated.Length == 0) return null;

            // Match output sample length to input chunk length.
            var aligned = new float[mixture16k.Length];
            Array.Copy(separated, aligned, Math.Min(separated.Length, aligned.Length));
            return Float32ToPcm16(aligned);
        }
    }

    public void Unload()
    {
        lock (gate)
        {
            activeSession = null;
            isFixed8kUsefModel = false;
            if (session is not null)
            {
                try { session.Dispose(); } catch { }
                session = null;
            }
            provider = "unloaded";
            adapterName = null;
            deviceId = null;
        }
    }

    private static bool DetectFixed8kUsefModel(InferenceSession s)
    {
        if (s.InputMetadata.Count < 2) return false;
        var metas = s.InputMetadata.Values.ToArray();
        int d0 = metas[0].Dimensions.Length >= 2 ? metas[0].Dimensions[^1] : -1;
        int d1 = metas[1].Dimensions.Length >= 2 ? metas[1].Dimensions[^1] : -1;
        return d0 == UsefMixtureSamples8k && d1 == UsefEnrollmentSamples8k;
    }

    private static void WarmupDirectMlLocked(InferenceSession s, bool fixed8kUsef)
    {
        if (!fixed8kUsef) return;
        try
        {
            var metaList = s.InputMetadata.ToArray();
            var inputs = new List<NamedOnnxValue>(2)
            {
                NamedOnnxValue.CreateFromTensor(metaList[0].Key, new DenseTensor<float>(new float[UsefMixtureSamples8k], [1, UsefMixtureSamples8k])),
                NamedOnnxValue.CreateFromTensor(metaList[1].Key, new DenseTensor<float>(new float[UsefEnrollmentSamples8k], [1, UsefEnrollmentSamples8k]))
            };
            using var _ = s.Run(inputs);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"AudioTse DirectML warmup warning ({ex.GetType().Name}): {ex.Message}");
        }
    }

    private static byte[]? ProcessFixed8kUsefChunkLocked(InferenceSession s, TseSessionInfo sess, float[] mixture16k)
    {
        var chunk8k = Downsample16kTo8k(mixture16k);
        if (chunk8k.Length == 0) return Float32ToPcm16(new float[mixture16k.Length]);

        var output8k = new float[chunk8k.Length];
        int offset = 0;
        var window = sess.MixtureWindow8k;
        var metaList = s.InputMetadata.ToArray();
        string mixName = metaList[0].Key;
        string enrollName = metaList[1].Key;
        var enrollTensor = new DenseTensor<float>(sess.Enrollment8k, [1, UsefEnrollmentSamples8k]);

        while (offset < chunk8k.Length)
        {
            int take = Math.Min(UsefMixtureSamples8k, chunk8k.Length - offset);
            if (take < UsefMixtureSamples8k)
            {
                Array.Copy(window, take, window, 0, UsefMixtureSamples8k - take);
                Array.Copy(chunk8k, offset, window, UsefMixtureSamples8k - take, take);
            }
            else
            {
                Array.Copy(chunk8k, offset, window, 0, UsefMixtureSamples8k);
            }

            var mixTensor = new DenseTensor<float>(window, [1, UsefMixtureSamples8k]);
            var inputs = new List<NamedOnnxValue>(2)
            {
                NamedOnnxValue.CreateFromTensor(mixName, mixTensor),
                NamedOnnxValue.CreateFromTensor(enrollName, enrollTensor)
            };
            using var results = s.Run(inputs);
            var extracted = results.First().AsEnumerable<float>().ToArray();
            if (extracted.Length < take) return null;

            int srcStart = Math.Max(0, extracted.Length - take);
            Array.Copy(extracted, srcStart, output8k, offset, take);
            offset += take;
        }

        var upsampled16k = Upsample8kTo16k(output8k, mixture16k.Length, sess);
        return Float32ToPcm16(upsampled16k);
    }

    /// <summary>Anti-aliased 5-tap symmetric low-pass FIR downsample by 2x (16 kHz -> 8 kHz).</summary>
    public static float[] Downsample16kTo8k(ReadOnlySpan<float> input16k)
    {
        int n8 = input16k.Length / 2;
        if (n8 == 0) return [];
        var out8 = new float[n8];
        int last = input16k.Length - 1;
        for (int i = 0; i < n8; i++)
        {
            int c = i * 2;
            float xm2 = input16k[Math.Max(0, c - 2)];
            float xm1 = input16k[Math.Max(0, c - 1)];
            float x0 = input16k[c];
            float xp1 = input16k[Math.Min(last, c + 1)];
            float xp2 = input16k[Math.Min(last, c + 2)];
            out8[i] = 0.0625f * xm2 + 0.25f * xm1 + 0.375f * x0 + 0.25f * xp1 + 0.0625f * xp2;
        }
        return out8;
    }

    /// <summary>Seamless linear-interpolation upsample by 2x (8 kHz -> 16 kHz) with boundary continuity.</summary>
    public static float[] Upsample8kTo16k(ReadOnlySpan<float> input8k, int targetLength16k, TseSessionInfo? sess = null)
    {
        var out16 = new float[targetLength16k];
        if (input8k.Length == 0 || targetLength16k == 0) return out16;
        float prev = sess is { HasOutput8kSample: true } ? sess.LastOutput8kSample : input8k[0];
        int outIdx = 0;
        for (int i = 0; i < input8k.Length && outIdx < targetLength16k; i++)
        {
            float curr = input8k[i];
            out16[outIdx++] = 0.5f * (prev + curr);
            if (outIdx < targetLength16k)
                out16[outIdx++] = curr;
            prev = curr;
        }
        while (outIdx < targetLength16k)
            out16[outIdx++] = prev;
        if (sess is not null)
        {
            sess.LastOutput8kSample = input8k[^1];
            sess.HasOutput8kSample = true;
        }
        return out16;
    }

    private static List<NamedOnnxValue> BuildInputs(
        InferenceSession session,
        float[] mixture,
        float[] anchorAudio,
        float[]? anchorEmbedding)
    {
        var inputs = new List<NamedOnnxValue>(session.InputMetadata.Count);
        var metaList = session.InputMetadata.ToArray();

        for (int i = 0; i < metaList.Length; i++)
        {
            var (name, meta) = metaList[i];
            if (i == 0 || name.Contains("mix", StringComparison.OrdinalIgnoreCase) || name.Contains("audio", StringComparison.OrdinalIgnoreCase))
            {
                var shape = meta.Dimensions.Length == 3 ? new[] { 1, 1, mixture.Length } : new[] { 1, mixture.Length };
                inputs.Add(NamedOnnxValue.CreateFromTensor(name, new DenseTensor<float>(mixture, shape)));
            }
            else if (name.Contains("emb", StringComparison.OrdinalIgnoreCase) || name.Contains("spk", StringComparison.OrdinalIgnoreCase))
            {
                int expectedDim = meta.Dimensions.Length >= 2 && meta.Dimensions[^1] > 0 ? meta.Dimensions[^1] : (anchorEmbedding?.Length ?? 256);
                var emb = new float[expectedDim];
                if (anchorEmbedding is not null)
                    Array.Copy(anchorEmbedding, emb, Math.Min(anchorEmbedding.Length, emb.Length));
                inputs.Add(NamedOnnxValue.CreateFromTensor(name, new DenseTensor<float>(emb, [1, emb.Length])));
            }
            else
            {
                var enroll = anchorAudio.Length > 0 ? anchorAudio : mixture;
                var shape = meta.Dimensions.Length == 3 ? new[] { 1, 1, enroll.Length } : new[] { 1, enroll.Length };
                inputs.Add(NamedOnnxValue.CreateFromTensor(name, new DenseTensor<float>(enroll, shape)));
            }
        }
        return inputs;
    }

    private static float[] Pcm16ToFloat32(ReadOnlySpan<byte> pcm)
    {
        int n = pcm.Length / 2;
        var res = new float[n];
        const float scale = 1.0f / 32768.0f;
        for (int i = 0; i < n; i++)
            res[i] = BinaryPrimitives.ReadInt16LittleEndian(pcm.Slice(i * 2, 2)) * scale;
        return res;
    }

    private static byte[] Float32ToPcm16(ReadOnlySpan<float> samples)
    {
        var res = new byte[samples.Length * 2];
        for (int i = 0; i < samples.Length; i++)
        {
            short val = (short)Math.Round(Math.Clamp(samples[i], -1f, 1f) * 32767f);
            BinaryPrimitives.WriteInt16LittleEndian(res.AsSpan(i * 2, 2), val);
        }
        return res;
    }

    public void Dispose()
    {
        lock (gate)
        {
            disposed = true;
        }
        Unload();
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct DxgiAdapterDesc1
    {
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] public string Description;
        public uint VendorId;
        public uint DeviceId;
        public uint SubSysId;
        public uint Revision;
        public UIntPtr DedicatedVideoMemory;
        public UIntPtr DedicatedSystemMemory;
        public UIntPtr SharedSystemMemory;
        public long AdapterLuid;
        public uint Flags;
    }

    [ComImport, Guid("770aae78-f26f-4dba-a829-253c83d1b387"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IDxgiFactory1
    {
        void _SetPrivateData(); void _SetPrivateDataInterface(); void _GetPrivateData(); void _GetParent();
        [PreserveSig] int EnumAdapters(uint adapter, out IntPtr ppAdapter);
        void _MakeWindowAssociation(); void _GetWindowAssociation(); void _CreateSwapChain(); void _CreateSoftwareAdapter();
        [PreserveSig] int EnumAdapters1(uint adapter, out IDxgiAdapter1 ppAdapter);
    }

    [ComImport, Guid("29038f61-3839-4626-91fd-086879011a05"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IDxgiAdapter1
    {
        void _SetPrivateData(); void _SetPrivateDataInterface(); void _GetPrivateData(); void _GetParent();
        void _EnumOutputs(); void _GetDesc(); void _CheckInterfaceSupport();
        [PreserveSig] int GetDesc1(out DxgiAdapterDesc1 pDesc);
    }

    [DllImport("dxgi.dll")]
    private static extern int CreateDXGIFactory1(ref Guid riid, out IDxgiFactory1 ppFactory);
}
