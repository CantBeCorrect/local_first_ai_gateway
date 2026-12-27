using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.Audio;

public interface IVadInferenceEngine : IDisposable
{
    bool IsAvailable { get; }
    float EvaluateFrame(ReadOnlySpan<float> frame512);
    void Reset();
}

/// <summary>
/// ONNX Runtime Silero VAD v5 (and v4 fallback) stateful 512-sample frame processor.
/// Thread-confined per audio session (CreateSession per active stream or cloned state).
/// </summary>
public sealed class OnnxSileroVadEngine : IVadInferenceEngine
{
    private const int ContextSamples = 64;
    private readonly InferenceSession? session;
    private readonly bool ownsSession;
    private readonly bool usesV5State;
    private readonly float[] state;
    private readonly float[] hState;
    private readonly float[] cState;
    private readonly float[] context = new float[ContextSamples];
    private readonly long[] srTensorData = [AudioConstants.SampleRate];

    public bool IsAvailable => session is not null;

    public OnnxSileroVadEngine(InferenceSession? sharedSession, bool ownsSession = false)
    {
        session = sharedSession;
        this.ownsSession = ownsSession;
        usesV5State = session is not null && session.InputMetadata.ContainsKey("state");
        state = new float[2 * 1 * 128];
        hState = new float[2 * 1 * 64];
        cState = new float[2 * 1 * 64];
    }

    public static InferenceSession? TryLoadSession(string modelPath, ILogger? log = null)
    {
        if (!File.Exists(modelPath)) return null;
        try
        {
            var opts = new Microsoft.ML.OnnxRuntime.SessionOptions
            {
                IntraOpNumThreads = 1,
                InterOpNumThreads = 1,
                GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL
            };
            return new InferenceSession(modelPath, opts);
        }
        catch (Exception ex)
        {
            log?.LogWarning("Failed to load Silero VAD ONNX session ({Type})", ex.GetType().Name);
            return null;
        }
    }

    public void Reset()
    {
        Array.Clear(state);
        Array.Clear(hState);
        Array.Clear(cState);
        Array.Clear(context);
    }

    public float EvaluateFrame(ReadOnlySpan<float> frame512)
    {
        if (session is null || frame512.Length != AudioConstants.SileroFrameSamples)
            return -1f;

        if (usesV5State)
        {
            // Silero VAD v5 prepends 64 samples of previous context -> [1, 576].
            var inputBuf = new float[ContextSamples + AudioConstants.SileroFrameSamples];
            context.AsSpan().CopyTo(inputBuf);
            frame512.CopyTo(inputBuf.AsSpan(ContextSamples));
            frame512.Slice(AudioConstants.SileroFrameSamples - ContextSamples, ContextSamples).CopyTo(context);

            var inputs = new List<NamedOnnxValue>(3)
            {
                NamedOnnxValue.CreateFromTensor("input", new DenseTensor<float>(inputBuf, [1, inputBuf.Length])),
                NamedOnnxValue.CreateFromTensor("state", new DenseTensor<float>(state, [2, 1, 128])),
                NamedOnnxValue.CreateFromTensor("sr", new DenseTensor<long>(srTensorData, [1]))
            };

            using var results = session.Run(inputs);
            float prob = 0f;
            foreach (var r in results)
            {
                if (r.Name == "output")
                    prob = r.AsEnumerable<float>().FirstOrDefault();
                else if (r.Name == "stateN")
                {
                    int i = 0;
                    foreach (var v in r.AsEnumerable<float>())
                        if (i < state.Length) state[i++] = v;
                }
            }
            return Math.Clamp(prob, 0f, 1f);
        }
        else
        {
            var inputBuf = frame512.ToArray();
            var inputs = new List<NamedOnnxValue>(4)
            {
                NamedOnnxValue.CreateFromTensor("input", new DenseTensor<float>(inputBuf, [1, inputBuf.Length])),
                NamedOnnxValue.CreateFromTensor("sr", new DenseTensor<long>(srTensorData, [1])),
                NamedOnnxValue.CreateFromTensor("h", new DenseTensor<float>(hState, [2, 1, 64])),
                NamedOnnxValue.CreateFromTensor("c", new DenseTensor<float>(cState, [2, 1, 64]))
            };

            using var results = session.Run(inputs);
            float prob = 0f;
            foreach (var r in results)
            {
                if (r.Name == "output")
                    prob = r.AsEnumerable<float>().FirstOrDefault();
                else if (r.Name == "hn")
                {
                    int i = 0;
                    foreach (var v in r.AsEnumerable<float>())
                        if (i < hState.Length) hState[i++] = v;
                }
                else if (r.Name == "cn")
                {
                    int i = 0;
                    foreach (var v in r.AsEnumerable<float>())
                        if (i < cState.Length) cState[i++] = v;
                }
            }
            return Math.Clamp(prob, 0f, 1f);
        }
    }

    public void Dispose()
    {
        if (ownsSession) session?.Dispose();
    }
}

public readonly record struct VadUpdate(
    bool StageAvailable,
    bool InSpeech,
    bool HasDetectedSpeech,
    bool PauseThresholdReached,
    bool SpeechResumed,
    float MaxProbability,
    double SpeechDurationMs,
    double SilenceDurationMs,
    double TotalAudioMs,
    double LastSpeechAudioMs);

/// <summary>
/// Stage 1: Silero VAD sub-millisecond speech/silence gate.
/// Processes arbitrary PCM chunks in 512-sample (32 ms) frames.
/// </summary>
public sealed class SileroVadStage
{
    private readonly IVadInferenceEngine engine;
    private readonly float threshold;
    private readonly double minSilenceMs;
    private readonly double minSpeechMs;
    private readonly float minSpeechRms;
    private readonly float[] pendingFrame = new float[AudioConstants.SileroFrameSamples];
    private int pendingCount;
    private bool inSpeech;
    private bool hasDetectedSpeech;
    private bool pauseNotifiedForCurrentSilence;
    private double pendingSpeechMs;
    private int pendingDipFrames;
    private double speechDurationMs;
    private double silenceDurationMs;
    private double totalAudioMs;
    private double lastSpeechAudioMs;
    private double relaxedSpeechMs;
    private double firstRelaxedSpeechAudioMs = -1;
    private double lastRelaxedSpeechAudioMs;
    private float peakProbability;
    private float lastProbability;
    private bool failedOpen;

    public bool IsAvailable => !failedOpen && engine.IsAvailable;
    public bool InSpeech => inSpeech;
    public bool HasDetectedSpeech => hasDetectedSpeech;
    public double SpeechDurationMs => speechDurationMs;
    public double SilenceDurationMs => silenceDurationMs;
    public double TotalAudioMs => totalAudioMs;
    public double LastSpeechAudioMs => lastSpeechAudioMs;
    public double RelaxedSpeechMs => relaxedSpeechMs;
    public double FirstRelaxedSpeechAudioMs => firstRelaxedSpeechAudioMs;
    public double LastRelaxedSpeechAudioMs => lastRelaxedSpeechAudioMs;
    public float PeakProbability => peakProbability;
    public float LastProbability => lastProbability;

    public SileroVadStage(
        IVadInferenceEngine engine,
        int thresholdPercent,
        int minSilenceMs,
        int minSpeechMs = 0,
        int minSpeechRmsDbfs = -96)
    {
        this.engine = engine;
        threshold = Math.Clamp(thresholdPercent, 10, 95) / 100f;
        this.minSilenceMs = Math.Clamp(minSilenceMs, 100, 2000);
        this.minSpeechMs = Math.Clamp(minSpeechMs, 0, 1000);
        minSpeechRms = minSpeechRmsDbfs <= -95 ? 0f : MathF.Pow(10f, Math.Clamp(minSpeechRmsDbfs, -90, -10) / 20f);
    }

    public VadUpdate ProcessFloatSamples(ReadOnlySpan<float> samples)
    {
        if (failedOpen || !engine.IsAvailable)
        {
            totalAudioMs += samples.Length * 1000.0 / AudioConstants.SampleRate;
            return new(false, false, false, false, false, 0f, speechDurationMs, silenceDurationMs, totalAudioMs, lastSpeechAudioMs);
        }

        bool pauseReached = false;
        bool speechResumed = false;
        float maxProb = 0f;

        int offset = 0;
        while (offset < samples.Length)
        {
            int needed = AudioConstants.SileroFrameSamples - pendingCount;
            int take = Math.Min(needed, samples.Length - offset);
            samples.Slice(offset, take).CopyTo(pendingFrame.AsSpan(pendingCount));
            pendingCount += take;
            offset += take;

            if (pendingCount == AudioConstants.SileroFrameSamples)
            {
                pendingCount = 0;
                float prob;
                try
                {
                    prob = engine.EvaluateFrame(pendingFrame);
                }
                catch
                {
                    failedOpen = true;
                    return new(false, inSpeech, hasDetectedSpeech, false, false, 0f, speechDurationMs, silenceDurationMs, totalAudioMs, lastSpeechAudioMs);
                }

                if (prob < 0f || !float.IsFinite(prob))
                {
                    failedOpen = true;
                    return new(false, inSpeech, hasDetectedSpeech, false, false, 0f, speechDurationMs, silenceDurationMs, totalAudioMs, lastSpeechAudioMs);
                }

                totalAudioMs += AudioConstants.SileroFrameMs;
                lastProbability = prob;
                if (prob > maxProb) maxProb = prob;
                if (prob > peakProbability) peakProbability = prob;

                float frameRms = minSpeechRms > 0f ? AudioDsp.ComputeRms(pendingFrame) : 1f;
                float relaxedProbThreshold = MathF.Max(0.25f, threshold * 0.6f);
                float relaxedMinRms = minSpeechRms * 0.5f;
                if (prob >= relaxedProbThreshold && frameRms >= relaxedMinRms)
                {
                    if (firstRelaxedSpeechAudioMs < 0) firstRelaxedSpeechAudioMs = totalAudioMs;
                    relaxedSpeechMs += AudioConstants.SileroFrameMs;
                    lastRelaxedSpeechAudioMs = totalAudioMs;
                }

                bool isSpeechFrame = prob >= threshold && frameRms >= minSpeechRms;
                if (isSpeechFrame)
                {
                    if (!hasDetectedSpeech)
                    {
                        pendingDipFrames = 0;
                        pendingSpeechMs += AudioConstants.SileroFrameMs;
                        inSpeech = true;
                        if (pendingSpeechMs >= minSpeechMs)
                        {
                            hasDetectedSpeech = true;
                            speechDurationMs += pendingSpeechMs;
                            silenceDurationMs = 0;
                            pauseNotifiedForCurrentSilence = false;
                            lastSpeechAudioMs = totalAudioMs;
                        }
                    }
                    else
                    {
                        if (!inSpeech)
                            speechResumed = true;
                        inSpeech = true;
                        speechDurationMs += AudioConstants.SileroFrameMs;
                        silenceDurationMs = 0;
                        pauseNotifiedForCurrentSilence = false;
                        lastSpeechAudioMs = totalAudioMs;
                    }
                }
                else
                {
                    inSpeech = false;
                    if (!hasDetectedSpeech)
                    {
                        // Tolerate a single isolated 32ms dip (e.g. voiceless consonant or brief AEC dip)
                        // during onset, while still resetting cleanly on >=2 non-speech frames so brief clicks never latch.
                        if (pendingSpeechMs > 0)
                        {
                            pendingDipFrames++;
                            if (pendingDipFrames >= 2)
                            {
                                pendingSpeechMs = 0;
                                pendingDipFrames = 0;
                            }
                        }
                    }
                    else
                    {
                        silenceDurationMs += AudioConstants.SileroFrameMs;
                        if (!pauseNotifiedForCurrentSilence && silenceDurationMs >= minSilenceMs)
                        {
                            pauseNotifiedForCurrentSilence = true;
                            pauseReached = true;
                        }
                    }
                }
            }
        }

        return new(true, inSpeech, hasDetectedSpeech, pauseReached, speechResumed, maxProb, speechDurationMs, silenceDurationMs, totalAudioMs, lastSpeechAudioMs);
    }
}
