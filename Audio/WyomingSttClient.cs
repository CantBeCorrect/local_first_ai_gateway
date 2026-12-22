using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Audio;

public interface IUpstreamSttSession : IAsyncDisposable
{
    Task SendChunkAsync(ReadOnlyMemory<byte> pcm16Mono16k, CancellationToken ct);
    Task<string> FinishAsync(CancellationToken ct);
}

public interface IUpstreamSttClient
{
    Task<IUpstreamSttSession> StartSessionAsync(
        string? language,
        string wyomingEndpoint,
        TimeSpan timeout,
        CancellationToken ct);

    Task<string> TranscribeAsync(
        ReadOnlyMemory<byte> pcm16Mono16k,
        string? language,
        string wyomingEndpoint,
        TimeSpan timeout,
        CancellationToken ct);
}

/// <summary>
/// Minimal, zero-dependency TCP client implementing the Wyoming STT protocol
/// with live streaming support (transcribe + audio-start -> live audio-chunk* -> audio-stop -> transcript)
/// for direct communication with Home Assistant's faster-whisper add-on.
/// </summary>
public sealed class WyomingSttClient : IUpstreamSttClient
{
    private const int ChunkBytes = 4096;
    private const int MaxHeaderLineBytes = 64 * 1024;
    private const int MaxDataPayloadBytes = 4 * 1024 * 1024;

    public static (string Host, int Port) ParseEndpoint(string endpoint)
    {
        if (string.IsNullOrWhiteSpace(endpoint))
            throw new ArgumentException("Wyoming STT endpoint is required.", nameof(endpoint));
        if (!Uri.TryCreate(endpoint.Trim(), UriKind.Absolute, out var uri) ||
            !string.Equals(uri.Scheme, "tcp", StringComparison.OrdinalIgnoreCase) ||
            string.IsNullOrWhiteSpace(uri.Host) ||
            uri.Port is < 1 or > 65535)
        {
            throw new ArgumentException("Wyoming STT endpoint must be tcp://host:port.", nameof(endpoint));
        }
        return (uri.Host, uri.Port);
    }

    public async Task<IUpstreamSttSession> StartSessionAsync(
        string? language,
        string wyomingEndpoint,
        TimeSpan timeout,
        CancellationToken ct)
    {
        var (host, port) = ParseEndpoint(wyomingEndpoint);
        using var connectCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        connectCts.CancelAfter(timeout);

        var tcp = new TcpClient { NoDelay = true };
        try
        {
            await tcp.ConnectAsync(host, port, connectCts.Token);
            var stream = tcp.GetStream();

            var transcribeData = new JsonObject();
            if (!string.IsNullOrWhiteSpace(language))
                transcribeData["language"] = language.Trim();
            await WriteEventAsync(stream, "transcribe", transcribeData.Count > 0 ? transcribeData : null, ReadOnlyMemory<byte>.Empty, connectCts.Token);

            var audioMeta = new JsonObject
            {
                ["rate"] = AudioConstants.SampleRate,
                ["width"] = AudioConstants.BytesPerSample,
                ["channels"] = AudioConstants.Channels
            };
            await WriteEventAsync(stream, "audio-start", audioMeta, ReadOnlyMemory<byte>.Empty, connectCts.Token);
            await stream.FlushAsync(connectCts.Token);

            return new WyomingSttSession(tcp, stream, audioMeta, timeout);
        }
        catch
        {
            tcp.Dispose();
            throw;
        }
    }

    public async Task<string> TranscribeAsync(
        ReadOnlyMemory<byte> pcm16Mono16k,
        string? language,
        string wyomingEndpoint,
        TimeSpan timeout,
        CancellationToken ct)
    {
        await using var session = await StartSessionAsync(language, wyomingEndpoint, timeout, ct);
        if (pcm16Mono16k.Length > 0)
            await session.SendChunkAsync(pcm16Mono16k, ct);
        return await session.FinishAsync(ct);
    }

    private sealed class WyomingSttSession(TcpClient tcp, NetworkStream stream, JsonObject audioMeta, TimeSpan timeout) : IUpstreamSttSession
    {
        private bool finished;
        private bool disposed;

        public async Task SendChunkAsync(ReadOnlyMemory<byte> pcm16Mono16k, CancellationToken ct)
        {
            if (disposed || finished || pcm16Mono16k.IsEmpty) return;

            using var writeCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            writeCts.CancelAfter(timeout);

            int offset = 0;
            while (offset < pcm16Mono16k.Length)
            {
                int len = Math.Min(ChunkBytes, pcm16Mono16k.Length - offset);
                await WriteEventAsync(stream, "audio-chunk", audioMeta, pcm16Mono16k.Slice(offset, len), writeCts.Token);
                offset += len;
            }
            await stream.FlushAsync(writeCts.Token);
        }

        public async Task<string> FinishAsync(CancellationToken ct)
        {
            if (finished) return "";
            finished = true;

            using var finishCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            finishCts.CancelAfter(timeout);
            var token = finishCts.Token;

            await WriteEventAsync(stream, "audio-stop", null, ReadOnlyMemory<byte>.Empty, token);
            await stream.FlushAsync(token);

            while (true)
            {
                var evt = await ReadEventAsync(stream, token);
                if (evt is null)
                    throw new IOException("Wyoming STT server closed connection before sending transcript.");

                if (string.Equals(evt.Type, "transcript", StringComparison.OrdinalIgnoreCase))
                    return evt.Data?["text"]?.GetValue<string>()?.Trim() ?? "";

                if (string.Equals(evt.Type, "error", StringComparison.OrdinalIgnoreCase))
                {
                    var errText = evt.Data?["text"]?.GetValue<string>() ?? "Wyoming STT returned error.";
                    throw new IOException($"Wyoming STT error: {errText}");
                }
            }
        }

        public async ValueTask DisposeAsync()
        {
            if (disposed) return;
            disposed = true;
            try { await stream.DisposeAsync(); } catch { }
            try { tcp.Dispose(); } catch { }
        }
    }

    public static async Task WriteEventAsync(
        Stream stream,
        string type,
        JsonObject? data,
        ReadOnlyMemory<byte> payload,
        CancellationToken ct)
    {
        var header = new JsonObject { ["type"] = type };
        if (data is not null && data.Count > 0)
            header["data"] = data.DeepClone();
        if (payload.Length > 0)
            header["payload_length"] = payload.Length;

        var headerBytes = Encoding.UTF8.GetBytes(header.ToJsonString() + "\n");
        await stream.WriteAsync(headerBytes, ct);
        if (payload.Length > 0)
            await stream.WriteAsync(payload, ct);
    }

    public sealed record WyomingEvent(string Type, JsonObject? Data, byte[] Payload);

    public static async Task<WyomingEvent?> ReadEventAsync(Stream stream, CancellationToken ct)
    {
        var lineBytes = new List<byte>(256);
        var single = new byte[1];
        while (true)
        {
            int n = await stream.ReadAsync(single, ct);
            if (n == 0)
            {
                if (lineBytes.Count == 0) return null;
                break;
            }
            if (single[0] == (byte)'\n') break;
            if (single[0] == (byte)'\r') continue;
            lineBytes.Add(single[0]);
            if (lineBytes.Count > MaxHeaderLineBytes)
                throw new InvalidDataException("Wyoming event header line too large.");
        }

        if (lineBytes.Count == 0) return null;
        var headerObj = JsonNode.Parse(Encoding.UTF8.GetString(lineBytes.ToArray())) as JsonObject
            ?? throw new InvalidDataException("Invalid Wyoming event header JSON.");
        var type = headerObj["type"]?.GetValue<string>()
            ?? throw new InvalidDataException("Wyoming event missing type.");

        int dataLength = headerObj["data_length"]?.GetValue<int>() ?? 0;
        int payloadLength = headerObj["payload_length"]?.GetValue<int>() ?? 0;
        if (dataLength < 0 || dataLength > MaxDataPayloadBytes || payloadLength < 0 || payloadLength > MaxDataPayloadBytes)
            throw new InvalidDataException("Wyoming event lengths out of bounds.");

        JsonObject? data = headerObj["data"] as JsonObject;
        if (dataLength > 0)
        {
            var dataBuf = new byte[dataLength];
            await ReadExactAsync(stream, dataBuf, ct);
            var parsed = JsonNode.Parse(dataBuf) as JsonObject;
            if (parsed is not null)
            {
                if (data is null) data = parsed;
                else foreach (var kv in parsed) data[kv.Key] = kv.Value?.DeepClone();
            }
        }

        byte[] payload = [];
        if (payloadLength > 0)
        {
            payload = new byte[payloadLength];
            await ReadExactAsync(stream, payload, ct);
        }

        return new WyomingEvent(type, data, payload);
    }

    private static async Task ReadExactAsync(Stream stream, byte[] buffer, CancellationToken ct)
    {
        int offset = 0;
        while (offset < buffer.Length)
        {
            int n = await stream.ReadAsync(buffer.AsMemory(offset, buffer.Length - offset), ct);
            if (n == 0) throw new EndOfStreamException("Unexpected EOF while reading Wyoming packet.");
            offset += n;
        }
    }
}
