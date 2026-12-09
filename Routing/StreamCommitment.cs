using System.Diagnostics;

namespace LocalFirstAiGateway.Routing;

public enum CandidateEventKind
{
    VisibleText,
    ReasoningOrProgress,
    PendingTool,
    ValidatedTerminalOrToolBatch,
    Error
}

public enum CandidateLifecycleState
{
    Uncommitted,
    Offered,
    Committed,
    Completed,
    Aborted
}

/// <summary>Irreversible single-provider commitment state machine for a logical request.
/// Once Committed(provider) is entered, no alternate provider may be selected.</summary>
public sealed class StreamCommitment
{
    private readonly object gate = new();
    public CandidateLifecycleState State { get; private set; } = CandidateLifecycleState.Uncommitted;
    public HandoverRoute? CommittedRoute { get; private set; }
    public string? CommitReason { get; private set; }
    public string? FailureReason { get; private set; }
    public long? CommittedAt { get; private set; }

    public bool IsCommitted
    {
        get { lock (gate) return State is CandidateLifecycleState.Committed or CandidateLifecycleState.Completed or CandidateLifecycleState.Aborted; }
    }

    public bool TryOffer()
    {
        lock (gate)
        {
            if (State != CandidateLifecycleState.Uncommitted) return false;
            State = CandidateLifecycleState.Offered;
            return true;
        }
    }

    public bool TryCommit(HandoverRoute route, string reason, long? timestamp = null)
    {
        lock (gate)
        {
            if (State is CandidateLifecycleState.Committed or CandidateLifecycleState.Completed or CandidateLifecycleState.Aborted)
                return false;
            State = CandidateLifecycleState.Committed;
            CommittedRoute = route;
            CommitReason = reason;
            CommittedAt = timestamp ?? Stopwatch.GetTimestamp();
            return true;
        }
    }

    public bool MarkCompleted()
    {
        lock (gate)
        {
            if (State != CandidateLifecycleState.Committed) return false;
            State = CandidateLifecycleState.Completed;
            return true;
        }
    }

    public bool MarkAborted(string reason)
    {
        lock (gate)
        {
            if (State is CandidateLifecycleState.Completed or CandidateLifecycleState.Aborted) return false;
            State = CandidateLifecycleState.Aborted;
            FailureReason = reason;
            return true;
        }
    }
}

/// <summary>Integration seam for resolved local execution identity, context, and residency epoch.</summary>
public sealed record LocalExecutionTarget(
    string Profile,
    string CanonicalModel,
    string? Digest,
    int? EffectiveContext,
    string ContextSource,
    long ConfigRevision,
    Guid? ResidencyEpoch,
    bool AuthoritativeContext);
