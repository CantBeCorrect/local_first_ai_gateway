"""Detect terminal transitions using the existing status coordinator, never prompt/result text."""
import uuid

TERMINAL = frozenset(("completed", "failed", "cancelled", "expired", "interrupted"))


class DeferredTerminalEvents:
    def __init__(self, entry_id):
        self.entry_id = entry_id
        self._seen = None

    def observe(self, status):
        deferred = status.get("deferred") if isinstance(status, dict) else None
        if not isinstance(deferred, dict) or deferred.get("healthy") is not True or not isinstance(deferred.get("jobs"), list):
            return []  # never reset deduplication on failed/unavailable snapshots
        seen = set()
        events = []
        for job in deferred["jobs"]:
            if not isinstance(job, dict) or job.get("state") not in TERMINAL or not isinstance(job.get("finishedAt"), str):
                continue
            try:
                job_id = str(uuid.UUID(job["id"]))
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            marker = (job_id, job["finishedAt"], job["state"])
            if marker in seen:
                continue
            seen.add(marker)
            if self._seen is not None and marker not in self._seen:
                events.append({"config_entry_id": self.entry_id, "job_id": job_id,
                               "state": job["state"], "finished_at": job["finishedAt"],
                               "winner": job.get("winner") if job.get("winner") in ("local", "cloud") else None})
        self._seen = seen
        return events
