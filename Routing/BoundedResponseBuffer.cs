namespace LocalFirstAiGateway.Routing;

// A fake response body is bounded before any copy can allocate beyond the limit.
// This stream is never attached to the real HTTP client.
public class BoundedResponseBuffer : MemoryStream
{
    private readonly int limit;
    public BoundedResponseBuffer(int limit) { this.limit=limit; }
    private void Check(int count) { if(count<0 || Position>limit-count) throw new IOException("Speculative response exceeds buffer limit."); }
    public override void Write(byte[] buffer,int offset,int count) { Check(count); base.Write(buffer,offset,count); }
    public override void Write(ReadOnlySpan<byte> buffer) { Check(buffer.Length); base.Write(buffer); }
    public override void WriteByte(byte value) { Check(1); base.WriteByte(value); }
    public override Task WriteAsync(byte[] buffer,int offset,int count,CancellationToken ct) { ct.ThrowIfCancellationRequested(); Write(buffer,offset,count); return Task.CompletedTask; }
    public override ValueTask WriteAsync(ReadOnlyMemory<byte> buffer,CancellationToken ct=default) { ct.ThrowIfCancellationRequested(); Write(buffer.Span); return ValueTask.CompletedTask; }
    public override void SetLength(long value) { if(value>limit) throw new IOException("Speculative response exceeds buffer limit."); base.SetLength(value); }
}
