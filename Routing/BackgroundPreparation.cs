using LocalFirstAiGateway.Scheduling;

namespace LocalFirstAiGateway.Routing;

// A detached loser is optional local preparation, never a second accepted answer.
// Its existing finite deadline stays in force. Only a genuinely correlated,
// cloud-permitted continuation of the same native context may leave it running.
public sealed record BackgroundPreparation(CancellationTokenSource Cancellation, Action<string> NoteReason,
    string? Conversation, int? Context, InferencePriority Priority, Guid Epoch) {
    public bool CanShare(string path,string? conversation,int? context,InferencePriority priority,bool cloudPermitted,Guid epoch) =>
        path=="/api/chat" && cloudPermitted && Conversation is not null && Conversation==conversation &&
        Context is not null && Context==context && (int)priority<=(int)Priority && Epoch==epoch && !Cancellation.IsCancellationRequested;
    public void Cancel(string reason) { NoteReason(reason); Cancellation.Cancel(); }
}
