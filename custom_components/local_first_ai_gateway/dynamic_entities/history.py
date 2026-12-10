"""Opt-in bounded read-only history adapter with concurrency, interval, and cumulative-delta guards."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .index import EntityRecord, IndexSnapshot
from .scope import DynamicEntitiesConfig, ScopeKind

ALLOWED_AGGREGATIONS = frozenset({"summary", "transitions", "delta"})
CUMULATIVE_STATE_CLASSES = frozenset({"total", "total_increasing"})


class RecorderUnavailableError(RuntimeError):
    """Raised when HA recorder/history backend is not available."""


@dataclass(frozen=True, slots=True)
class HistorySample:
    """Single historical observation for an authorized entity."""

    timestamp: str
    state: str
    value: float | None = None
    unit: str | None = None
    state_class: str | None = None


class HistoryProvider(Protocol):
    """Port for bounded read-only recorder queries."""

    async def fetch_history(
        self,
        entity_ids: tuple[str, ...],
        hours: float,
        *,
        include_transitions: bool,
    ) -> dict[str, list[HistorySample]]:
        ...


class BoundedHistoryService:
    """Enforces opt-in per-scope enablement, live auth, concurrency, timeout, and unit semantics."""

    def __init__(
        self,
        provider: HistoryProvider,
        config: DynamicEntitiesConfig,
        *,
        timezone_name: str = "UTC",
    ) -> None:
        self._provider = provider
        self._config = config
        self._timezone = timezone_name
        self._semaphore = asyncio.Semaphore(max(1, config.history_max_concurrent))

    async def query(
        self,
        snapshot: IndexSnapshot,
        scope: ScopeKind,
        *,
        entity_ids: tuple[str, ...],
        hours: float = 24.0,
        aggregation: str = "summary",
        is_visible: Callable[[EntityRecord], bool],
    ) -> dict[str, Any]:
        enabled = (
            self._config.history_enabled_private
            if scope is ScopeKind.PRIVATE
            else self._config.history_enabled_public
        )
        if not enabled:
            return {"ok": False, "error": "history_disabled_for_scope"}

        agg = str(aggregation).strip().lower()
        if agg not in ALLOWED_AGGREGATIONS:
            return {"ok": False, "error": "unsupported_aggregation"}

        clean_ids = tuple(dict.fromkeys(str(e).strip() for e in entity_ids if str(e).strip()))
        if not clean_ids:
            return {"ok": False, "error": "missing_entity_ids"}
        if len(clean_ids) > self._config.history_max_entities:
            return {
                "ok": False,
                "error": "entity_limit_exceeded",
                "max_entities": self._config.history_max_entities,
            }

        try:
            bounded_hours = float(hours)
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid_interval"}
        if bounded_hours <= 0 or bounded_hours > float(self._config.history_max_hours):
            return {
                "ok": False,
                "error": "interval_exceeds_limit",
                "max_hours": self._config.history_max_hours,
            }

        # Enforce live visibility & public private-entity exclusion BEFORE hitting recorder.
        authorized_records: list[EntityRecord] = []
        for eid in clean_ids:
            rec = snapshot.records_by_id.get(eid)
            if rec is None or not is_visible(rec):
                return {"ok": False, "error": "not_found_or_unauthorized"}
            authorized_records.append(rec)

        try:
            async with self._semaphore:
                async with asyncio.timeout(self._config.history_timeout_seconds):
                    raw = await self._provider.fetch_history(
                        clean_ids,
                        bounded_hours,
                        include_transitions=(agg == "transitions"),
                    )
        except TimeoutError:
            return {"ok": False, "error": "history_query_timeout"}
        except RecorderUnavailableError:
            return {"ok": False, "error": "recorder_unavailable"}
        except Exception as err:  # noqa: BLE001
            return {"ok": False, "error": f"history_query_failed:{type(err).__name__}"}

        # Re-check visibility after async await before serializing any data.
        for rec in authorized_records:
            if not is_visible(rec):
                return {"ok": False, "error": "not_found_or_unauthorized"}

        items: list[dict[str, Any]] = []
        transition_budget = self._config.history_max_transitions
        truncated = False

        for rec in authorized_records:
            samples = raw.get(rec.entity_id, [])
            if not samples:
                items.append({
                    "entity_id": rec.entity_id,
                    "name": rec.name,
                    "coverage": "none",
                    "sample_count": 0,
                })
                continue

            unit = next((s.unit for s in samples if s.unit), None)
            state_class = next((s.state_class for s in samples if s.state_class), None)
            numeric = [s.value for s in samples if s.value is not None]

            if agg == "summary":
                if state_class in CUMULATIVE_STATE_CLASSES:
                    items.append({
                        "entity_id": rec.entity_id,
                        "name": rec.name,
                        "error": "unsupported_cumulative_summary_use_delta",
                        "state_class": state_class,
                        "unit": unit,
                    })
                    continue
                entry: dict[str, Any] = {
                    "entity_id": rec.entity_id,
                    "name": rec.name,
                    "latest": samples[-1].state,
                    "latest_at": samples[-1].timestamp,
                    "sample_count": len(samples),
                    "coverage": "complete",
                }
                if unit:
                    entry["unit"] = unit
                if numeric:
                    entry["min"] = min(numeric)
                    entry["max"] = max(numeric)
                    entry["mean"] = round(sum(numeric) / len(numeric), 4)
                items.append(entry)
            elif agg == "delta":
                if len(numeric) < 2:
                    items.append({
                        "entity_id": rec.entity_id,
                        "name": rec.name,
                        "error": "insufficient_numeric_samples",
                        "unit": unit,
                    })
                    continue
                delta = 0.0
                for prev, curr in zip(numeric, numeric[1:]):
                    if curr >= prev:
                        delta += curr - prev
                    elif state_class == "total_increasing":
                        # Counter reset: treat new value as post-reset accumulation.
                        delta += curr
                    else:
                        delta += curr - prev
                items.append({
                    "entity_id": rec.entity_id,
                    "name": rec.name,
                    "delta": round(delta, 4),
                    "first_value": numeric[0],
                    "latest_value": numeric[-1],
                    "unit": unit,
                    "state_class": state_class,
                    "coverage": "complete",
                })
            else:
                if transition_budget <= 0:
                    truncated = True
                    items.append({
                        "entity_id": rec.entity_id,
                        "name": rec.name,
                        "transitions": [],
                        "coverage": "truncated",
                    })
                    continue
                take = samples[:transition_budget]
                is_cut = len(samples) > transition_budget
                if is_cut:
                    truncated = True
                transition_budget -= len(take)
                items.append({
                    "entity_id": rec.entity_id,
                    "name": rec.name,
                    "transitions": [
                        {"at": s.timestamp, "state": s.state}
                        for s in take
                    ],
                    "coverage": "truncated" if is_cut else "complete",
                })

        return {
            "ok": True,
            "source": "home_assistant_recorder",
            "interval_hours": bounded_hours,
            "timezone": self._timezone,
            "aggregation": agg,
            "truncated": truncated,
            "entities": items,
        }
