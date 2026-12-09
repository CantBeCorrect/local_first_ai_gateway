using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Routing;

/// <summary>Strict incremental parser for Ollama native /api/chat NDJSON frames.
/// Releases non-terminal visible text frames into the outbound buffer while holding
/// tool-call frames and the terminal frame until full response validation succeeds.</summary>
public sealed class NativeChatStreamScanner(bool allowTools)
{
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    private readonly MemoryStream outbound = new();
    private readonly MemoryStream held = new();
    private readonly StringBuilder visibleText = new();
    private int toolCallCount;

    public bool Terminal { get; private set; }
    public bool UsableVisibleText { get; private set; }
    public bool SawParseableFrame { get; private set; }
    public bool SawReasoningOrPendingTool { get; private set; }
    public bool HasHeldFrames => held.Length > 0;
    public int OutboundLength => checked((int)outbound.Length);

    public CandidateEventKind? FeedLine(ReadOnlySpan<byte> line)
    {
        if (line.IsEmpty || (line.Length == 1 && line[0] == '\r')) return null;

        var text = StrictUtf8.GetString(line).TrimEnd('\r');
        var node = JsonNode.Parse(text) as JsonObject;
        if (Terminal || node is null || node.ContainsKey("error") ||
            node["done"] is not JsonValue endValue || !endValue.TryGetValue<bool>(out var done))
        {
            throw new IOException("Invalid native stream frame.");
        }

        SawParseableFrame = true;
        Terminal = done;

        string? contentStr = null;
        bool hasCalls = false;
        bool hasThinking = false;

        if (node["message"] is JsonObject message)
        {
            if (message["role"]?.GetValue<string>() != "assistant")
                throw new IOException("Invalid assistant role in stream frame.");

            if (message["content"] is JsonNode contentNode)
            {
                if (contentNode is not JsonValue textVal || !textVal.TryGetValue<string>(out contentStr) || contentStr is null)
                    throw new IOException("Invalid stream content.");
            }

            if (message["tool_calls"] is JsonNode toolsNode)
            {
                if (toolsNode is not JsonArray list)
                    throw new IOException("Invalid tool_calls field in stream frame.");
                if (list.Count > 0)
                {
                    if (!allowTools)
                        throw new IOException("Unexpected tool/role in plain text stream.");
                    if (toolCallCount + list.Count > NativeChatCandidate.MaxToolCalls)
                        throw new IOException("Tool call count exceeds limit.");
                    foreach (var call in list)
                    {
                        if (call is not JsonObject entry || entry["function"] is not JsonObject fn ||
                            fn["name"] is not JsonValue nameVal || !nameVal.TryGetValue<string>(out var name) ||
                            string.IsNullOrWhiteSpace(name) || name.Length > 256 ||
                            fn["arguments"] is not JsonObject args ||
                            Encoding.UTF8.GetByteCount(args.ToJsonString()) > NativeChatCandidate.MaxToolArgumentsBytes)
                        {
                            throw new IOException("Invalid tool call in stream frame.");
                        }
                    }
                    toolCallCount += list.Count;
                    hasCalls = true;
                }
            }

            hasThinking = IsNonEmptyString(message["thinking"]) || IsNonEmptyString(message["reasoning_content"]);
        }
        else if (!done || node["message"] is not null)
        {
            throw new IOException("Missing stream message.");
        }

        if (done)
        {
            if (toolCallCount > 0 && node["done_reason"]?.GetValue<string>() == "length")
                throw new IOException("Tool calls truncated at length limit.");
            AppendLine(held, line);
            if (!string.IsNullOrEmpty(contentStr)) visibleText.Append(contentStr);
            return CandidateEventKind.ValidatedTerminalOrToolBatch;
        }

        if (hasCalls)
        {
            SawReasoningOrPendingTool = true;
            if (!string.IsNullOrEmpty(contentStr) && held.Length == 0)
            {
                var textFrame = (JsonObject)node.DeepClone();
                textFrame["message"]!.AsObject().Remove("tool_calls");
                AppendLine(outbound, Encoding.UTF8.GetBytes(textFrame.ToJsonString()));

                var toolFrame = (JsonObject)node.DeepClone();
                toolFrame["message"]!.AsObject()["content"] = "";
                AppendLine(held, Encoding.UTF8.GetBytes(toolFrame.ToJsonString()));

                visibleText.Append(contentStr);
                if (NativeChatCandidate.IsMeaningfulVisibleText(visibleText.ToString()))
                {
                    UsableVisibleText = true;
                    return CandidateEventKind.VisibleText;
                }
            }
            else
            {
                AppendLine(held, line);
            }
            return CandidateEventKind.PendingTool;
        }

        if (held.Length > 0)
        {
            AppendLine(held, line);
            if (!string.IsNullOrEmpty(contentStr)) visibleText.Append(contentStr);
            return hasThinking ? CandidateEventKind.ReasoningOrProgress : CandidateEventKind.VisibleText;
        }

        AppendLine(outbound, line);
        if (!string.IsNullOrEmpty(contentStr))
        {
            visibleText.Append(contentStr);
            if (NativeChatCandidate.IsMeaningfulVisibleText(visibleText.ToString()))
            {
                UsableVisibleText = true;
                return CandidateEventKind.VisibleText;
            }
        }

        if (hasThinking)
        {
            SawReasoningOrPendingTool = true;
            return CandidateEventKind.ReasoningOrProgress;
        }

        return null;
    }

    public ReadOnlyMemory<byte> TakeOutbound(ref int offset)
    {
        int length = checked((int)outbound.Length);
        if (offset >= length) return ReadOnlyMemory<byte>.Empty;
        var slice = outbound.GetBuffer().AsMemory(offset, length - offset);
        offset = length;
        return slice;
    }

    public ReadOnlyMemory<byte> HeldBytes() => held.GetBuffer().AsMemory(0, checked((int)held.Length));

    private static bool IsNonEmptyString(JsonNode? node) =>
        node is JsonValue v && v.TryGetValue<string>(out var s) && !string.IsNullOrEmpty(s);

    private static void AppendLine(MemoryStream target, ReadOnlySpan<byte> line)
    {
        var trimmed = line.Length > 0 && line[^1] == (byte)'\r' ? line[..^1] : line;
        target.Write(trimmed);
        target.WriteByte((byte)'\n');
    }
}
