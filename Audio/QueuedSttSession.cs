using System.Threading.Channels;

namespace LocalFirstAiGateway.Audio;

// Only used when desktop recognition is available. One worker owns the
// Wyoming connection, including disposal, even if the desktop wins early.
internal sealed class QueuedSttSession : IUpstreamSttSession
{
    private readonly Channel<byte[]> queue = Channel.CreateBounded<byte[]>(
        new BoundedChannelOptions(256) { SingleReader = true, SingleWriter = true });
    private readonly CancellationTokenSource stop;
    private readonly Task<string> worker;

    public QueuedSttSession(IUpstreamSttClient client, string? language, string endpoint,
        TimeSpan timeout, ILogger log, CancellationToken ct)
    {
        stop = CancellationTokenSource.CreateLinkedTokenSource(ct);
        worker = PumpAsync();

        async Task<string> PumpAsync()
        {
            try
            {
                await using var session = await client.StartSessionAsync(language, endpoint, timeout, stop.Token);
                await foreach (var chunk in queue.Reader.ReadAllAsync(stop.Token))
                {
                    stop.Token.ThrowIfCancellationRequested();
                    await session.SendChunkAsync(chunk, stop.Token);
                }
                stop.Token.ThrowIfCancellationRequested();
                return await session.FinishAsync(stop.Token);
            }
            catch (OperationCanceledException) when (stop.IsCancellationRequested) { return ""; }
            catch (Exception ex)
            {
                log.LogWarning("Wyoming backup failed ({Type})", ex.GetType().Name);
                return "";
            }
        }
    }

    public Task SendChunkAsync(ReadOnlyMemory<byte> chunk, CancellationToken ct)
    {
        ct.ThrowIfCancellationRequested();
        if (!worker.IsCompleted && !stop.IsCancellationRequested && !queue.Writer.TryWrite(chunk.ToArray()))
        {
            // Never finalize a truncated transcript if a stalled backup falls behind.
            stop.Cancel();
        }
        return Task.CompletedTask;
    }

    public async Task<string> FinishAsync(CancellationToken ct)
    {
        queue.Writer.TryComplete();
        using var cancel = ct.Register(stop.Cancel);
        var text = await worker.WaitAsync(ct);
        return stop.IsCancellationRequested ? "" : text;
    }

    public ValueTask DisposeAsync()
    {
        stop.Cancel();
        queue.Writer.TryComplete();
        _ = worker.ContinueWith(_ => stop.Dispose(), CancellationToken.None,
            TaskContinuationOptions.ExecuteSynchronously, TaskScheduler.Default);
        return ValueTask.CompletedTask;
    }
}
