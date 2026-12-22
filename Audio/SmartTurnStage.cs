using System.Diagnostics;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.Audio;

public enum SmartTurnOutcome
{
    Complete,
    Incomplete,
    TimedOut,
    Unavailable
}

public readonly record struct SmartTurnResult(
    SmartTurnOutcome Outcome,
    float Probability,
    double ElapsedMs);

public interface ISmartTurnInferenceEngine
{
    bool IsAvailable { get; }
    Task<float> PredictEndOfTurnAsync(ReadOnlyMemory<float> trailingAudio16k, CancellationToken ct);
}

/// <summary>
/// ONNX Runtime Smart Turn v3 prosodic/semantic end-of-turn detector (Proxmox CPU).
/// Automatically adapts to log-mel [1, 80, 800] or raw waveform [1, N] model input signatures.
/// </summary>
public sealed class OnnxSmartTurnEngine : ISmartTurnInferenceEngine, IDisposable
{
    private readonly InferenceSession? session;
    private readonly string? inputName;
    private readonly int[]? inputDims;
    private readonly bool expectsMelSpectrogram;
    private readonly SemaphoreSlim runLock = new(1, 1);

    public bool IsAvailable => session is not null && inputName is not null;

    public OnnxSmartTurnEngine(InferenceSession? session)
    {
        this.session = session;
        if (session is not null && session.InputMetadata.Count > 0)
        {
            var first = session.InputMetadata.First();
            inputName = first.Key;
            inputDims = first.Value.Dimensions;
            expectsMelSpectrogram = inputDims.Length == 3 && (inputDims[1] == 80 || inputDims[1] == 128);
        }
    }

    public static InferenceSession? TryLoadSession(string modelPath, ILogger? log = null)
    {
        if (!File.Exists(modelPath)) return null;
        try
        {
            var opts = new Microsoft.ML.OnnxRuntime.SessionOptions
            {
                IntraOpNumThreads = Math.Clamp(Environment.ProcessorCount / 2, 1, 4),
                InterOpNumThreads = 1,
                GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL
            };
            return new InferenceSession(modelPath, opts);
        }
        catch (Exception ex)
        {
            log?.LogWarning("Failed to load Smart Turn ONNX session ({Type})", ex.GetType().Name);
            return null;
        }
    }

    public async Task<float> PredictEndOfTurnAsync(ReadOnlyMemory<float> trailingAudio16k, CancellationToken ct)
    {
        if (session is null || inputName is null) return -1f;
        await runLock.WaitAsync(ct);
        try
        {
            return await Task.Run(() => RunInference(trailingAudio16k.Span), ct);
        }
        finally
        {
            runLock.Release();
        }
    }

    private float RunInference(ReadOnlySpan<float> audio)
    {
        if (session is null || inputName is null) return -1f;

        // Trim or left-pad to at most 8 seconds (128,000 samples).
        int maxSamples = AudioConstants.SmartTurnMaxWindowSamples;
        var window = new float[maxSamples];
        if (audio.Length >= maxSamples)
        {
            audio.Slice(audio.Length - maxSamples, maxSamples).CopyTo(window);
        }
        else if (audio.Length > 0)
        {
            // Right-align trailing speech so the pause sits at the end of the 8s window.
            audio.CopyTo(window.AsSpan(maxSamples - audio.Length));
        }

        DenseTensor<float> tensor;
        if (expectsMelSpectrogram && inputDims is { Length: 3 })
        {
            int nMels = inputDims[1] > 0 ? inputDims[1] : 80;
            int frames = inputDims[2] > 0 ? inputDims[2] : 800;
            var mel = AudioDsp.ComputeLogMelSpectrogram(
                window,
                nFft: 400,
                hopLength: 160,
                nMels: nMels,
                sampleRate: AudioConstants.SampleRate,
                fixedFrames: frames,
                whisperNormalization: true);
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
            // If output looks like a logit outside [0, 1], apply sigmoid.
            if (raw < 0f || raw > 1f)
                raw = 1f / (1f + MathF.Exp(-raw));
        }
        else
        {
            // 2-class logits [incomplete, complete] -> softmax probability for class 1.
            float m = MathF.Max(values[0], values[1]);
            float e0 = MathF.Exp(values[0] - m);
            float e1 = MathF.Exp(values[1] - m);
            raw = e1 / (e0 + e1);
        }
        return float.IsFinite(raw) ? Math.Clamp(raw, 0f, 1f) : -1f;
    }

    public void Dispose()
    {
        session?.Dispose();
        runLock.Dispose();
    }
}

/// <summary>
/// Stage 2: Smart Turn prosodic/semantic end-of-turn detector.
/// Runs only on pauses >= min_silence_ms and fails open within timeout_ms.
/// </summary>
public sealed class SmartTurnStage
{
    private readonly ISmartTurnInferenceEngine engine;
    private readonly float threshold;
    private readonly TimeSpan timeout;

    public bool IsAvailable => engine.IsAvailable;

    public SmartTurnStage(ISmartTurnInferenceEngine engine, int thresholdPercent, int timeoutMs)
    {
        this.engine = engine;
        threshold = Math.Clamp(thresholdPercent, 20, 95) / 100f;
        timeout = TimeSpan.FromMilliseconds(Math.Clamp(timeoutMs, 30, 1000));
    }

    public async Task<SmartTurnResult> EvaluatePauseAsync(ReadOnlyMemory<float> trailingAudio16k, CancellationToken ct)
    {
        if (!engine.IsAvailable)
            return new(SmartTurnOutcome.Unavailable, 0f, 0);

        var started = Stopwatch.GetTimestamp();
        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeoutCts.CancelAfter(timeout);

        try
        {
            var inferenceTask = engine.PredictEndOfTurnAsync(trailingAudio16k, timeoutCts.Token);
            var completed = await Task.WhenAny(inferenceTask, Task.Delay(timeout, ct));
            double elapsedMs = Stopwatch.GetElapsedTime(started).TotalMilliseconds;

            if (!ReferenceEquals(completed, inferenceTask))
            {
                timeoutCts.Cancel();
                return new(SmartTurnOutcome.TimedOut, 0f, Math.Round(elapsedMs, 2));
            }

            float prob = await inferenceTask;
            elapsedMs = Stopwatch.GetElapsedTime(started).TotalMilliseconds;
            if (prob < 0f || !float.IsFinite(prob))
                return new(SmartTurnOutcome.Unavailable, 0f, Math.Round(elapsedMs, 2));

            var outcome = prob >= threshold ? SmartTurnOutcome.Complete : SmartTurnOutcome.Incomplete;
            return new(outcome, prob, Math.Round(elapsedMs, 2));
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            return new(SmartTurnOutcome.TimedOut, 0f, Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2));
        }
        catch (Exception) when (!ct.IsCancellationRequested)
        {
            return new(SmartTurnOutcome.Unavailable, 0f, Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2));
        }
    }
}
