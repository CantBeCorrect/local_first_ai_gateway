"""Allowlisted action validation, native delegation, side-effect disclosure, and replay protection."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
import math
import time
from typing import TYPE_CHECKING, Any, Protocol

from .index import EntityRecord, IndexSnapshot
from .ranking import normalize_text, resolve_action_targets
from .scope import DynamicEntitiesConfig

if TYPE_CHECKING:
    from .lights import LightPrograms

ALLOWED_ACTIONS: dict[str, frozenset[str]] = {
    "light": frozenset({"turn_on", "turn_off", "toggle", "rainbow", "stop_light_effect"}),
    "switch": frozenset({"turn_on", "turn_off", "toggle"}),
    "input_boolean": frozenset({"turn_on", "turn_off", "toggle"}),
    "fan": frozenset({"turn_on", "turn_off", "toggle", "set_percentage"}),
    "cover": frozenset({"open_cover", "close_cover", "stop_cover", "set_cover_position"}),
    "climate": frozenset({"set_temperature", "set_hvac_mode", "turn_on", "turn_off"}),
    "media_player": frozenset({"turn_on", "turn_off", "media_play", "media_pause", "media_stop", "volume_set", "volume_mute"}),
    "vacuum": frozenset({"start", "pause", "return_to_base"}),
    "scene": frozenset({"turn_on"}),
    "script": frozenset({"turn_on"}),
    "input_number": frozenset({"set_value"}),
    "number": frozenset({"set_value"}),
    "input_select": frozenset({"select_option"}),
    "select": frozenset({"select_option"}),
}

SENSITIVE_DOMAINS = frozenset({
    "lock",
    "alarm_control_panel",
    "siren",
    "notify",
    "shell_command",
    "rest_command",
    "python_script",
    "homeassistant",
})

SIDE_EFFECT_DOMAINS = frozenset({"scene", "script"})
NON_IDEMPOTENT_ACTIONS = frozenset({"toggle"})

LIGHT_COLORS = frozenset({"color_name", "color_temp_kelvin", "hs_color", "rgb_color", "xy_color"})
LIGHT_BRIGHTNESS = frozenset({"brightness", "brightness_pct", "relative_brightness_pct"})
LIGHT_TIMING = frozenset({"delay_seconds", "transition", "off_after_seconds", "cycle_seconds"})
_GERMAN_LIGHT_COLORS = {
    "rot": "red",
    "dunkelrot": "darkred",
    "gelb": "yellow",
    "gruen": "green",
    "hellgruen": "lightgreen",
    "dunkelgruen": "darkgreen",
    "blau": "blue",
    "hellblau": "lightblue",
    "dunkelblau": "darkblue",
    "himmelblau": "skyblue",
    "tuerkis": "turquoise",
    "violett": "violet",
    "lila": "purple",
    "rosa": "pink",
    "weiss": "white",
    "schwarz": "black",
    "grau": "gray",
    "braun": "brown",
    "goldfarben": "gold",
}

ALLOWED_PARAMS: dict[tuple[str, str], frozenset[str]] = {
    ("light", "turn_on"): LIGHT_COLORS | LIGHT_BRIGHTNESS | {"transition", "delay_seconds", "off_after_seconds"},
    ("light", "turn_off"): frozenset({"transition", "delay_seconds"}),
    ("light", "toggle"): frozenset({"delay_seconds"}),
    ("light", "rainbow"): frozenset({"cycle_seconds", "delay_seconds", "brightness_pct"}),
    ("light", "stop_light_effect"): frozenset({"delay_seconds"}),
    ("fan", "turn_on"): frozenset({"percentage"}),
    ("fan", "set_percentage"): frozenset({"percentage"}),
    ("cover", "set_cover_position"): frozenset({"position"}),
    ("climate", "set_temperature"): frozenset({"temperature"}),
    ("climate", "set_hvac_mode"): frozenset({"hvac_mode"}),
    ("media_player", "volume_set"): frozenset({"volume_level"}),
    ("media_player", "volume_mute"): frozenset({"is_volume_muted"}),
    ("input_number", "set_value"): frozenset({"value"}),
    ("number", "set_value"): frozenset({"value"}),
    ("input_select", "select_option"): frozenset({"option"}),
    ("select", "select_option"): frozenset({"option"}),
}


@dataclass(frozen=True, slots=True)
class ActionInvocationOutcome:
    """Result from native HA service/intent execution on a single entity."""

    service_accepted: bool
    state_verified: bool
    resulting_state: str | None = None
    error: str | None = None
    status: str | None = None


class ActionExecutor(Protocol):
    """Port for executing validated HA native actions while preserving HA Context."""

    async def execute(
        self,
        entity_id: str,
        domain: str,
        action: str,
        params: dict[str, Any],
        *,
        user_id: str | None,
    ) -> ActionInvocationOutcome:
        ...


@dataclass(slots=True)
class _ReplayRecord:
    state: str  # "in_progress" | "completed" | "unknown"
    created_at: float
    summary: dict[str, Any] | None = None


class ActionReplayGuard:
    """Bounded replay guard per scope/conversation/invocation; blocks retry on unknown outcome."""

    def __init__(self, *, max_entries: int = 1024, ttl_seconds: float = 300.0) -> None:
        self._max_entries = max(1, max_entries)
        self._ttl_seconds = max(1.0, ttl_seconds)
        self._entries: OrderedDict[tuple[str, str, str], _ReplayRecord] = OrderedDict()

    def _prune(self, now: float) -> None:
        while self._entries:
            key, rec = next(iter(self._entries.items()))
            if now - rec.created_at > self._ttl_seconds:
                self._entries.popitem(last=False)
            else:
                break
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def acquire(
        self,
        scope: str,
        conversation_id: str | None,
        invocation_id: str | None,
        *,
        non_idempotent: bool,
    ) -> tuple[bool, str | None, dict[str, Any] | None]:
        """Begin or reject an invocation. Returns ``(acquired, reason, cached_summary)``."""
        if not invocation_id:
            return True, None, None
        now = time.monotonic()
        self._prune(now)
        key = (scope, conversation_id or "", invocation_id)
        existing = self._entries.get(key)
        if existing is not None:
            if existing.state == "in_progress":
                return False, "invocation_in_progress", None
            if existing.state == "unknown":
                return False, "unknown_outcome_do_not_retry", existing.summary
            if non_idempotent:
                return False, "duplicate_non_idempotent_blocked", existing.summary
            return False, "duplicate_invocation_blocked", existing.summary
        self._entries[key] = _ReplayRecord(state="in_progress", created_at=now)
        return True, None, None

    def finish(
        self,
        scope: str,
        conversation_id: str | None,
        invocation_id: str | None,
        *,
        state: str,
        summary: dict[str, Any] | None = None,
    ) -> None:
        if not invocation_id:
            return
        key = (scope, conversation_id or "", invocation_id)
        now = time.monotonic()
        self._entries[key] = _ReplayRecord(state=state, created_at=now, summary=summary)
        self._entries.move_to_end(key)


def validate_action_params(
    domain: str,
    action: str,
    raw_params: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], str | None]:
    """Preflight action name, domain safety, and typed value bounds."""
    if domain in SENSITIVE_DOMAINS:
        return {}, "unsupported_sensitive_domain"
    allowed = ALLOWED_ACTIONS.get(domain)
    if not allowed or action not in allowed:
        return {}, "unsupported_action"

    params = dict(raw_params or {})
    allowed_keys = ALLOWED_PARAMS.get((domain, action), frozenset())
    unknown = set(params) - allowed_keys
    if unknown:
        return {}, "unsupported_action_parameters"

    clean: dict[str, Any] = {}
    for k, v in params.items():
        if k in ("brightness_pct", "percentage", "position"):
            val = _finite_float(v)
            if val is None or not 0.0 <= val <= 100.0:
                return {}, f"invalid_range:{k}"
            clean[k] = round(val)
        elif k == "brightness":
            val = _finite_float(v)
            if val is None or not 0.0 <= val <= 255.0:
                return {}, "invalid_range:brightness"
            clean[k] = round(val)
        elif k == "relative_brightness_pct":
            val = _finite_float(v)
            if val is None or not -100 <= val <= 100:
                return {}, f"invalid_range:{k}"
            clean[k] = val
        elif k == "color_temp_kelvin":
            val = _finite_float(v)
            if val is None or not 1000.0 <= val <= 12000.0:
                return {}, f"invalid_range:{k}"
            clean[k] = round(val)
        elif k == "rgb_color":
            if not isinstance(v, (list, tuple)) or len(v) != 3:
                return {}, "invalid_range:rgb_color"
            rgb = []
            for ch in v:
                if isinstance(ch, bool) or not isinstance(ch, (int, float)) or not 0 <= ch <= 255:
                    return {}, "invalid_range:rgb_color"
                rgb.append(int(ch))
            clean[k] = rgb
        elif k == "hs_color":
            if not isinstance(v, (list, tuple)) or len(v) != 2:
                return {}, "invalid_range:hs_color"
            hue = _finite_float(v[0])
            sat = _finite_float(v[1])
            if hue is None or sat is None or not (0.0 <= hue <= 360.0 and 0.0 <= sat <= 100.0):
                return {}, "invalid_range:hs_color"
            clean[k] = [hue, sat]
        elif k == "xy_color":
            if not isinstance(v, (list, tuple)) or len(v) != 2:
                return {}, "invalid_range:xy_color"
            x_val = _finite_float(v[0])
            y_val = _finite_float(v[1])
            if x_val is None or y_val is None or not (0.0 <= x_val <= 1.0 and 0.0 <= y_val <= 1.0):
                return {}, "invalid_range:xy_color"
            clean[k] = [x_val, y_val]
        elif k in LIGHT_TIMING:
            val = _finite_float(v)
            if val is None or val < 0 or (k in {"cycle_seconds", "off_after_seconds"} and val == 0):
                return {}, f"invalid_range:{k}"
            clean[k] = val
        elif k == "temperature":
            val = _finite_float(v)
            if val is None or not -20.0 <= val <= 100.0:
                return {}, "invalid_range:temperature"
            clean[k] = val
        elif k == "volume_level":
            val = _finite_float(v)
            if val is None or not 0.0 <= val <= 1.0:
                return {}, "invalid_range:volume_level"
            clean[k] = val
        elif k == "is_volume_muted":
            if not isinstance(v, bool):
                return {}, "invalid_type:is_volume_muted"
            clean[k] = v
        elif k == "value":
            val = _finite_float(v)
            if val is None:
                return {}, "invalid_range:value"
            clean[k] = val
        elif k in ("color_name", "hvac_mode", "option"):
            if not isinstance(v, str) or not v.strip() or len(v) > 64:
                return {}, f"invalid_value:{k}"
            name = v.strip()
            clean[k] = _GERMAN_LIGHT_COLORS.get(normalize_text(name), name) if k == "color_name" else name

    # Enforce required fields for parameterized setter actions
    if action == "set_percentage" and "percentage" not in clean:
        return {}, "missing_parameter:percentage"
    if action == "set_cover_position" and "position" not in clean:
        return {}, "missing_parameter:position"
    if action == "set_temperature" and "temperature" not in clean:
        return {}, "missing_parameter:temperature"
    if action == "set_hvac_mode" and "hvac_mode" not in clean:
        return {}, "missing_parameter:hvac_mode"
    if action == "volume_set" and "volume_level" not in clean:
        return {}, "missing_parameter:volume_level"
    if action == "volume_mute" and "is_volume_muted" not in clean:
        return {}, "missing_parameter:is_volume_muted"
    if action == "set_value" and "value" not in clean:
        return {}, "missing_parameter:value"
    if action == "select_option" and "option" not in clean:
        return {}, "missing_parameter:option"

    if domain == "light":
        if action == "rainbow" and "cycle_seconds" not in clean:
            return {}, "missing_parameter:cycle_seconds"
        if len(clean.keys() & LIGHT_COLORS) > 1:
            return {}, "conflicting_color_parameters"
        if len(clean.keys() & LIGHT_BRIGHTNESS) > 1:
            return {}, "conflicting_brightness_parameters"
        if clean.get("brightness", clean.get("brightness_pct")) == 0 and (
            clean.keys() & {"cycle_seconds", "off_after_seconds"}
        ):
            return {}, "invalid_brightness_for_light_program"

    return clean, None


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


class ActionController:
    """Safely resolves, preflights, re-authorizes, and delegates smart-home actions."""

    def __init__(
        self,
        executor: ActionExecutor,
        replay_guard: ActionReplayGuard | None = None,
        light_programs: LightPrograms | None = None,
    ) -> None:
        self._executor = executor
        self._guard = replay_guard or ActionReplayGuard()
        self._light_programs = light_programs

    async def execute_control(
        self,
        snapshot: IndexSnapshot,
        config: DynamicEntitiesConfig,
        *,
        scope_label: str,
        conversation_id: str | None,
        invocation_id: str | None,
        action: str,
        params: Mapping[str, Any] | None,
        target_ids: tuple[str, ...] = (),
        query: str | None = None,
        area: str | None = None,
        floor: str | None = None,
        domain: str | None = None,
        group_intent: bool = False,
        satellite_area_id: str | None = None,
        presence_area_id: str | None = None,
        is_visible: Callable[[EntityRecord], bool],
        can_control: Callable[[EntityRecord], bool],
        is_private_or_unauthorized_id: Callable[[str], bool],
        user_id: str | None = None,
        authorize_light: Callable[[EntityRecord], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        if group_intent and not config.group_actions_enabled:
            return {"ok": False, "error": "group_actions_disabled"}

        resolution = resolve_action_targets(
            snapshot,
            is_visible=is_visible,
            is_private_or_unauthorized_id=is_private_or_unauthorized_id,
            target_ids=target_ids,
            query=query,
            area=area,
            floor=floor,
            domain=domain,
            group_intent=group_intent,
            target_limit=config.action_target_limit,
            satellite_area_id=satellite_area_id,
            presence_area_id=presence_area_id,
        )
        if resolution.error:
            result: dict[str, Any] = {
                "ok": False,
                "error": resolution.error,
                "ambiguous": resolution.ambiguous,
            }
            if resolution.ambiguous and resolution.candidates:
                result["candidates"] = [
                    {
                        "entity_id": c.entity_id,
                        "name": c.name,
                        "area": c.area_name or c.area_id,
                        "domain": c.domain,
                    }
                    for c in resolution.candidates[: config.search_limit]
                ]
            return result

        targets = resolution.resolved
        preflighted: list[tuple[EntityRecord, dict[str, Any]]] = []
        for rec in targets:
            if not rec.available:
                return {"ok": False, "error": "target_unavailable", "entity_id": rec.entity_id}
            if not can_control(rec):
                return {"ok": False, "error": "not_found_or_unauthorized"}
            clean_params, err = validate_action_params(rec.domain, action, params)
            if err:
                err_resp: dict[str, Any] = {"ok": False, "error": err, "domain": rec.domain}
                if err == "unsupported_action_parameters":
                    err_resp["allowed_params"] = sorted(ALLOWED_PARAMS.get((rec.domain, action), ()))
                return err_resp
            preflighted.append((rec, clean_params))

        non_idempotent = (action in NON_IDEMPOTENT_ACTIONS) or any(
            rec.domain in SIDE_EFFECT_DOMAINS or any(clean.get(key) for key in LIGHT_TIMING)
            for rec, clean in preflighted
        )
        acquired, block_reason, cached = self._guard.acquire(
            scope_label, conversation_id, invocation_id, non_idempotent=non_idempotent
        )
        if not acquired:
            return {
                "ok": False,
                "error": block_reason or "replay_blocked",
                "replay_blocked": True,
                "prior": cached,
            }

        results: list[dict[str, Any]] = []
        disclosed_side_effects = False
        dispatched_any = False
        had_unknown = False
        had_error = False

        try:
            for rec, clean_params in preflighted:
                # Re-check live visibility/authorization right before dispatch.
                if not (is_visible(rec) and can_control(rec)):
                    had_error = True
                    results.append({
                        "entity_id": rec.entity_id,
                        "status": "not_authorized",
                        "service_accepted": False,
                        "state_verified": False,
                    })
                    continue

                if rec.domain in SIDE_EFFECT_DOMAINS:
                    disclosed_side_effects = True

                dispatched_any = True
                try:
                    if rec.domain == "light" and self._light_programs is not None:
                        async def _authorize(target: EntityRecord = rec) -> bool:
                            if authorize_light is not None:
                                return await authorize_light(target)
                            return is_visible(target) and can_control(target)

                        outcome = await self._light_programs.execute(
                            rec.entity_id, action, clean_params, user_id=user_id, authorize=_authorize
                        )
                    else:
                        outcome = await self._executor.execute(
                            rec.entity_id, rec.domain, action, clean_params, user_id=user_id
                        )
                    status = outcome.status or (
                        "completed"
                        if (outcome.service_accepted and outcome.state_verified)
                        else ("accepted_unverified" if outcome.service_accepted else "failed")
                    )
                    if not outcome.service_accepted:
                        had_error = True
                    results.append({
                        "entity_id": rec.entity_id,
                        "name": rec.name,
                        "status": status,
                        "service_accepted": outcome.service_accepted,
                        "state_verified": outcome.state_verified,
                        "state": outcome.resulting_state,
                        **({"error": outcome.error} if outcome.error else {}),
                    })
                except asyncio.CancelledError:
                    had_unknown = True
                    self._guard.finish(
                        scope_label,
                        conversation_id,
                        invocation_id,
                        state="unknown",
                        summary={"reason": "cancelled_during_execution", "completed": results},
                    )
                    raise
                except Exception as err:  # noqa: BLE001
                    had_unknown = True
                    had_error = True
                    results.append({
                        "entity_id": rec.entity_id,
                        "status": "unknown",
                        "service_accepted": False,
                        "state_verified": False,
                        "error": type(err).__name__,
                    })

            final_summary: dict[str, Any] = {
                "ok": not had_error and not had_unknown,
                "action": action,
                "target_count": len(results),
                "results": results,
            }
            if disclosed_side_effects:
                final_summary["side_effect_disclosure"] = "Scenes and scripts can trigger side effects beyond the named entity."

            guard_state = "unknown" if (had_unknown and dispatched_any) else "completed"
            self._guard.finish(
                scope_label,
                conversation_id,
                invocation_id,
                state=guard_state,
                summary=final_summary,
            )
            return final_summary
        except BaseException:
            if dispatched_any:
                self._guard.finish(
                    scope_label,
                    conversation_id,
                    invocation_id,
                    state="unknown",
                    summary={"reason": "aborted_after_dispatch"},
                )
            else:
                self._guard.finish(
                    scope_label,
                    conversation_id,
                    invocation_id,
                    state="completed",
                    summary={"ok": False, "error": "aborted_before_dispatch"},
                )
            raise
