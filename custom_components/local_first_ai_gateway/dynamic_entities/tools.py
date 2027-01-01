"""Tool orchestration, strict attribute allowlisting, authorization checks, and response byte caps."""
from __future__ import annotations

from collections.abc import Callable, Mapping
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
from .ranking import (
    SearchResult, cursor_offset, has_specific_area, has_specific_domain, rank_entities,
    resolve_action_targets, resolve_entity_id_relaxed, search_entities,
)
from .state_query import MAX_STATE_LOOKUP_ENTITIES, LiveEntityState, read_states
from .scope import (
    TAINT_KEY,
    TAINT_VALUE,
    CallerInfo,
    ConversationTaintTracker,
    ScopeKind,
    ScopePolicy,
    is_v2_tool_schema,
    tool_call_fingerprint,
)

MAX_TODO_ITEMS = 100
MAX_CALENDAR_EVENTS = 50
MAX_CALENDAR_HOURS = 720.0
_LIGHT_CONTROL_FIELDS = LIGHT_TIMING | {"brightness_pct", "relative_brightness_pct", "color_name"}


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


def enforce_result_byte_budget(
    payload: dict[str, Any], max_bytes: int, *, offset: int = 0,
) -> tuple[dict[str, Any], bool]:
    """Trim whole rows and advance cursors only past rows actually returned."""
    def fits(value: dict[str, Any]) -> bool:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= max_bytes

    if fits(payload):
        return payload, False

    trimmed = {**payload, "truncated": True}
    if "operation_id" in payload and "counts" in payload:
        # Keep uncertainty and failures visible even for a 100-leaf batch.
        trimmed.pop("observations", None)
        rows = sorted(payload.get("results", ()), key=lambda r: (
            r.get("status") in ("completed", "running"), r.get("status") == "completed"))
        trimmed["results"] = rows
        while rows and not fits(trimmed):
            rows.pop()
        if fits(trimmed):
            return trimmed, True
    if "public_browse_hint" in trimmed:
        hint = dict(trimmed["public_browse_hint"])
        trimmed["public_browse_hint"] = hint
        samples = list(hint["sample_entities"])
        hint["sample_entities"] = samples
        while samples:
            samples.pop()
            hint["sample_has_more"] = True
            hint["sample_next_cursor"] = str(len(samples)) if samples else None
            if fits(trimmed):
                return trimmed, True
        del trimmed["public_browse_hint"]
        if fits(trimmed):
            return trimmed, True

    if payload.get("aggregation") == "transitions":
        # Discard oldest changes before removing entire entities.
        rows = [dict(row) for row in payload["entities"]]
        trimmed["entities"] = rows
        while rows:
            largest = max(rows, key=lambda row: len(row.get("transitions", ())))
            changes = largest.get("transitions", ())
            if len(changes) < 2:
                break
            largest.update(transitions=changes[1:], coverage="truncated")
            if fits(trimmed):
                return trimmed, True

    for key in ("matches", "entities", "groups", "results", "candidates", "items", "events"):
        if not trimmed.get(key) or not isinstance(trimmed[key], list):
            continue
        rows = list(trimmed[key])
        trimmed[key] = rows
        while rows:
            rows.pop()
            if "next_cursor" in trimmed:
                trimmed.update(has_more=True, next_cursor=str(offset + len(rows)))
            if not rows and key != "candidates" and not (key == "results" and "action" in payload):
                break
            if fits(trimmed):
                return trimmed, True

    # A missing read result is not evidence that the requested list was empty.
    # Preserve the outcome of an already-dispatched action to prevent retries.
    fallback = {"ok": False, "error": "result_too_large", "truncated": True}
    if "results" in payload and "action" in payload:
        fallback = {"ok": payload["ok"], "truncated": True, "results": []}
    if TAINT_KEY in payload:
        fallback[TAINT_KEY] = payload[TAINT_KEY]
    return fallback, True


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
        self.active = True
        self.v2 = None
        self._active_by_device: dict[str, int] = {}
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

    def available_tool_names(self, caller: CallerInfo | None = None) -> tuple[str, ...]:
        caller_schema = self.policy.config.tool_schema_for_caller(caller)
        if self.v2 and is_v2_tool_schema(caller_schema):
            return self.v2.names(compact=(caller_schema == "extended_compact")) + (
                "get_todo_items", "get_calendar_events", "get_weather_forecast"
            )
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

    def _visibility_checker(
        self, caller: CallerInfo, scope: ScopeKind | None = None,
    ) -> Callable[[EntityRecord], bool]:
        scope = scope or self.scope
        members_current = getattr(self.state_reader, "group_members_current", None)

        def _single_visible(rec: EntityRecord) -> bool:
            if self.v2 and self.v2.hidden(rec):
                return False
            exposed = self.state_reader.is_exposed(caller.assistant, rec.entity_id)
            can_read = self.state_reader.can_read(caller.user_id, rec.entity_id)
            visible = self.policy.is_entity_visible(
                scope,
                rec.entity_id,
                exposed=exposed,
                user_can_read=can_read,
                registry_id=rec.registry_id,
                unique_id=rec.unique_id,
                labels=rec.labels,
            )
            if not visible and exposed and can_read and scope is ScopeKind.PUBLIC:
                self.metrics.private_exclusions += 1
            if visible and rec.is_group and members_current is not None:
                return members_current(rec)
            return visible

        def _visible(rec: EntityRecord) -> bool:
            current = self.index.snapshot
            if current is None or current.records_by_id.get(rec.entity_id) != rec:
                return False
            return current.all_members_match(rec, _single_visible)

        return _visible

    def _visibility_checker_all(self, caller: CallerInfo) -> Callable[[EntityRecord], bool]:
        return self._visibility_checker(caller, ScopeKind.PRIVATE)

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

    def _finalize(self, payload: dict[str, Any], *, offset: int = 0) -> dict[str, Any]:
        bounded, was_truncated = enforce_result_byte_budget(payload, self.policy.config.result_bytes, offset=offset)
        if was_truncated:
            self.metrics.truncated_responses += 1
        if not bounded.get("ok", True):
            self.metrics.errors += 1
        return bounded

    def has_active_tool_for_device(self, device_id: str | None) -> bool:
        """Return True if a dynamic entity tool call is currently executing for this device."""
        if not device_id:
            return False
        return self._active_by_device.get(device_id, 0) > 0

    async def call_tool(
        self,
        tool_name: str,
        args: Mapping[str, Any] | None,
        caller: CallerInfo,
        *,
        invocation_id: str | None = None,
        turn=None,
    ) -> dict[str, Any]:
        if not self.active:
            return {"ok": False, "error": "stale_api_session"}
        dev_id = caller.device_id
        if dev_id:
            self._active_by_device[dev_id] = self._active_by_device.get(dev_id, 0) + 1
        try:
            return await self._call_tool_inner(
                tool_name,
                args,
                caller,
                invocation_id=invocation_id,
                turn=turn,
            )
        finally:
            if dev_id:
                rem = self._active_by_device.get(dev_id, 1) - 1
                if rem <= 0:
                    self._active_by_device.pop(dev_id, None)
                else:
                    self._active_by_device[dev_id] = rem

    async def _call_tool_inner(
        self,
        tool_name: str,
        args: Mapping[str, Any] | None,
        caller: CallerInfo,
        *,
        invocation_id: str | None = None,
        turn=None,
    ) -> dict[str, Any]:
        self.metrics.tool_invocations += 1
        verification = self.policy.verify_caller(self.scope, caller)
        if not verification.allowed:
            self.metrics.rejected_callers += 1
            return self._finalize({"ok": False, "error": verification.reason})

        snap = self.index.snapshot
        if snap is None:
            return self._finalize({"ok": False, "error": "index_not_ready"})

        caller_schema = self.policy.config.tool_schema_for_caller(caller)
        use_v2 = self.v2 is not None and is_v2_tool_schema(caller_schema)
        if use_v2 and args is not None and not isinstance(args, Mapping):
            return self._finalize({"ok": False, "error": "invalid_arguments", "next_action": "correct_parameters"})
        clean_args = dict(args or {})
        if use_v2 and tool_name not in ("get_todo_items", "get_calendar_events", "get_weather_forecast"):
            start = time.perf_counter()
            result = await self.v2.call(tool_name, clean_args, caller, invocation_id, turn=turn)
            elapsed = (time.perf_counter() - start) * 1000
            if tool_name == "find_entities":
                if result.get("ok") or result.get("error") == "ambiguous_target":
                    self.metrics.record_search(elapsed, count=len(result.get("entities") or result.get("candidates") or []),
                                               ambiguous=result.get("ambiguous", False) or result.get("error") == "ambiguous_target")
            elif tool_name == "get_history":
                self.metrics.record_history(elapsed)
            elif tool_name in ("control", "manage_schedules", "undo"):
                self.metrics.record_action(elapsed)
            elif tool_name != "get_tool_help":
                self.metrics.record_state(elapsed)
            return result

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
            return not snap.all_members_match(rec, lambda member: not _is_priv_rec(member))

        def _id_touches_priv(eid: str) -> bool:
            rec = snap.records_by_id.get(eid)
            return _touches_priv(rec) if rec else _is_priv_id(eid)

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

        async def _rank_read(**filters: Any) -> tuple[SearchResult, bool]:
            # Authorize the complete candidate set before computing counts, cursors
            # or live state filters. A private row can otherwise shift later pages.
            def _rank(visible: Callable[[EntityRecord], bool]) -> SearchResult:
                return rank_entities(snap, is_visible=visible, **filters)

            ranked = _rank(allow_all_visible if has_private_cfg else is_visible_public)
            if any(_touches_priv(m.record) for m in ranked.matches):
                if await _authorize_private():
                    # Exposure or group membership may have changed during the route check.
                    return _rank(allow_all_visible), True
                ranked = _rank(is_visible_public)
            return ranked, False

        if tool_name in ("search_entities", "get_area_entities"):
            t0 = time.perf_counter()
            listing_area = tool_name == "get_area_entities"
            sat_area_id, pres_area_id = self._contextual_areas(caller)
            area_str = _opt_str(clean_args.get("area"))
            floor_str = _opt_str(clean_args.get("floor"))
            if listing_area and not area_str and not floor_str:
                return self._finalize({"ok": False, "error": "area_or_floor_required"})
            domain_str = _opt_str(clean_args.get("domain"))
            limit_val = _opt_limit(clean_args.get("limit"), 20 if listing_area else self.policy.config.search_limit)
            cursor_str = _opt_str(clean_args.get("cursor"))
            ranked, tainted = await _rank_read(
                query="" if listing_area else (_opt_str(clean_args.get("query")) or ""),
                area=area_str,
                floor=floor_str,
                domain=domain_str,
                device_class=None if listing_area else _opt_str(clean_args.get("device_class")),
                satellite_area_id=sat_area_id,
                presence_area_id=pres_area_id,
            )
            res = ranked.page(limit_val, cursor_str)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.metrics.record_search(elapsed_ms, count=len(res.matches), ambiguous=res.ambiguous)
            _LOGGER.debug("Dynamic tool %s returned %d matches (tainted=%s)", tool_name, len(res.matches), tainted)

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
                "entities" if listing_area else "matches": [_serialize_match(m.record) for m in res.matches],
                "truncated": res.has_more,
                "has_more": res.has_more,
                "next_cursor": res.next_cursor,
            }
            if not listing_area:
                payload["ambiguous"] = res.ambiguous
            if not listing_area and not res.matches and not tainted and not cursor_str:
                _public_browse_visible = self._visibility_checker(caller, ScopeKind.PUBLIC)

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
            return self._finalize(
                _stamp_taint(payload) if tainted else payload, offset=cursor_offset(cursor_str)
            )

        if tool_name == "get_entity_states":
            t0 = time.perf_counter()
            target_ids = _parse_entity_id_args(clean_args.get("entity_ids"), clean_args.get("entity_id"))
            query = _opt_str(clean_args.get("query")) or ""
            domain = _opt_str(clean_args.get("domain"))
            area = _opt_str(clean_args.get("area"))
            floor = _opt_str(clean_args.get("floor"))
            device_class = _opt_str(clean_args.get("device_class"))
            state_filter = _opt_str(clean_args.get("state"))
            unit = _opt_str(clean_args.get("unit"))
            above = clean_args.get("above")
            below = clean_args.get("below")
            aggregation = _opt_str(clean_args.get("aggregation"))
            compact = clean_args.get("compact", False)
            attribute = _opt_str(clean_args.get("attribute"))
            for key in ("compact", "exclude_groups", "include_capabilities"):
                if not isinstance(clean_args.get(key, False), bool):
                    return self._finalize({"ok": False, "error": f"invalid_type:{key}"})
            offset = cursor_offset(_opt_str(clean_args.get("cursor")))
            default_limit = MAX_STATE_LOOKUP_ENTITIES if target_ids else self.policy.config.search_limit
            limit = max(1, min(MAX_STATE_LOOKUP_ENTITIES, _opt_limit(clean_args.get("limit"), default_limit)))
            denied = {"ok": False, "error": "not_found_or_unauthorized"}
            records: list[EntityRecord] = []
            if target_ids:
                seen: set[str] = set()
                for eid in target_ids:
                    rec = resolve_entity_id_relaxed(snap, eid, is_visible=allow_all_visible)
                    if rec is None:
                        return self._finalize(denied)
                    if rec.entity_id not in seen:
                        seen.add(rec.entity_id)
                        records.append(rec)
                tainted = any(_touches_priv(rec) for rec in records) or any(_is_priv_id(eid) for eid in target_ids)
                if tainted and not await _authorize_private():
                    return self._finalize(denied)
            else:
                if not (query or has_specific_domain(domain) or has_specific_area(area)
                        or floor or has_specific_domain(device_class) or state_filter
                        or unit or attribute or above is not None or below is not None):
                    return self._finalize({
                        **denied,
                        "hint": "Pass entity_id, query, area, or domain to read live states.",
                    })
                sat_area_id, pres_area_id = self._contextual_areas(caller)
                ranked, tainted = await _rank_read(
                    query=query, area=area, floor=floor, domain=domain,
                    device_class=device_class, strict_device_class=True,
                    satellite_area_id=sat_area_id, presence_area_id=pres_area_id,
                )
                records = [match.record for match in ranked.matches]
                if not records:
                    return self._finalize(denied)

            effective_visible = allow_all_visible if tainted else is_visible_public
            if clean_args.get("exclude_groups"):
                records = [rec for rec in records if not rec.is_group]
            payload = read_states(
                records, self.state_reader.get_state, effective_visible,
                state=state_filter, unit=unit, above=above, below=below,
                aggregation=aggregation, compact=compact, offset=offset, limit=limit,
                attribute=attribute, attribute_value=clean_args.get("attribute_value"),
                group_by=_opt_str(clean_args.get("group_by")), sort_by=_opt_str(clean_args.get("sort_by")),
                order=_opt_str(clean_args.get("order")) or "asc",
                include_capabilities=clean_args.get("include_capabilities", False),
                can_control=self._control_checker(caller),
            )
            if snap.truncated and not target_ids and payload.get("ok"):
                payload["truncated"] = True
            self.metrics.record_state((time.perf_counter() - t0) * 1000.0)
            return self._finalize(_stamp_taint(payload) if tainted else payload, offset=offset)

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
            dup_keys = light_fields.keys() & (params or {}).keys()
            if dup_keys:
                return self._finalize({
                    "ok": False,
                    "error": "duplicate_action_parameters",
                    "duplicate_params": sorted(dup_keys),
                    "hint": "Pass light and timing fields at top level, not inside params.",
                })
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
                snapshot_getter=lambda: self.index.snapshot,
                state_getter=self.state_reader.get_state,
            )
            if res.get("replay_blocked"):
                self.metrics.replay_blocks += 1
            self.metrics.record_action((time.perf_counter() - t0) * 1000.0)
            if tainted and (res.get("ok") or res.get("candidates") or res.get("results") or "entity_id" in res):
                res = _stamp_taint(res)
            return self._finalize(res)

        if tool_name in ("get_todo_items", "get_calendar_events"):
            todo = tool_name == "get_todo_items"
            domain = "todo" if todo else "calendar"
            read = getattr(self.state_reader, f"async_{tool_name}", None)
            if read is None:
                return self._finalize({"ok": False, "error": f"{domain}_read_unavailable"})
            options: dict[str, Any] = {"user_id": caller.user_id}
            if todo:
                status = _opt_str(clean_args.get("status")) or "needs_action"
                if status not in ("needs_action", "completed", "all"):
                    return self._finalize({"ok": False, "error": "invalid_value:status"})
                options["status"] = status
            else:
                try:
                    hours = float(clean_args["hours"]) if clean_args.get("hours") is not None else 24.0
                except (TypeError, ValueError):
                    return self._finalize({"ok": False, "error": "invalid_range:hours"})
                if not 0.0 < hours <= MAX_CALENDAR_HOURS:
                    return self._finalize({"ok": False, "error": "invalid_range:hours"})
                options.update(
                    hours=hours,
                    start_date_time=_opt_str(clean_args.get("start_date_time")),
                    end_date_time=_opt_str(clean_args.get("end_date_time")),
                )

            target_ids = _parse_entity_id_args(clean_args.get("entity_ids"), clean_args.get("entity_id"))
            denied = {"ok": False, "error": "not_found_or_unauthorized"}
            if target_ids:
                tainted = any(_id_touches_priv(eid) for eid in target_ids)
                if tainted and not await _authorize_private():
                    return self._finalize(denied)
                truncated = len(target_ids) > MAX_STATE_LOOKUP_ENTITIES
                target_ids = target_ids[:MAX_STATE_LOOKUP_ENTITIES]
            else:
                sat_area_id, pres_area_id = self._contextual_areas(caller)
                ranked, tainted = await _rank_read(
                    query=_opt_str(clean_args.get("query")) or "", domain=domain,
                    satellite_area_id=sat_area_id, presence_area_id=pres_area_id,
                )
                page = ranked.page(self.policy.config.search_limit, None)
                target_ids = tuple(m.record.entity_id for m in page.matches)
                truncated = page.has_more

            visible = allow_all_visible if tainted else is_visible_public

            def _authorized() -> bool:
                return bool(target_ids) and all(
                    (rec := snap.records_by_id.get(eid)) is not None and rec.domain == domain and visible(rec)
                    for eid in target_ids
                )

            if not _authorized():
                return self._finalize(denied)
            try:
                raw = await read(target_ids, **options)
                if hasattr(self.state_reader, "async_warm_user"):
                    await self.state_reader.async_warm_user(caller.user_id)
            except Exception as err:  # noqa: BLE001
                return self._finalize({"ok": False, "error": f"{domain}_read_failed:{type(err).__name__}"})
            if not _authorized():
                return self._finalize(denied)
            if not isinstance(raw, Mapping) or any(
                not isinstance(raw.get(eid), (list, tuple))
                or any(not isinstance(item, Mapping) for item in raw[eid])
                for eid in target_ids
            ):
                return self._finalize({"ok": False, "error": f"{domain}_read_failed:incomplete_response"})

            rows: list[dict[str, Any]] = []
            cap = MAX_TODO_ITEMS if todo else MAX_CALENDAR_EVENTS
            for eid in target_ids:
                name = snap.records_by_id[eid].name
                for item in raw[eid]:
                    if len(rows) == cap:
                        truncated = True
                        break
                    row = {"entity_id": eid, "summary": str(item.get("summary", ""))}
                    if todo:
                        row.update(list_name=name, status=str(item.get("status", "needs_action")))
                        if item.get("due"):
                            row["due"] = str(item["due"])
                    else:
                        row.update(calendar_name=name, start=str(item.get("start", "")), end=str(item.get("end", "")))
                        if item.get("location"):
                            row["location"] = str(item["location"])[:128]
                    if item.get("description"):
                        row["description"] = str(item["description"])[:256]
                    rows.append(row)
            payload = {"ok": True, "items" if todo else "events": rows, "truncated": truncated}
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
            if hasattr(self.state_reader, "async_warm_user"):
                await self.state_reader.async_warm_user(caller.user_id)
            if not allow_all_visible(rec):
                return self._finalize({"ok": False, "error": "entity_not_found"})
            result = ({"ok": True, "entity_id": entity_id, **forecast} if forecast
                      else {"ok": False, "error": "forecast_unavailable"})
            return self._finalize(_stamp_taint(result) if private else result)

        if tool_name == "get_entity_history":
            if self.history_service is None or not (
                self.policy.config.history_enabled_public or self.policy.config.history_enabled_private
            ):
                return self._finalize({"ok": False, "error": "history_disabled_for_scope"})
            t0 = time.perf_counter()
            entity_ids = _parse_entity_id_args(clean_args.get("entity_ids"), clean_args.get("entity_id"))
            query = _opt_str(clean_args.get("query")) or ""
            area = _opt_str(clean_args.get("area"))
            floor = _opt_str(clean_args.get("floor"))
            domain = _opt_str(clean_args.get("domain"))
            device_class = _opt_str(clean_args.get("device_class"))

            tainted = False
            hist_scope = ScopeKind.PUBLIC
            hist_visible = is_visible_public
            selection_truncated = False
            matched_entities: int | None = None

            if entity_ids:
                if len(entity_ids) <= self.policy.config.history_max_entities:
                    resolved_ids: list[str] = []
                    for eid in entity_ids:
                        rec = snap.records_by_id.get(eid) or resolve_entity_id_relaxed(
                            snap, eid, is_visible=allow_all_visible
                        )
                        resolved_ids.append(rec.entity_id if rec is not None else eid)
                    entity_ids = tuple(dict.fromkeys(resolved_ids))
                touched = any(_id_touches_priv(eid) for eid in entity_ids)
                if touched or self.scope is ScopeKind.PRIVATE:
                    if not await _authorize_private():
                        return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                    hist_scope = ScopeKind.PRIVATE
                    hist_visible = allow_all_visible
                    tainted = touched
            elif (
                query or has_specific_domain(domain) or has_specific_area(area)
                or floor or has_specific_domain(device_class)
            ):
                sat_area_id, pres_area_id = self._contextual_areas(caller)
                ranked, tainted = await _rank_read(
                    query=query, area=area, floor=floor, domain=domain,
                    device_class=device_class, strict_device_class=True,
                    satellite_area_id=sat_area_id, presence_area_id=pres_area_id,
                )
                if not ranked.matches:
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                if tainted or self.scope is ScopeKind.PRIVATE:
                    if not await _authorize_private():
                        return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                    hist_scope = ScopeKind.PRIVATE
                    hist_visible = allow_all_visible
                cap = self.policy.config.history_max_entities
                matched_entities = len(ranked.matches)
                selection_truncated = matched_entities > cap
                entity_ids = tuple(m.record.entity_id for m in ranked.matches[:cap])
            elif self.scope is ScopeKind.PRIVATE:
                if not await _authorize_private():
                    return self._finalize({"ok": False, "error": "not_found_or_unauthorized"})
                hist_scope = ScopeKind.PRIVATE
                hist_visible = allow_all_visible

            res = await self.history_service.query(
                snap,
                hist_scope,
                entity_ids=entity_ids,
                now=self._now(),
                hours=clean_args.get("hours"),
                aggregation=_opt_str(clean_args.get("aggregation")) or "summary",
                source=_opt_str(clean_args.get("source")) or "auto",
                **{key: _opt_str(clean_args.get(key)) for key in (
                    "period", "start", "end", "at", "state", "attribute",
                    "compare_to", "compare_start", "compare_end",
                )},
                is_visible=hist_visible,
            )
            self.metrics.record_history((time.perf_counter() - t0) * 1000.0)
            if selection_truncated and res.get("ok"):
                res = {**res, "truncated": True, "matched_entities": matched_entities}
            if tainted and (res.get("ok") or res.get("entities")):
                res = _stamp_taint(res)
            return self._finalize(res)

        return self._finalize({"ok": False, "error": f"unknown_tool:{tool_name}"})
