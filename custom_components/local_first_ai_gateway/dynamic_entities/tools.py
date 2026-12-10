"""Tool orchestration, strict attribute allowlisting, authorization checks, and response byte caps."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import time
from typing import Any, Protocol

from .actions import ActionController
from .history import BoundedHistoryService
from .index import EntityMetadataIndex, EntityRecord
from .metrics import MetricsRecorder
from .presence import PresenceReading, resolve_presence_hint
from .ranking import search_entities
from .scope import CallerInfo, ScopeKind, ScopePolicy

STATE_ATTRIBUTE_ALLOWLIST = frozenset({
    "unit_of_measurement",
    "device_class",
    "brightness",
    "color_temp_kelvin",
    "rgb_color",
    "current_temperature",
    "temperature",
    "hvac_mode",
    "humidity",
    "current_position",
    "percentage",
    "volume_level",
    "is_volume_muted",
    "media_title",
    "media_artist",
    "state_class",
})

MAX_STATE_LOOKUP_ENTITIES = 20


@dataclass(frozen=True, slots=True)
class LiveEntityState:
    """Authorized live HA state snapshot with filtered attributes."""

    entity_id: str
    state: str
    last_updated: str | None = None
    attributes: Mapping[str, Any] = None  # type: ignore[assignment]


class StateReader(Protocol):
    """Port for reading live HA state and authorization checks."""

    def is_exposed(self, assistant: str, entity_id: str) -> bool:
        ...

    def can_read(self, user_id: str | None, entity_id: str) -> bool:
        ...

    def can_control(self, user_id: str | None, entity_id: str) -> bool:
        ...

    def get_state(self, entity_id: str) -> LiveEntityState | None:
        ...

    def area_for_device(self, device_id: str | None) -> tuple[str | None, str | None]:
        ...

    def presence_reading(self, entity_id: str, confidence_entity: str) -> PresenceReading | None:
        ...


def enforce_result_byte_budget(payload: dict[str, Any], max_bytes: int) -> tuple[dict[str, Any], bool]:
    """Ensure serialized JSON response stays within UTF-8 byte budget without breaking valid JSON."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) <= max_bytes:
        return payload, False

    trimmed = dict(payload)
    trimmed["truncated"] = True
    # Drop list items cleanly until within budget.
    for list_key in ("matches", "entities", "results", "candidates"):
        if isinstance(trimmed.get(list_key), list):
            items = list(trimmed[list_key])
            while items:
                trimmed[list_key] = items
                if len(json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= max_bytes:
                    return trimmed, True
                items.pop()
            trimmed[list_key] = []
    return trimmed, True


class DynamicToolSuite:
    """Scope-bound tool suite executed by HA LLM APIs."""

    def __init__(
        self,
        *,
        scope: ScopeKind,
        policy: ScopePolicy,
        index: EntityMetadataIndex,
        state_reader: StateReader,
        action_controller: ActionController,
        history_service: BoundedHistoryService | None,
        metrics: MetricsRecorder,
        now_provider: Callable[[], Any] | None = None,
    ) -> None:
        self.scope = scope
        self.policy = policy
        self.index = index
        self.state_reader = state_reader
        self.action_controller = action_controller
        self.history_service = history_service
        self.metrics = metrics
        if now_provider is None:
            from datetime import datetime, timezone
            self._now = lambda: datetime.now(timezone.utc)
        else:
            self._now = now_provider

    def available_tool_names(self) -> tuple[str, ...]:
        names = ["search_entities", "get_area_entities", "get_entity_states", "control_entities"]
        history_on = (
            self.policy.config.history_enabled_private
            if self.scope is ScopeKind.PRIVATE
            else self.policy.config.history_enabled_public
        )
        if history_on and self.history_service is not None:
            names.append("get_entity_history")
        return tuple(names)

    def _visibility_checker(self, caller: CallerInfo) -> Callable[[EntityRecord], bool]:
        def _visible(rec: EntityRecord) -> bool:
            exposed = self.state_reader.is_exposed(caller.assistant, rec.entity_id)
            can_read = self.state_reader.can_read(caller.user_id, rec.entity_id)
            visible = self.policy.is_entity_visible(
                self.scope,
                rec.entity_id,
                exposed=exposed,
                user_can_read=can_read,
                registry_id=rec.registry_id,
                unique_id=rec.unique_id,
            )
            if not visible and exposed and can_read and self.scope is ScopeKind.PUBLIC:
                self.metrics.private_exclusions += 1
            return visible

        return _visible

    def _control_checker(self, caller: CallerInfo) -> Callable[[EntityRecord], bool]:
        def _can_control(rec: EntityRecord) -> bool:
            return self.state_reader.can_control(caller.user_id, rec.entity_id)

        return _can_control

    def _hidden_member_checker(self, caller: CallerInfo) -> Callable[[str], bool]:
        def _is_hidden_or_unauthorized(entity_id: str) -> bool:
            exposed = self.state_reader.is_exposed(caller.assistant, entity_id)
            can_read = self.state_reader.can_read(caller.user_id, entity_id)
            if not exposed or not can_read:
                return True
            if self.scope is ScopeKind.PUBLIC:
                snap = self.index.snapshot
                rec = snap.records_by_id.get(entity_id) if snap else None
                return self.policy.is_private_entity(
                    entity_id,
                    registry_id=rec.registry_id if rec else None,
                    unique_id=rec.unique_id if rec else None,
                )
            return False

        return _is_hidden_or_unauthorized

    def _contextual_areas(self, caller: CallerInfo) -> tuple[str | None, str | None]:
        sat_area_id: str | None = None
        if self.policy.config.area_hints and caller.device_id:
            sat_area_id, _ = self.state_reader.area_for_device(caller.device_id)
        snap = self.index.snapshot
        known_areas = snap.records_by_id and self.index.known_area_ids() if snap else frozenset()
        pres_area_id: str | None = None
        if self.policy.config.presence_enabled and self.policy.config.presence_entity:
            reading = self.state_reader.presence_reading(
                self.policy.config.presence_entity,
                self.policy.config.presence_confidence_entity,
            )
            hint = resolve_presence_hint(
                self.policy.config,
                self.scope,
                reading,
                now=self._now(),
                known_area_ids=known_areas,
            )
            if hint is not None and hint.fresh:
                pres_area_id = hint.area_id
        return sat_area_id, pres_area_id

    def _finalize(self, payload: dict[str, Any]) -> dict[str, Any]:
        bounded, was_truncated = enforce_result_byte_budget(payload, self.policy.config.result_bytes)
        if was_truncated:
            self.metrics.truncated_responses += 1
        if not bounded.get("ok", True):
            self.metrics.errors += 1
        return bounded

    async def call_tool(
        self,
        tool_name: str,
        args: Mapping[str, Any] | None,
        caller: CallerInfo,
        *,
        invocation_id: str | None = None,
    ) -> dict[str, Any]:
        self.metrics.tool_invocations += 1
        verification = self.policy.verify_caller(self.scope, caller)
        if not verification.allowed:
            self.metrics.rejected_callers += 1
            return self._finalize({"ok": False, "error": verification.reason})

        snap = self.index.snapshot
        if snap is None:
            return self._finalize({"ok": False, "error": "index_not_ready"})

        clean_args = dict(args or {})
        is_visible = self._visibility_checker(caller)

        if tool_name == "search_entities":
            t0 = time.perf_counter()
            sat_area_id, pres_area_id = self._contextual_areas(caller)
            res = search_entities(
                snap,
                is_visible=is_visible,
                query=str(clean_args.get("query", "")),
                area=clean_args.get("area"),
                floor=clean_args.get("floor"),
                domain=clean_args.get("domain"),
                device_class=clean_args.get("device_class"),
                limit=clean_args.get("limit", self.policy.config.search_limit),
                cursor=clean_args.get("cursor"),
                satellite_area_id=sat_area_id,
                presence_area_id=pres_area_id,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.metrics.record_search(elapsed_ms, count=len(res.matches), ambiguous=res.ambiguous)
            return self._finalize({
                "ok": True,
                "matches": [
                    {
                        "entity_id": m.record.entity_id,
                        "name": m.record.name,
                        "domain": m.record.domain,
                        "area": m.record.area_name or m.record.area_id,
                        "available": m.record.available,
                    }
                    for m in res.matches
                ],
                "ambiguous": res.ambiguous,
                "has_more": res.has_more,
                "next_cursor": res.next_cursor,
            })

        if tool_name == "get_area_entities":
            area_arg = clean_args.get("area")
            floor_arg = clean_args.get("floor")
            if not area_arg and not floor_arg:
                return self._finalize({"ok": False, "error": "area_or_floor_required"})
            t0 = time.perf_counter()
            sat_area_id, pres_area_id = self._contextual_areas(caller)
            res = search_entities(
                snap,
                is_visible=is_visible,
                query="",
                area=str(area_arg) if area_arg else None,
                floor=str(floor_arg) if floor_arg else None,
                domain=clean_args.get("domain"),
                limit=clean_args.get("limit", 20),
                cursor=clean_args.get("cursor"),
                satellite_area_id=sat_area_id,
                presence_area_id=pres_area_id,
            )
            self.metrics.record_search((time.perf_counter() - t0) * 1000.0, count=len(res.matches), ambiguous=False)
            return self._finalize({
                "ok": True,
                "entities": [
                    {
                        "entity_id": m.record.entity_id,
                        "name": m.record.name,
                        "domain": m.record.domain,
                        "area": m.record.area_name or m.record.area_id,
                        "available": m.record.available,
                    }
                    for m in res.matches
                ],
                "truncated": res.has_more,
                "has_more": res.has_more,
                "next_cursor": res.next_cursor,
            })

        if tool_name == "get_entity_states":
            t0 = time.perf_counter()
            raw_ids = clean_args.get("entity_ids")
            target_ids: tuple[str, ...] = ()
            if isinstance(raw_ids, (list, tuple)):
                target_ids = tuple(str(x).strip() for x in raw_ids if str(x).strip())
            elif isinstance(clean_args.get("entity_id"), str):
                target_ids = (clean_args["entity_id"].strip(),)
            if not target_ids and clean_args.get("query"):
                sat_area_id, pres_area_id = self._contextual_areas(caller)
                found = search_entities(
                    snap,
                    is_visible=is_visible,
                    query=str(clean_args["query"]),
                    area=clean_args.get("area"),
                    domain=clean_args.get("domain"),
                    limit=self.policy.config.search_limit,
                    satellite_area_id=sat_area_id,
                    presence_area_id=pres_area_id,
                )
                target_ids = tuple(m.record.entity_id for m in found.matches)
            if not target_ids:
                return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
            if len(target_ids) > MAX_STATE_LOOKUP_ENTITIES:
                target_ids = target_ids[:MAX_STATE_LOOKUP_ENTITIES]
                exceeded = True
            else:
                exceeded = False

            states_out: list[dict[str, Any]] = []
            for eid in target_ids:
                rec = snap.records_by_id.get(eid)
                if rec is None or not is_visible(rec):
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                live = self.state_reader.get_state(eid)
                if live is None:
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                # Re-check visibility after reading live state in case exposure/scope changed.
                if not is_visible(rec):
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                filtered_attrs = {
                    k: v
                    for k, v in dict(live.attributes or {}).items()
                    if k in STATE_ATTRIBUTE_ALLOWLIST
                }
                states_out.append({
                    "entity_id": eid,
                    "name": rec.name,
                    "state": live.state,
                    "available": live.state not in ("unavailable", "unknown"),
                    "last_updated": live.last_updated,
                    "attributes": filtered_attrs,
                })
            self.metrics.record_state((time.perf_counter() - t0) * 1000.0)
            return self._finalize({"ok": True, "entities": states_out, "truncated": exceeded})

        if tool_name == "control_entities":
            t0 = time.perf_counter()
            raw_ids = clean_args.get("entity_ids")
            if isinstance(raw_ids, str):
                target_ids = (raw_ids.strip(),) if raw_ids.strip() else ()
            elif isinstance(raw_ids, (list, tuple)):
                target_ids = tuple(str(x).strip() for x in raw_ids if str(x).strip())
            elif isinstance(clean_args.get("entity_id"), str) and clean_args["entity_id"].strip():
                target_ids = (clean_args["entity_id"].strip(),)
            else:
                target_ids = ()

            action_name = str(clean_args.get("action", "")).strip()
            if not action_name:
                return self._finalize({"ok": False, "error": "missing_action"})

            sat_area_id, pres_area_id = self._contextual_areas(caller)
            res = await self.action_controller.execute_control(
                snap,
                self.policy.config,
                scope_label=self.scope.value,
                conversation_id=caller.conversation_id,
                invocation_id=invocation_id,
                action=action_name,
                params=clean_args.get("params") if isinstance(clean_args.get("params"), Mapping) else None,
                target_ids=target_ids,
                query=clean_args.get("query"),
                area=clean_args.get("area"),
                floor=clean_args.get("floor"),
                domain=clean_args.get("domain"),
                group_intent=bool(clean_args.get("group_intent", False)),
                satellite_area_id=sat_area_id,
                presence_area_id=pres_area_id,
                is_visible=is_visible,
                can_control=self._control_checker(caller),
                is_private_or_unauthorized_id=self._hidden_member_checker(caller),
                user_id=caller.user_id,
            )
            if res.get("replay_blocked"):
                self.metrics.replay_blocks += 1
            self.metrics.record_action((time.perf_counter() - t0) * 1000.0)
            return self._finalize(res)

        if tool_name == "get_entity_history":
            if self.history_service is None:
                return self._finalize({"ok": False, "error": "history_disabled_for_scope"})
            t0 = time.perf_counter()
            raw_ids = clean_args.get("entity_ids")
            if isinstance(raw_ids, (list, tuple)):
                entity_ids = tuple(str(x).strip() for x in raw_ids if str(x).strip())
            elif isinstance(clean_args.get("entity_id"), str) and clean_args["entity_id"].strip():
                entity_ids = (clean_args["entity_id"].strip(),)
            else:
                entity_ids = ()
            res = await self.history_service.query(
                snap,
                self.scope,
                entity_ids=entity_ids,
                hours=clean_args.get("hours", 24.0),
                aggregation=clean_args.get("aggregation", "summary"),
                is_visible=is_visible,
            )
            self.metrics.record_history((time.perf_counter() - t0) * 1000.0)
            return self._finalize(res)

        return self._finalize({"ok": False, "error": f"unknown_tool:{tool_name}"})
