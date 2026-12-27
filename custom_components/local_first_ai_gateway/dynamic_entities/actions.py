"""Allowlisted action validation, native delegation, side-effect disclosure, and replay protection."""
from __future__ import annotations

import asyncio
from functools import partial

from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
import math
import time
from typing import TYPE_CHECKING, Any, Protocol

from .verification import VerificationWindow
from .index import EntityRecord, IndexSnapshot
from .ranking import normalize_text, resolve_action_targets
from .scope import DynamicEntitiesConfig

if TYPE_CHECKING:
    from .lights import LightPrograms
    from .schedules import ScheduledActions

ALLOWED_ACTIONS: dict[str, frozenset[str]] = {
    "light": frozenset({"turn_on", "turn_off", "toggle", "rainbow", "stop_light_effect"}),
    "switch": frozenset({"turn_on", "turn_off", "toggle", "cancel_scheduled"}),
    "input_boolean": frozenset({"turn_on", "turn_off", "toggle", "cancel_scheduled"}),
    "fan": frozenset({
        "turn_on",
        "turn_off",
        "toggle",
        "set_percentage",
        "oscillate",
        "set_direction",
        "set_preset_mode",
        "increase_speed",
        "decrease_speed",
        "cancel_scheduled",
    }),
    "cover": frozenset({
        "open_cover",
        "close_cover",
        "stop_cover",
        "toggle",
        "set_cover_position",
        "open_cover_tilt",
        "close_cover_tilt",
        "stop_cover_tilt",
        "set_cover_tilt_position",
        "cancel_scheduled",
    }),
    "climate": frozenset({
        "set_temperature",
        "set_hvac_mode",
        "set_preset_mode",
        "set_fan_mode",
        "set_swing_mode",
        "set_humidity",
        "turn_on",
        "turn_off",
        "cancel_scheduled",
    }),
    "media_player": frozenset({
        "turn_on",
        "turn_off",
        "media_play",
        "media_pause",
        "media_stop",
        "media_play_pause",
        "media_next_track",
        "media_previous_track",
        "volume_set",
        "volume_up",
        "volume_down",
        "volume_mute",
        "select_source",
        "select_sound_mode",
        "shuffle_set",
        "repeat_set",
        "cancel_scheduled",
    }),
    "vacuum": frozenset({
        "start",
        "pause",
        "stop",
        "return_to_base",
        "locate",
        "set_fan_speed",
        "clean_spot",
        "cancel_scheduled",
    }),
    "scene": frozenset({"turn_on", "cancel_scheduled"}),
    "script": frozenset({"turn_on", "turn_off", "cancel_scheduled"}),
    "input_number": frozenset({"set_value", "cancel_scheduled"}),
    "number": frozenset({"set_value", "cancel_scheduled"}),
    "input_select": frozenset({"select_option", "cancel_scheduled"}),
    "select": frozenset({"select_option", "cancel_scheduled"}),
    "button": frozenset({"press", "cancel_scheduled"}),
    "input_button": frozenset({"press", "cancel_scheduled"}),
    "timer": frozenset({"start", "pause", "cancel", "finish", "cancel_scheduled"}),
    "counter": frozenset({"increment", "decrement", "reset", "set_value", "cancel_scheduled"}),
    "text": frozenset({"set_value", "cancel_scheduled"}),
    "input_text": frozenset({"set_value", "cancel_scheduled"}),
    "input_datetime": frozenset({"set_datetime", "cancel_scheduled"}),
    "datetime": frozenset({"set_value", "cancel_scheduled"}),
    "date": frozenset({"set_value", "cancel_scheduled"}),
    "time": frozenset({"set_value", "cancel_scheduled"}),
    "remote": frozenset({"turn_on", "turn_off", "toggle", "cancel_scheduled"}),
    "todo": frozenset({"add_item", "remove_item", "update_item", "remove_completed_items", "cancel_scheduled"}),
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
NON_IDEMPOTENT_ACTIONS = frozenset({
    "toggle",
    "press",
    "increment",
    "decrement",
    "volume_up",
    "volume_down",
    "increase_speed",
    "decrease_speed",
    "media_play_pause",
    "media_next_track",
    "media_previous_track",
    "add_item",
    "remove_item",
    "remove_completed_items",
})

LIGHT_COLORS = frozenset({"color_name", "color_temp_kelvin", "hs_color", "rgb_color", "xy_color"})
LIGHT_BRIGHTNESS = frozenset({"brightness", "brightness_pct", "relative_brightness_pct"})
LIGHT_TIMING = frozenset({"delay_seconds", "transition", "off_after_seconds", "cycle_seconds"})
SCHEDULE_TIMING = frozenset({"delay_seconds", "off_after_seconds"})
MAX_SCHEDULE_SECONDS = 86400.0
_OFF_AFTER_NON_LIGHT_ACTIONS = frozenset({
    ("switch", "turn_on"),
    ("input_boolean", "turn_on"),
    ("fan", "turn_on"),
    ("fan", "set_percentage"),
    ("climate", "turn_on"),
    ("climate", "set_hvac_mode"),
    ("climate", "set_temperature"),
    ("media_player", "turn_on"),
    ("media_player", "media_play"),
    ("remote", "turn_on"),
    ("vacuum", "start"),
    ("cover", "open_cover"),
})
_GERMAN_LIGHT_COLORS = {
    "rot": "red",
    "dunkelrot": "darkred",
    "hellrot": "lightcoral",
    "weihnachtsrot": "crimson",
    "gelb": "yellow",
    "hellgelb": "lightyellow",
    "dunkelgelb": "goldenrod",
    "gruen": "green",
    "hellgruen": "lightgreen",
    "dunkelgruen": "darkgreen",
    "weihnachtsgruen": "forestgreen",
    "tannengruen": "forestgreen",
    "blau": "blue",
    "hellblau": "lightblue",
    "dunkelblau": "darkblue",
    "himmelblau": "skyblue",
    "tuerkis": "turquoise",
    "violett": "violet",
    "hellviolett": "plum",
    "lila": "purple",
    "helllila": "plum",
    "dunkellila": "indigo",
    "rosa": "pink",
    "weiss": "white",
    "warmweiss": "antiquewhite",
    "warm weiss": "antiquewhite",
    "warmwhite": "antiquewhite",
    "warm white": "antiquewhite",
    "kaltweiss": "aliceblue",
    "kalt weiss": "aliceblue",
    "cool white": "aliceblue",
    "cold white": "aliceblue",
    "tageslicht": "white",
    "tageslichtweiss": "white",
    "neutralweiss": "white",
    "schwarz": "black",
    "grau": "gray",
    "silber": "silver",
    "silbern": "silver",
    "braun": "brown",
    "goldfarben": "gold",
    "golden": "gold",
}
WHITE_COLOR_TEMP_KELVIN: dict[str, int] = {
    "warmweiss": 2700,
    "warm weiss": 2700,
    "warmwhite": 2700,
    "warm white": 2700,
    "neutralweiss": 4000,
    "neutral weiss": 4000,
    "neutralwhite": 4000,
    "neutral white": 4000,
    "tageslicht": 5000,
    "tageslichtweiss": 5000,
    "daylight": 5000,
    "kaltweiss": 6000,
    "kalt weiss": 6000,
    "coolwhite": 6000,
    "cool white": 6000,
    "coldwhite": 6000,
    "cold white": 6000,
}


def resolve_white_color_temp_kelvin(
    raw_color_name: Any,
    supported_color_modes: Any,
    min_kelvin: int | float | None = None,
    max_kelvin: int | float | None = None,
) -> int | None:
    """Map white-temperature color names (e.g. warmweiß/kaltweiß) to color_temp_kelvin on CT-capable lights."""
    if not isinstance(raw_color_name, str) or not raw_color_name.strip():
        return None
    modes = (
        set(supported_color_modes)
        if isinstance(supported_color_modes, (list, tuple, set, frozenset))
        else set()
    )
    if "color_temp" not in modes:
        return None
    kelvin = WHITE_COLOR_TEMP_KELVIN.get(normalize_text(raw_color_name))
    if kelvin is None:
        return None
    if isinstance(min_kelvin, (int, float)):
        kelvin = max(int(round(min_kelvin)), kelvin)
    if isinstance(max_kelvin, (int, float)):
        kelvin = min(int(round(max_kelvin)), kelvin)
    return kelvin

ALLOWED_PARAMS: dict[tuple[str, str], frozenset[str]] = {
    ("light", "turn_on"): LIGHT_COLORS | LIGHT_BRIGHTNESS | {"effect", "flash", "transition", "delay_seconds", "off_after_seconds"},
    ("light", "turn_off"): frozenset({"transition", "delay_seconds"}),
    ("light", "toggle"): frozenset({"delay_seconds"}),
    ("light", "rainbow"): frozenset({"cycle_seconds", "delay_seconds", "brightness_pct"}),
    ("light", "stop_light_effect"): frozenset({"delay_seconds"}),
    ("fan", "turn_on"): frozenset({"percentage", "preset_mode"}),
    ("fan", "set_percentage"): frozenset({"percentage"}),
    ("fan", "oscillate"): frozenset({"oscillating"}),
    ("fan", "set_direction"): frozenset({"direction"}),
    ("fan", "set_preset_mode"): frozenset({"preset_mode"}),
    ("fan", "increase_speed"): frozenset({"percentage_step"}),
    ("fan", "decrease_speed"): frozenset({"percentage_step"}),
    ("cover", "set_cover_position"): frozenset({"position"}),
    ("cover", "set_cover_tilt_position"): frozenset({"tilt_position"}),
    ("climate", "set_temperature"): frozenset({"temperature", "target_temp_high", "target_temp_low", "hvac_mode"}),
    ("climate", "set_hvac_mode"): frozenset({"hvac_mode"}),
    ("climate", "set_preset_mode"): frozenset({"preset_mode"}),
    ("climate", "set_fan_mode"): frozenset({"fan_mode"}),
    ("climate", "set_swing_mode"): frozenset({"swing_mode"}),
    ("climate", "set_humidity"): frozenset({"humidity"}),
    ("media_player", "volume_set"): frozenset({"volume_level"}),
    ("media_player", "volume_mute"): frozenset({"is_volume_muted"}),
    ("media_player", "select_source"): frozenset({"source"}),
    ("media_player", "select_sound_mode"): frozenset({"sound_mode"}),
    ("media_player", "shuffle_set"): frozenset({"shuffle"}),
    ("media_player", "repeat_set"): frozenset({"repeat"}),
    ("vacuum", "set_fan_speed"): frozenset({"fan_speed"}),
    ("input_number", "set_value"): frozenset({"value"}),
    ("number", "set_value"): frozenset({"value"}),
    ("counter", "set_value"): frozenset({"value"}),
    ("text", "set_value"): frozenset({"value"}),
    ("input_text", "set_value"): frozenset({"value"}),
    ("input_select", "select_option"): frozenset({"option"}),
    ("select", "select_option"): frozenset({"option"}),
    ("timer", "start"): frozenset({"duration"}),
    ("input_datetime", "set_datetime"): frozenset({"date", "time", "datetime"}),
    ("datetime", "set_value"): frozenset({"datetime"}),
    ("date", "set_value"): frozenset({"date"}),
    ("time", "set_value"): frozenset({"time"}),
    ("remote", "turn_on"): frozenset({"activity"}),
    ("todo", "add_item"): frozenset({"item", "due_date", "due_datetime", "description"}),
    ("todo", "remove_item"): frozenset({"item"}),
    ("todo", "update_item"): frozenset({"item", "rename", "status", "due_date", "due_datetime", "description"}),
}


@dataclass(frozen=True, slots=True)
class ActionInvocationOutcome:
    """Result from native HA service/intent execution on a single entity."""

    service_accepted: bool
    state_verified: bool
    resulting_state: str | None = None
    error: str | None = None
    status: str | None = None
    recheck: Callable[[], tuple[bool, str | None]] | None = None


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


def _allowed_params_for(domain: str, action: str) -> frozenset[str]:
    base = ALLOWED_PARAMS.get((domain, action), frozenset())
    if domain == "light" or action == "cancel_scheduled":
        return base
    extras = {"delay_seconds"}
    if (domain, action) in _OFF_AFTER_NON_LIGHT_ACTIONS:
        extras.add("off_after_seconds")
    return base | extras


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
    allowed_keys = _allowed_params_for(domain, action)
    unknown = set(params) - allowed_keys
    if unknown:
        return {}, "unsupported_action_parameters"

    clean: dict[str, Any] = {}
    for k, v in params.items():
        if k in ("brightness_pct", "percentage", "position", "tilt_position", "humidity"):
            val = _finite_float(v)
            if val is None or not 0.0 <= val <= 100.0:
                return {}, f"invalid_range:{k}"
            clean[k] = round(val)
        elif k == "percentage_step":
            val = _finite_float(v)
            if val is None or not 1.0 <= val <= 100.0:
                return {}, "invalid_range:percentage_step"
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
            if domain != "light" and val > MAX_SCHEDULE_SECONDS:
                return {}, f"invalid_range:{k}"
            clean[k] = val
        elif k in ("temperature", "target_temp_high", "target_temp_low"):
            val = _finite_float(v)
            if val is None or not -20.0 <= val <= 100.0:
                return {}, f"invalid_range:{k}"
            clean[k] = val
        elif k == "volume_level":
            val = _finite_float(v)
            if val is None or not 0.0 <= val <= 1.0:
                return {}, "invalid_range:volume_level"
            clean[k] = val
        elif k in ("is_volume_muted", "oscillating", "shuffle"):
            if not isinstance(v, bool):
                return {}, f"invalid_type:{k}"
            clean[k] = v
        elif k == "direction":
            if not isinstance(v, str) or v.strip().lower() not in ("forward", "reverse"):
                return {}, "invalid_value:direction"
            clean[k] = v.strip().lower()
        elif k == "repeat":
            if not isinstance(v, str) or v.strip().lower() not in ("off", "all", "one"):
                return {}, "invalid_value:repeat"
            clean[k] = v.strip().lower()
        elif k == "flash":
            if not isinstance(v, str) or v.strip().lower() not in ("short", "long"):
                return {}, "invalid_value:flash"
            clean[k] = v.strip().lower()
        elif k == "status":
            if not isinstance(v, str) or v.strip().lower() not in ("needs_action", "completed"):
                return {}, "invalid_value:status"
            clean[k] = v.strip().lower()
        elif k == "duration":
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                val = _finite_float(v)
                if val is None or not 0 < val <= MAX_SCHEDULE_SECONDS:
                    return {}, "invalid_range:duration"
                clean[k] = round(val)
            elif isinstance(v, str) and v.strip() and len(v.strip()) <= 32:
                clean[k] = v.strip()
            else:
                return {}, "invalid_value:duration"
        elif k == "value":
            if domain in ("text", "input_text"):
                if not isinstance(v, str) or len(v) > 255:
                    return {}, "invalid_value:value"
                clean[k] = v
            elif domain == "counter":
                val = _finite_float(v)
                if val is None or not float(val).is_integer():
                    return {}, "invalid_range:value"
                clean[k] = int(val)
            else:
                val = _finite_float(v)
                if val is None:
                    return {}, "invalid_range:value"
                clean[k] = val
        elif k in ("date", "time", "datetime", "due_date", "due_datetime"):
            if not isinstance(v, str) or not v.strip() or len(v.strip()) > 64:
                return {}, f"invalid_value:{k}"
            clean[k] = v.strip()
        elif k == "description":
            if not isinstance(v, str) or len(v) > 512:
                return {}, "invalid_value:description"
            clean[k] = v.strip()
        elif k in ("item", "rename"):
            if not isinstance(v, str) or not v.strip() or len(v.strip()) > 255:
                return {}, f"invalid_value:{k}"
            clean[k] = v.strip()
        elif k in ("effect", "source", "sound_mode", "fan_speed", "preset_mode", "fan_mode", "swing_mode", "activity"):
            if not isinstance(v, str) or not v.strip() or len(v.strip()) > 128:
                return {}, f"invalid_value:{k}"
            clean[k] = v.strip()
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
    if action == "set_cover_tilt_position" and "tilt_position" not in clean:
        return {}, "missing_parameter:tilt_position"
    if action == "set_temperature":
        has_single = "temperature" in clean
        has_range = "target_temp_high" in clean or "target_temp_low" in clean
        if not has_single and not has_range:
            return {}, "missing_parameter:temperature"
        if has_single and has_range:
            return {}, "conflicting_temperature_parameters"
        if "target_temp_high" in clean and "target_temp_low" in clean and clean["target_temp_low"] > clean["target_temp_high"]:
            return {}, "invalid_range:temperature_range"
    if action == "set_hvac_mode" and "hvac_mode" not in clean:
        return {}, "missing_parameter:hvac_mode"
    if action == "set_preset_mode" and "preset_mode" not in clean:
        return {}, "missing_parameter:preset_mode"
    if action == "set_fan_mode" and "fan_mode" not in clean:
        return {}, "missing_parameter:fan_mode"
    if action == "set_swing_mode" and "swing_mode" not in clean:
        return {}, "missing_parameter:swing_mode"
    if action == "set_humidity" and "humidity" not in clean:
        return {}, "missing_parameter:humidity"
    if action == "volume_set" and "volume_level" not in clean:
        return {}, "missing_parameter:volume_level"
    if action == "volume_mute" and "is_volume_muted" not in clean:
        return {}, "missing_parameter:is_volume_muted"
    if action == "select_source" and "source" not in clean:
        return {}, "missing_parameter:source"
    if action == "select_sound_mode" and "sound_mode" not in clean:
        return {}, "missing_parameter:sound_mode"
    if action == "shuffle_set" and "shuffle" not in clean:
        return {}, "missing_parameter:shuffle"
    if action == "repeat_set" and "repeat" not in clean:
        return {}, "missing_parameter:repeat"
    if action == "oscillate" and "oscillating" not in clean:
        return {}, "missing_parameter:oscillating"
    if action == "set_direction" and "direction" not in clean:
        return {}, "missing_parameter:direction"
    if action == "set_fan_speed" and "fan_speed" not in clean:
        return {}, "missing_parameter:fan_speed"
    if action == "select_option" and "option" not in clean:
        return {}, "missing_parameter:option"
    if action == "set_value":
        if domain == "datetime" and "datetime" not in clean:
            return {}, "missing_parameter:datetime"
        if domain == "date" and "date" not in clean:
            return {}, "missing_parameter:date"
        if domain == "time" and "time" not in clean:
            return {}, "missing_parameter:time"
        if domain in ("number", "input_number", "counter", "text", "input_text") and "value" not in clean:
            return {}, "missing_parameter:value"
    if action == "set_datetime":
        if not (clean.keys() & {"date", "time", "datetime"}):
            return {}, "missing_parameter:datetime"
        if "datetime" in clean and (clean.keys() & {"date", "time"}):
            return {}, "conflicting_datetime_parameters"
    if domain == "todo":
        if action in ("add_item", "remove_item", "update_item") and "item" not in clean:
            return {}, "missing_parameter:item"
        if action == "update_item" and not (clean.keys() & {"rename", "status", "due_date", "due_datetime", "description"}):
            return {}, "missing_parameter:update_fields"
        if "due_date" in clean and "due_datetime" in clean:
            return {}, "conflicting_due_parameters"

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


class _AsyncSlotPool:
    """Bounded concurrency slot pool supporting dynamic limit updates (e.g. rollback to 1)."""

    def __init__(self, limit: int = 4) -> None:
        self._limit = max(1, int(limit))
        self._active = 0
        self._waiters: list[asyncio.Future[None]] = []

    @property
    def active(self) -> int:
        return self._active

    @property
    def limit(self) -> int:
        return self._limit

    def set_limit(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._wake_waiters()

    def _wake_waiters(self) -> None:
        while self._active < self._limit and self._waiters:
            fut = self._waiters.pop(0)
            if not fut.done():
                fut.set_result(None)

    async def acquire(self) -> None:
        while self._active >= self._limit:
            fut = asyncio.get_running_loop().create_future()
            self._waiters.append(fut)
            try:
                await fut
            except BaseException:
                if fut in self._waiters:
                    self._waiters.remove(fut)
                raise
        self._active += 1

    def release(self) -> None:
        self._active = max(0, self._active - 1)
        self._wake_waiters()


def _record_identity_key(rec: EntityRecord) -> tuple[Any, ...]:
    return (rec.entity_id, rec.domain, rec.registry_id, rec.unique_id, rec.device_id, rec.is_group)


def _is_parallel_light_batch_eligible(
    preflighted: list[tuple[EntityRecord, dict[str, Any]]],
    action: str,
    config: DynamicEntitiesConfig,
) -> bool:
    """True only for opt-in immediate, absolute on/off commands across distinct light devices with known bridges."""
    if not getattr(config, "parallel_light_actions", False):
        return False
    if int(getattr(config, "parallel_light_max_concurrent", 4)) <= 1:
        return False
    if len(preflighted) <= 1:
        return False
    if action not in ("turn_on", "turn_off"):
        return False
    seen_eids: set[str] = set()
    seen_devices: set[str] = set()
    for rec, clean in preflighted:
        if rec.domain != "light" or rec.is_group or rec.group_member_ids:
            return False
        if rec.source != "registry" or not rec.device_id or not rec.bridge_id:
            return False
        if any(clean.get(k) for k in LIGHT_TIMING):
            return False
        if "relative_brightness_pct" in clean or "flash" in clean:
            return False
        if rec.entity_id in seen_eids or rec.device_id in seen_devices:
            return False
        seen_eids.add(rec.entity_id)
        seen_devices.add(rec.device_id)
    return True


class ActionController:
    """Safely resolves, preflights, re-authorizes, and delegates smart-home actions."""

    def __init__(
        self,
        executor: ActionExecutor,
        replay_guard: ActionReplayGuard | None = None,
        light_programs: LightPrograms | None = None,
        scheduled_actions: ScheduledActions | None = None,
        *,
        verification_timeout: float = 0.75,
    ) -> None:
        self._executor = executor
        self._guard = replay_guard or ActionReplayGuard()
        self._light_programs = light_programs
        self._scheduled_actions = scheduled_actions
        self._verification_timeout = float(verification_timeout)
        self._controller_slots = _AsyncSlotPool(4)
        self._bridge_slots: dict[str, _AsyncSlotPool] = {}
        self._target_tails: dict[str, asyncio.Future[None]] = {}

    def set_parallel_limits(self, *, max_concurrent: int = 4, per_bridge: int = 1) -> None:
        """Update concurrency bounds (setting max_concurrent=1 cleanly forces serial execution)."""
        self._controller_slots.set_limit(max(1, min(4, int(max_concurrent))))
        pb = max(1, min(4, int(per_bridge)))
        for pool in self._bridge_slots.values():
            pool.set_limit(pb)

    def _bridge_pool(self, bridge_id: str, per_bridge: int) -> _AsyncSlotPool:
        pool = self._bridge_slots.get(bridge_id)
        if pool is None:
            pool = _AsyncSlotPool(per_bridge)
            self._bridge_slots[bridge_id] = pool
        elif pool.limit != per_bridge:
            pool.set_limit(per_bridge)
        return pool

    def _reserve_target_turns(self, entity_ids: list[str]) -> list[tuple[str, asyncio.Future[None] | None, asyncio.Future[None]]]:
        """Synchronously reserve FIFO admission slots per target across both parallel and serial paths."""
        loop = asyncio.get_running_loop()
        reservations: list[tuple[str, asyncio.Future[None] | None, asyncio.Future[None]]] = []
        for eid in entity_ids:
            prev = self._target_tails.get(eid)
            mine: asyncio.Future[None] = loop.create_future()
            self._target_tails[eid] = mine
            reservations.append((eid, prev, mine))
        return reservations

    def _release_target_turn(self, eid: str, mine: asyncio.Future[None]) -> None:
        if not mine.done():
            mine.set_result(None)
        if self._target_tails.get(eid) is mine:
            self._target_tails.pop(eid, None)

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
        authorize_entity: Callable[[EntityRecord], Awaitable[bool]] | None = None,
        snapshot_getter: Callable[[], IndexSnapshot | None] | None = None,
        state_getter: Callable[[str], Any] | None = None,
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
            if not (target_ids or query or area or floor or domain):
                result["hint"] = (
                    "Provide entity_id (or query/area + domain) to target a device, or call search_entities first."
                )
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
                if err == "unsupported_action":
                    err_resp["allowed_actions"] = sorted(ALLOWED_ACTIONS.get(rec.domain, ()))
                elif err == "unsupported_action_parameters":
                    err_resp["allowed_params"] = sorted(_allowed_params_for(rec.domain, action))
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

        results_by_idx: list[dict[str, Any] | None] = [None] * len(preflighted)
        pending: list[tuple[EntityRecord, dict[str, Any], Callable[[], tuple[bool, str | None]]]] = []
        disclosed_side_effects = False
        dispatched_any = False
        had_unknown = False
        had_error = False

        use_parallel = _is_parallel_light_batch_eligible(preflighted, action, config)
        max_concurrent = max(1, min(4, int(getattr(config, "parallel_light_max_concurrent", 4))))
        per_bridge = max(1, min(4, int(getattr(config, "parallel_light_per_bridge", 1))))
        if use_parallel:
            self._controller_slots.set_limit(max_concurrent)

        # Reserve per-target admission order synchronously BEFORE any await (covers both parallel & serial paths).
        reservations = self._reserve_target_turns([rec.entity_id for rec, _ in preflighted])

        async def _recheck_live(rec: EntityRecord) -> tuple[bool, str | None, EntityRecord]:
            live_rec = rec
            if snapshot_getter is not None:
                live_snap = snapshot_getter()
                if live_snap is None:
                    return False, "not_authorized", rec
                found = live_snap.records_by_id.get(rec.entity_id)
                if found is None or _record_identity_key(found) != _record_identity_key(rec):
                    return False, "not_authorized", rec
                live_rec = found
            if not live_rec.available:
                return False, "target_unavailable", live_rec
            if state_getter is not None:
                live_st = state_getter(rec.entity_id)
                if live_st is None or getattr(live_st, "state", None) == "unavailable":
                    return False, "target_unavailable", live_rec
            if not (is_visible(live_rec) and can_control(live_rec)):
                return False, "not_authorized", live_rec
            return True, None, live_rec

        async def _dispatch_single(
            idx: int,
            rec: EntityRecord,
            clean_params: dict[str, Any],
            *,
            check_authorize_light: bool = False,
        ) -> None:
            nonlocal disclosed_side_effects, dispatched_any, had_unknown, had_error
            ok_live, fail_status, live_rec = await _recheck_live(rec)
            if not ok_live:
                had_error = True
                results_by_idx[idx] = {
                    "entity_id": rec.entity_id,
                    "name": rec.name,
                    "status": fail_status or "not_authorized",
                    "service_accepted": False,
                    "state_verified": False,
                }
                return

            if check_authorize_light and authorize_light is not None and self._light_programs is None:
                if not await authorize_light(live_rec):
                    had_error = True
                    results_by_idx[idx] = {
                        "entity_id": rec.entity_id,
                        "name": rec.name,
                        "status": "not_authorized",
                        "service_accepted": False,
                        "state_verified": False,
                    }
                    return

            if live_rec.domain in SIDE_EFFECT_DOMAINS:
                disclosed_side_effects = True

            dispatched_any = True
            try:
                if live_rec.domain == "light" and self._light_programs is not None:
                    async def _authorize(target: EntityRecord = live_rec) -> bool:
                        if authorize_light is not None:
                            return await authorize_light(target)
                        return is_visible(target) and can_control(target)

                    outcome = await self._light_programs.execute(
                        live_rec.entity_id, action, clean_params, user_id=user_id, authorize=_authorize
                    )
                elif live_rec.domain != "light" and self._scheduled_actions is not None and (
                    action == "cancel_scheduled" or any(clean_params.get(k) for k in SCHEDULE_TIMING)
                ):
                    async def _authorize_scheduled(target: EntityRecord = live_rec) -> bool:
                        if authorize_entity is not None:
                            return await authorize_entity(target)
                        return is_visible(target) and can_control(target)

                    outcome = await self._scheduled_actions.execute(
                        live_rec.entity_id, live_rec.domain, action, clean_params, user_id=user_id, authorize=_authorize_scheduled
                    )
                else:
                    if live_rec.domain != "light" and self._scheduled_actions is not None:
                        self._scheduled_actions._cancel(live_rec.entity_id)
                    exec_params = (
                        {k: v for k, v in clean_params.items() if k not in SCHEDULE_TIMING}
                        if live_rec.domain != "light"
                        else clean_params
                    )
                    outcome = await self._executor.execute(
                        live_rec.entity_id, live_rec.domain, action, exec_params, user_id=user_id
                    )
                status = outcome.status or (
                    "completed"
                    if (outcome.service_accepted and outcome.state_verified)
                    else ("accepted_unverified" if outcome.service_accepted else "failed")
                )
                if not outcome.service_accepted:
                    had_error = True
                row = {
                    "entity_id": live_rec.entity_id,
                    "name": live_rec.name,
                    "status": status,
                    "service_accepted": outcome.service_accepted,
                    "state_verified": outcome.state_verified,
                    "state": outcome.resulting_state,
                    **({"error": outcome.error} if outcome.error else {}),
                }
                results_by_idx[idx] = row
                if status == "accepted_unverified" and outcome.recheck is not None:
                    pending.append((live_rec, row, outcome.recheck))
            except asyncio.CancelledError:
                had_unknown = True
                results_by_idx[idx] = {
                    "entity_id": live_rec.entity_id,
                    "name": live_rec.name,
                    "status": "unknown",
                    "service_accepted": False,
                    "state_verified": False,
                    "error": "CancelledError",
                }
                raise
            except Exception as err:  # noqa: BLE001
                had_unknown = True
                had_error = True
                results_by_idx[idx] = {
                    "entity_id": live_rec.entity_id,
                    "name": live_rec.name,
                    "status": "unknown",
                    "service_accepted": False,
                    "state_verified": False,
                    "error": type(err).__name__,
                }

        window = VerificationWindow()
        try:
            window.start(self._executor, {rec.entity_id for rec, _ in preflighted})
            if use_parallel:
                cancel_requested = False

                async def _run_parallel_item(
                    idx: int,
                    rec: EntityRecord,
                    clean_params: dict[str, Any],
                    prev_fut: asyncio.Future[None] | None,
                    my_fut: asyncio.Future[None],
                ) -> None:
                    bridge_pool = self._bridge_pool(rec.bridge_id or "", per_bridge)
                    acquired_bridge = False
                    acquired_ctrl = False
                    try:
                        if prev_fut is not None:
                            await prev_fut
                        if cancel_requested:
                            return
                        await bridge_pool.acquire()
                        acquired_bridge = True
                        if cancel_requested:
                            return
                        await self._controller_slots.acquire()
                        acquired_ctrl = True
                        if cancel_requested:
                            return
                        await _dispatch_single(idx, rec, clean_params, check_authorize_light=True)
                    finally:
                        if acquired_ctrl:
                            self._controller_slots.release()
                        if acquired_bridge:
                            bridge_pool.release()
                        self._release_target_turn(rec.entity_id, my_fut)

                workers = [
                    asyncio.create_task(
                        _run_parallel_item(idx, rec, clean_params, reservations[idx][1], reservations[idx][2])
                    )
                    for idx, (rec, clean_params) in enumerate(preflighted)
                ]
                try:
                    await asyncio.gather(*workers)
                except asyncio.CancelledError:
                    cancel_requested = True
                    for w in workers:
                        if not w.done():
                            w.cancel()
                    await asyncio.gather(*workers, return_exceptions=True)
                    self._guard.finish(
                        scope_label,
                        conversation_id,
                        invocation_id,
                        state="unknown" if dispatched_any else "completed",
                        summary={
                            "reason": "cancelled_during_execution",
                            "completed": [r for r in results_by_idx if r is not None],
                        },
                    )
                    raise
            else:
                for idx, (rec, clean_params) in enumerate(preflighted):
                    eid, prev_fut, my_fut = reservations[idx]
                    try:
                        if prev_fut is not None:
                            await prev_fut
                        await _dispatch_single(idx, rec, clean_params, check_authorize_light=False)
                    except asyncio.CancelledError:
                        self._guard.finish(
                            scope_label,
                            conversation_id,
                            invocation_id,
                            state="unknown" if dispatched_any else "completed",
                            summary={
                                "reason": "cancelled_during_execution",
                                "completed": [r for r in results_by_idx if r is not None],
                            },
                        )
                        raise
                    finally:
                        self._release_target_turn(eid, my_fut)

            def resolved(target, row, observe):
                if not is_visible(target) or not can_control(target):
                    row["state"] = None
                    return True
                verified, row["state"] = observe()
                if verified:
                    row.update(status="completed", state_verified=True)
                return verified

            await window.verify(
                [partial(resolved, target, row, observe) for target, row, observe in pending],
                timeout=self._verification_timeout,
            )

            results = [r for r in results_by_idx if r is not None]
            accepted_count = sum(1 for r in results if r.get("service_accepted") is True)
            verified_count = sum(1 for r in results if r.get("state_verified") is True)
            if had_unknown and accepted_count == 0:
                overall_status = "unknown"
            elif had_error or had_unknown:
                overall_status = "partial" if accepted_count > 0 else "failed"
            elif results and all(r.get("status") == "scheduled" for r in results):
                overall_status = "scheduled"
            elif results and any(r.get("status") == "running" for r in results):
                overall_status = "running"
            elif results and verified_count == len(results):
                overall_status = "completed"
            else:
                overall_status = "accepted_unverified"

            final_summary: dict[str, Any] = {
                "ok": not had_error and not had_unknown,
                "status": overall_status,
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
        finally:
            for eid, _prev, mine in reservations:
                self._release_target_turn(eid, mine)
            window.close()
