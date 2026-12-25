using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace LocalFirstAiGateway.Statistics;

// Best-effort correlation, not an identity mechanism. Only keyed digests are kept in RAM;
// the random key and correlation index disappear at restart. No content is written to history.
public sealed class ConversationTracker(TimeProvider? timeProvider = null)
{
    private readonly TimeProvider clock = timeProvider ?? TimeProvider.System;
    private readonly byte[] key = RandomNumberGenerator.GetBytes(32);
    private readonly object gate = new();
    private readonly Dictionary<string, Candidate> candidates = new(StringComparer.Ordinal);
    private const int Capacity = 4096, MaxBytes=256*1024;
    internal sealed record TimestampPlacement(string SystemFingerprint, int MessageIndex);
    private sealed record Candidate(string? Id, DateTimeOffset Expires, DateTimeOffset AffinityExpires, bool LocalAffinity, int Failures, Guid? PreparedEpoch=null, string? Model=null, bool PrivacyTainted=false, TimestampPlacement? Timestamp=null);
    public sealed record Match(string Id, string Fingerprint, bool LocalAffinity = false, int Failures = 0, Guid? PreparedEpoch=null, bool Continued=false, string? Model=null, bool PrivacyTainted=false) {
        private int committed;
        internal string? AcceptedFingerprint { get; set; }
        internal TimestampPlacement? PreviousTimestamp { get; init; }
        internal TimestampPlacement? Timestamp { get; set; }
        internal bool TryCommit() => Interlocked.Exchange(ref committed,1)==0;
    }
    private sealed record Message(string Role,string Text,string Calls,int CallCount);
    private string Hash(string value) => Convert.ToHexString(HMACSHA256.HashData(key, Encoding.UTF8.GetBytes(value)));
    private string Append(string chain, Message m) => Hash($"{chain}:{m.Role.Length}:{m.Role}:{m.Text.Length}:{m.Text}:{m.Calls.Length}:{m.Calls}");
    // Canonicalize tool arguments, ignoring provider-generated IDs and argument key order.
    // The returned representation is temporary and never persisted or put into the index.
    private static JsonNode? Canonical(JsonNode? node,int depth=0) {
        if(depth>32) throw new InvalidOperationException("Tool arguments too deep.");
        if(node is JsonObject obj) {
            var sorted=new JsonObject(); foreach(var pair in obj.OrderBy(p=>p.Key,StringComparer.Ordinal)) sorted[pair.Key]=Canonical(pair.Value,depth+1);
            return sorted;
        }
        if(node is JsonArray array) return new JsonArray(array.Select(v=>Canonical(v,depth+1)).ToArray());
        return node?.DeepClone();
    }
    private static Message? Normalize(JsonObject m) {
        if(m["role"] is not JsonValue rv || !rv.TryGetValue<string>(out var role) || role is not ("user" or "assistant" or "tool")) return null;
        if(m["images"] is JsonNode image && image is not JsonArray {Count:0}) return null;
        string text="";
        if(m["content"] is JsonNode content) {
            if(content is not JsonValue cv || !cv.TryGetValue<string>(out var value) || value is null) return null;
            text=value;
        }
        var canonical=new JsonArray();
        if(m["tool_calls"] is JsonNode callNode) {
            if(callNode is not JsonArray calls || calls.Count>32 || (calls.Count>0 && role!="assistant")) return null;
            foreach(var call in calls) {
                if(call is not JsonObject c || c["function"] is not JsonObject fn || fn["name"] is not JsonValue nv || !nv.TryGetValue<string>(out var name) || string.IsNullOrEmpty(name) || name.Length>256) return null;
                JsonNode? args=fn["arguments"];
                if(args is JsonValue av && av.TryGetValue<string>(out var encoded)) args=JsonNode.Parse(encoded!);
                if(args is not JsonObject) return null;
                canonical.Add(new JsonObject { ["name"]=name,["arguments"]=Canonical(args) });
            }
        }
        if(string.IsNullOrEmpty(text) && canonical.Count==0 && role!="tool") return null;
        return new(role,text,canonical.ToJsonString(),canonical.Count);
    }
    public Match? Begin(JsonObject input, string scope)
    {
        if (input["messages"] is not JsonArray messages || messages.Count is < 1 or > 128) return null;
        string chain = Hash(scope); string? prefix = null; int count = 0, bytes = 0, toolsRemaining=0;
        string? lastRole = null;
        try {
            foreach(var value in messages) {
                if(value is not JsonObject m) return null;
                if(m["role"] is JsonValue rv && rv.TryGetValue<string>(out var role) && role=="system") continue;
                var normalized=Normalize(m); if(normalized is null) return null;
                var n=normalized;
                switch(n.Role) {
                    case "user":
                        if(lastRole is not (null or "assistant") || toolsRemaining!=0) return null;
                        prefix=lastRole=="assistant"?chain:null;
                        break;
                    case "assistant":
                        if(lastRole is not ("user" or "tool") || toolsRemaining!=0) return null;
                        toolsRemaining=n.CallCount; prefix=null;
                        break;
                    case "tool":
                        if(lastRole is not ("assistant" or "tool") || toolsRemaining<=0) return null;
                        if(lastRole=="assistant") prefix=chain;
                        toolsRemaining--;
                        break;
                }
                bytes+=Encoding.UTF8.GetByteCount(n.Text)+Encoding.UTF8.GetByteCount(n.Calls); if(bytes>MaxBytes) return null;
                chain=Append(chain,n); lastRole=n.Role; count++;
            }
        } catch(Exception e) when(e is InvalidOperationException or JsonException or ArgumentException) { return null; }
        if(lastRole is not ("user" or "tool") || count==0 || toolsRemaining!=0) return null;
        lock(gate) {
            Prune();
            // Consume a unique continuation only. A branch, retry, duplicate answer or
            // competing candidate must not silently join another conversation.
            if(prefix is not null && candidates.Remove(prefix,out var candidate) && candidate.Id is not null)
                return new(candidate.Id,chain,candidate.LocalAffinity && candidate.AffinityExpires>clock.GetUtcNow(),candidate.Failures,candidate.AffinityExpires>clock.GetUtcNow()?candidate.PreparedEpoch:null,true,candidate.Model,candidate.PrivacyTainted) {
                    PreviousTimestamp = candidate.Timestamp
                };
            return new("inferred-"+Guid.NewGuid().ToString("N"),chain);
        }
    }
    // HA can reuse the same clock line throughout a chat. Keep its original position
    // only on a unique continuation with the same leading system text (including clock).
    // Keep this independent of the conversation fingerprint used for privacy and affinity.
    internal int PlaceTimestamp(Match match, string systemText, int latestUser)
    {
        if (Encoding.UTF8.GetByteCount(systemText) > MaxBytes) return latestUser;
        var fingerprint = Hash("system:" + systemText);
        var previous = match.PreviousTimestamp;
        var index = previous?.SystemFingerprint == fingerprint && previous.MessageIndex <= latestUser
            ? previous.MessageIndex : latestUser;
        match.Timestamp = new(fingerprint, index);
        return index;
    }
    public void Finish(Match match,string answer,bool localAffinity=false) => Finish(match,new JsonObject { ["role"]="assistant",["content"]=answer },localAffinity);
    // Only call Finish with the accepted response, never a speculative candidate.
    public void Finish(Match match,JsonObject message,bool localAffinity=false, int affinityMinutes=30, int failures=0, string? model=null, bool privacyTainted=false)
    {
        string fingerprint;
        try {
            var n=Normalize(message);
            if(n is null || n.Role!="assistant" || Encoding.UTF8.GetByteCount(n.Text)+Encoding.UTF8.GetByteCount(n.Calls)>MaxBytes) return;
            fingerprint=Append(match.Fingerprint,n);
        } catch(Exception e) when(e is InvalidOperationException or JsonException or ArgumentException) { return; }
        if(!match.TryCommit()) return; // A late or repeated completion cannot replace a committed response.
        lock(gate) {
            Prune();
            // Even equal text from a second independent request makes this prefix ambiguous.
            var id=candidates.ContainsKey(fingerprint) ? null : match.Id;
            if(candidates.Count>=Capacity) candidates.Remove(candidates.MinBy(p=>p.Value.Expires).Key);
            match.AcceptedFingerprint=fingerprint;
            bool tainted=id is not null && (match.PrivacyTainted || privacyTainted);
            candidates[fingerprint]=new(id,clock.GetUtcNow()+TimeSpan.FromMinutes(Math.Max(30,affinityMinutes)),clock.GetUtcNow()+TimeSpan.FromMinutes(affinityMinutes),id is not null && localAffinity,localAffinity?failures:0,null,model,tainted,match.Timestamp);
        }
    }
    public void InvalidateModel(string model) {
        if(string.IsNullOrWhiteSpace(model)) return;
        lock(gate) foreach(var p in candidates.Where(kv=>string.Equals(kv.Value.Model,model,StringComparison.OrdinalIgnoreCase)).ToArray()) {
            if(p.Value.PrivacyTainted)
                candidates[p.Key]=p.Value with { LocalAffinity=false, PreparedEpoch=null, Model=null };
            else
                candidates.Remove(p.Key);
        }
    }
    // Attach preparation evidence ONLY to a uniquely committed, unconsumed accepted
    // prefix. The discarded response itself is never normalized or recorded here.
    public bool MarkPrepared(Match match,Guid epoch) {
        lock(gate) {
            Prune();
            if(match.AcceptedFingerprint is not string fingerprint || !candidates.TryGetValue(fingerprint,out var candidate) || candidate.Id!=match.Id || candidate.AffinityExpires<=clock.GetUtcNow()) return false;
            candidates[fingerprint]=candidate with { PreparedEpoch=epoch }; return true;
        }
    }
    public void Clear() { lock(gate) candidates.Clear(); }
    private void Prune() {
        var now=clock.GetUtcNow();
        foreach(var p in candidates.Where(p=>p.Value.Expires<=now).ToArray()) candidates.Remove(p.Key);
    }
}
