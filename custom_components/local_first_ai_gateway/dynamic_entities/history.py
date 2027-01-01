"""Bounded Home Assistant state history and long-term statistics."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import math
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from .history_time import ALLOWED_PERIODS, Window, resolve_windows
from .index import EntityRecord, IndexSnapshot
from .scope import DynamicEntitiesConfig, ScopeKind
from .state_query import READABLE_ATTRIBUTES

ALLOWED_AGGREGATIONS = frozenset({
    "summary", "transitions", "delta", "duration", "count", "last_occurrence", "state_at",
})
_AGGREGATION_ALIASES = {
    "min": "summary",
    "max": "summary",
    "mean": "summary",
    "avg": "summary",
    "average": "summary",
}
CUMULATIVE_STATE_CLASSES = frozenset({"total", "total_increasing"})
RAW_MAX_HOURS = 168
GROUPED_COUNT_WINDOW_SECONDS = 5.0


class RecorderUnavailableError(RuntimeError):
    """The recorder is not available."""


@dataclass(frozen=True, slots=True)
class HistorySample:
    timestamp: str
    state: str
    value: float | None = None
    unit: str | None = None
    state_class: str | None = None


class HistoryProvider(Protocol):
    async def fetch_history(
        self, entity_ids: tuple[str, ...], start: datetime, end: datetime, *, attribute: str | None,
    ) -> dict[str, list[HistorySample]]: ...

    async def fetch_statistics(
        self, entity_ids: tuple[str, ...], start: datetime, end: datetime, *, aggregation: str,
    ) -> dict[str, dict[str, Any]]: ...


def _timeline(samples: list[HistorySample], window: Window) -> list[tuple[datetime, HistorySample]]:
    """Keep the last baseline at or before the start and all in-window reports."""
    rows = sorted(
        ((datetime.fromisoformat(s.timestamp).astimezone(UTC), s) for s in samples),
        key=lambda row: row[0],
    )
    timeline = []
    for when, sample in rows:
        if when >= window.end:
            break
        if when < window.start:
            timeline = [(window.start, sample)]
        else:
            timeline.append((when, sample))
    return timeline


def _calculate(
    samples: list[HistorySample], window: Window, agg: str, state: str | None, budget: int,
) -> dict[str, Any]:
    rows = _timeline(samples, window)
    if not rows:
        return {"error": "no_history", "coverage": "none", "sample_count": 0}
    latest_at, latest = rows[-1]
    result: dict[str, Any] = {"coverage": "complete" if rows[0][0] == window.start else "partial"}
    if agg == "state_at":
        return {"at": (window.end - timedelta(microseconds=1)).isoformat(),
                "state": latest.state, "unit": latest.unit, "coverage": "point"}

    # Keep only the most recent requested transitions, even for noisy sensors.
    changes = deque(maxlen=budget if agg == "transitions" else 1)
    entries = 0
    duration = 0.0
    durations_by_state: dict[str, float] = {}
    observed_seconds = 0.0
    known_seconds = 0.0
    numeric = []
    weighted = []
    units = set()
    missing = ("unknown", "unavailable")
    state_class = next((s.state_class for _, s in rows if s.state_class), None)
    for i, (when, sample) in enumerate(rows):
        until = rows[i + 1][0] if i + 1 < len(rows) else window.end
        seconds = (until - when).total_seconds()
        if sample.state in missing and state != sample.state:
            if seconds:
                result["coverage"] = "partial"
            continue
        observed_seconds += seconds
        if state is not None:
            if sample.state == state:
                duration += seconds
        elif agg == "duration":
            durations_by_state[sample.state] = durations_by_state.get(sample.state, 0.0) + seconds
        # A baseline, an attribute-only update or a return from missing data
        # does not establish an entry into the requested state.
        if agg in ("count", "transitions", "last_occurrence") and i:
            previous = rows[i - 1][1].state
            if previous not in missing and previous != sample.state and state in (None, sample.state):
                entries += 1
                if agg != "count":
                    changes.append({"at": when.isoformat(), "state": sample.state})
        if agg in ("summary", "delta") and sample.value is not None and math.isfinite(sample.value):
            units.add(sample.unit)
            numeric.append(sample.value)
            known_seconds += seconds
            weighted.append(sample.value * seconds)

    if not observed_seconds:
        return {"error": "no_usable_history", "coverage": "none"}
    if agg == "duration":
        if state is not None:
            result.update(state=state, duration_seconds=duration)
        elif len(durations_by_state) > 10:
            return {
                "error": "too_many_states_for_duration",
                "distinct_states": len(durations_by_state),
                "hint": "Specify state='...' to time a specific state, or use aggregation='summary' for numeric sensors.",
            }
        else:
            ordered = sorted(durations_by_state.items(), key=lambda kv: (-kv[1], kv[0]))
            result.update(
                durations_by_state={k: round(v, 3) for k, v in ordered},
                latest=latest.state,
                latest_at=latest_at.isoformat(),
            )
    elif agg == "count":
        result.update(state=state, count=entries)
    elif agg == "last_occurrence":
        result["last_occurrence"] = changes[-1] if changes else None
    elif agg == "transitions":
        result["transitions"] = list(changes)
        if entries > budget:
            result["coverage"] = "truncated"
    elif len(units) > 1:
        return {"error": "incompatible_units"}
    elif agg == "summary":
        if state_class in CUMULATIVE_STATE_CLASSES:
            return {"error": "unsupported_cumulative_summary_use_delta", "state_class": state_class}
        result.update(latest=latest.state, latest_at=latest_at.isoformat(), sample_count=len(rows))
        if numeric:
            result.update(min=min(numeric), max=max(numeric), unit=next(iter(units)))
            if known_seconds:
                result["mean"] = round(math.fsum(weighted) / known_seconds, 4)
            if len(numeric) != len(rows):
                result["coverage"] = "partial"
    elif agg == "delta":
        if len(numeric) < 2:
            return {"error": "insufficient_numeric_samples"}
        delta = math.fsum(
            curr if curr < prev and state_class == "total_increasing" else curr - prev
            for prev, curr in zip(numeric, numeric[1:])
        )
        result.update(delta=round(delta, 4), first_value=numeric[0], latest_value=numeric[-1],
                      unit=next(iter(units)), state_class=state_class)
        if len(numeric) != len(rows):
            result["coverage"] = "partial"
    return result


def _count_event_timestamps(
    samples: list[HistorySample], window: Window, state: str | None,
) -> list[datetime]:
    """Return timestamps of qualifying state entries matching `_calculate(..., agg='count')`."""
    rows = _timeline(samples, window)
    if not rows:
        return []
    missing = ("unknown", "unavailable")
    events: list[datetime] = []
    for i, (when, sample) in enumerate(rows):
        if sample.state in missing and state != sample.state:
            continue
        if i:
            previous = rows[i - 1][1].state
            if previous not in missing and previous != sample.state and state in (None, sample.state):
                events.append(when)
    return events


def _cluster_event_count(
    timestamps: list[datetime], window_seconds: float = GROUPED_COUNT_WINDOW_SECONDS,
) -> int:
    """Count distinct coordinated events across entities, coalescing transitions within `window_seconds`."""
    if not timestamps:
        return 0
    ordered = sorted(timestamps)
    clusters = 1
    anchor = ordered[0]
    for when in ordered[1:]:
        if (when - anchor).total_seconds() > window_seconds:
            clusters += 1
            anchor = when
    return clusters


def _compare(current: dict, previous: dict) -> dict:
    if "error" in previous or "error" in current:
        return {"error": "comparison_unavailable", "previous": previous}
    if current.get("unit") != previous.get("unit"):
        return {"error": "incompatible_units"}
    difference: dict[str, Any] = {
        key: round(current[key] - previous[key], 4)
        for key in ("mean", "min", "max", "count", "duration_seconds", "delta")
        if key in current and key in previous
    }
    if "durations_by_state" in current and "durations_by_state" in previous:
        all_states = sorted(set(current["durations_by_state"]) | set(previous["durations_by_state"]))
        difference["durations_by_state"] = {
            s: round(current["durations_by_state"].get(s, 0.0) - previous["durations_by_state"].get(s, 0.0), 4)
            for s in all_states
        }
    if not difference:
        return {"error": "no_comparable_values", "previous": previous}
    return {"previous": previous, "difference": difference}


class BoundedHistoryService:
    def __init__(self, provider: HistoryProvider, config: DynamicEntitiesConfig, *, timezone_name: str = "UTC"):
        self._provider = provider
        self._config = config
        self._zone = ZoneInfo(timezone_name)
        self._semaphore = asyncio.Semaphore(max(1, config.history_max_concurrent))

    async def query(
        self, snapshot: IndexSnapshot, scope: ScopeKind, *, entity_ids: tuple[str, ...],
        is_visible: Callable[[EntityRecord], bool], aggregation: str = "summary",
        state: str | None = None, attribute: str | None = None, source: str = "auto",
        now: datetime | None = None, **time_args: Any,
    ) -> dict[str, Any]:
        cfg = self._config
        enabled = cfg.history_enabled_private if scope is ScopeKind.PRIVATE else cfg.history_enabled_public
        if not enabled:
            return {"ok": False, "error": "history_disabled_for_scope"}
        raw_agg = str(aggregation).strip().lower()
        agg = _AGGREGATION_ALIASES.get(raw_agg, raw_agg)
        if agg not in ALLOWED_AGGREGATIONS:
            return {
                "ok": False,
                "error": "unsupported_aggregation",
                "allowed_aggregations": sorted(ALLOWED_AGGREGATIONS),
            }
        source = str(source).strip().lower()
        if source not in ("auto", "recorder", "statistics"):
            return {"ok": False, "error": "unsupported_source", "allowed_sources": ["auto", "recorder", "statistics"]}
        if attribute is not None and attribute not in READABLE_ATTRIBUTES:
            return {"ok": False, "error": "unsupported_attribute"}
        if state is not None and agg not in ("duration", "count", "transitions", "last_occurrence"):
            return {"ok": False, "error": "unsupported_state_filter"}
        ids = tuple(dict.fromkeys(e.strip() for e in entity_ids if e.strip()))
        if not ids:
            return {"ok": False, "error": "missing_entity_ids"}
        if len(ids) > cfg.history_max_entities:
            return {"ok": False, "error": "entity_limit_exceeded", "max_entities": cfg.history_max_entities}
        now = now or datetime.now(UTC)
        try:
            windows = resolve_windows(now=now, zone=self._zone, max_hours=cfg.history_max_hours,
                                      aggregation=agg, **time_args)
        except ValueError as err:
            err_payload: dict[str, Any] = {"ok": False, "error": str(err), "max_hours": cfg.history_max_hours}
            if str(err) == "invalid_period":
                err_payload["allowed_periods"] = list(ALLOWED_PERIODS)
            return err_payload
        except OverflowError:
            return {"ok": False, "error": "invalid_interval"}
        if len(windows) > 1 and agg not in ("summary", "delta", "count", "duration"):
            return {"ok": False, "error": "unsupported_comparison"}
        stats_supported = agg in ("summary", "delta") and not attribute
        long_window = any(w.hours > RAW_MAX_HOURS for w in windows)
        if source == "statistics" and not stats_supported:
            return {"ok": False, "error": "unsupported_statistics_query"}
        use_stats = source == "statistics" or (source == "auto" and long_window and stats_supported)
        if long_window and not use_stats:
            return {"ok": False, "error": "interval_exceeds_limit", "max_hours": RAW_MAX_HOURS}

        records = [snapshot.records_by_id[eid] for eid in ids if eid in snapshot.records_by_id]

        def authorized() -> bool:
            return len(records) == len(ids) and all(is_visible(rec) for rec in records)

        denied = {"ok": False, "error": "not_found_or_unauthorized"}
        if not authorized():
            return denied
        if source == "auto" and stats_supported and hasattr(self._provider, "retention_days"):
            retention_days = self._provider.retention_days()
            if retention_days:
                cutoff = now - timedelta(days=retention_days)
                use_stats |= any(w.start < cutoff for w in windows)
        try:
            async with asyncio.timeout(cfg.history_timeout_seconds), self._semaphore:
                responses = []
                for window in windows:
                    if not authorized():
                        return denied
                    if use_stats:
                        data = await self._provider.fetch_statistics(ids, window.start, window.end, aggregation=agg)
                    else:
                        data = await self._provider.fetch_history(ids, window.start, window.end, attribute=attribute)
                    responses.append(data)
        except TimeoutError:
            return {"ok": False, "error": "history_query_timeout"}
        except RecorderUnavailableError:
            return {"ok": False, "error": "recorder_unavailable"}
        except Exception as err:  # noqa: BLE001
            return {"ok": False, "error": f"history_query_failed:{type(err).__name__}"}
        if not authorized():
            return denied

        budget = cfg.history_max_transitions
        truncated = False
        items = []
        for rec in records:
            results = []
            for window, data in zip(windows, responses):
                if use_stats:
                    item = data.get(rec.entity_id) or {"error": "no_statistics", "coverage": "none"}
                else:
                    try:
                        item = _calculate(data.get(rec.entity_id, []), window, agg, state, budget)
                    except (ValueError, OverflowError):
                        item = {"error": "invalid_history_data"}
                results.append(item)
            row = {"entity_id": rec.entity_id, "name": rec.name, **results[0]}
            area = rec.area_name or rec.area_id
            if area:
                row["area"] = area
            if len(results) == 2:
                row["comparison"] = _compare(*results)
                if results[1].get("coverage") == "partial":
                    row["coverage"] = "partial"
                if "error" in row["comparison"]:
                    row["error"] = row["comparison"]["error"]
            budget -= len(row.get("transitions", ()))
            truncated |= row.get("coverage") == "truncated"
            items.append(row)
        errors = [item["error"] for item in items if "error" in item]
        result = {
            "ok": len(errors) < len(items), "source": "home_assistant_statistics" if use_stats else "home_assistant_recorder",
            "timezone": self._zone.key, "aggregation": agg, "truncated": truncated,
            "entities": items,
        }
        if agg == "state_at":
            result["at"] = (windows[0].end - timedelta(microseconds=1)).isoformat()
        else:
            result.update(windows[0].describe())
        if not result["ok"]:
            result["error"] = errors[0]
        if errors or any(item.get("coverage") == "partial" for item in items):
            result["partial"] = True
        if attribute:
            result["attribute"] = attribute
        if agg == "count" and not use_stats and len(records) > 1 and result["ok"]:
            valid_ids = [item["entity_id"] for item in items if "error" not in item]
            if len(valid_ids) > 1:
                curr_ts = [
                    ts
                    for eid in valid_ids
                    for ts in _count_event_timestamps(responses[0].get(eid, []), windows[0], state)
                ]
                grouped_count = _cluster_event_count(curr_ts)
                result["grouped_count"] = grouped_count
                result["grouped_window_seconds"] = int(GROUPED_COUNT_WINDOW_SECONDS)
                total_entity_counts = sum(int(item.get("count", 0)) for item in items if "error" not in item)
                if grouped_count < total_entity_counts:
                    result["note"] = (
                        f"Multiple entities changed simultaneously within {int(GROUPED_COUNT_WINDOW_SECONDS)}s; "
                        "grouped_count counts each coordinated event once (do not sum individual bulb counts for a room)."
                    )
                if len(windows) == 2:
                    prev_ts = [
                        ts
                        for eid in valid_ids
                        for ts in _count_event_timestamps(responses[1].get(eid, []), windows[1], state)
                    ]
                    prev_grouped = _cluster_event_count(prev_ts)
                    result["grouped_comparison"] = {
                        "previous": prev_grouped,
                        "difference": grouped_count - prev_grouped,
                    }
        if len(windows) == 2:
            result["comparison_window"] = windows[1].describe()
        return result
