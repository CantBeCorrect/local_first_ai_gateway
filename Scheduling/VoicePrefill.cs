using System.Text.Json.Nodes;
using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Routing;
using LocalFirstAiGateway.Statistics;

namespace LocalFirstAiGateway.Scheduling;

// Single-use, short-lived permission for this listening window. The gateway
// retains no previous message, tool definition or caller identity.
public sealed record PrefillInput(Guid Ticket,string Satellite,string Session,string Alias,int Context,
                                   string SystemPrompt,JsonArray Tools,bool? Think=null)
{
    public JsonObject? Prepare(string model,bool instant,RuntimeSettings cfg) {
        if(!new VoiceInput(SystemPrompt,Tools,[],Context,0,false).Valid()) return null;
        var body=new JsonObject {
            ["model"]=model,["options"]=new JsonObject {["num_ctx"]=Context},
            ["messages"]=new JsonArray(
                new JsonObject {["role"]="system",["content"]=SystemPrompt},
                new JsonObject {["role"]="user",["content"]=""})
        };
        if(Tools.Count>0) body["tools"]=Tools.DeepClone();
        if(Think.HasValue) body["think"]=Think.Value;
        AssistContext.Extract(body);
        if(instant) VoiceResponsePolicy.Apply(body,cfg.VoiceResponseTargetWords);
        PromptCacheNormalizer.StabilizeSystemTimestamp(body);
        body["messages"]![1]!["content"]="";
        return body;
    }
}

public sealed class VoicePrefill(TimeProvider? time=null)
{
    readonly TimeProvider clock=time??TimeProvider.System;
    readonly object gate=new();
    (Guid Id,string Satellite,string Session,long Started,RuntimeSettings Settings)? ticket;
    CancellationTokenSource? active;
    TaskCompletionSource<bool>? completion;
    string outcome="idle";
    string? reason;
    int tokens;
    int transcribing;

    public Guid? Offer(string satellite,string session,RuntimeSettings cfg) {
        lock(gate) {
            if(!cfg.NativeLlamaEnabled || !cfg.VoicePrefillEnabled || cfg.VoicePreparationMode=="off" ||
               active!=null || transcribing!=0) return null;
            var id=Guid.NewGuid();
            ticket=(id,satellite,session,clock.GetTimestamp(),cfg);
            return id;
        }
    }

    public CancellationTokenSource? Start(PrefillInput request,RuntimeSettings cfg,CancellationToken disconnected) {
        lock(gate) {
            if(ticket is not {} t || request.Ticket!=t.Id || request.Session!=t.Session || request.Satellite!=t.Satellite ||
               !ReferenceEquals(cfg,t.Settings) || active!=null || transcribing!=0) return null;
            ticket=null;
            var remaining=TimeSpan.FromMilliseconds(cfg.VoicePrefillTimeoutMs)-clock.GetElapsedTime(t.Started);
            if(remaining<=TimeSpan.Zero) {outcome="expired";return null;}
            completion=new(TaskCreationOptions.RunContinuationsAsynchronously);
            active=CancellationTokenSource.CreateLinkedTokenSource(disconnected);
            active.CancelAfter(remaining);
            outcome="preparing";
            reason=null;
            tokens=0;
            return active;
        }
    }

    public void Finish(string result,int count,bool released,string? detail=null) {
        lock(gate) {
            outcome=result; reason=detail; tokens=count;
            active?.Dispose(); active=null;
            completion?.TrySetResult(released); completion=null;
        }
    }

    public void Cancel() {
        lock(gate) { ticket=null; active?.Cancel(); }
    }

    // Begin draining an active native batch while Smart Turn evaluates the pause.
    // Preserve the drain outcome even if it completes before final recognition.
    public Task<bool>? BeginDrain() {
        lock(gate) {
            var pending=completion?.Task;
            if(pending!=null) active?.Cancel();
            return pending;
        }
    }

    // Only the desktop leg waits for a decode boundary. Wyoming remains free
    // to finish immediately. A missed deadline forces CPU transcription.
    public async Task<bool> YieldToWhisper(int milliseconds,CancellationToken ct,Task<bool>? earlierDrain=null) {
        Task<bool>? released;
        lock(gate) {
            transcribing++;
            Cancel();
            released=completion?.Task ?? earlierDrain;
        }
        if(released==null) return true;
        try { return await released.WaitAsync(TimeSpan.FromMilliseconds(milliseconds),ct); }
        catch(TimeoutException) { return false; }
    }
    public bool TryBeginWhisperPreview() {
        lock(gate) {
            if(active!=null || transcribing!=0) return false;
            transcribing++;
            return true;
        }
    }

    public void EndWhisper() { lock(gate) transcribing--; }
    public bool Running { get { lock(gate) return active!=null; } }
    public object Status() { lock(gate) return new {outcome,reason,tokens,active=active!=null}; }
}
