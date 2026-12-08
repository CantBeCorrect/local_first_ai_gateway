namespace LocalFirstAiGateway.Scheduling;

public enum EventuallyAction { WaitNaturally, QueueLocal, Wake, WaitForLocal, RaceCloud, ContinuePrivate, Expire }
public sealed record EventuallyDeadline(DateTimeOffset NaturalUntil, DateTimeOffset CloudEligibleAt,
    DateTimeOffset? HardDeadline, bool AllowCloud, bool WakeAllowed, bool WaitPrivatelyAfterDeadline);

// Deadlines change routing eligibility, never execution priority. The caller must
// capture privacy permission and separately enforce provider budgets and admission.
public static class EventuallyPolicy
{
    public static EventuallyAction Decide(EventuallyDeadline policy, DateTimeOffset now,
        bool desktopOnline, bool localAvailable, bool wakeInProgress)
    {
        if(policy.CloudEligibleAt<policy.NaturalUntil || policy.HardDeadline is DateTimeOffset hard && hard<policy.CloudEligibleAt)
            throw new ArgumentException("Deadlines must be monotonic.");
        if(policy.HardDeadline is DateTimeOffset end && now>=end) return EventuallyAction.Expire;
        if(now>=policy.CloudEligibleAt) {
            if(policy.AllowCloud) return EventuallyAction.RaceCloud;
            if(localAvailable && desktopOnline) return EventuallyAction.QueueLocal;
            return policy.WaitPrivatelyAfterDeadline?EventuallyAction.ContinuePrivate:EventuallyAction.Expire;
        }
        if(desktopOnline) return EventuallyAction.QueueLocal;
        if(now<policy.NaturalUntil) return EventuallyAction.WaitNaturally;
        if(policy.WakeAllowed && !wakeInProgress) return EventuallyAction.Wake;
        return EventuallyAction.WaitForLocal;
    }
}
