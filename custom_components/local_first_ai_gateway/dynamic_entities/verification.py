"""Translate native service requests to observable Home Assistant outcomes."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import asyncio
import math
from typing import Any

StateCheck = Callable[[str, Mapping[str, Any]], bool]

# Actions whose requested result is a specific state, independent of parameters.
_STATES = {
    ("cover", "open_cover"): "open",
    ("cover", "close_cover"): "closed",
    ("media_player", "media_play"): "playing",
    ("media_player", "media_pause"): "paused",
    ("media_player", "media_stop"): "idle",
    ("vacuum", "start"): "cleaning",
    ("vacuum", "pause"): "paused",
    ("vacuum", "return_to_base"): "docked",
    ("timer", "start"): "active",
    ("timer", "pause"): "paused",
    ("timer", "cancel"): "idle",
    ("timer", "finish"): "idle",
}

_ATTRIBUTE_ACTIONS = {
    "set_temperature", "set_hvac_mode", "set_preset_mode", "set_fan_mode", "set_swing_mode",
    "set_humidity", "set_fan_speed", "set_percentage", "oscillate", "set_direction",
    "set_cover_position", "set_cover_tilt_position", "volume_set", "volume_mute",
    "select_source", "select_sound_mode", "shuffle_set", "repeat_set",
}
_ATTRIBUTE_NAMES = {
    "position": "current_position", "tilt_position": "current_tilt_position", "activity": "current_activity",
}


def _matches(actual: Any, requested: Any, tolerance: float = 0.0) -> bool:
    if isinstance(requested, (tuple, list)):
        return isinstance(actual, (tuple, list)) and len(actual) == len(requested) and all(
            _matches(a, b) for a, b in zip(actual, requested)
        )
    if isinstance(requested, bool):
        return actual is requested
    if isinstance(requested, (int, float)):
        try:
            return not isinstance(actual, bool) and math.isclose(
                float(actual), requested, rel_tol=0.0, abs_tol=tolerance
            )
        except (ValueError, TypeError, OverflowError):
            return False
    return actual == requested


def _relative_check(
    domain: str, action: str, before: str | None, attrs: Mapping[str, Any],
) -> StateCheck | None:
    key = {"fan": "percentage", "media_player": "volume_level"}.get(domain)
    try:
        initial = float(attrs.get(key) if key else before)
    except (ValueError, TypeError, OverflowError):
        return None
    increase = action in {"increment", "volume_up", "increase_speed"}

    def compare(state: str, reported: Mapping[str, Any]) -> bool:
        try:
            current = float(reported.get(key) if key else state)
        except (ValueError, TypeError, OverflowError):
            return False
        return math.isfinite(current) and math.isfinite(initial) and (
            current > initial if increase else current < initial
        )

    return compare


def expected_outcome(
    domain: str, action: str, params: Mapping[str, Any], before: str | None,
    previous_attrs: Mapping[str, Any] | None = None,
) -> StateCheck | None:
    """Return no check when a readable state cannot confirm this command."""
    if domain in {"scene", "script", "button", "input_button", "todo"} or "flash" in params:
        return None
    attrs = dict(params)
    attrs.pop("transition", None)
    expected = _STATES.get((domain, action))
    if action in {"increment", "decrement", "volume_up", "volume_down", "increase_speed", "decrease_speed"}:
        return _relative_check(domain, action, before, previous_attrs or {})
    if action == "media_play_pause":
        expected = {"playing": "paused", "paused": "playing"}.get(before)
        if expected is None:
            return None
    elif action == "toggle":
        if domain == "cover":
            expected = {"open": "closed", "closed": "open"}.get(before)
        else:
            expected = {"on": "off", "off": "on"}.get(before)
        if expected is None:
            return None
    elif action in ("turn_on", "turn_off"):
        expected = "on" if action == "turn_on" else "off"
        if "brightness_pct" in attrs:
            attrs["brightness"] = round(attrs.pop("brightness_pct") * 255 / 100)
        if attrs.get("brightness") == 0:
            expected = "off"
            del attrs["brightness"]
        if expected == "on" and domain == "climate":
            return lambda state, _: state in {"heat", "cool", "heat_cool", "auto", "dry", "fan_only"}
        if expected == "on" and domain == "media_player":
            return lambda state, _: state in {"on", "idle", "playing", "paused", "buffering"}
    elif action in ("select_option", "set_value", "set_datetime"):
        if not attrs:
            return None
        if "date" in attrs and "time" in attrs:
            target = f"{attrs['date']} {attrs['time']}"
        else:
            target = next(iter(attrs.values()))
        return lambda state, _: _matches(state, target)
    elif action in _ATTRIBUTE_ACTIONS:
        expected = attrs.pop("hvac_mode", None)
        if expected is None and not attrs:
            return None
    elif action in ("open_cover_tilt", "close_cover_tilt"):
        attrs["current_tilt_position"] = 100 if action == "open_cover_tilt" else 0
    elif expected is None:
        return None

    def check(state: str, reported: Mapping[str, Any]) -> bool:
        if expected is not None and state != expected:
            return False
        for key, value in attrs.items():
            name = _ATTRIBUTE_NAMES.get(key, key)
            # HA and device integrations can round percentage brightness differently.
            if not _matches(reported.get(name), value, 1 if key == "brightness" else 0):
                return False
        return True

    return check


class VerificationWindow:
    """Listen before dispatch, then bound the batch wait independently of target count."""

    def __init__(self):
        self.changed = asyncio.Event()
        self.unsubscribe = None

    def start(self, executor, ids):
        subscribe = getattr(executor, "subscribe_updates", None)
        if subscribe and ids:
            self.unsubscribe = subscribe(ids, self.changed.set)

    def close(self):
        if self.unsubscribe:
            self.unsubscribe()
            self.unsubscribe = None

    async def verify(self, checks, timeout=0.75):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while checks:
            # Read after subscribing and again on timeout, even if a device
            # reported synchronously inside its service call.
            self.changed.clear()
            expired = loop.time() >= deadline
            checks = [check for check in checks if not check()]
            if not checks or expired:
                return
            try:
                await asyncio.wait_for(self.changed.wait(), max(0, deadline - loop.time()))
            except TimeoutError:
                pass
