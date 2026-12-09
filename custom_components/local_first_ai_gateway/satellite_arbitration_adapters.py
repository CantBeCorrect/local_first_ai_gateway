"""Adapter interfaces and diagnostics/dry-run observers for HA-local satellite arbitration.

Pure Python importable without Home Assistant installed; any Home Assistant imports
are strictly lazy inside runtime helper methods.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from .satellite_arbitration import (
    ArbitrationCandidate,
    ArbitrationConfig,
    OverlapGroupConfig,
    SatelliteArbitrationCoordinator,
    SatelliteConfig,
    VoiceRunEvent,
    opaque_satellite_key,
)


@dataclass(frozen=True)
class AdapterCapabilities:
    """Explicit capability declaration per satellite integration adapter."""

    observed_only: bool
    supported_active_arbitration: bool
    pre_intent_gate: bool
    early_cancel: bool
    silent_loser: bool
    comparable_audio_metrics: bool
    playback_metrics: bool
    native_intents_preserved: bool
    notes: str = ""


class SatelliteArbitrationAdapter(ABC):
    """Contract for HA-native satellite admission & cancellation adapters.

    Implementations of admit_run and cancel_run must not re-enter the calling
    SatelliteArbitrationCoordinator synchronously on the same task.
    """

    name: str
    capabilities: AdapterCapabilities
    is_simulated: bool = False

    @abstractmethod
    async def admit_run(self, candidate: ArbitrationCandidate, group_key: str) -> bool:
        """Allow an admitted winner to proceed to native intent / LLM execution."""

    @abstractmethod
    async def cancel_run(
        self,
        candidate: ArbitrationCandidate,
        group_key: str,
        *,
        winner_run_id: str | None,
    ) -> None:
        """Cancel or suppress a losing run via supported native satellite API."""


class DryRunObserverAdapter(SatelliteArbitrationAdapter):
    """Opt-in diagnostics-only observer adapter.

    Does NOT cancel pipelines, does NOT block native intents, and NEVER claims
    active deduplication protection (supported_active_arbitration = False).
    """

    name = "dry_run_observer"
    is_simulated = False
    capabilities = AdapterCapabilities(
        observed_only=True,
        supported_active_arbitration=False,
        pre_intent_gate=False,
        early_cancel=False,
        silent_loser=False,
        comparable_audio_metrics=False,
        playback_metrics=False,
        native_intents_preserved=True,
        notes=(
            "Diagnostics-only observer: state changes cannot prevent native intents; "
            "active arbitration blocked pending verified HA Core pre-intent hook."
        ),
    )

    def __init__(self, max_records: int = 100) -> None:
        self.observations: deque[dict[str, Any]] = deque(maxlen=max(1, max_records))

    async def admit_run(self, candidate: ArbitrationCandidate, group_key: str) -> bool:
        self.observations.append(
            {
                "action": "observe_admit_noop",
                "run_id": candidate.run_id,
                "satellite_key": candidate.satellite_key,
                "group_key": group_key,
            }
        )
        return True

    async def cancel_run(
        self,
        candidate: ArbitrationCandidate,
        group_key: str,
        *,
        winner_run_id: str | None,
    ) -> None:
        self.observations.append(
            {
                "action": "observe_cancel_noop",
                "run_id": candidate.run_id,
                "satellite_key": candidate.satellite_key,
                "group_key": group_key,
                "winner_run_id": winner_run_id,
            }
        )


class SimulatedNativeGateAdapter(SatelliteArbitrationAdapter):
    """Fake pre-intent gate adapter for deterministic unit & simulation tests ONLY.

    Never treat tests using this adapter as real Home Assistant Core or hardware
    acceptance proof.
    """

    name = "simulated_native_gate"
    is_simulated = True

    def __init__(
        self,
        *,
        early_cancel: bool = True,
        silent_loser: bool = True,
        comparable_audio_metrics: bool = True,
        playback_metrics: bool = True,
        fail_on_admit: Exception | None = None,
        fail_on_cancel: Exception | None = None,
    ) -> None:
        self.capabilities = AdapterCapabilities(
            observed_only=False,
            supported_active_arbitration=True,
            pre_intent_gate=True,
            early_cancel=early_cancel,
            silent_loser=silent_loser,
            comparable_audio_metrics=comparable_audio_metrics,
            playback_metrics=playback_metrics,
            native_intents_preserved=True,
            notes="SIMULATED GATE FOR UNIT/SIMULATION TESTS ONLY; NOT REAL HA HARDWARE PROOF.",
        )
        self.admitted_runs: list[str] = []
        self.cancelled_runs: list[tuple[str, str | None]] = []
        self.fail_on_admit = fail_on_admit
        self.fail_on_cancel = fail_on_cancel

    async def admit_run(self, candidate: ArbitrationCandidate, group_key: str) -> bool:
        if self.fail_on_admit is not None:
            raise self.fail_on_admit
        self.admitted_runs.append(candidate.run_id)
        return True

    async def cancel_run(
        self,
        candidate: ArbitrationCandidate,
        group_key: str,
        *,
        winner_run_id: str | None,
    ) -> None:
        if self.fail_on_cancel is not None:
            raise self.fail_on_cancel
        self.cancelled_runs.append((candidate.run_id, winner_run_id))


def noop_voice_run_event_sink(event: VoiceRunEvent) -> None:
    """Default no-op VoiceRunEvent sink on baseline before Track B bridge integration."""
    return None


class CollectingVoiceRunEventSink:
    """Bounded in-memory VoiceRunEvent collector for diagnostics and unit tests."""

    def __init__(self, max_events: int = 200) -> None:
        self.events: deque[VoiceRunEvent] = deque(maxlen=max(1, max_events))

    def __call__(self, event: VoiceRunEvent) -> None:
        self.events.append(event)


_ARBITRATION_OUTCOME_MAP = {
    "admitted": "accepted",
    "admitted_uncertain": "accepted",
    "accepted": "accepted",
    "suppressed_duplicate": "rejected",
    "rejected_stale": "rejected",
    "rejected_fail_closed": "rejected",
    "rejected_rate_limited": "rejected",
    "rejected": "rejected",
    "expired": "expired",
    "observed_dry_run": "unsupported",
    "unsupported": "unsupported",
    "bypassed_excluded": "disabled",
    "bypassed_unconfigured": "disabled",
    "disabled": "disabled",
}

_VOICE_PHASE_MAP = {
    "released": "release",
    "suppressed": "rejected",
    "admitted": "processing",
}

_VALID_VOICE_PHASES = {
    "wake_detected",
    "listening",
    "processing",
    "responding",
    "idle",
    "idle_estimated",
    "release",
    "rejected",
    "expired",
    "cancelled",
    "error",
}


def make_voice_bridge_event_sink(
    bridge: Any,
    entry_id: str,
    satellites: list[str],
) -> Callable[[VoiceRunEvent], None]:
    """Bridge HA-local arbitration VoiceRunEvents into Track B's VoiceSessionBridge.

    Non-blocking and fail-safe: gateway errors never block or fail HA-local admission.
    """
    key_to_entity = {
        opaque_satellite_key(entry_id, entity): entity for entity in satellites
    }
    entity_set = set(satellites)

    def _sink(event: VoiceRunEvent) -> None:
        try:
            entity = key_to_entity.get(event.satelliteKey)
            if entity is None and event.satelliteKey in entity_set:
                entity = event.satelliteKey
            if entity is None:
                return
            phase = _VOICE_PHASE_MAP.get(event.phase, event.phase)
            if phase not in _VALID_VOICE_PHASES:
                return
            mapped_outcome = _ARBITRATION_OUTCOME_MAP.get(
                event.arbitrationOutcome or "", "unknown"
            )
            bridge.report_run_event(
                entity,
                phase,
                run_id=event.runId,
                quality=event.quality,
                profile=event.profile,
                arbitration_outcome=mapped_outcome,
                group_key=event.groupKey,
                reason=event.reason,
            )
        except Exception:
            return

    return _sink


class HaDryRunStateObserver:
    """Opt-in HA state observer that feeds DryRunObserverAdapter diagnostics only.

    Uses lazy Home Assistant imports so this module stays pure-Python testable.
    Does not modify voice_sessions.py or intercept active pipelines.
    """

    def __init__(
        self,
        hass: Any,
        entry: Any,
        coordinator: SatelliteArbitrationCoordinator,
        entities: list[str],
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.entities = list(entities)
        self._clock = clock or coordinator._clock
        self._unsubscribe: Any = None
        self._seq_by_entity: dict[str, int] = {}
        self._active_run_by_entity: dict[str, str] = {}
        self._closed = False

    def start(self) -> None:
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_track_state_change_event

        initial_states: dict[str, str] = {}
        for entity_id in self.entities:
            state = self.hass.states.get(entity_id)
            if state is not None:
                initial_states[entity_id] = state.state
        self.coordinator.register_startup_states(initial_states)

        @callback
        def _on_state_changed(event: Any) -> None:
            if self._closed:
                return
            state = event.data.get("new_state")
            if state is None:
                return
            self.hass.async_create_task(self._handle_state(state.entity_id, state.state))

        self._unsubscribe = async_track_state_change_event(self.hass, self.entities, _on_state_changed)
        self.entry.async_on_unload(self.close)

    async def _handle_state(self, entity_id: str, phase: str) -> None:
        if self._closed or entity_id not in self.entities:
            return
        now = self._clock()
        if phase == "listening":
            seq = self._seq_by_entity.get(entity_id, 0) + 1
            self._seq_by_entity[entity_id] = seq
            run_id = f"obs-{self.coordinator.generation}-{entity_id}-{seq}"
            self._active_run_by_entity[entity_id] = run_id
            candidate = ArbitrationCandidate(
                run_id=run_id,
                satellite_key=entity_id,
                entity_id=entity_id,
                monotonic_arrival=now,
                sequence=seq,
                trigger_type="wake_word",
                generation=self.coordinator.generation,
                observation_quality="measured",
            )
            await self.coordinator.submit_and_wait(candidate)
        elif phase == "responding":
            run_id = self._active_run_by_entity.get(entity_id)
            if run_id:
                await self.coordinator.mark_responding(run_id)
        elif phase == "idle":
            self.coordinator.observe_satellite_idle(entity_id)
            run_id = self._active_run_by_entity.pop(entity_id, None)
            if run_id:
                await self.coordinator.release_run(run_id, reason="observed_idle")

    def close(self) -> None:
        self._closed = True
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        self.hass.async_create_task(self.coordinator.unload())


def build_dry_run_arbitration_config(
    entry_id: str,
    satellites: list[str],
    *,
    collection_window_ms: int = 200,
    group_key: str = "default",
) -> ArbitrationConfig:
    """Build an explicitly diagnostics-only dry-run ArbitrationConfig from HA options."""
    clamped_ms = max(0, min(500, int(collection_window_ms)))
    sat_tuple = tuple(dict.fromkeys(s for s in satellites if s))
    sat_configs = {
        s: SatelliteConfig(satellite_key=s, entity_id=s, group_key=group_key)
        for s in sat_tuple
    }
    groups = (
        {group_key: OverlapGroupConfig(group_key=group_key, satellites=sat_tuple, enabled=True)}
        if sat_tuple
        else {}
    )
    return ArbitrationConfig(
        enabled=False,
        dry_run=True,
        collection_window_ms=clamped_ms,
        groups=groups,
        satellites=sat_configs,
        entry_scope_id=entry_id,
    )
