"""Non-verbal audio and visual progress cues for slow voice assistant turns."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Iterable
from functools import lru_cache
import io
import logging
import math
import struct
import wave
from typing import Any

from .const import (
    DEFAULT_VOICE_PROGRESS_CUE_SOUND,
    DEFAULT_VOICE_PROGRESS_CUE_THRESHOLD_MS,
    DOMAIN,
    VOICE_PROGRESS_CUE_SOUNDS,
)

_LOGGER = logging.getLogger(__name__)
EVENT_VOICE_PROGRESS_CUE = "local_first_ai_gateway_voice_progress_cue"
SOUND_URL_PREFIX = "/local_first_ai_gateway/sounds"
_SAMPLE_RATE = 16000


def _envelope(t: float, duration: float, attack: float = 0.012, decay: float = 6.0) -> float:
    if t < 0 or t >= duration:
        return 0.0
    env = 1.0 if attack <= 0 else min(1.0, t / attack)
    return env * math.exp(-decay * (t / duration))


def _render_pcm(duration_s: float, sample_fn: Callable[[float], float]) -> bytes:
    total = int(_SAMPLE_RATE * duration_s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(_SAMPLE_RATE)
        frames = bytearray(total * 2)
        for i in range(total):
            t = i / _SAMPLE_RATE
            val = max(-0.95, min(0.95, sample_fn(t)))
            struct.pack_into("<h", frames, i * 2, int(val * 32767))
        wav.writeframes(bytes(frames))
    return buf.getvalue()


@lru_cache(maxsize=16)
def synthesize_cue_wav(sound: str) -> bytes:
    """Synthesize a short, pleasant non-verbal WAV cue in memory (16 kHz mono PCM)."""
    if sound not in VOICE_PROGRESS_CUE_SOUNDS or sound == "none":
        raise ValueError(f"Unsupported cue sound: {sound}")

    if sound == "chime":
        def fn(t: float) -> float:
            s = 0.28 * _envelope(t, 0.22, 0.01, 4.5) * math.sin(2 * math.pi * 523.25 * t)
            if t >= 0.11:
                t2 = t - 0.11
                s += 0.26 * _envelope(t2, 0.23, 0.01, 4.8) * math.sin(2 * math.pi * 783.99 * t2)
            return s
        return _render_pcm(0.35, fn)

    if sound == "soft_pulse":
        def fn(t: float) -> float:
            env = math.sin(math.pi * t / 0.28) ** 1.5
            return 0.26 * env * (
                0.75 * math.sin(2 * math.pi * 440.0 * t)
                + 0.25 * math.sin(2 * math.pi * 880.0 * t)
            )
        return _render_pcm(0.28, fn)

    if sound == "marimba":
        def fn(t: float) -> float:
            s = 0.30 * _envelope(t, 0.14, 0.004, 7.5) * math.sin(2 * math.pi * 659.25 * t)
            if t >= 0.10:
                t2 = t - 0.10
                s += 0.28 * _envelope(t2, 0.15, 0.004, 7.5) * math.sin(2 * math.pi * 880.0 * t2)
            return s
        return _render_pcm(0.26, fn)

    if sound == "sonar":
        def fn(t: float) -> float:
            return 0.28 * _envelope(t, 0.36, 0.008, 5.5) * (
                0.85 * math.sin(2 * math.pi * 698.46 * t)
                + 0.15 * math.sin(2 * math.pi * 1396.91 * t)
            )
        return _render_pcm(0.36, fn)

    # tick
    def fn(t: float) -> float:
        s = 0.24 * _envelope(t, 0.045, 0.002, 10.0) * math.sin(2 * math.pi * 1200.0 * t)
        if t >= 0.075:
            t2 = t - 0.075
            s += 0.22 * _envelope(t2, 0.045, 0.002, 10.0) * math.sin(2 * math.pi * 1600.0 * t2)
        return s
    return _render_pcm(0.14, fn)


def register_progress_cue_sounds(hass: Any) -> None:
    """Register the HTTP endpoint serving synthesized progress cue WAVs."""
    marker = f"{DOMAIN}_progress_cue_sounds_registered"
    if hass.data.get(marker):
        return
    try:
        from aiohttp import web
        from homeassistant.components.http import HomeAssistantView
    except ImportError:
        return

    class ProgressCueSoundView(HomeAssistantView):
        url = SOUND_URL_PREFIX + "/{sound}.wav"
        name = "api:local_first_ai_gateway:progress_cue_sound"
        requires_auth = False

        async def get(self, request: Any, sound: str) -> Any:
            if sound not in VOICE_PROGRESS_CUE_SOUNDS or sound == "none":
                return web.Response(status=404)
            data = synthesize_cue_wav(sound)
            return web.Response(
                body=data,
                content_type="audio/wav",
                headers={"Cache-Control": "public, max-age=86400"},
            )

    hass.http.register_view(ProgressCueSoundView())
    hass.data[marker] = True


def _resolve_sibling_media_player(hass: Any, satellite_id: str) -> str | None:
    """Find an enabled media_player entity sharing the satellite's device."""
    try:
        from homeassistant.helpers import entity_registry as er
        registry = er.async_get(hass)
    except Exception:  # noqa: BLE001
        return None
    sat_entry = registry.async_get(satellite_id)
    if sat_entry is None or not sat_entry.device_id:
        return None
    for entry in er.async_entries_for_device(registry, sat_entry.device_id):
        if entry.entity_id.startswith("media_player.") and entry.disabled_by is None:
            return entry.entity_id
    return None


def _build_sound_url(hass: Any, sound: str) -> str:
    rel = f"{SOUND_URL_PREFIX}/{sound}.wav"
    try:
        from homeassistant.helpers.network import get_url
        base = get_url(hass, allow_internal=True)
        return f"{base.rstrip('/')}{rel}"
    except Exception:  # noqa: BLE001
        return rel


async def _default_play_audio(hass: Any, satellite_id: str, sound: str) -> bool:
    if sound == "none" or sound not in VOICE_PROGRESS_CUE_SOUNDS:
        return False
    media_player = _resolve_sibling_media_player(hass, satellite_id)
    if not media_player:
        return False
    services = getattr(hass, "services", None)
    if services is None or not services.has_service("media_player", "play_media"):
        return False
    try:
        await services.async_call(
            "media_player",
            "play_media",
            {
                "entity_id": media_player,
                "media_content_id": _build_sound_url(hass, sound),
                "media_content_type": "music",
                "announce": True,
            },
            blocking=False,
        )
        return True
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("Progress cue playback failed on %s: %s", media_player, err)
        return False


class VoiceProgressCueManager:
    """Emit delayed visual and non-verbal audio cues when a satellite stays in processing."""

    def __init__(
        self,
        hass: Any,
        *,
        threshold_ms: int = DEFAULT_VOICE_PROGRESS_CUE_THRESHOLD_MS,
        sound: str = DEFAULT_VOICE_PROGRESS_CUE_SOUND,
        satellites: Iterable[str] | None = None,
        play_audio: Callable[[Any, str, str], Any] | None = None,
    ) -> None:
        self.hass = hass
        self.threshold_ms = max(0, int(threshold_ms))
        self.sound = sound if sound in VOICE_PROGRESS_CUE_SOUNDS else DEFAULT_VOICE_PROGRESS_CUE_SOUND
        self.satellites: set[str] | None = (
            {s for s in satellites if s.startswith("assist_satellite.")} if satellites else None
        )
        self._play_audio = play_audio or _default_play_audio
        self._timers: dict[str, asyncio.Task[Any]] = {}
        self.active_satellites: set[str] = set()
        self._listeners: list[Callable[[], None]] = []
        self._unsubscribe: Callable[[], None] | None = None
        self._closed = False
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=64)
        self._suppressed_count: int = 0

    def diagnostics_snapshot(self) -> dict[str, Any]:
        return {
            "threshold_ms": self.threshold_ms,
            "sound": self.sound,
            "active_count": len(self.active_satellites),
            "suppressed_count": self._suppressed_count,
            "recent_events": list(self._recent_events),
        }

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Progress cue listener failed", exc_info=True)

    def _tracks(self, entity_id: str) -> bool:
        if not entity_id.startswith("assist_satellite."):
            return False
        return self.satellites is None or entity_id in self.satellites

    def reconfigure(
        self,
        *,
        threshold_ms: int,
        sound: str,
        satellites: Iterable[str] | None = None,
    ) -> None:
        self.threshold_ms = max(0, int(threshold_ms))
        self.sound = sound if sound in VOICE_PROGRESS_CUE_SOUNDS else DEFAULT_VOICE_PROGRESS_CUE_SOUND
        self.satellites = (
            {s for s in satellites if s.startswith("assist_satellite.")} if satellites else None
        )
        if self.threshold_ms <= 0:
            self._cancel_all()
        self._notify()

    def start(self) -> None:
        from homeassistant.const import EVENT_STATE_CHANGED
        from homeassistant.core import callback

        @callback
        def _on_state_change(event: Any) -> None:
            if self._closed:
                return
            entity_id = event.data.get("entity_id")
            if not isinstance(entity_id, str):
                return
            new_state = event.data.get("new_state")
            old_state = event.data.get("old_state")
            # If any TTS entity begins generating/streaming while a satellite is waiting in
            # processing, suppress pending progress-cue audio immediately so an announce=True
            # chime never collides with or preempts the satellite's real TTS response.
            if entity_id.startswith("tts."):
                new_val = new_state.state if new_state is not None else ""
                old_val = old_state.state if old_state is not None else ""
                if new_val and new_val not in ("unavailable", "unknown") and new_val != old_val:
                    self.observe_tts_started()
                return
            if not self._tracks(entity_id):
                return
            phase = new_state.state if new_state is not None else "unavailable"
            self.observe_state(entity_id, phase)

        self._unsubscribe = self.hass.bus.async_listen(EVENT_STATE_CHANGED, _on_state_change)

    def observe_tts_started(self) -> None:
        """Cancel pending progress cue timers once TTS streaming begins."""
        if self._closed or not self._timers:
            return
        pending = list(self._timers.items())
        self._timers.clear()
        for sat_id, task in pending:
            if not task.done():
                task.cancel()
            self._suppressed_count += 1
            self._recent_events.append({"state": "suppressed_tts_started", "satellite_id": sat_id})

    def observe_state(self, satellite_id: str, phase: str) -> None:
        if self._closed or not self._tracks(satellite_id):
            return
        if phase == "processing":
            if self.threshold_ms <= 0:
                return
            if satellite_id in self._timers or satellite_id in self.active_satellites:
                return
            task = asyncio.create_task(self._fire_after_delay(satellite_id, self.threshold_ms))
            self._timers[satellite_id] = task
            return

        # Any transition out of processing cancels pending timers and clears active cue.
        timer = self._timers.pop(satellite_id, None)
        if timer is not None and not timer.done():
            timer.cancel()
        if satellite_id in self.active_satellites:
            self.active_satellites.discard(satellite_id)
            self._fire_event("stopped", satellite_id)
            self._notify()

    async def _fire_after_delay(self, satellite_id: str, delay_ms: int) -> None:
        try:
            await asyncio.sleep(delay_ms / 1000.0)
        except asyncio.CancelledError:
            return
        finally:
            if self._timers.get(satellite_id) is asyncio.current_task():
                self._timers.pop(satellite_id, None)
        if self._closed or self.threshold_ms <= 0:
            return
        # Re-check live state immediately before firing audio cue so we never interrupt responding/idle.
        states = getattr(self.hass, "states", None)
        if states is not None and hasattr(states, "get"):
            live = states.get(satellite_id)
            if live is not None and getattr(live, "state", None) != "processing":
                self._suppressed_count += 1
                self._recent_events.append({"state": "suppressed_phase_changed", "phase": getattr(live, "state", None)})
                return
        self.active_satellites.add(satellite_id)
        self._recent_events.append({"state": "started", "sound": self.sound})
        self._fire_event("started", satellite_id)
        self._notify()
        if self.sound != "none":
            await self._play_audio(self.hass, satellite_id, self.sound)

    def _fire_event(self, state: str, satellite_id: str) -> None:
        bus = getattr(self.hass, "bus", None)
        if bus is not None and hasattr(bus, "async_fire"):
            bus.async_fire(
                EVENT_VOICE_PROGRESS_CUE,
                {
                    "state": state,
                    "satellite_id": satellite_id,
                    "sound": self.sound,
                    "threshold_ms": self.threshold_ms,
                },
            )

    def _cancel_all(self) -> None:
        for task in self._timers.values():
            if not task.done():
                task.cancel()
        self._timers.clear()
        if self.active_satellites:
            active = list(self.active_satellites)
            self.active_satellites.clear()
            for sat in active:
                self._fire_event("stopped", sat)

    def close(self) -> None:
        self._closed = True
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._cancel_all()
        self._notify()
