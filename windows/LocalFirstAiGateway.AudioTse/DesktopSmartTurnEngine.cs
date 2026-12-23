using System.Diagnostics;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.AudioTse;

/// <summary>
/// Stage 2 Smart Turn v3.2 prosodic/semantic end-of-turn detector running on Windows CPU ONNX
/// (~25-40 ms, 0 MiB GPU VRAM). Uses the exact same Whisper log-mel spectrogram and ONNX signature
/// handling as Proxmox OnnxSmartTurnEngine, reading trailing up to 8.0 s (128,000 samples).
/// </summary>
public sealed class DesktopSmartTurnEngine : IDisposable
{
    public const int SampleRate = 16_000;
    public const int MaxWindowSamples = SampleRate * 8; // 8 seconds

    private readonly object gate = new();
    private InferenceSession? session;
    private string? inputName;
    private int[]? inputDims;
    private bool expectsMelSpectrogram;
    private double[]? cachedHannWindow;
    private double[]? cachedMelBank;
    private int[]? cachedMelBinStart;
    private int[]? cachedMelBinEnd;
    private int cachedMelMels;
    private static readonly (double[] W400Re, double[] W400Im, double[] W25Re, double[] W25Im) Fft400Twiddles = BuildFft400Twiddles();
    private bool disposed;

    public bool IsLoaded { get { lock (gate) return session is not null && inputName is not null; } }

    public bool TryLoad(string modelPath)
    {
        lock (gate)
        {
            if (disposed) return false;
            if (session is not null && inputName is not null) return true;
            if (!File.Exists(modelPath)) return false;

            InferenceSession? loaded = null;
            try
            {
                int threads = Math.Clamp(Environment.ProcessorCount / 2, 1, 4);
                var opts = new Microsoft.ML.OnnxRuntime.SessionOptions
                {
                    IntraOpNumThreads = threads,
                    InterOpNumThreads = 1,
                    GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL
                };

                var sw = Stopwatch.StartNew();
                loaded = new InferenceSession(modelPath, opts);
                if (loaded.InputMetadata.Count == 0)
                {
                    loaded.Dispose();
                    return false;
                }

                var first = loaded.InputMetadata.First();
                inputName = first.Key;
                inputDims = first.Value.Dimensions;
                expectsMelSpectrogram = inputDims.Length == 3 && (inputDims[1] == 80 || inputDims[1] == 128);
                session = loaded;
                loaded = null;

                // Pre-warm ONNX Runtime thread pool & kernel cache with a tiny silent input.
                _ = RunInferenceLocked(new float[SampleRate / 2]);
                sw.Stop();
                Console.WriteLine($"AudioTse SmartTurn-CPU initialized ({threads} threads) in {sw.ElapsedMilliseconds}ms.");
                return true;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"AudioTse SmartTurn load failed ({ex.GetType().Name}): {ex.Message}");
                try { loaded?.Dispose(); } catch { }
                return false;
            }
        }
    }

    public (float Probability, double ElapsedMs) Evaluate(ReadOnlySpan<float> trailingAudio16k)
    {
        var sw = Stopwatch.StartNew();
        lock (gate)
        {
            if (disposed || session is null || inputName is null)
                return (-1f, 0);

            float prob = RunInferenceLocked(trailingAudio16k);
            sw.Stop();
            return (prob, Math.Round(sw.Elapsed.TotalMilliseconds, 2));
        }
    }

    public void Unload()
    {
        lock (gate)
        {
            if (session is not null)
            {
                try { session.Dispose(); } catch { }
                session = null;
            }
            inputName = null;
            inputDims = null;
        }
    }

    private float RunInferenceLocked(ReadOnlySpan<float> audio)
    {
        if (session is null || inputName is null) return -1f;

        var window = new float[MaxWindowSamples];
        if (audio.Length >= MaxWindowSamples)
            audio.Slice(audio.Length - MaxWindowSamples, MaxWindowSamples).CopyTo(window);
        else if (audio.Length > 0)
            audio.CopyTo(window.AsSpan(MaxWindowSamples - audio.Length));

        DenseTensor<float> tensor;
        if (expectsMelSpectrogram && inputDims is { Length: 3 })
        {
            int nMels = inputDims[1] > 0 ? inputDims[1] : 80;
            int frames = inputDims[2] > 0 ? inputDims[2] : 800;
            var mel = ComputeWhisperLogMel(window, nMels, frames);
            tensor = new DenseTensor<float>(mel, [1, nMels, frames]);
        }
        else
        {
            tensor = new DenseTensor<float>(window, [1, window.Length]);
        }

        var inputs = new List<NamedOnnxValue>(1) { NamedOnnxValue.CreateFromTensor(inputName, tensor) };
        using var results = session.Run(inputs);
        var values = results.First().AsEnumerable<float>().ToArray();
        if (values.Length == 0) return -1f;

        float raw;
        if (values.Length == 1)
        {
            raw = values[0];
            if (raw < 0f || raw > 1f)
                raw = 1f / (1f + MathF.Exp(-raw));
        }
        else
        {
            float m = MathF.Max(values[0], values[1]);
            float e0 = MathF.Exp(values[0] - m);
            float e1 = MathF.Exp(values[1] - m);
            raw = e1 / (e0 + e1);
        }

        return float.IsFinite(raw) ? Math.Clamp(raw, 0f, 1f) : -1f;
    }

    private float[] ComputeWhisperLogMel(ReadOnlySpan<float> samples, int nMels, int fixedFrames)
    {
        const int nFft = 400;
        const int hopLength = 160;
        const int nFreqs = nFft / 2 + 1;
        const int pad = nFft / 2;
        const float SilenceLog10 = -10.0f;

        cachedHannWindow ??= BuildHannWindow(nFft);
        if (cachedMelBank is null || cachedMelBinStart is null || cachedMelBinEnd is null || cachedMelMels != nMels)
        {
            (cachedMelBank, cachedMelBinStart, cachedMelBinEnd) = BuildSlaneyMelFilterbank(nMels, nFft, SampleRate);
            cachedMelMels = nMels;
        }

        var window = cachedHannWindow;
        var melBank = cachedMelBank;
        var melStart = cachedMelBinStart;
        var melEnd = cachedMelBinEnd;

        int paddedLen = samples.Length + 2 * pad;
        int stftFrames = paddedLen >= nFft ? 1 + (paddedLen - nFft) / hopLength : 1;
        int whisperFrames = Math.Max(1, stftFrames - 1);
        int numFrames = fixedFrames;
        int framesToCompute = Math.Min(numFrames, whisperFrames);

        var output = new float[nMels * numFrames];
        Array.Fill(output, SilenceLog10);

        var frame = new double[nFft];
        var power = new double[nFreqs];
        var stageRe = new double[400];
        var stageIm = new double[400];

        float maxLogMel = SilenceLog10;
        int sampleLen = samples.Length;

        for (int f = 0; f < framesToCompute; f++)
        {
            int frameStartOrig = f * hopLength - pad;
            bool nonZero = false;

            if (frameStartOrig >= 0 && frameStartOrig + nFft <= sampleLen)
            {
                for (int i = 0; i < nFft; i++)
                {
                    float s = samples[frameStartOrig + i];
                    if (s != 0f) nonZero = true;
                    frame[i] = s * window[i];
                }
            }
            else if (sampleLen > 0)
            {
                for (int i = 0; i < nFft; i++)
                {
                    float s = ReflectSample(samples, frameStartOrig + i);
                    if (s != 0f) nonZero = true;
                    frame[i] = s * window[i];
                }
            }

            if (!nonZero)
                continue;

            ComputePowerSpectrum400(frame, power, stageRe, stageIm);

            for (int m = 0; m < nMels; m++)
            {
                double energy = 0;
                int offset = m * nFreqs;
                int kStart = melStart[m];
                int kEnd = melEnd[m];
                for (int k = kStart; k <= kEnd; k++)
                    energy += melBank[offset + k] * power[k];
                float val = (float)Math.Log10(Math.Max(energy, 1e-10));
                output[m * numFrames + f] = val;
                if (val > maxLogMel) maxLogMel = val;
            }
        }

        if (!float.IsFinite(maxLogMel)) maxLogMel = SilenceLog10;
        float floor = maxLogMel - 8.0f;
        for (int i = 0; i < output.Length; i++)
            output[i] = (Math.Max(output[i], floor) + 4.0f) / 4.0f;

        return output;
    }

    private static float ReflectSample(ReadOnlySpan<float> samples, int idx)
    {
        int n = samples.Length;
        if (n <= 1) return n == 1 ? samples[0] : 0f;
        while (idx < 0 || idx >= n)
        {
            if (idx < 0) idx = -idx;
            else idx = 2 * (n - 1) - idx;
        }
        return samples[idx];
    }

    private static double[] BuildHannWindow(int size)
    {
        var w = new double[size];
        for (int i = 0; i < size; i++)
            w[i] = 0.5 * (1.0 - Math.Cos(2.0 * Math.PI * i / size));
        return w;
    }

    private static (double[] Weights, int[] BinStart, int[] BinEnd) BuildSlaneyMelFilterbank(int nMels, int nFft, int sampleRate)
    {
        const double FSp = 200.0 / 3.0;
        const double MinLogHz = 1000.0;
        const double MinLogMel = MinLogHz / FSp; // 15.0
        double logStep = Math.Log(6.4) / 27.0;

        double HzToMel(double hz) => hz >= MinLogHz
            ? MinLogMel + Math.Log(hz / MinLogHz) / logStep
            : hz / FSp;

        double MelToHz(double mel) => mel >= MinLogMel
            ? MinLogHz * Math.Exp(logStep * (mel - MinLogMel))
            : mel * FSp;

        int nFreqs = nFft / 2 + 1;
        var weights = new double[nMels * nFreqs];
        var binStart = new int[nMels];
        var binEnd = new int[nMels];

        double nyquist = sampleRate / 2.0;
        var fftFreqs = new double[nFreqs];
        for (int k = 0; k < nFreqs; k++)
            fftFreqs[k] = k * nyquist / (nFreqs - 1);

        double melMin = HzToMel(0.0);
        double melMax = HzToMel(nyquist);
        var filterFreqs = new double[nMels + 2];
        for (int i = 0; i < filterFreqs.Length; i++)
            filterFreqs[i] = MelToHz(melMin + (melMax - melMin) * i / (nMels + 1));

        for (int m = 0; m < nMels; m++)
        {
            double fLeft = filterFreqs[m];
            double fCenter = filterFreqs[m + 1];
            double fRight = filterFreqs[m + 2];
            double enorm = 2.0 / Math.Max(fRight - fLeft, 1e-12);
            double leftDenom = Math.Max(fCenter - fLeft, 1e-12);
            double rightDenom = Math.Max(fRight - fCenter, 1e-12);
            int offset = m * nFreqs;
            int first = nFreqs;
            int last = -1;

            for (int k = 0; k < nFreqs; k++)
            {
                double f = fftFreqs[k];
                double lower = (f - fLeft) / leftDenom;
                double upper = (fRight - f) / rightDenom;
                double w = Math.Max(0.0, Math.Min(lower, upper)) * enorm;
                if (w > 0.0)
                {
                    weights[offset + k] = w;
                    if (k < first) first = k;
                    if (k > last) last = k;
                }
            }

            binStart[m] = first <= last ? first : 0;
            binEnd[m] = first <= last ? last : -1;
        }

        return (weights, binStart, binEnd);
    }

    private static (double[] W400Re, double[] W400Im, double[] W25Re, double[] W25Im) BuildFft400Twiddles()
    {
        var w400Re = new double[400];
        var w400Im = new double[400];
        for (int i = 0; i < 400; i++)
        {
            double a = -2.0 * Math.PI * i / 400.0;
            w400Re[i] = Math.Cos(a);
            w400Im[i] = Math.Sin(a);
        }

        var w25Re = new double[25];
        var w25Im = new double[25];
        for (int i = 0; i < 25; i++)
        {
            double a = -2.0 * Math.PI * i / 25.0;
            w25Re[i] = Math.Cos(a);
            w25Im[i] = Math.Sin(a);
        }

        return (w400Re, w400Im, w25Re, w25Im);
    }

    private static void ComputePowerSpectrum400(ReadOnlySpan<double> realInput, Span<double> powerOut, double[] stageRe, double[] stageIm)
    {
        var (w400Re, w400Im, w25Re, w25Im) = Fft400Twiddles;
        Span<double> r16 = stackalloc double[16];
        Span<double> i16 = stackalloc double[16];

        for (int n2 = 0; n2 < 25; n2++)
        {
            r16[0] = realInput[n2];
            r16[1] = realInput[200 + n2];
            r16[2] = realInput[100 + n2];
            r16[3] = realInput[300 + n2];
            r16[4] = realInput[50 + n2];
            r16[5] = realInput[250 + n2];
            r16[6] = realInput[150 + n2];
            r16[7] = realInput[350 + n2];
            r16[8] = realInput[25 + n2];
            r16[9] = realInput[225 + n2];
            r16[10] = realInput[125 + n2];
            r16[11] = realInput[325 + n2];
            r16[12] = realInput[75 + n2];
            r16[13] = realInput[275 + n2];
            r16[14] = realInput[175 + n2];
            r16[15] = realInput[375 + n2];
            i16.Clear();

            Fft16InPlaceBitReversed(r16, i16);

            for (int k1 = 0; k1 < 16; k1++)
            {
                int tw = (k1 * n2) % 400;
                double wr = w400Re[tw];
                double wi = w400Im[tw];
                double re = r16[k1];
                double im = i16[k1];
                int dst = k1 * 25 + n2;
                stageRe[dst] = re * wr - im * wi;
                stageIm[dst] = re * wi + im * wr;
            }
        }

        Span<double> tRe = stackalloc double[25];
        Span<double> tIm = stackalloc double[25];
        Span<double> outRe = stackalloc double[25];
        Span<double> outIm = stackalloc double[25];

        for (int k1 = 0; k1 < 16; k1++)
        {
            int row = k1 * 25;
            for (int b = 0; b < 5; b++)
            {
                Dft5(
                    stageRe[row + b], stageIm[row + b],
                    stageRe[row + 5 + b], stageIm[row + 5 + b],
                    stageRe[row + 10 + b], stageIm[row + 10 + b],
                    stageRe[row + 15 + b], stageIm[row + 15 + b],
                    stageRe[row + 20 + b], stageIm[row + 20 + b],
                    out double f0r, out double f0i,
                    out double f1r, out double f1i,
                    out double f2r, out double f2i,
                    out double f3r, out double f3i,
                    out double f4r, out double f4i);

                tRe[b] = f0r; tIm[b] = f0i;

                int tw1 = b % 25;
                tRe[5 + b] = f1r * w25Re[tw1] - f1i * w25Im[tw1];
                tIm[5 + b] = f1r * w25Im[tw1] + f1i * w25Re[tw1];

                int tw2 = (2 * b) % 25;
                tRe[10 + b] = f2r * w25Re[tw2] - f2i * w25Im[tw2];
                tIm[10 + b] = f2r * w25Im[tw2] + f2i * w25Re[tw2];

                int tw3 = (3 * b) % 25;
                tRe[15 + b] = f3r * w25Re[tw3] - f3i * w25Im[tw3];
                tIm[15 + b] = f3r * w25Im[tw3] + f3i * w25Re[tw3];

                int tw4 = (4 * b) % 25;
                tRe[20 + b] = f4r * w25Re[tw4] - f4i * w25Im[tw4];
                tIm[20 + b] = f4r * w25Im[tw4] + f4i * w25Re[tw4];
            }

            for (int c = 0; c < 5; c++)
            {
                int baseIdx = c * 5;
                Dft5(
                    tRe[baseIdx], tIm[baseIdx],
                    tRe[baseIdx + 1], tIm[baseIdx + 1],
                    tRe[baseIdx + 2], tIm[baseIdx + 2],
                    tRe[baseIdx + 3], tIm[baseIdx + 3],
                    tRe[baseIdx + 4], tIm[baseIdx + 4],
                    out outRe[c], out outIm[c],
                    out outRe[c + 5], out outIm[c + 5],
                    out outRe[c + 10], out outIm[c + 10],
                    out outRe[c + 15], out outIm[c + 15],
                    out outRe[c + 20], out outIm[c + 20]);
            }

            for (int k2 = 0; k2 < 25; k2++)
            {
                int k = k1 + 16 * k2;
                if (k <= 200)
                {
                    double re = outRe[k2];
                    double im = outIm[k2];
                    powerOut[k] = re * re + im * im;
                }
            }
        }
    }

    private static void Fft16InPlaceBitReversed(Span<double> re, Span<double> im)
    {
        for (int i = 0; i < 16; i += 2)
        {
            double ur = re[i], ui = im[i], vr = re[i + 1], vi = im[i + 1];
            re[i] = ur + vr; im[i] = ui + vi;
            re[i + 1] = ur - vr; im[i + 1] = ui - vi;
        }
        for (int i = 0; i < 16; i += 4)
        {
            double u0r = re[i], u0i = im[i], v0r = re[i + 2], v0i = im[i + 2];
            re[i] = u0r + v0r; im[i] = u0i + v0i;
            re[i + 2] = u0r - v0r; im[i + 2] = u0i - v0i;

            double u1r = re[i + 1], u1i = im[i + 1], v1r = im[i + 3], v1i = -re[i + 3];
            re[i + 1] = u1r + v1r; im[i + 1] = u1i + v1i;
            re[i + 3] = u1r - v1r; im[i + 3] = u1i - v1i;
        }
        const double InvSqrt2 = 0.70710678118654752440;
        for (int i = 0; i < 16; i += 8)
        {
            for (int k = 0; k < 4; k++)
            {
                double wr = k switch { 0 => 1.0, 1 => InvSqrt2, 2 => 0.0, _ => -InvSqrt2 };
                double wi = k switch { 0 => 0.0, 1 => -InvSqrt2, 2 => -1.0, _ => -InvSqrt2 };
                int u = i + k, v = u + 4;
                double ur = re[u], ui = im[u];
                double vr = re[v] * wr - im[v] * wi;
                double vi = re[v] * wi + im[v] * wr;
                re[u] = ur + vr; im[u] = ui + vi;
                re[v] = ur - vr; im[v] = ui - vi;
            }
        }
        const double C1 = 0.92387953251128675613;
        const double S1 = 0.38268343236508977173;
        for (int k = 0; k < 8; k++)
        {
            double wr = k switch { 0 => 1.0, 1 => C1, 2 => InvSqrt2, 3 => S1, 4 => 0.0, 5 => -S1, 6 => -InvSqrt2, _ => -C1 };
            double wi = k switch { 0 => 0.0, 1 => -S1, 2 => -InvSqrt2, 3 => -C1, 4 => -1.0, 5 => -C1, 6 => -InvSqrt2, _ => -S1 };
            int v = k + 8;
            double ur = re[k], ui = im[k];
            double vr = re[v] * wr - im[v] * wi;
            double vi = re[v] * wi + im[v] * wr;
            re[k] = ur + vr; im[k] = ui + vi;
            re[v] = ur - vr; im[v] = ui - vi;
        }
    }

    private static void Dft5(
        double r0, double i0,
        double r1, double i1,
        double r2, double i2,
        double r3, double i3,
        double r4, double i4,
        out double f0r, out double f0i,
        out double f1r, out double f1i,
        out double f2r, out double f2i,
        out double f3r, out double f3i,
        out double f4r, out double f4i)
    {
        const double C1 = 0.30901699437494742410;
        const double S1 = 0.95105651629515357212;
        const double C2 = -0.80901699437494742410;
        const double S2 = 0.58778525229247312917;

        double t1r = r1 + r4, t1i = i1 + i4;
        double t2r = r2 + r3, t2i = i2 + i3;
        double d1r = r1 - r4, d1i = i1 - i4;
        double d2r = r2 - r3, d2i = i2 - i3;

        f0r = r0 + t1r + t2r;
        f0i = i0 + t1i + t2i;

        double m1r = r0 + C1 * t1r + C2 * t2r;
        double m1i = i0 + C1 * t1i + C2 * t2i;
        double n1r = S1 * d1i + S2 * d2i;
        double n1i = -S1 * d1r - S2 * d2r;
        f1r = m1r + n1r; f1i = m1i + n1i;
        f4r = m1r - n1r; f4i = m1i - n1i;

        double m2r = r0 + C2 * t1r + C1 * t2r;
        double m2i = i0 + C2 * t1i + C1 * t2i;
        double n2r = S2 * d1i - S1 * d2i;
        double n2i = -S2 * d1r + S1 * d2r;
        f2r = m2r + n2r; f2i = m2i + n2i;
        f3r = m2r - n2r; f3i = m2i - n2i;
    }

    public void Dispose()
    {
        lock (gate)
        {
            disposed = true;
        }
        Unload();
    }
}
