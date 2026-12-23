using System.Diagnostics;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;

namespace LocalFirstAiGateway.Audio;

public interface ISpeakerEmbeddingEngine
{
    bool IsAvailable { get; }
    Task<float[]?> ExtractEmbeddingAsync(ReadOnlyMemory<float> audio16k, CancellationToken ct);
}

/// <summary>
/// ONNX Runtime WeSpeaker / ECAPA-TDNN speaker embedding extractor (Proxmox CPU).
/// Automatically handles [1, T, 80] (WeSpeaker Fbank), [1, 80, T], or [1, N] raw waveform inputs.
/// </summary>
public sealed class OnnxSpeakerEmbeddingEngine : ISpeakerEmbeddingEngine, IDisposable
{
    private readonly InferenceSession? session;
    private readonly string? inputName;
    private readonly int[]? inputDims;
    private readonly SemaphoreSlim runLock = new(1, 1);

    public bool IsAvailable => session is not null && inputName is not null;

    public OnnxSpeakerEmbeddingEngine(InferenceSession? session)
    {
        this.session = session;
        if (session is not null && session.InputMetadata.Count > 0)
        {
            var first = session.InputMetadata.First();
            inputName = first.Key;
            inputDims = first.Value.Dimensions;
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
            log?.LogWarning("Failed to load WeSpeaker ONNX session ({Type})", ex.GetType().Name);
            return null;
        }
    }

    public async Task<float[]?> ExtractEmbeddingAsync(ReadOnlyMemory<float> audio16k, CancellationToken ct)
    {
        if (session is null || inputName is null || audio16k.Length < 400) return null;
        await runLock.WaitAsync(ct);
        try
        {
            return await Task.Run(() => RunInference(audio16k.Span), ct);
        }
        finally
        {
            runLock.Release();
        }
    }

    private float[]? RunInference(ReadOnlySpan<float> audio)
    {
        if (session is null || inputName is null) return null;

        DenseTensor<float> tensor;
        if (inputDims is { Length: 3 })
        {
            int nMels = inputDims[2] == 80 ? 80 : (inputDims[1] == 80 ? 80 : 80);
            bool timeFirst = inputDims[2] == 80 || (inputDims[1] <= 0 && inputDims[2] > 0);
            int numFrames = Math.Max(1, 1 + Math.Max(0, audio.Length - 400) / 160);
            var mel = AudioDsp.ComputeLogMelSpectrogram(
                audio,
                nFft: 400,
                hopLength: 160,
                nMels: nMels,
                sampleRate: AudioConstants.SampleRate,
                fixedFrames: numFrames,
                whisperNormalization: false);

            if (timeFirst)
            {
                // Transpose [nMels, numFrames] -> [1, numFrames, nMels] for WeSpeaker ECAPA-TDNN.
                var transposed = new float[numFrames * nMels];
                for (int m = 0; m < nMels; m++)
                    for (int f = 0; f < numFrames; f++)
                        transposed[f * nMels + m] = mel[m * numFrames + f];
                tensor = new DenseTensor<float>(transposed, [1, numFrames, nMels]);
            }
            else
            {
                tensor = new DenseTensor<float>(mel, [1, nMels, numFrames]);
            }
        }
        else
        {
            tensor = new DenseTensor<float>(audio.ToArray(), [1, audio.Length]);
        }

        var inputs = new List<NamedOnnxValue>(1) { NamedOnnxValue.CreateFromTensor(inputName, tensor) };
        using var results = session.Run(inputs);
        var raw = results.First().AsEnumerable<float>().ToArray();
        if (raw.Length == 0 || raw.Any(v => !float.IsFinite(v))) return null;
        return AudioDsp.L2Normalize(raw);
    }

    public void Dispose()
    {
        session?.Dispose();
        runLock.Dispose();
    }
}

public readonly record struct SpeakerGateDecision(
    bool Checked,
    bool SpeakerChangeDetected,
    float? Similarity,
    double ElapsedMs,
    bool TimedOut,
    int? TrimSampleIndex);

/// <summary>
/// Stage 3: Speaker-Gated VAD (WeSpeaker / ECAPA-TDNN ONNX, Proxmox CPU).
/// Anchors on the active speaker's voiceprint and cuts off immediately when another person
/// or TV takes over, returning TrimSampleIndex to discard non-matching trailing audio.
/// </summary>
public sealed class SpeakerGateStage
{
    private readonly ISpeakerEmbeddingEngine engine;
    private readonly float threshold;
    private readonly int anchorSamples;
    private readonly double mismatchThresholdMs;
    private readonly TimeSpan timeout;
    private readonly string anchorMode;
    private readonly EnrolledVoiceprint[] enrolled;

    private float[]? anchorEmbedding;
    private string? matchedSpeakerId;
    private int speechOnsetSampleIndex = -1;
    private int nextCheckSpeechSamples = -1;
    private int lastMatchedSampleIndex = -1;
    private double continuousMismatchMs;
    private int consecutiveMismatchChecks;
    private double totalInferenceMs;
    private int checkCount;
    private bool anchorAttempted;
    private bool failedOpen;
    private bool usingObservedSpeechBuffer;
    private readonly List<float> activeSpeechSamples = new(AudioConstants.SampleRate * 4);

    public bool IsAvailable => !failedOpen && engine.IsAvailable;
    public bool HasAnchor => anchorEmbedding is not null;
    public float[]? AnchorEmbedding => anchorEmbedding;
    public string? MatchedSpeakerId => matchedSpeakerId;
    public double TotalInferenceMs => Math.Round(totalInferenceMs, 2);
    public int CheckCount => checkCount;

    public SpeakerGateStage(
        ISpeakerEmbeddingEngine engine,
        int thresholdPercent,
        int anchorMs,
        int mismatchMs,
        int timeoutMs,
        string anchorMode,
        EnrolledVoiceprint[]? enrolledVoiceprints = null)
    {
        this.engine = engine;
        threshold = Math.Clamp(thresholdPercent, 20, 90) / 100f;
        anchorSamples = Math.Clamp(anchorMs, 400, 2000) * AudioConstants.SampleRate / 1000;
        mismatchThresholdMs = Math.Clamp(mismatchMs, 200, 2000);
        timeout = TimeSpan.FromMilliseconds(Math.Clamp(timeoutMs, 30, 1000));
        this.anchorMode = anchorMode is "onset_only" or "enrolled_preferred" or "enrolled_only" ? anchorMode : "onset_only";
        enrolled = enrolledVoiceprints ?? [];
    }

    public void NoteSpeechStarted(int currentSampleIndex)
    {
        if (speechOnsetSampleIndex < 0)
            speechOnsetSampleIndex = currentSampleIndex;
    }

    /// <summary>
    /// Feeds raw audio chunks tagged with live VAD speech activity so the anchor and 1-second
    /// speaker comparison windows contain only active speech — never pause silence or inter-word noise.
    /// </summary>
    public void ObserveAudio(ReadOnlySpan<float> chunkFloats, bool inSpeech)
    {
        usingObservedSpeechBuffer = true;
        if (!inSpeech || chunkFloats.IsEmpty) return;
        foreach (var s in chunkFloats)
            activeSpeechSamples.Add(s);
    }

    /// <summary>
    /// Evaluates speaker consistency when speech is ongoing.
    /// Builds anchor after anchorMs of active speech, then evaluates every 500 ms of active speech
    /// on a 1000 ms sliding speech window, requiring sustained mismatch without pause-gap inflation.
    /// </summary>
    public async Task<SpeakerGateDecision> EvaluateAsync(
        ReadOnlyMemory<float> allAudio16k,
        bool currentlyInSpeech,
        CancellationToken ct)
    {
        if (failedOpen || !engine.IsAvailable || !currentlyInSpeech || speechOnsetSampleIndex < 0)
            return new(false, false, null, 0, false, null);

        int totalSamples = allAudio16k.Length;
        int activeSpeechCount = usingObservedSpeechBuffer
            ? activeSpeechSamples.Count
            : Math.Max(0, totalSamples - speechOnsetSampleIndex);

        // Step A: Build onset / enrolled anchor once we have anchorSamples of active speech.
        if (!anchorAttempted)
        {
            if (activeSpeechCount < anchorSamples)
                return new(false, false, null, 0, false, null);

            anchorAttempted = true;
            ReadOnlyMemory<float> onsetSlice = usingObservedSpeechBuffer
                ? activeSpeechSamples.GetRange(0, anchorSamples).ToArray()
                : allAudio16k.Slice(speechOnsetSampleIndex, anchorSamples);
            var (emb, elapsedMs, timedOut) = await ExtractBoundedAsync(onsetSlice, ct);
            totalInferenceMs += elapsedMs;
            checkCount++;

            if (timedOut || emb is null)
            {
                // Fail open if anchor extraction fails/times out.
                failedOpen = true;
                return new(true, false, null, elapsedMs, timedOut, null);
            }

            if (anchorMode is "enrolled_preferred" or "enrolled_only")
            {
                EnrolledVoiceprint? best = null;
                float bestSim = -1f;
                foreach (var vp in enrolled)
                {
                    if (vp.Embedding.Length != emb.Length) continue;
                    float sim = AudioDsp.CosineSimilarity(emb, vp.Embedding);
                    if (sim > bestSim)
                    {
                        bestSim = sim;
                        best = vp;
                    }
                }

                if (best is not null && bestSim >= threshold)
                {
                    anchorEmbedding = best.Embedding;
                    matchedSpeakerId = best.SpeakerId;
                }
                else if (anchorMode == "enrolled_only")
                {
                    // No enrolled speaker matched -> fail open cleanly rather than blocking guests.
                    failedOpen = true;
                    return new(true, false, best is not null ? bestSim : null, elapsedMs, false, null);
                }
                else
                {
                    anchorEmbedding = emb;
                    matchedSpeakerId = "onset";
                }
            }
            else
            {
                anchorEmbedding = emb;
                matchedSpeakerId = "onset";
            }

            lastMatchedSampleIndex = totalSamples;
            nextCheckSpeechSamples = activeSpeechCount + AudioConstants.SpeakerCheckStepSamples;
            return new(true, false, 1.0f, elapsedMs, false, null);
        }

        if (anchorEmbedding is null)
            return new(false, false, null, 0, false, null);

        // Step B: Every 500 ms of active speech, evaluate the trailing 1000 ms sliding speech window.
        if (activeSpeechCount < nextCheckSpeechSamples)
            return new(false, false, null, 0, false, null);

        const double stepMs = AudioConstants.SpeakerCheckStepSamples * 1000.0 / AudioConstants.SampleRate;
        nextCheckSpeechSamples = activeSpeechCount + AudioConstants.SpeakerCheckStepSamples;

        ReadOnlyMemory<float> windowSlice;
        if (usingObservedSpeechBuffer)
        {
            int winLen = Math.Min(AudioConstants.SpeakerWindowSamples, activeSpeechSamples.Count);
            windowSlice = activeSpeechSamples.GetRange(activeSpeechSamples.Count - winLen, winLen).ToArray();
        }
        else
        {
            int winLen = Math.Min(AudioConstants.SpeakerWindowSamples, totalSamples);
            windowSlice = allAudio16k.Slice(totalSamples - winLen, winLen);
        }

        var (windowEmb, evalMs, evalTimedOut) = await ExtractBoundedAsync(windowSlice, ct);
        totalInferenceMs += evalMs;
        checkCount++;

        if (evalTimedOut || windowEmb is null)
        {
            // Fail open on timeout: do not accumulate mismatch or trigger false cutoff.
            return new(true, false, null, evalMs, evalTimedOut, null);
        }

        float similarity = AudioDsp.CosineSimilarity(anchorEmbedding, windowEmb);
        if (similarity >= threshold)
        {
            continuousMismatchMs = 0;
            consecutiveMismatchChecks = 0;
            lastMatchedSampleIndex = totalSamples;
            return new(true, false, similarity, evalMs, false, null);
        }

        // Advance mismatch by one active-speech check step (never inflated by inter-word pauses)
        // and require at least 2 consecutive mismatch checks whenever mismatchThresholdMs >= 400 ms
        // so a single noisy window cannot clip the user mid-sentence.
        continuousMismatchMs += stepMs;
        consecutiveMismatchChecks++;
        int requiredChecks = mismatchThresholdMs >= 400.0 ? 2 : 1;
        if (continuousMismatchMs >= mismatchThresholdMs && consecutiveMismatchChecks >= requiredChecks)
        {
            // Trim trailing non-matching audio back to the last confirmed target-speaker position.
            int trimIdx = Math.Clamp(lastMatchedSampleIndex, speechOnsetSampleIndex + anchorSamples, totalSamples);
            return new(true, true, similarity, evalMs, false, trimIdx);
        }

        return new(true, false, similarity, evalMs, false, null);
    }

    private async Task<(float[]? Embedding, double ElapsedMs, bool TimedOut)> ExtractBoundedAsync(
        ReadOnlyMemory<float> audio,
        CancellationToken ct)
    {
        var started = Stopwatch.GetTimestamp();
        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeoutCts.CancelAfter(timeout);

        try
        {
            var task = engine.ExtractEmbeddingAsync(audio, timeoutCts.Token);
            var completed = await Task.WhenAny(task, Task.Delay(timeout, ct));
            double elapsedMs = Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2);

            if (!ReferenceEquals(completed, task))
            {
                timeoutCts.Cancel();
                return (null, elapsedMs, true);
            }

            var emb = await task;
            elapsedMs = Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2);
            return (emb, elapsedMs, false);
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            return (null, Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2), true);
        }
        catch (Exception) when (!ct.IsCancellationRequested)
        {
            return (null, Math.Round(Stopwatch.GetElapsedTime(started).TotalMilliseconds, 2), false);
        }
    }
}
