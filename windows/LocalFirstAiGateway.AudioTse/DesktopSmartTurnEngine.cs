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
    private int cachedMelMels;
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
        const int fftSize = 512;
        const int nFreqs = fftSize / 2 + 1;

        cachedHannWindow ??= BuildHannWindow(nFft);
        if (cachedMelBank is null || cachedMelMels != nMels)
        {
            cachedMelBank = BuildMelFilterbank(nMels, fftSize, SampleRate);
            cachedMelMels = nMels;
        }

        var window = cachedHannWindow;
        var melBank = cachedMelBank;

        int rawFrames = samples.Length >= nFft ? 1 + (samples.Length - nFft) / hopLength : 1;
        int numFrames = fixedFrames;
        var output = new float[nMels * numFrames];
        var real = new double[fftSize];
        var imag = new double[fftSize];
        var power = new double[nFreqs];

        float maxLogMel = float.NegativeInfinity;
        int framesToCompute = Math.Min(numFrames, rawFrames);

        for (int f = 0; f < framesToCompute; f++)
        {
            Array.Clear(real);
            Array.Clear(imag);
            int start = f * hopLength;
            int copyLen = Math.Min(nFft, Math.Max(0, samples.Length - start));
            for (int i = 0; i < copyLen; i++)
                real[i] = samples[start + i] * window[i];

            FftInPlace(real, imag);
            for (int k = 0; k < nFreqs; k++)
                power[k] = real[k] * real[k] + imag[k] * imag[k];

            for (int m = 0; m < nMels; m++)
            {
                double energy = 0;
                int offset = m * nFreqs;
                for (int k = 0; k < nFreqs; k++)
                    energy += melBank[offset + k] * power[k];
                float val = (float)Math.Log10(Math.Max(energy, 1e-10));
                output[m * numFrames + f] = val;
                if (val > maxLogMel) maxLogMel = val;
            }
        }

        if (!float.IsFinite(maxLogMel)) maxLogMel = 0f;
        float floor = maxLogMel - 8.0f;
        for (int i = 0; i < output.Length; i++)
            output[i] = (Math.Max(output[i], floor) + 4.0f) / 4.0f;

        return output;
    }

    private static double[] BuildHannWindow(int size)
    {
        var w = new double[size];
        for (int i = 0; i < size; i++)
            w[i] = 0.5 * (1.0 - Math.Cos(2.0 * Math.PI * i / size));
        return w;
    }

    private static double[] BuildMelFilterbank(int nMels, int fftSize, int sampleRate)
    {
        static double HzToMel(double hz) => 2595.0 * Math.Log10(1.0 + hz / 700.0);
        static double MelToHz(double mel) => 700.0 * (Math.Pow(10.0, mel / 2595.0) - 1.0);

        int nFreqs = fftSize / 2 + 1;
        var bank = new double[nMels * nFreqs];
        double melMin = HzToMel(0.0);
        double melMax = HzToMel(sampleRate / 2.0);
        var binPoints = new int[nMels + 2];
        for (int i = 0; i < binPoints.Length; i++)
        {
            double mel = melMin + (melMax - melMin) * i / (nMels + 1);
            double hz = MelToHz(mel);
            binPoints[i] = Math.Clamp((int)Math.Floor((fftSize + 1) * hz / sampleRate), 0, nFreqs - 1);
        }

        for (int m = 0; m < nMels; m++)
        {
            int left = binPoints[m];
            int center = binPoints[m + 1];
            int right = binPoints[m + 2];
            int offset = m * nFreqs;
            if (center > left)
            {
                for (int k = left; k < center; k++)
                    bank[offset + k] = (double)(k - left) / (center - left);
            }
            if (right > center)
            {
                for (int k = center; k <= right; k++)
                    bank[offset + k] = (double)(right - k) / (right - center);
            }
            if (center == left && center == right)
                bank[offset + center] = 1.0;
        }
        return bank;
    }

    private static void FftInPlace(double[] real, double[] imag)
    {
        int n = real.Length;
        int j = 0;
        for (int i = 1; i < n; i++)
        {
            int bit = n >> 1;
            for (; (j & bit) != 0; bit >>= 1) j ^= bit;
            j ^= bit;
            if (i < j)
            {
                (real[i], real[j]) = (real[j], real[i]);
                (imag[i], imag[j]) = (imag[j], imag[i]);
            }
        }

        for (int len = 2; len <= n; len <<= 1)
        {
            double angle = -2.0 * Math.PI / len;
            double wLenRe = Math.Cos(angle);
            double wLenIm = Math.Sin(angle);
            int half = len >> 1;
            for (int i = 0; i < n; i += len)
            {
                double wRe = 1.0, wIm = 0.0;
                for (int k = 0; k < half; k++)
                {
                    int uIdx = i + k;
                    int vIdx = uIdx + half;
                    double uRe = real[uIdx], uIm = imag[uIdx];
                    double vRe = real[vIdx] * wRe - imag[vIdx] * wIm;
                    double vIm = real[vIdx] * wIm + imag[vIdx] * wRe;
                    real[uIdx] = uRe + vRe;
                    imag[uIdx] = uIm + vIm;
                    real[vIdx] = uRe - vRe;
                    imag[vIdx] = uIm - vIm;
                    double nextRe = wRe * wLenRe - wIm * wLenIm;
                    wIm = wRe * wLenIm + wIm * wLenRe;
                    wRe = nextRe;
                }
            }
        }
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
