using System.Threading.Channels;
using LocalFirstAiGateway.Audio;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Statistics;

// One encoder per gateway. Capacity includes the item being encoded. The caller never
// waits on storage, encoding or a full queue, even when a disk write is in progress.
public sealed class VoiceClipWriter : IAsyncDisposable
{
    private sealed record Work(string Key, byte[]? Raw, byte[]? Clean, int Days, int Limit, int Seconds, long Generation);
    private readonly object gate = new();
    private readonly VoiceAudioClipStore store;
    private readonly ILogger log;
    private readonly Channel<Work> channel;
    private readonly Task worker;
    private readonly int capacity;
    private readonly long maxBytes;
    private readonly Dictionary<string,long> removed = new(StringComparer.Ordinal);
    private long generation, cleared, bytes, saved, dropped, failed, cancelled;
    private int count;

    public VoiceClipWriter(VoiceAudioClipStore store, ILogger log, int capacity=64, long maxBytes=128*1024*1024)
    {
        this.store=store;
        this.log=log;
        this.capacity=capacity;
        this.maxBytes=maxBytes;
        channel=Channel.CreateBounded<Work>(new BoundedChannelOptions(capacity) {
            SingleReader=true, AllowSynchronousContinuations=false
        });
        worker=Task.Run(RunAsync);
    }

    public long Generation { get { lock(gate) return generation; } }
    public object Status()
    {
        lock(gate) return new {pending=count, bytes, saved, dropped, failed, cancelled};
    }

    private bool IsValid(string key, long started)
    {
        lock(gate) return started>=cleared && started>=removed.GetValueOrDefault(key);
    }

    public bool TryQueue(string key, AudioTelemetryRecord turn, RuntimeSettings cfg)
    {
        if(!cfg.AudioClipRetentionEnabled || string.IsNullOrEmpty(key)) return false;
        long size=(turn.UnprocessedPcm?.LongLength??0)+(turn.ProcessedPcm?.LongLength??0);
        if(size<2) return false;
        lock(gate)
        {
            if(!IsValid(key,turn.CaptureGeneration)) { cancelled++; return false; }
            // The channel is sized for the hard ceiling. Runtime limits also
            // include the item being encoded. Lowering a limit lets existing work drain.
            if(count>=Math.Min(capacity,cfg.AudioClipQueueCapacity) ||
                bytes+size>Math.Min(maxBytes,cfg.AudioClipQueueMiB*1024L*1024) ||
                !channel.Writer.TryWrite(new(key,turn.UnprocessedPcm,turn.ProcessedPcm,cfg.AudioClipRetentionDays,
                    cfg.AudioClipMaxCount,cfg.AudioClipMaxSeconds,turn.CaptureGeneration)))
            {
                dropped++;
                return false;
            }
            bytes+=size;
            count++;
            return true;
        }
    }

    public void CancelPending()
    {
        lock(gate) { cleared=++generation; removed.Clear(); }
    }

    public void Delete(string? key)
    {
        lock(gate)
        {
            if(key is null || removed.Count>=1024) CancelPending();
            else removed[key]=++generation;
        }
        // Recheck the generation under the store's write lock after encoding. A
        // concurrent write either skips its commit or completes before this delete.
        store.Delete(key);
    }

    private async Task RunAsync()
    {
        await foreach(var work in channel.Reader.ReadAllAsync())
        {
            bool ok=false;
            try
            {
                bool Allowed() => IsValid(work.Key,work.Generation);
                ok=Allowed() && store.Save(work.Key,work.Raw,work.Clean,work.Days,work.Limit,work.Seconds,Allowed);
            }
            catch(Exception ex)
            {
                log.LogWarning("Diagnostic recording failed ({Type})",ex.GetType().Name);
            }
            finally
            {
                lock(gate)
                {
                    if(ok) saved++;
                    else if(!IsValid(work.Key,work.Generation)) cancelled++;
                    else failed++;
                    count--;
                    bytes-=(work.Raw?.LongLength??0)+(work.Clean?.LongLength??0);
                }
            }
        }
    }

    public async ValueTask DisposeAsync()
    {
        channel.Writer.TryComplete();
        await worker;
    }
}
