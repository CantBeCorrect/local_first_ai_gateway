using System.Buffers.Binary;
using System.Numerics;

namespace LocalFirstAiGateway.Audio;

public static class AudioConstants
{
    public const int SampleRate = 16_000;
    public const int Channels = 1;
    public const int BitsPerSample = 16;
    public const int BytesPerSample = BitsPerSample / 8;
    public const int BytesPerSecond = SampleRate * Channels * BytesPerSample;
    public const int SileroFrameSamples = 512;
    public const int SileroFrameBytes = SileroFrameSamples * BytesPerSample;
    public const double SileroFrameMs = (double)SileroFrameSamples * 1000.0 / SampleRate; // 32.0 ms
    public const int SmartTurnMaxWindowSamples = SampleRate * 8; // 8 seconds
    public const int SpeakerCheckStepSamples = SampleRate / 2; // 500 ms
    public const int SpeakerWindowSamples = SampleRate; // 1000 ms
}

public static class EndpointReasons
{
    public const string SmartTurn = "smart_turn";
    public const string SmartTurnMaxWait = "smart_turn_max_wait";
    public const string SpeakerChange = "speaker_change";
    public const string SileroSilence = "silero_silence";
    public const string MaxListenTimeout = "max_listen_timeout";
    public const string UpstreamEof = "upstream_eof";
    public const string DisabledPassthrough = "disabled_passthrough";
}

public sealed record AudioStreamRequest(
    string? Language,
    int SampleRate,
    string? SatelliteEntity,
    string? ConversationId,
    string? VoiceRunId,
    string? UpstreamSttEndpointOverride,
    string? VoiceSessionId = null, long CaptureGeneration = 0);

public sealed record SttSelection(bool DesktopReady, bool DesktopAttempted, double? DesktopElapsedMs,
    string Reason, int GraceMs, double? WyomingElapsedMs = null, double? BackupHeldMs = null);

public sealed record PauseDiagnostics(int Holds, int Resumes, int Timeouts, int DesktopMisses);

public sealed record AudioPreviewDiagnostics(
    double? StartOffsetMs = null,
    double? ElapsedMs = null,
    int Attempts = 0,
    bool Reused = false,
    string? Reason = null);

public sealed record AudioPipelineResult(
    string Text,
    string EndpointReason,
    double ListenMs,
    double EndpointLatencyMs,
    double? SmartTurnMs,
    double? SpeakerGateMs,
    bool GpuTseUsed,
    string? GpuTseSkipReason,
    double UpstreamSttMs,
    long AudioBytesReceived,
    long AudioBytesSentToStt,
    string[] StagesExecuted,
    string? SttBackend = null,
    string? SmartTurnBackend = null,
    double? SmartTurnProbability = null,
    int? SmartTurnEvaluations = null, PauseDiagnostics? Pauses = null, SttSelection? Selection = null,
    double? LastSpeechOffsetMs = null, AudioPreviewDiagnostics? Preview = null);

public sealed record AudioModelFileStatus(
    string Key,
    string FileName,
    string State,
    bool Verified,
    long SizeBytes,
    string? Sha256,
    string? Error);

public sealed record AudioStatusSnapshot(
    bool PipelineEnabled,
    bool GpuTseActive,
    string? GpuTseSkipReason,
    string? LastEndpointReason,
    double? LastEndpointLatencyMs,
    DateTimeOffset? LastTurnUtc,
    int ModelsReady,
    int ModelsTotal,
    AudioModelFileStatus[] Models,
    bool DesktopSttReady = false,
    string? LastSttBackend = null,
    string? LastSmartTurnBackend = null,
    bool DesktopSmartTurnReady = false,
    string? DesktopSttModel = null,
    bool DesktopSttGpuLoaded = false);

public sealed record VoxLockEligibility(
    bool Eligible,
    string? SkipReason,
    string? EndpointUrl,
    string? BearerToken,
    long? FreeVramMiB);

public sealed record AudioTelemetryRecord(
    string? SatelliteEntity,
    string? ConversationId,
    string? VoiceRunId,
    string EndpointReason,
    double ListenMs,
    double EndpointLatencyMs,
    double? SmartTurnMs,
    double? SpeakerGateMs,
    bool GpuTseUsed,
    string? GpuTseSkipReason,
    double UpstreamSttMs,
    string? VoiceSessionId = null,
    byte[]? UnprocessedPcm = null,
    byte[]? ProcessedPcm = null,
    string? SttBackend = null,
    string? SmartTurnBackend = null,
    double? SmartTurnProbability = null,
    int? SmartTurnEvaluations = null, long CaptureGeneration = 0, PauseDiagnostics? Pauses = null, SttSelection? Selection = null, AudioPreviewDiagnostics? Preview = null);

public static class AudioDsp
{
    public static int Pcm16ToFloat32(ReadOnlySpan<byte> pcm, Span<float> dst)
    {
        int samples = Math.Min(pcm.Length / 2, dst.Length);
        const float scale = 1.0f / 32768.0f;
        for (int i = 0; i < samples; i++)
        {
            short s = BinaryPrimitives.ReadInt16LittleEndian(pcm.Slice(i * 2, 2));
            dst[i] = s * scale;
        }
        return samples;
    }

    public static float[] Pcm16ToFloat32Array(ReadOnlySpan<byte> pcm)
    {
        int samples = pcm.Length / 2;
        var result = new float[samples];
        Pcm16ToFloat32(pcm, result);
        return result;
    }

    public static byte[] Float32ToPcm16Array(ReadOnlySpan<float> samples)
    {
        var bytes = new byte[samples.Length * 2];
        for (int i = 0; i < samples.Length; i++)
        {
            float clamped = Math.Clamp(samples[i], -1.0f, 1.0f);
            short val = (short)Math.Round(clamped * 32767.0f);
            BinaryPrimitives.WriteInt16LittleEndian(bytes.AsSpan(i * 2, 2), val);
        }
        return bytes;
    }

    public static byte[] WrapPcm16AsWav(
        ReadOnlySpan<byte> pcm16,
        int sampleRate = AudioConstants.SampleRate,
        short channels = AudioConstants.Channels,
        short bitsPerSample = AudioConstants.BitsPerSample)
    {
        int dataLen = pcm16.Length - (pcm16.Length % 2);
        var wav = new byte[44 + dataLen];
        var span = wav.AsSpan();
        // RIFF header
        span[0] = (byte)'R'; span[1] = (byte)'I'; span[2] = (byte)'F'; span[3] = (byte)'F';
        BinaryPrimitives.WriteInt32LittleEndian(span.Slice(4, 4), 36 + dataLen);
        span[8] = (byte)'W'; span[9] = (byte)'A'; span[10] = (byte)'V'; span[11] = (byte)'E';
        // fmt chunk
        span[12] = (byte)'f'; span[13] = (byte)'m'; span[14] = (byte)'t'; span[15] = (byte)' ';
        BinaryPrimitives.WriteInt32LittleEndian(span.Slice(16, 4), 16);
        BinaryPrimitives.WriteInt16LittleEndian(span.Slice(20, 2), 1); // PCM
        BinaryPrimitives.WriteInt16LittleEndian(span.Slice(22, 2), channels);
        BinaryPrimitives.WriteInt32LittleEndian(span.Slice(24, 4), sampleRate);
        int byteRate = sampleRate * channels * (bitsPerSample / 8);
        BinaryPrimitives.WriteInt32LittleEndian(span.Slice(28, 4), byteRate);
        short blockAlign = (short)(channels * (bitsPerSample / 8));
        BinaryPrimitives.WriteInt16LittleEndian(span.Slice(32, 2), blockAlign);
        BinaryPrimitives.WriteInt16LittleEndian(span.Slice(34, 2), bitsPerSample);
        // data chunk
        span[36] = (byte)'d'; span[37] = (byte)'a'; span[38] = (byte)'t'; span[39] = (byte)'a';
        BinaryPrimitives.WriteInt32LittleEndian(span.Slice(40, 4), dataLen);
        pcm16.Slice(0, dataLen).CopyTo(span.Slice(44));
        return wav;
    }

    public static float ComputeRms(ReadOnlySpan<float> samples)
    {
        if (samples.IsEmpty) return 0f;
        double sum = 0;
        for (int i = 0; i < samples.Length; i++)
        {
            double v = samples[i];
            sum += v * v;
        }
        return (float)Math.Sqrt(sum / samples.Length);
    }

    public static float[] L2Normalize(ReadOnlySpan<float> vector)
    {
        var normalized = new float[vector.Length];
        double normSq = 0;
        for (int i = 0; i < vector.Length; i++)
            normSq += (double)vector[i] * vector[i];
        if (normSq <= 1e-12) return normalized;
        float invNorm = (float)(1.0 / Math.Sqrt(normSq));
        for (int i = 0; i < vector.Length; i++)
            normalized[i] = vector[i] * invNorm;
        return normalized;
    }

    public static float CosineSimilarity(ReadOnlySpan<float> a, ReadOnlySpan<float> b)
    {
        if (a.Length == 0 || a.Length != b.Length) return 0f;
        double dot = 0, normA = 0, normB = 0;
        for (int i = 0; i < a.Length; i++)
        {
            double va = a[i];
            double vb = b[i];
            dot += va * vb;
            normA += va * va;
            normB += vb * vb;
        }
        double denom = Math.Sqrt(normA) * Math.Sqrt(normB);
        if (denom <= 1e-12) return 0f;
        return (float)Math.Clamp(dot / denom, -1.0, 1.0);
    }

    /// <summary>
    /// Computes an [nMels, numFrames] Whisper (Slaney mel + 400-pt FFT + reflect center pad) or
    /// WeSpeaker-compatible (HTK + CMVN) log-Mel spectrogram. Zero external native DSP dependencies.
    /// </summary>
    public static float[] ComputeLogMelSpectrogram(
        ReadOnlySpan<float> samples,
        int nFft = 400,
        int hopLength = 160,
        int nMels = 80,
        int sampleRate = AudioConstants.SampleRate,
        int? fixedFrames = null,
        bool whisperNormalization = false)
    {
        if (whisperNormalization)
            return ComputeWhisperLogMelSpectrogram(samples, nFft, hopLength, nMels, sampleRate, fixedFrames);

        int fftSize = 1;
        while (fftSize < nFft) fftSize <<= 1;
        int nFreqs = fftSize / 2 + 1;

        int rawFrames = samples.Length >= nFft ? 1 + (samples.Length - nFft) / hopLength : 1;
        int numFrames = fixedFrames ?? rawFrames;

        var window = BuildHannWindow(nFft);
        var melBank = BuildMelFilterbank(nMels, fftSize, sampleRate);
        var output = new float[nMels * numFrames];
        var real = new double[fftSize];
        var imag = new double[fftSize];
        var power = new double[nFreqs];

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
                output[m * numFrames + f] = (float)Math.Log(Math.Max(energy, 1e-10));
            }
        }

        if (numFrames > 1)
        {
            // Per-mel-bin CMVN (zero-mean) expected by WeSpeaker ECAPA-TDNN/ResNet fbank models.
            for (int m = 0; m < nMels; m++)
            {
                int row = m * numFrames;
                double mean = 0;
                for (int f = 0; f < framesToCompute; f++) mean += output[row + f];
                mean /= Math.Max(1, framesToCompute);
                for (int f = 0; f < framesToCompute; f++) output[row + f] -= (float)mean;
            }
        }

        return output;
    }

    private sealed class WhisperMelCache
    {
        public readonly int NMels;
        public readonly int NFft;
        public readonly int SampleRate;
        public readonly double[] HannWindow;
        public readonly double[] MelWeights;
        public readonly int[] MelBinStart;
        public readonly int[] MelBinEnd;

        public WhisperMelCache(int nMels, int nFft, int sampleRate)
        {
            NMels = nMels;
            NFft = nFft;
            SampleRate = sampleRate;
            HannWindow = BuildHannWindow(nFft);
            (MelWeights, MelBinStart, MelBinEnd) = BuildSlaneyMelFilterbank(nMels, nFft, sampleRate);
        }
    }

    private static readonly object WhisperCacheGate = new();
    private static WhisperMelCache? cachedWhisperMel;
    private static readonly (double[] W400Re, double[] W400Im, double[] W25Re, double[] W25Im) Fft400Twiddles = BuildFft400Twiddles();

    /// <summary>
    /// Exact OpenAI Whisper / HuggingFace WhisperFeatureExtractor log-Mel spectrogram:
    /// center reflect padding (pad = nFft / 2), periodic Hann window, exact nFft-point DFT
    /// (accelerated with a mixed-radix 16x5x5 FFT for nFft = 400), Slaney mel scale with
    /// Slaney area normalization, log10 floor clamping (max - 8.0), and (x + 4.0) / 4.0 scaling.
    /// </summary>
    public static float[] ComputeWhisperLogMelSpectrogram(
        ReadOnlySpan<float> samples,
        int nFft = 400,
        int hopLength = 160,
        int nMels = 80,
        int sampleRate = AudioConstants.SampleRate,
        int? fixedFrames = null)
    {
        WhisperMelCache cache;
        lock (WhisperCacheGate)
        {
            if (cachedWhisperMel is null || cachedWhisperMel.NMels != nMels || cachedWhisperMel.NFft != nFft || cachedWhisperMel.SampleRate != sampleRate)
                cachedWhisperMel = new WhisperMelCache(nMels, nFft, sampleRate);
            cache = cachedWhisperMel;
        }

        int nFreqs = nFft / 2 + 1;
        int pad = nFft / 2;
        int paddedLen = samples.Length + 2 * pad;
        int stftFrames = paddedLen >= nFft ? 1 + (paddedLen - nFft) / hopLength : 1;
        // Whisper drops the trailing center-padded frame (stft[:, :-1]) so 128,000 samples -> 800 frames.
        int whisperFrames = Math.Max(1, stftFrames - 1);
        int numFrames = fixedFrames ?? whisperFrames;
        int framesToCompute = Math.Min(numFrames, whisperFrames);

        var output = new float[nMels * numFrames];
        const float SilenceLog10 = -10.0f; // log10(1e-10)
        Array.Fill(output, SilenceLog10);

        var window = cache.HannWindow;
        var melWeights = cache.MelWeights;
        var melStart = cache.MelBinStart;
        var melEnd = cache.MelBinEnd;

        var frame = new double[nFft];
        var power = new double[nFreqs];
        var stageRe = nFft == 400 ? new double[400] : Array.Empty<double>();
        var stageIm = nFft == 400 ? new double[400] : Array.Empty<double>();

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

            if (nFft == 400)
                ComputePowerSpectrum400(frame, power, stageRe, stageIm);
            else
                ComputePowerSpectrumDirect(frame, power, nFft);

            for (int m = 0; m < nMels; m++)
            {
                double energy = 0;
                int rowOffset = m * nFreqs;
                int kStart = melStart[m];
                int kEnd = melEnd[m];
                for (int k = kStart; k <= kEnd; k++)
                    energy += melWeights[rowOffset + k] * power[k];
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

    /// <summary>
    /// Exact 400-point real-to-power-spectrum via Cooley-Tukey mixed-radix 16 x (5 x 5) FFT.
    /// Produces |X[k]|^2 for k = 0..200 matching the direct 400-point DFT to machine precision.
    /// </summary>
    public static void ComputePowerSpectrum400(ReadOnlySpan<double> realInput, Span<double> powerOut, double[] stageRe, double[] stageIm)
    {
        var (w400Re, w400Im, w25Re, w25Im) = Fft400Twiddles;
        Span<double> r16 = stackalloc double[16];
        Span<double> i16 = stackalloc double[16];

        // Stage 1: 25 independent 16-point real FFTs + W_400^(k1 * n2) twiddle multiply.
        for (int n2 = 0; n2 < 25; n2++)
        {
            // Bit-reversed load of x[25 * n1 + n2] for n1 = 0..15.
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

        // Stage 2: 16 independent 25-point complex FFTs (5 x 5) -> X[k1 + 16 * k2] for k <= 200.
        Span<double> tRe = stackalloc double[25];
        Span<double> tIm = stackalloc double[25];
        Span<double> outRe = stackalloc double[25];
        Span<double> outIm = stackalloc double[25];

        for (int k1 = 0; k1 < 16; k1++)
        {
            int row = k1 * 25;
            // 5-point DFTs along a = 0..4 for each b = 0..4, then multiply by W_25^(c * b).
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

            // 5-point DFTs along b = 0..4 for each c = 0..4 -> k2 = c + 5 * d.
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
        // Stage len=2
        for (int i = 0; i < 16; i += 2)
        {
            double ur = re[i], ui = im[i], vr = re[i + 1], vi = im[i + 1];
            re[i] = ur + vr; im[i] = ui + vi;
            re[i + 1] = ur - vr; im[i + 1] = ui - vi;
        }
        // Stage len=4 (twiddles: 1, -i)
        for (int i = 0; i < 16; i += 4)
        {
            double u0r = re[i], u0i = im[i], v0r = re[i + 2], v0i = im[i + 2];
            re[i] = u0r + v0r; im[i] = u0i + v0i;
            re[i + 2] = u0r - v0r; im[i + 2] = u0i - v0i;

            double u1r = re[i + 1], u1i = im[i + 1], v1r = im[i + 3], v1i = -re[i + 3];
            re[i + 1] = u1r + v1r; im[i + 1] = u1i + v1i;
            re[i + 3] = u1r - v1r; im[i + 3] = u1i - v1i;
        }
        // Stage len=8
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
        // Stage len=16
        const double C1 = 0.92387953251128675613; // cos(pi/8)
        const double S1 = 0.38268343236508977173; // sin(pi/8)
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
        const double C1 = 0.30901699437494742410;  // cos(2*pi/5)
        const double S1 = 0.95105651629515357212;  // sin(2*pi/5)
        const double C2 = -0.80901699437494742410; // cos(4*pi/5)
        const double S2 = 0.58778525229247312917;  // sin(4*pi/5)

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

    private static void ComputePowerSpectrumDirect(ReadOnlySpan<double> realInput, Span<double> powerOut, int nFft)
    {
        int nFreqs = nFft / 2 + 1;
        double twoPiOverN = -2.0 * Math.PI / nFft;
        for (int k = 0; k < nFreqs; k++)
        {
            double re = 0, im = 0;
            double step = twoPiOverN * k;
            for (int n = 0; n < nFft; n++)
            {
                double a = step * n;
                re += realInput[n] * Math.Cos(a);
                im += realInput[n] * Math.Sin(a);
            }
            powerOut[k] = re * re + im * im;
        }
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
}
