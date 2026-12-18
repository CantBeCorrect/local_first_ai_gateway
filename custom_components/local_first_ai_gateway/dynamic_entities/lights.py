"""Run timed light actions on the Home Assistant event loop."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
import logging
from typing import Any
from weakref import WeakValueDictionary

from .actions import LIGHT_BRIGHTNESS, LIGHT_COLORS, LIGHT_TIMING, ActionExecutor, ActionInvocationOutcome

_LOGGER = logging.getLogger(__name__)
_COLOR_MODES = {"hs", "xy", "rgb", "rgbw", "rgbww"}
_ALL_CHANNELS = frozenset({"brightness", "color"})


@dataclass(eq=False, slots=True)
class _LightProgram:
    operation: str | None = None
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    channels: frozenset[str] = frozenset()

    async def wait(self, seconds: float) -> bool:
        """Return whether the delay elapsed before the command was replaced."""
        try:
            await asyncio.wait_for(self.cancelled.wait(), max(0, seconds))
        except TimeoutError:
            return not self.cancelled.is_set()
        return False


class LightPrograms:
    """Run independent light schedules and arbitrate simultaneous writes."""

    def __init__(
        self,
        executor: ActionExecutor,
        get_state: Callable[[str], Any],
        color_to_rgb: Callable[[str, Any], tuple[int, int, int]],
        create_task: Callable[[Coroutine, str], asyncio.Task],
    ) -> None:
        self._executor = executor
        self._get_state = get_state
        self._color_to_rgb = color_to_rgb
        self._create_task = create_task
        self._programs: dict[str, set[_LightProgram]] = {}
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._closed = False

    def close(self) -> None:
        self._closed = True
        for entity_id in self._programs:
            self._cancel(entity_id)
        self._programs.clear()

    def cancel_operation(self, operation: str) -> int:
        """Stop only the channels still owned by this v2 operation."""
        count = 0
        for programs in self._programs.values():
            for program in programs:
                if program.operation == operation and not program.cancelled.is_set():
                    program.cancelled.set()
                    count += 1
        return count

    def _cancel(
        self, entity_id: str, *, except_program: _LightProgram | None = None, channels: frozenset[str] | None = None
    ) -> bool:
        """Cancel all jobs or just those actively writing the requested channels."""
        cancelled = False
        for program in self._programs.get(entity_id, ()):
            if program is except_program or program.cancelled.is_set():
                continue
            if channels is None or channels & program.channels:
                program.cancelled.set()
                cancelled = True
        return cancelled

    @staticmethod
    def _channels(action: str, params: dict[str, Any]) -> frozenset[str]:
        if action in {"turn_off", "toggle"} or params.get("brightness", params.get("brightness_pct")) == 0:
            return _ALL_CHANNELS
        channels = set()
        if params.keys() & LIGHT_BRIGHTNESS:
            channels.add("brightness")
        if action == "rainbow" or params.keys() & LIGHT_COLORS or "effect" in params:
            channels.add("color")
        return frozenset(channels) if channels else _ALL_CHANNELS

    async def execute(
        self,
        entity_id: str,
        action: str,
        params: dict[str, Any],
        *,
        user_id: str | None,
        authorize: Callable[[], Awaitable[bool]],
        operation: str | None = None,
        finished: Callable[[bool, bool], Awaitable[None]] | None = None,
    ) -> ActionInvocationOutcome:
        if self._closed:
            return ActionInvocationOutcome(False, False, error="light_controls_unavailable")

        delay = params.get("delay_seconds", 0)
        duration = params.get("transition", 0)
        hold = params.get("off_after_seconds", 0)
        period = params.get("cycle_seconds", 0)
        service_params = {key: value for key, value in params.items() if key not in LIGHT_TIMING}
        timed = bool(delay or duration or hold or period)
        relative = "relative_brightness_pct" in service_params
        loop = asyncio.get_running_loop()
        due_at = loop.time() + delay

        if (timed or relative or action == "stop_light_effect" or entity_id in self._programs) and not await authorize():
            return ActionInvocationOutcome(False, False, error="not_found_or_unauthorized")
        if self._closed:
            return ActionInvocationOutcome(False, False, error="light_controls_unavailable")

        if timed or relative:
            state = self._get_state(entity_id)
            if state is None or state.state in ("unknown", "unavailable"):
                return ActionInvocationOutcome(False, False, error="target_unavailable")
            modes = set(state.attributes.get("supported_color_modes") or ())
            color_keys = service_params.keys() & LIGHT_COLORS
            if (period or color_keys - {"color_temp_kelvin"}) and modes and not modes & _COLOR_MODES:
                return ActionInvocationOutcome(False, False, error="light_color_unsupported")
            if "color_temp_kelvin" in color_keys and modes and not modes & (_COLOR_MODES | {"color_temp"}):
                return ActionInvocationOutcome(False, False, error="light_color_temperature_unsupported")
            needs_dimming = bool(duration or service_params.keys() & LIGHT_BRIGHTNESS)
            if needs_dimming and modes == {"onoff"}:
                return ActionInvocationOutcome(False, False, error="light_dimming_unsupported")
            if "color_name" in service_params:
                try:
                    self._color_to_rgb("color_name", service_params["color_name"])
                except ValueError:
                    return ActionInvocationOutcome(False, False, error="invalid_value:color_name")

        program = _LightProgram(operation=operation)
        lock = self._locks.setdefault(entity_id, asyncio.Lock())

        def _begin() -> tuple[Any, dict[str, Any]] | ActionInvocationOutcome:
            if self._closed or program.cancelled.is_set():
                return ActionInvocationOutcome(False, False, error="light_controls_unavailable")
            if action == "stop_light_effect":
                if self._cancel(entity_id, except_program=program):
                    return ActionInvocationOutcome(True, False, status="cancelled")
                return ActionInvocationOutcome(False, False, error="no_active_light_program")
            state = self._get_state(entity_id)
            if state is None or state.state in ("unknown", "unavailable"):
                return ActionInvocationOutcome(False, False, error="target_unavailable")
            data = dict(service_params)
            if relative:
                brightness = state.attributes.get("brightness") if state.state == "on" else 0
                if brightness is None:
                    return ActionInvocationOutcome(False, False, error="light_brightness_unknown")
                adjustment = data.pop("relative_brightness_pct")
                data["brightness"] = max(0, min(255, round(brightness * (1 + adjustment / 100))))
            program.channels = self._channels(action, data)
            self._cancel(entity_id, except_program=program, channels=program.channels)
            return state, data

        prepared = None
        if not delay:
            async with lock:
                prepared = _begin()
                if isinstance(prepared, ActionInvocationOutcome):
                    return prepared
                if not timed:
                    _, data = prepared
                    if "transition" in params or "delay_seconds" in params:
                        data["transition"] = 0
                    return await self._executor.execute(entity_id, "light", action, data, user_id=user_id)

        programs = self._programs.setdefault(entity_id, set())
        programs.add(program)

        verified = False

        async def _write(service: str, data: dict[str, Any]) -> bool:
            nonlocal verified
            async with lock:
                if program.cancelled.is_set():
                    return False
                if not await authorize():
                    _LOGGER.warning("Timed light.%s for %s skipped because live authorization failed", service, entity_id)
                    return False
                if program.cancelled.is_set():
                    return False
                if service == "turn_off":
                    self._cancel(entity_id, except_program=program, channels=_ALL_CHANNELS)
                outcome = await self._executor.execute(entity_id, "light", service, data, user_id=user_id)
                verified = outcome.state_verified
                return outcome.service_accepted

        async def _run() -> None:
            accepted = False
            try:
                ready = prepared
                if ready is None:
                    if not await program.wait(due_at - loop.time()):
                        return
                    async with lock:
                        if program.cancelled.is_set():
                            return
                        if not await authorize():
                            _LOGGER.warning("Delayed light.%s for %s skipped because live authorization failed", action, entity_id)
                            return
                        ready = _begin()
                if isinstance(ready, ActionInvocationOutcome):
                    if ready.error == "light_brightness_unknown":
                        _LOGGER.warning("Timed relative light change requires a reported brightness")
                    return
                state, data = ready
                if period:
                    await self._rainbow(program, _write, data, period)
                    return
                if duration:
                    accepted = await self._fade(program, _write, state, action, data, duration)
                else:
                    accepted = await _write(action, {**data, "transition": 0})
                if accepted and hold:
                    program.channels = frozenset()
                    if await program.wait(hold):
                        await _write("turn_off", {"transition": 0})
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Timed light action ended after a service error (%s)", type(err).__name__)
            finally:
                programs.discard(program)
                if not programs and self._programs.get(entity_id) is programs:
                    self._programs.pop(entity_id)
                if finished:
                    await finished(accepted and verified, program.cancelled.is_set())

        self._create_task(_run(), "Gateway timed light action")
        return ActionInvocationOutcome(True, False, status="scheduled" if delay else "running")

    async def _fade(
        self,
        program: _LightProgram,
        write: Callable[[str, dict[str, Any]], Awaitable[bool]],
        state: Any,
        action: str,
        params: dict[str, Any],
        duration: float,
    ) -> bool:
        attrs = state.attributes
        on = state.state == "on"
        start_level = (attrs.get("brightness") or 255) if on else 0
        target_level = params.get("brightness", start_level if on else (attrs.get("brightness") or 255))
        if "brightness_pct" in params:
            target_level = round(params["brightness_pct"] * 255 / 100)
        fade_off = action == "turn_off" or target_level == 0
        if fade_off and not on:
            return await write("turn_off", {"transition": 0})
        if fade_off:
            target_level = 0

        color_key = next(iter(params.keys() & LIGHT_COLORS), None)
        if color_key == "color_temp_kelvin" and attrs.get("color_temp_kelvin"):
            color_field = color_key
            start_color = (attrs[color_key],)
            target_color = (params[color_key],)
        elif color_key and on and (set(attrs.get("supported_color_modes") or ()) & _COLOR_MODES):
            color_field = "rgb_color"
            start_color = attrs.get("rgb_color")
            if start_color is None and attrs.get("color_temp_kelvin"):
                start_color = self._color_to_rgb("color_temp_kelvin", attrs["color_temp_kelvin"])
            target_color = self._color_to_rgb(color_key, params[color_key])
            if start_color is None:
                color_field = None
        else:
            color_field = None

        loop = asyncio.get_running_loop()
        started = loop.time()
        interval = min(5, max(0.2, duration / 100))
        if not on:
            starting_params = {key: value for key, value in params.items() if key not in LIGHT_BRIGHTNESS}
            if not await write("turn_on", {**starting_params, "transition": 0, "brightness": 1}):
                return False
            params = {**starting_params, "brightness": target_level}
        while await program.wait(min(interval, duration - (loop.time() - started))):
            elapsed = loop.time() - started
            if elapsed >= duration:
                if fade_off:
                    return await write("turn_off", {"transition": 0})
                return await write("turn_on", {**params, "transition": 0})
            fraction = elapsed / duration
            data: dict[str, Any] = {"transition": 0}
            if start_level != target_level:
                data["brightness"] = max(1, round(start_level + (target_level - start_level) * fraction))
            if color_field:
                color = [round(start + (end - start) * fraction) for start, end in zip(start_color, target_color)]
                data[color_field] = color[0] if color_field == "color_temp_kelvin" else color
            if len(data) > 1 and not await write("turn_on", data):
                return False
        return False

    async def _rainbow(
        self,
        program: _LightProgram,
        write: Callable[[str, dict[str, Any]], Awaitable[bool]],
        params: dict[str, Any],
        period: float,
    ) -> None:
        if not await write("turn_on", {**params, "hs_color": [0, 100], "transition": 0}):
            return
        program.channels = frozenset({"color"})
        loop = asyncio.get_running_loop()
        started = loop.time()
        interval = min(5, max(0.2, period / 120))
        while await program.wait(interval):
            hue = 360 * (((loop.time() - started) % period) / period)
            if not await write("turn_on", {"hs_color": [hue, 100], "transition": 0}):
                return
