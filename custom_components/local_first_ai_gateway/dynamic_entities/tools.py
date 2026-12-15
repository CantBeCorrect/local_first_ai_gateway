"""Tool orchestration, strict attribute allowlisting, authorization checks, and response byte caps."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import logging
import time
from typing import Any, Protocol

_LOGGER = logging.getLogger(__name__)

from .actions import LIGHT_TIMING, ActionController
from .history import BoundedHistoryService
from .index import EntityMetadataIndex, EntityRecord
from .metrics import MetricsRecorder
from .presence import PresenceReading, resolve_presence_hint
from .ranking import resolve_action_targets, resolve_entity_id_relaxed, search_entities
from .scope import (
    TAINT_KEY,
    TAINT_VALUE,
    CallerInfo,
    ConversationTaintTracker,
    ScopeKind,
    ScopePolicy,
    tool_call_fingerprint,
)

STATE_ATTRIBUTE_ALLOWLIST = frozenset({
    "unit_of_measurement",
    "device_class",
    "state_class",
    # light
    "brightness",
    "color_mode",
    "supported_color_modes",
    "color_temp_kelvin",
    "min_color_temp_kelvin",
    "max_color_temp_kelvin",
    "rgb_color",
    "hs_color",
    "xy_color",
    "effect",
    "effect_list",
    # climate
    "current_temperature",
    "temperature",
    "target_temp_high",
    "target_temp_low",
    "min_temp",
    "max_temp",
    "hvac_mode",
    "hvac_modes",
    "preset_mode",
    "preset_modes",
    "fan_mode",
    "fan_modes",
    "swing_mode",
    "swing_modes",
    "humidity",
    # cover
    "current_position",
    "current_tilt_position",
    # fan
    "percentage",
    "oscillating",
    "direction",
    # media_player
    "volume_level",
    "is_volume_muted",
    "media_title",
    "media_artist",
    "source",
    "source_list",
    "sound_mode",
    "sound_mode_list",
    "shuffle",
    "repeat",
    # select / input_select
    "options",
    # number / input_number
    "min",
    "max",
    "step",
    # vacuum
    "battery_level",
    "fan_speed",
    "fan_speed_list",
    # timer
    "duration",
    "remaining",
    "finishes_at",
    # calendar
    "message",
    "start_time",
    "end_time",
    "all_day",
    "location",
    # input_datetime
    "has_date",
    "has_time",
})

MAX_STATE_LOOKUP_ENTITIES = 20
MAX_TODO_ITEMS = 100
MAX_CALENDAR_EVENTS = 50
MAX_CALENDAR_HOURS = 720.0
_LIGHT_CONTROL_FIELDS = LIGHT_TIMING | {"brightness_pct", "relative_brightness_pct", "color_name"}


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

    async def async_daily_forecast(self, entity_id: str, day: str, user_id: str | None) -> dict[str, Any] | None:
        ...

    def area_for_device(self, device_id: str | None) -> tuple[str | None, str | None]:
        ...

    def presence_reading(self, entity_id: str, confidence_entity: str) -> PresenceReading | None:
        ...


class ToolRouteChecker(Protocol):
    """Port for verifying with the gateway whether a tool call originated on a local route."""

    async def check_tool_route(self, fingerprint: str) -> str:
        ...


def _parse_params_arg(raw_params: Any) -> Mapping[str, Any] | None:
    """Accept mapping or JSON-encoded object string for tool params."""
    if isinstance(raw_params, Mapping):
        return raw_params
    if isinstance(raw_params, str) and raw_params.strip():
        try:
            parsed = json.loads(raw_params.strip())
            if isinstance(parsed, Mapping):
                return parsed
        except (ValueError, TypeError):
            return None
    return None


def _parse_entity_id_args(raw_ids: Any, raw_single: Any) -> tuple[str, ...]:
    """Normalize entity_ids/entity_id tool arguments, accepting lists or comma-separated strings."""
    items: list[str] = []
    if isinstance(raw_ids, (list, tuple)):
        for entry in raw_ids:
            for part in str(entry).split(","):
                s = part.strip()
                if s:
                    items.append(s)
    elif isinstance(raw_ids, str) and raw_ids.strip():
        s_raw = raw_ids.strip()
        if s_raw.startswith("[") and s_raw.endswith("]"):
            try:
                parsed = json.loads(s_raw)
                if isinstance(parsed, list):
                    for entry in parsed:
                        for part in str(entry).split(","):
                            s = part.strip()
                            if s:
                                items.append(s)
            except (ValueError, TypeError):
                pass
        if not items:
            for part in s_raw.split(","):
                s = part.strip()
                if s:
                    items.append(s)
    elif isinstance(raw_single, str) and raw_single.strip():
        for part in raw_single.split(","):
            s = part.strip()
            if s:
                items.append(s)
    return tuple(dict.fromkeys(items))


def enforce_result_byte_budget(payload: dict[str, Any], max_bytes: int) -> tuple[dict[str, Any], bool]:
    """Ensure serialized JSON response stays within UTF-8 byte budget without breaking valid JSON."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) <= max_bytes:
        return payload, False

    trimmed = dict(payload)
    trimmed["truncated"] = True
    # Drop list items cleanly until within budget.
    if isinstance(trimmed.get("public_browse_hint"), dict) and isinstance(
        trimmed["public_browse_hint"].get("sample_entities"), list
    ):
        hint = dict(trimmed["public_browse_hint"])
        items = list(hint["sample_entities"])
        while items:
            hint["sample_entities"] = items
            trimmed["public_browse_hint"] = hint
            if len(json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= max_bytes:
                return trimmed, True
            items.pop()
        hint["sample_entities"] = []
        trimmed["public_browse_hint"] = hint
    for list_key in ("matches", "entities", "results", "candidates", "items", "events"):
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
        route_checker: ToolRouteChecker | None = None,
        taint_tracker: ConversationTaintTracker | None = None,
        now_provider: Callable[[], Any] | None = None,
    ) -> None:
        self.scope = scope
        self.policy = policy
        self.index = index
        self.state_reader = state_reader
        self.action_controller = action_controller
        self.history_service = history_service
        self.metrics = metrics
        self.route_checker = route_checker
        self.taint_tracker = taint_tracker or ConversationTaintTracker()
        if now_provider is None:
            from datetime import datetime, timezone
            self._now = lambda: datetime.now(timezone.utc)
        else:
            self._now = now_provider

    def available_tool_names(self) -> tuple[str, ...]:
        names = ["search_entities", "get_area_entities", "get_entity_states", "control_entities", "get_todo_items", "get_calendar_events"]
        names.append("get_weather_forecast")
        history_on = (
            self.policy.config.history_enabled_private
            if self.scope is ScopeKind.PRIVATE
            else (self.policy.config.history_enabled_public or self.policy.config.history_enabled_private)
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
                labels=rec.labels,
            )
            if not visible and exposed and can_read and self.scope is ScopeKind.PUBLIC:
                self.metrics.private_exclusions += 1
            return visible

        return _visible

    def _visibility_checker_all(self, caller: CallerInfo) -> Callable[[EntityRecord], bool]:
        def _visible_all(rec: EntityRecord) -> bool:
            return (
                self.policy.config.config_valid
                and self.state_reader.is_exposed(caller.assistant, rec.entity_id)
                and self.state_reader.can_read(caller.user_id, rec.entity_id)
            )

        return _visible_all

    def _control_checker(self, caller: CallerInfo) -> Callable[[EntityRecord], bool]:
        def _can_control(rec: EntityRecord) -> bool:
            return self.state_reader.can_control(caller.user_id, rec.entity_id)

        return _can_control

    async def authorize_light(
        self, caller: CallerInfo, target: EntityRecord, *, allow_private: bool
    ) -> bool:
        """Check live access and group membership before dispatching a timed service call."""
        visible = self._visibility_checker_all(caller) if allow_private else self._visibility_checker(caller)
        snapshot = self.index.snapshot
        if snapshot is None:
            return False
        pending = [target.entity_id]
        checked: set[str] = set()
        while pending:
            entity_id = pending.pop()
            if entity_id in checked:
                continue
            rec = snapshot.records_by_id.get(entity_id)
            if rec is None or not visible(rec) or not self.state_reader.can_control(caller.user_id, entity_id):
                return False
            state = self.state_reader.get_state(entity_id)
            if state is None or state.state in ("unknown", "unavailable"):
                return False
            members = set((state.attributes or {}).get("entity_id") or ())
            if members != set(rec.group_member_ids):
                return False
            pending.extend(members)
            checked.add(entity_id)
        if hasattr(self.state_reader, "async_check_light_permissions"):
            return await self.state_reader.async_check_light_permissions(caller.user_id, checked)
        return True

    async def authorize_entity(
        self, caller: CallerInfo, target: EntityRecord, *, allow_private: bool
    ) -> bool:
        """Check live access and availability before dispatching a delayed/auto-off non-light service call."""
        visible = self._visibility_checker_all(caller) if allow_private else self._visibility_checker(caller)
        snapshot = self.index.snapshot
        if snapshot is None:
            return False
        rec = snapshot.records_by_id.get(target.entity_id)
        if rec is None or not visible(rec) or not self.state_reader.can_control(caller.user_id, target.entity_id):
            return False
        state = self.state_reader.get_state(target.entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return False
        if hasattr(self.state_reader, "async_check_light_permissions"):
            return await self.state_reader.async_check_light_permissions(caller.user_id, {target.entity_id})
        return True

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
                    labels=rec.labels if rec else (),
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
        def _opt_str(val: Any) -> str | None:
            if val is None:
                return None
            s = str(val).strip()
            return s if s else None

        def _opt_limit(val: Any, default: int) -> int:
            if val is None:
                return default
            try:
                return int(val)
            except (TypeError, ValueError):
                return default

        has_private_cfg = bool(
            self.policy.config.private_entities
            or self.policy.config.quarantined_entity_ids
            or self.policy.config.private_label
        )
        allow_all_visible = self._visibility_checker_all(caller)
        is_visible_public = self._visibility_checker(caller)
        private_decision: bool | None = None

        def _is_priv_rec(rec: EntityRecord) -> bool:
            return self.policy.is_private_entity(
                rec.entity_id,
                registry_id=rec.registry_id,
                unique_id=rec.unique_id,
                labels=rec.labels,
            )

        def _is_priv_id(eid: str) -> bool:
            rec = snap.records_by_id.get(eid)
            if rec is not None:
                return _is_priv_rec(rec)
            return self.policy.is_private_entity(eid)

        def _touches_priv(rec: EntityRecord) -> bool:
            if _is_priv_rec(rec):
                return True
            if rec.is_group and any(_is_priv_id(m) for m in rec.group_member_ids):
                return True
            return False

        def _can_expose_and_read_id(eid: str) -> bool:
            return (
                self.policy.config.config_valid
                and self.state_reader.is_exposed(caller.assistant, eid)
                and self.state_reader.can_read(caller.user_id, eid)
            )

        async def _authorize_private() -> bool:
            nonlocal private_decision
            if private_decision is not None:
                return private_decision
            if self.scope is ScopeKind.PRIVATE or self.policy.is_strict_local_caller(caller):
                private_decision = True
                return True
            if self.route_checker is None:
                self.metrics.cloud_private_blocks += 1
                private_decision = False
                return False
            fp = tool_call_fingerprint(tool_name, clean_args)
            self.metrics.route_checks += 1
            route = "unknown"
            try:
                route = str(await self.route_checker.check_tool_route(fp) or "unknown").strip().lower()
            except Exception:  # noqa: BLE001
                self.metrics.route_check_failures += 1
                route = "unknown"
            if route == "local":
                private_decision = True
                return True
            self.metrics.cloud_private_blocks += 1
            private_decision = False
            return False

        def _stamp_taint(payload: dict[str, Any]) -> dict[str, Any]:
            stamped = dict(payload)
            stamped[TAINT_KEY] = TAINT_VALUE
            self.taint_tracker.mark_tainted(caller.conversation_id, self.policy.config.policy_generation)
            self.metrics.private_tainted_responses += 1
            return stamped

        if tool_name == "search_entities":
            t0 = time.perf_counter()
            sat_area_id, pres_area_id = self._contextual_areas(caller)
            q_str = _opt_str(clean_args.get("query")) or ""
            area_str = _opt_str(clean_args.get("area"))
            floor_str = _opt_str(clean_args.get("floor"))
            domain_str = _opt_str(clean_args.get("domain"))
            dc_str = _opt_str(clean_args.get("device_class"))
            limit_val = _opt_limit(clean_args.get("limit"), self.policy.config.search_limit)
            cursor_str = _opt_str(clean_args.get("cursor"))
            probe_visible = allow_all_visible if (self.scope is ScopeKind.PRIVATE or has_private_cfg) else is_visible_public
            res = search_entities(
                snap,
                is_visible=probe_visible,
                query=q_str,
                area=area_str,
                floor=floor_str,
                domain=domain_str,
                device_class=dc_str,
                limit=limit_val,
                cursor=cursor_str,
                satellite_area_id=sat_area_id,
                presence_area_id=pres_area_id,
            )
            touched = any(_touches_priv(m.record) for m in res.matches)
            tainted = False
            if touched:
                if await _authorize_private():
                    tainted = True
                else:
                    res = search_entities(
                        snap,
                        is_visible=is_visible_public,
                        query=q_str,
                        area=area_str,
                        floor=floor_str,
                        domain=domain_str,
                        device_class=dc_str,
                        limit=limit_val,
                        cursor=cursor_str,
                        satellite_area_id=sat_area_id,
                        presence_area_id=pres_area_id,
                    )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.metrics.record_search(elapsed_ms, count=len(res.matches), ambiguous=res.ambiguous)
            _LOGGER.debug("Dynamic tool search_entities returned %d matches (tainted=%s)", len(res.matches), tainted)

            def _serialize_match(rec: EntityRecord) -> dict[str, Any]:
                return {
                    "entity_id": rec.entity_id,
                    "name": rec.name,
                    "domain": rec.domain,
                    "area": rec.area_name or rec.area_id,
                    "available": rec.available,
                }

            payload: dict[str, Any] = {
                "ok": True,
                "matches": [_serialize_match(m.record) for m in res.matches],
                "ambiguous": res.ambiguous,
                "has_more": res.has_more,
                "next_cursor": res.next_cursor,
            }
            if not res.matches and not tainted and not cursor_str:
                def _public_browse_visible(rec: EntityRecord) -> bool:
                    return _can_expose_and_read_id(rec.entity_id) and not _touches_priv(rec)

                domain_counts: dict[str, int] = {}
                for rec in snap.records_by_id.values():
                    if _public_browse_visible(rec):
                        domain_counts[rec.domain] = domain_counts.get(rec.domain, 0) + 1
                sample_limit = max(1, min(limit_val, 10))
                sample_res = search_entities(
                    snap,
                    is_visible=_public_browse_visible,
                    query="",
                    area=area_str,
                    floor=floor_str,
                    domain=domain_str,
                    limit=sample_limit,
                    satellite_area_id=sat_area_id,
                    presence_area_id=pres_area_id,
                )
                if not sample_res.matches and (area_str or floor_str or domain_str):
                    sample_res = search_entities(
                        snap,
                        is_visible=_public_browse_visible,
                        query="",
                        limit=sample_limit,
                        satellite_area_id=sat_area_id,
                        presence_area_id=pres_area_id,
                    )
                payload["public_browse_hint"] = {
                    "available_domains": {k: domain_counts[k] for k in sorted(domain_counts)},
                    "sample_entities": [_serialize_match(m.record) for m in sample_res.matches],
                    "sample_has_more": sample_res.has_more,
                    "sample_next_cursor": sample_res.next_cursor,
                }
            return self._finalize(_stamp_taint(payload) if tainted else payload)

        if tool_name == "get_area_entities":
            area_arg = _opt_str(clean_args.get("area"))
            floor_arg = _opt_str(clean_args.get("floor"))
            if not area_arg and not floor_arg:
                return self._finalize({"ok": False, "error": "area_or_floor_required"})
            t0 = time.perf_counter()
            sat_area_id, pres_area_id = self._contextual_areas(caller)
            domain_str = _opt_str(clean_args.get("domain"))
            limit_val = _opt_limit(clean_args.get("limit"), 20)
            cursor_str = _opt_str(clean_args.get("cursor"))
            probe_visible = allow_all_visible if (self.scope is ScopeKind.PRIVATE or has_private_cfg) else is_visible_public
            res = search_entities(
                snap,
                is_visible=probe_visible,
                query="",
                area=area_arg,
                floor=floor_arg,
                domain=domain_str,
                limit=limit_val,
                cursor=cursor_str,
                satellite_area_id=sat_area_id,
                presence_area_id=pres_area_id,
            )
            touched = any(_touches_priv(m.record) for m in res.matches)
            tainted = False
            if touched:
                if await _authorize_private():
                    tainted = True
                else:
                    res = search_entities(
                        snap,
                        is_visible=is_visible_public,
                        query="",
                        area=area_arg,
                        floor=floor_arg,
                        domain=domain_str,
                        limit=limit_val,
                        cursor=cursor_str,
                        satellite_area_id=sat_area_id,
                        presence_area_id=pres_area_id,
                    )
            self.metrics.record_search((time.perf_counter() - t0) * 1000.0, count=len(res.matches), ambiguous=False)
            _LOGGER.debug("Dynamic tool get_area_entities returned %d entities (tainted=%s)", len(res.matches), tainted)
            payload = {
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
            }
            return self._finalize(_stamp_taint(payload) if tainted else payload)

        if tool_name == "get_entity_states":
            t0 = time.perf_counter()
            target_ids = _parse_entity_id_args(clean_args.get("entity_ids"), clean_args.get("entity_id"))
            explicit_ids = bool(target_ids)

            tainted = False
            effective_visible = is_visible_public if self.scope is ScopeKind.PUBLIC else allow_all_visible

            if explicit_ids:
                touched = False
                for eid in target_ids:
                    rec = snap.records_by_id.get(eid) or resolve_entity_id_relaxed(snap, eid, is_visible=allow_all_visible)
                    if _is_priv_id(eid) or (rec is not None and _touches_priv(rec)):
                        touched = True
                        break
                if touched:
                    if await _authorize_private():
                        effective_visible = allow_all_visible
                        tainted = True
                    else:
                        return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
            elif clean_args.get("query"):
                sat_area_id, pres_area_id = self._contextual_areas(caller)
                probe_visible = allow_all_visible if (self.scope is ScopeKind.PRIVATE or has_private_cfg) else is_visible_public
                found = search_entities(
                    snap,
                    is_visible=probe_visible,
                    query=str(clean_args["query"]),
                    area=clean_args.get("area"),
                    domain=clean_args.get("domain"),
                    limit=self.policy.config.search_limit,
                    satellite_area_id=sat_area_id,
                    presence_area_id=pres_area_id,
                )
                touched = any(_touches_priv(m.record) for m in found.matches)
                if touched:
                    if await _authorize_private():
                        effective_visible = allow_all_visible
                        tainted = True
                    else:
                        found = search_entities(
                            snap,
                            is_visible=is_visible_public,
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
            seen_state_ids: set[str] = set()
            for eid in target_ids:
                rec = resolve_entity_id_relaxed(snap, eid, is_visible=effective_visible)
                if rec is None:
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                if rec.entity_id in seen_state_ids:
                    continue
                seen_state_ids.add(rec.entity_id)
                live = self.state_reader.get_state(rec.entity_id)
                if live is None:
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                # Re-check visibility after reading live state in case exposure/scope changed.
                if not effective_visible(rec):
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                filtered_attrs = {
                    k: v
                    for k, v in dict(live.attributes or {}).items()
                    if k in STATE_ATTRIBUTE_ALLOWLIST
                }
                states_out.append({
                    "entity_id": rec.entity_id,
                    "name": rec.name,
                    "state": live.state,
                    "available": live.state not in ("unavailable", "unknown"),
                    "last_updated": live.last_updated,
                    "attributes": filtered_attrs,
                })
            self.metrics.record_state((time.perf_counter() - t0) * 1000.0)
            payload = {"ok": True, "entities": states_out, "truncated": exceeded}
            return self._finalize(_stamp_taint(payload) if tainted else payload)

        if tool_name == "control_entities":
            t0 = time.perf_counter()
            target_ids = _parse_entity_id_args(clean_args.get("entity_ids"), clean_args.get("entity_id"))

            action_name = str(clean_args.get("action", "")).strip()
            if not action_name:
                return self._finalize({"ok": False, "error": "missing_action"})

            raw_params = clean_args.get("params")
            params = _parse_params_arg(raw_params)
            if raw_params is not None and params is None:
                return self._finalize({"ok": False, "error": "invalid_action_parameters"})
            light_fields = {
                field: clean_args[field] for field in _LIGHT_CONTROL_FIELDS
                if clean_args.get(field) is not None
            }
            if light_fields.keys() & (params or {}).keys():
                return self._finalize({"ok": False, "error": "duplicate_action_parameters"})
            params = {**(params or {}), **light_fields}

            sat_area_id, pres_area_id = self._contextual_areas(caller)
            touched = False
            if target_ids:
                for eid in target_ids:
                    rec = snap.records_by_id.get(eid) or resolve_entity_id_relaxed(snap, eid, is_visible=allow_all_visible)
                    if _is_priv_id(eid) or (rec is not None and _touches_priv(rec)):
                        touched = True
                        break
            elif has_private_cfg or self.scope is ScopeKind.PRIVATE:
                probe = resolve_action_targets(
                    snap,
                    is_visible=allow_all_visible,
                    is_private_or_unauthorized_id=lambda eid: not _can_expose_and_read_id(eid),
                    target_ids=(),
                    query=clean_args.get("query"),
                    area=clean_args.get("area"),
                    floor=clean_args.get("floor"),
                    domain=clean_args.get("domain"),
                    group_intent=bool(clean_args.get("group_intent", False)),
                    target_limit=self.policy.config.action_target_limit,
                    satellite_area_id=sat_area_id,
                    presence_area_id=pres_area_id,
                )
                touched = any(_touches_priv(r) for r in (*probe.resolved, *probe.candidates))

            tainted = False
            use_private = False
            if touched:
                if await _authorize_private():
                    use_private = True
                    tainted = True

            async def _authorize_light(rec: EntityRecord) -> bool:
                return await self.authorize_light(caller, rec, allow_private=use_private)

            async def _authorize_entity(rec: EntityRecord) -> bool:
                return await self.authorize_entity(caller, rec, allow_private=use_private)

            res = await self.action_controller.execute_control(
                snap,
                self.policy.config,
                scope_label="private" if use_private else self.scope.value,
                conversation_id=caller.conversation_id,
                invocation_id=invocation_id,
                action=action_name,
                params=params,
                target_ids=target_ids,
                query=clean_args.get("query"),
                area=clean_args.get("area"),
                floor=clean_args.get("floor"),
                domain=clean_args.get("domain"),
                group_intent=bool(clean_args.get("group_intent", False)),
                satellite_area_id=sat_area_id,
                presence_area_id=pres_area_id,
                is_visible=allow_all_visible if use_private else is_visible_public,
                can_control=self._control_checker(caller),
                is_private_or_unauthorized_id=(
                    (lambda eid: not _can_expose_and_read_id(eid))
                    if use_private
                    else self._hidden_member_checker(caller)
                ),
                user_id=caller.user_id,
                authorize_light=_authorize_light,
                authorize_entity=_authorize_entity,
            )
            if res.get("replay_blocked"):
                self.metrics.replay_blocks += 1
            self.metrics.record_action((time.perf_counter() - t0) * 1000.0)
            if tainted and (res.get("ok") or res.get("candidates") or res.get("results") or "entity_id" in res):
                res = _stamp_taint(res)
            return self._finalize(res)

        if tool_name == "get_todo_items":
            if not hasattr(self.state_reader, "async_get_todo_items"):
                return self._finalize({"ok": False, "error": "todo_read_unavailable"})
            target_ids = _parse_entity_id_args(clean_args.get("entity_ids"), clean_args.get("entity_id"))
            status_filter = _opt_str(clean_args.get("status")) or "needs_action"
            if status_filter not in ("needs_action", "completed", "all"):
                return self._finalize({"ok": False, "error": "invalid_value:status"})
            tainted = False
            effective_visible = is_visible_public if self.scope is ScopeKind.PUBLIC else allow_all_visible
            if target_ids:
                if any(_is_priv_id(eid) for eid in target_ids):
                    if await _authorize_private():
                        effective_visible = allow_all_visible
                        tainted = True
                    else:
                        return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
            else:
                sat_area_id, pres_area_id = self._contextual_areas(caller)
                probe_visible = allow_all_visible if (self.scope is ScopeKind.PRIVATE or has_private_cfg) else is_visible_public
                found = search_entities(
                    snap,
                    is_visible=probe_visible,
                    query=_opt_str(clean_args.get("query")) or "",
                    domain="todo",
                    limit=self.policy.config.search_limit,
                    satellite_area_id=sat_area_id,
                    presence_area_id=pres_area_id,
                )
                if any(_touches_priv(m.record) for m in found.matches):
                    if await _authorize_private():
                        effective_visible = allow_all_visible
                        tainted = True
                    else:
                        found = search_entities(
                            snap,
                            is_visible=is_visible_public,
                            query=_opt_str(clean_args.get("query")) or "",
                            domain="todo",
                            limit=self.policy.config.search_limit,
                            satellite_area_id=sat_area_id,
                            presence_area_id=pres_area_id,
                        )
                target_ids = tuple(m.record.entity_id for m in found.matches)
            if not target_ids:
                return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
            valid_ids: list[str] = []
            for eid in target_ids[:MAX_STATE_LOOKUP_ENTITIES]:
                rec = snap.records_by_id.get(eid)
                if rec is None or rec.domain != "todo" or not effective_visible(rec):
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                valid_ids.append(eid)
            try:
                raw_items = await self.state_reader.async_get_todo_items(
                    tuple(valid_ids), status=status_filter, user_id=caller.user_id
                )
            except Exception as err:  # noqa: BLE001
                return self._finalize({"ok": False, "error": f"todo_read_failed:{type(err).__name__}"})
            items_out: list[dict[str, Any]] = []
            truncated = False
            for eid in valid_ids:
                rec = snap.records_by_id[eid]
                for entry in raw_items.get(eid, ()):
                    if len(items_out) >= MAX_TODO_ITEMS:
                        truncated = True
                        break
                    row: dict[str, Any] = {
                        "entity_id": eid,
                        "list_name": rec.name,
                        "summary": str(entry.get("summary", "")),
                        "status": str(entry.get("status", "needs_action")),
                    }
                    if entry.get("due"):
                        row["due"] = str(entry["due"])
                    if entry.get("description"):
                        row["description"] = str(entry["description"])[:256]
                    items_out.append(row)
                if truncated:
                    break
            payload = {"ok": True, "items": items_out, "truncated": truncated}
            return self._finalize(_stamp_taint(payload) if tainted else payload)

        if tool_name == "get_calendar_events":
            if not hasattr(self.state_reader, "async_get_calendar_events"):
                return self._finalize({"ok": False, "error": "calendar_read_unavailable"})
            target_ids = _parse_entity_id_args(clean_args.get("entity_ids"), clean_args.get("entity_id"))
            raw_hours = clean_args.get("hours")
            hours_val = 24.0
            if raw_hours is not None:
                try:
                    hours_val = float(raw_hours)
                except (TypeError, ValueError):
                    return self._finalize({"ok": False, "error": "invalid_range:hours"})
                if not (0.0 < hours_val <= MAX_CALENDAR_HOURS):
                    return self._finalize({"ok": False, "error": "invalid_range:hours"})
            start_str = _opt_str(clean_args.get("start_date_time"))
            end_str = _opt_str(clean_args.get("end_date_time"))
            tainted = False
            effective_visible = is_visible_public if self.scope is ScopeKind.PUBLIC else allow_all_visible
            if target_ids:
                if any(_is_priv_id(eid) for eid in target_ids):
                    if await _authorize_private():
                        effective_visible = allow_all_visible
                        tainted = True
                    else:
                        return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
            else:
                sat_area_id, pres_area_id = self._contextual_areas(caller)
                probe_visible = allow_all_visible if (self.scope is ScopeKind.PRIVATE or has_private_cfg) else is_visible_public
                found = search_entities(
                    snap,
                    is_visible=probe_visible,
                    query=_opt_str(clean_args.get("query")) or "",
                    domain="calendar",
                    limit=self.policy.config.search_limit,
                    satellite_area_id=sat_area_id,
                    presence_area_id=pres_area_id,
                )
                if any(_touches_priv(m.record) for m in found.matches):
                    if await _authorize_private():
                        effective_visible = allow_all_visible
                        tainted = True
                    else:
                        found = search_entities(
                            snap,
                            is_visible=is_visible_public,
                            query=_opt_str(clean_args.get("query")) or "",
                            domain="calendar",
                            limit=self.policy.config.search_limit,
                            satellite_area_id=sat_area_id,
                            presence_area_id=pres_area_id,
                        )
                target_ids = tuple(m.record.entity_id for m in found.matches)
            if not target_ids:
                return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
            valid_ids = []
            for eid in target_ids[:MAX_STATE_LOOKUP_ENTITIES]:
                rec = snap.records_by_id.get(eid)
                if rec is None or rec.domain != "calendar" or not effective_visible(rec):
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                valid_ids.append(eid)
            try:
                raw_events = await self.state_reader.async_get_calendar_events(
                    tuple(valid_ids),
                    start_date_time=start_str,
                    end_date_time=end_str,
                    hours=hours_val,
                    user_id=caller.user_id,
                )
            except Exception as err:  # noqa: BLE001
                return self._finalize({"ok": False, "error": f"calendar_read_failed:{type(err).__name__}"})
            events_out: list[dict[str, Any]] = []
            truncated = False
            for eid in valid_ids:
                rec = snap.records_by_id[eid]
                for ev in raw_events.get(eid, ()):
                    if len(events_out) >= MAX_CALENDAR_EVENTS:
                        truncated = True
                        break
                    row = {
                        "entity_id": eid,
                        "calendar_name": rec.name,
                        "summary": str(ev.get("summary", "")),
                        "start": str(ev.get("start", "")),
                        "end": str(ev.get("end", "")),
                    }
                    if ev.get("location"):
                        row["location"] = str(ev["location"])[:128]
                    if ev.get("description"):
                        row["description"] = str(ev["description"])[:256]
                    events_out.append(row)
                if truncated:
                    break
            payload = {"ok": True, "events": events_out, "truncated": truncated}
            return self._finalize(_stamp_taint(payload) if tainted else payload)

        if tool_name == "get_weather_forecast":
            entity_id = _opt_str(clean_args.get("entity_id"))
            rec = snap.records_by_id.get(entity_id)
            if not rec or rec.domain != "weather" or not allow_all_visible(rec):
                return self._finalize({"ok": False, "error": "entity_not_found"})
            private = _touches_priv(rec)
            if private and not await _authorize_private():
                return self._finalize({"ok": False, "error": "entity_not_found"})
            try:
                forecast = await self.state_reader.async_daily_forecast(
                    entity_id, _opt_str(clean_args.get("day")) or "tomorrow", caller.user_id
                )
            except ValueError:
                return self._finalize({"ok": False, "error": "invalid_day"})
            except Exception:
                forecast = None
            result = ({"ok": True, "entity_id": entity_id, **forecast} if forecast
                      else {"ok": False, "error": "forecast_unavailable"})
            return self._finalize(_stamp_taint(result) if private else result)

        if tool_name == "get_entity_history":
            if self.history_service is None:
                return self._finalize({"ok": False, "error": "history_disabled_for_scope"})
            t0 = time.perf_counter()
            entity_ids = _parse_entity_id_args(clean_args.get("entity_ids"), clean_args.get("entity_id"))

            touched = any(_is_priv_id(eid) for eid in entity_ids)
            tainted = False
            hist_scope = ScopeKind.PUBLIC
            hist_visible = is_visible_public
            if touched or self.scope is ScopeKind.PRIVATE:
                if not await _authorize_private():
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                hist_scope = ScopeKind.PRIVATE
                hist_visible = allow_all_visible
                tainted = touched

            res = await self.history_service.query(
                snap,
                hist_scope,
                entity_ids=entity_ids,
                hours=clean_args.get("hours", 24.0),
                aggregation=clean_args.get("aggregation", "summary"),
                is_visible=hist_visible,
            )
            self.metrics.record_history((time.perf_counter() - t0) * 1000.0)
            if tainted and res.get("ok"):
                res = _stamp_taint(res)
            return self._finalize(res)

        return self._finalize({"ok": False, "error": f"unknown_tool:{tool_name}"})
