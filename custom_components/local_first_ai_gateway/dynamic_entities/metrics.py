"""Content-free metrics and bounded percentile summaries for dynamic entity tools."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field


def _percentile(samples: list[float], pct: float) -> float | None:
    if not samples:
        return None
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


@dataclass(slots=True)
class MetricsRecorder:
    """Bounded content-free operational counters and latencies."""

    max_samples: int = 256
    tool_invocations: int = 0
    references: int = 0
    reference_errors: int = 0
    ambiguous_targets: int = 0
    accepted_targets: int = 0
    verified_targets: int = 0
    unknown_targets: int = 0
    failed_targets: int = 0
    exact_matches: int = 0
    ambiguous_matches: int = 0
    no_matches: int = 0
    truncated_responses: int = 0
    errors: int = 0
    rejected_callers: int = 0
    private_exclusions: int = 0
    private_tainted_responses: int = 0
    cloud_private_blocks: int = 0
    route_checks: int = 0
    route_check_failures: int = 0
    replay_blocks: int = 0
    last_initial_context_bytes: int = 0
    indexed_entity_count: int = 0
    index_cache_hits: int = 0
    schema_cache_hits: int = 0
    prompt_prefix_cache_hits: int = 0
    search_ms: deque[float] = field(init=False)
    state_ms: deque[float] = field(init=False)
    action_ms: deque[float] = field(init=False)
    history_ms: deque[float] = field(init=False)
    index_build_ms: deque[float] = field(init=False)
    context_build_ms: deque[float] = field(init=False)
    tool_schema_ms: deque[float] = field(init=False)

    def __post_init__(self) -> None:
        self.search_ms = deque(maxlen=self.max_samples)
        self.state_ms = deque(maxlen=self.max_samples)
        self.action_ms = deque(maxlen=self.max_samples)
        self.history_ms = deque(maxlen=self.max_samples)
        self.index_build_ms = deque(maxlen=self.max_samples)
        self.context_build_ms = deque(maxlen=self.max_samples)
        self.tool_schema_ms = deque(maxlen=self.max_samples)

    def record_search(self, elapsed_ms: float, *, count: int, ambiguous: bool) -> None:
        self.search_ms.append(round(elapsed_ms, 3))
        if count == 0:
            self.no_matches += 1
        elif ambiguous:
            self.ambiguous_matches += 1
        else:
            self.exact_matches += 1

    def record_result(self, name, args, result) -> None:
        """Observe only structured status. Never retain identifiers, arguments or state."""
        if result.get("replayed"):
            return
        if args.get("reference"):
            self.references += 1
            self.reference_errors += int(not result.get("ok"))
        if result.get("error") == "ambiguous_target":
            self.ambiguous_targets += 1
        counts = result.get("counts")
        if name in ("control", "undo") and isinstance(counts, dict):
            for key in ("accepted", "verified", "unknown", "failed"):
                value = counts.get(key)
                if type(value) is int and value > 0:
                    attr = f"{key}_targets"
                    setattr(self, attr, getattr(self, attr) + value)

    def record_state(self, elapsed_ms: float) -> None:
        self.state_ms.append(round(elapsed_ms, 3))

    def record_action(self, elapsed_ms: float) -> None:
        self.action_ms.append(round(elapsed_ms, 3))

    def record_history(self, elapsed_ms: float) -> None:
        self.history_ms.append(round(elapsed_ms, 3))

    def record_index_build(self, elapsed_ms: float, entity_count: int) -> None:
        self.index_build_ms.append(round(elapsed_ms, 3))
        self.indexed_entity_count = entity_count

    def record_context_build(self, elapsed_ms: float) -> None:
        self.context_build_ms.append(round(elapsed_ms, 3))

    def record_tool_schema(self, elapsed_ms: float) -> None:
        self.tool_schema_ms.append(round(elapsed_ms, 3))

    def snapshot(self) -> dict[str, object]:
        s_list = list(self.search_ms)
        st_list = list(self.state_ms)
        ac_list = list(self.action_ms)
        hi_list = list(self.history_ms)
        ib_list = list(self.index_build_ms)
        cb_list = list(self.context_build_ms)
        ts_list = list(self.tool_schema_ms)
        return {
            "counters": {
                "tool_invocations": self.tool_invocations,
                "references": self.references,
                "reference_errors": self.reference_errors,
                "ambiguous_targets": self.ambiguous_targets,
                "accepted_targets": self.accepted_targets,
                "verified_targets": self.verified_targets,
                "unknown_targets": self.unknown_targets,
                "failed_targets": self.failed_targets,
                "exact_matches": self.exact_matches,
                "ambiguous_matches": self.ambiguous_matches,
                "no_matches": self.no_matches,
                "truncated_responses": self.truncated_responses,
                "errors": self.errors,
                "rejected_callers": self.rejected_callers,
                "private_exclusions": self.private_exclusions,
                "private_tainted_responses": self.private_tainted_responses,
                "cloud_private_blocks": self.cloud_private_blocks,
                "route_checks": self.route_checks,
                "route_check_failures": self.route_check_failures,
                "replay_blocks": self.replay_blocks,
                "last_initial_context_bytes": self.last_initial_context_bytes,
                "indexed_entity_count": self.indexed_entity_count,
                "index_cache_hits": self.index_cache_hits,
                "schema_cache_hits": self.schema_cache_hits,
                "prompt_prefix_cache_hits": self.prompt_prefix_cache_hits,
            },
            "latency_ms": {
                "search_p50": _percentile(s_list, 50),
                "search_p95": _percentile(s_list, 95),
                "state_p50": _percentile(st_list, 50),
                "state_p95": _percentile(st_list, 95),
                "action_p50": _percentile(ac_list, 50),
                "action_p95": _percentile(ac_list, 95),
                "history_p50": _percentile(hi_list, 50),
                "history_p95": _percentile(hi_list, 95),
                "index_build_p50": _percentile(ib_list, 50),
                "index_build_p95": _percentile(ib_list, 95),
                "index_build_last": ib_list[-1] if ib_list else None,
                "context_build_p50": _percentile(cb_list, 50),
                "context_build_p95": _percentile(cb_list, 95),
                "context_build_last": cb_list[-1] if cb_list else None,
                "tool_schema_p50": _percentile(ts_list, 50),
                "tool_schema_p95": _percentile(ts_list, 95),
                "tool_schema_last": ts_list[-1] if ts_list else None,
            },
        }

    def reset(self) -> None:
        self.tool_invocations = 0
        self.references = self.reference_errors = self.ambiguous_targets = 0
        self.accepted_targets = self.verified_targets = self.unknown_targets = self.failed_targets = 0
        self.exact_matches = 0
        self.ambiguous_matches = 0
        self.no_matches = 0
        self.truncated_responses = 0
        self.errors = 0
        self.rejected_callers = 0
        self.private_exclusions = 0
        self.private_tainted_responses = 0
        self.cloud_private_blocks = 0
        self.route_checks = 0
        self.route_check_failures = 0
        self.replay_blocks = 0
        self.last_initial_context_bytes = 0
        self.indexed_entity_count = 0
        self.index_cache_hits = 0
        self.schema_cache_hits = 0
        self.prompt_prefix_cache_hits = 0
        self.search_ms.clear()
        self.state_ms.clear()
        self.action_ms.clear()
        self.history_ms.clear()
        self.index_build_ms.clear()
        self.context_build_ms.clear()
        self.tool_schema_ms.clear()
