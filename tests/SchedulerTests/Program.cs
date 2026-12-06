using LocalFirstAiGateway.Scheduling;
using P = LocalFirstAiGateway.Scheduling.InferencePriority;

await PriorityAndFifo();
await Aging();
await PrivacyAging();
await CapacityAndCancellation();
await ConcurrentCancellation();
Console.WriteLine("All scheduler regression tests passed.");

static void Check(bool condition, string message)
{
    if (!condition) throw new Exception(message);
}
static async Task<InferenceScheduler.Lease> Get(Task<InferenceScheduler.Lease?> task) =>
    await task.WaitAsync(TimeSpan.FromSeconds(5)) ?? throw new Exception("Unexpected rejection");
static async Task Canceled(Task task)
{
    try { await task.WaitAsync(TimeSpan.FromSeconds(5)); }
    catch (OperationCanceledException) { return; }
    throw new Exception("Expected cancellation");
}
static async Task PriorityAndFifo()
{
    var s = new InferenceScheduler(4, TimeSpan.FromMinutes(1));
    using var first = await Get(s.AcquireAsync("first", P.Normal, default));
    var low = s.AcquireAsync("low", P.Background, default);
    var high1 = s.AcquireAsync("high1", P.Interactive, default);
    var high2 = s.AcquireAsync("high2", P.Interactive, default);
    var normal = s.AcquireAsync("normal", P.Normal, default);
    first.SetStage("forwarding");
    var snap = s.Snapshot();
    Check(snap.Active && snap.Queue == 4 && snap.ActiveRequest?.Stage == "forwarding", "snapshot");
    Check(snap.Waiting.Select(e => e.Endpoint).SequenceEqual(new[]{"high1","high2","normal","low"}), "dispatch order");
    first.Dispose();
    using var h1 = await Get(high1);
    Check(!high2.IsCompleted && !low.IsCompleted, "single slot");
    first.Dispose(); // A second dispose must not release another request's lease.
    Check(!high2.IsCompleted, "idempotent release");
    h1.Dispose();
    using var h2 = await Get(high2); h2.Dispose();
    using var n = await Get(normal); n.Dispose();
    using var l = await Get(low); l.Dispose();
    Check(!s.Snapshot().Active && s.Snapshot().Queue == 0, "idle");
}
static async Task Aging()
{
    var clock = new TestClock();
    var s = new InferenceScheduler(4, TimeSpan.FromSeconds(30), clock);
    using var active = await Get(s.AcquireAsync("first", P.Normal, default));
    var older = s.AcquireAsync("older", P.Background, default);
    clock.Advance(TimeSpan.FromSeconds(61));
    var newer = s.AcquireAsync("newer", P.Interactive, default);
    Check(s.Snapshot().Waiting[0].Endpoint == "older" && s.Snapshot().Waiting[0].EffectivePriority == "interactive", "aging");
    active.Dispose();
    using var o = await Get(older); o.Dispose();
    using var n = await Get(newer);
}
static async Task PrivacyAging()
{
    var clock = new TestClock();
    var s = new InferenceScheduler(4, TimeSpan.FromSeconds(30), clock);
    using var active = await Get(s.AcquireAsync("first", P.Normal, default));
    var pending = s.AcquireAsync("private", P.Background, default, "private", false, 180);
    clock.Advance(TimeSpan.FromSeconds(61));
    var item = s.Snapshot().Waiting.Single();
    Check(item.EffectivePriority == "interactive" && !item.AllowCloud && item.RemainingLocalWaitSeconds == 119, "privacy must survive aging");
    active.Dispose();
    using var lease = await Get(pending);
    Check(s.Snapshot().ActiveRequest?.AllowCloud == false, "privacy must survive dispatch");
}
static async Task CapacityAndCancellation()
{
    var s = new InferenceScheduler(1, TimeSpan.FromSeconds(30));
    using var active = await Get(s.AcquireAsync("first", P.Normal, default));
    using var cts = new CancellationTokenSource();
    var pending = s.AcquireAsync("pending", P.Normal, cts.Token);
    Check(await s.AcquireAsync("full", P.Interactive, default) is null, "queue full");
    cts.Cancel(); await Canceled(pending);
    Check(s.Snapshot().Queue == 0, "cancel removes waiting entry");
    await Canceled(s.AcquireAsync("already canceled", P.Normal, cts.Token));
    var next = s.AcquireAsync("replacement", P.Normal, default);
    active.Dispose();
    using var replacement = await Get(next);
}
static async Task ConcurrentCancellation()
{
    for (var i = 0; i < 100; i++)
    {
        var s = new InferenceScheduler(2, TimeSpan.FromSeconds(30));
        using var a = await Get(s.AcquireAsync("first", P.Normal, default));
        using var cts = new CancellationTokenSource();
        var p = s.AcquireAsync("racing", P.Normal, cts.Token);
        var next = s.AcquireAsync("next", P.Background, default);
        await Task.WhenAll(Task.Run(a.Dispose), Task.Run(cts.Cancel));
        try { using var granted = await Get(p); }
        catch (OperationCanceledException) { }
        using var n = await Get(next); n.Dispose();
        Check(!s.Snapshot().Active && s.Snapshot().Queue == 0, "race leaked slot");
    }
}
sealed class TestClock : TimeProvider
{
    private long ticks;
    public override long TimestampFrequency => TimeSpan.TicksPerSecond;
    public override long GetTimestamp() => ticks;
    public override DateTimeOffset GetUtcNow() => DateTimeOffset.UnixEpoch.AddTicks(ticks);
    public void Advance(TimeSpan amount) => ticks += amount.Ticks;
}
