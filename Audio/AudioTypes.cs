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
    public const int TseChunkSamples = SampleRate * 250 / 1000; // 250 ms (4000 samples)
    public const int TseChunkBytes = TseChunkSamples * BytesPerSample;
}

public static class EndpointReasons
{
    public const string SmartTurn = "smart_turn";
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
    string? VoiceSessionId = null);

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
    string? SmartTurnBackend = null);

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

public sealed record AudioGpuTseEligibility(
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
    string? SmartTurnBackend = null);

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
    /// Computes an [nMels, numFrames] Whisper/WeSpeaker-compatible log-Mel spectrogram.
    /// Zero external native DSP dependencies.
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
                float val = whisperNormalization
                    ? (float)Math.Log10(Math.Max(energy, 1e-10))
                    : (float)Math.Log(Math.Max(energy, 1e-10));
                output[m * numFrames + f] = val;
                if (val > maxLogMel) maxLogMel = val;
            }
        }

        if (whisperNormalization)
        {
            if (!float.IsFinite(maxLogMel)) maxLogMel = 0f;
            float floor = maxLogMel - 8.0f;
            for (int i = 0; i < output.Length; i++)
                output[i] = (Math.Max(output[i], floor) + 4.0f) / 4.0f;
        }
        else if (numFrames > 1)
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
