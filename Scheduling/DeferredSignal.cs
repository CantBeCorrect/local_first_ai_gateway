namespace LocalFirstAiGateway.Scheduling;

// One pending notification per worker, plus a bounded poll fallback for clocks and external changes.
public sealed class DeferredSignal : IDisposable
{
    private readonly SemaphoreSlim signal = new(0,1);
    public void Pulse() { try { signal.Release(); } catch(SemaphoreFullException) { } catch(ObjectDisposedException) { /* shutdown */ } }
    public Task<bool> WaitAsync(TimeSpan fallback,CancellationToken ct) => signal.WaitAsync(fallback,ct);
    public void Dispose() => signal.Dispose();
}
