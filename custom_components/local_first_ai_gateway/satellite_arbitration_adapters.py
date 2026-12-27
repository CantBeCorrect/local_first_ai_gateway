"""Adapter interfaces and diagnostics/dry-run observers for HA-local satellite arbitration.

Pure Python importable without Home Assistant installed; any Home Assistant imports
are strictly lazy inside runtime helper methods.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from inspect import isawaitable
from typing import Any, Callable

from .const import (
    DEFAULT_ARBITRATION_AUDIO_TIE_EPSILON_DB,
    DEFAULT_ARBITRATION_AUDIO_WAIT_MS,
    DEFAULT_ARBITRATION_ENDPOINT_PRUNE_LOSERS,
    DEFAULT_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS,
    DEFAULT_ARBITRATION_ENDPOINT_WAIT_MS,
    DEFAULT_ARBITRATION_TIMING,
)
from .satellite_arbitration import (
    ArbitrationCandidate,
    ArbitrationConfig,
    OverlapGroupConfig,
    PresenceSignal,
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
    *, state_tracked: bool = False,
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
            run_id = event.runId
            if state_tracked:
                # The state listener owns phase timing and the opaque run ID.
                # Admission can precede the end of speech by several seconds.
                current = bridge.sessions.get(entity)
                if current is None or event.sessionId != current[0]:
                    return
                if event.phase in ("admitted", "observed"):
                    phase = current[1]
                elif phase != "rejected":
                    return  # already reported by the state listener
                run_id = None
            if phase not in _VALID_VOICE_PHASES:
                return
            mapped_outcome = _ARBITRATION_OUTCOME_MAP.get(
                event.arbitrationOutcome or "", "unknown"
            )
            bridge.report_run_event(
                entity,
                phase,
                run_id=run_id,
                quality=event.quality,
                profile=event.profile,
                arbitration_outcome=mapped_outcome,
                group_key=event.groupKey,
                reason=event.reason.replace(":", "_") if event.reason else None,
            )
        except Exception:
            return

    return _sink


class HaActiveSatelliteAdapter(SatelliteArbitrationAdapter):
    """Opt-in HA-local active pipeline cancellation adapter.

    Resolves the losing AssistSatelliteEntity via HA's assist_satellite EntityComponent,
    emits a duplicate_wake_up_detected PipelineEvent for compatible satellites,
    and requests cancellation of the active pipeline during STT.

    All internal HA accesses are runtime-probed and fail-safe; any missing hook or runtime
    cancellation failure invokes on_degraded(True, reason) to raise a native HA Repair warning.
    """

    name = "ha_active_satellite_gate"
    is_simulated = False

    def __init__(
        self,
        hass: Any,
        *,
        on_degraded: Callable[[bool, str], None] | None = None,
        is_tool_active: Callable[[str], bool] | None = None,
        max_records: int = 100,
    ) -> None:
        self._hass = hass
        self._on_degraded = on_degraded
        self._is_tool_active = is_tool_active
        self.actions: deque[dict[str, Any]] = deque(maxlen=max(1, max_records))
        self._capabilities: AdapterCapabilities | None = None
        self._refresh_capabilities()

    @property
    def capabilities(self) -> AdapterCapabilities:
        # The gateway may load before assist_satellite during HA startup.
        return self._refresh_capabilities()

    def _refresh_capabilities(self) -> AdapterCapabilities:
        supported = callable(getattr(self._get_component(), "get_entity", None))
        if self._capabilities and self._capabilities.supported_active_arbitration == supported:
            return self._capabilities
        self._capabilities = AdapterCapabilities(
            observed_only=not supported,
            supported_active_arbitration=supported,
            pre_intent_gate=supported,
            early_cancel=supported,
            silent_loser=supported,
            comparable_audio_metrics=supported,
            playback_metrics=True,
            native_intents_preserved=True,
            notes=(
                "Opt-in HA-local early pipeline cancellation via AssistSatelliteEntity._pipeline_task "
                "with duplicate_wake_up_detected event emission and Smart STT acoustic SNR arbitration."
                if supported
                else "assist_satellite EntityComponent unavailable; degraded to Layer 2 gateway fallback."
            ),
        )
        if not supported:
            self._notify_degraded(True, "assist_satellite_component_unavailable")
        else:
            self._notify_degraded(False, "")
        return self._capabilities

    def _notify_degraded(self, degraded: bool, reason: str) -> None:
        if self._on_degraded is None:
            return
        try:
            self._on_degraded(degraded, reason)
        except Exception:
            return

    def _get_component(self) -> Any:
        data = getattr(self._hass, "data", None)
        if not isinstance(data, dict):
            return None
        entity_components = data.get("entity_components")
        if isinstance(entity_components, dict):
            comp = entity_components.get("assist_satellite")
            if comp is not None:
                return comp
        return data.get("assist_satellite")

    @staticmethod
    def _emit_duplicate_wake_event(entity: Any) -> bool:
        on_event = getattr(entity, "on_pipeline_event", None)
        if not callable(on_event):
            return False
        try:
            from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType

            event = PipelineEvent(
                PipelineEventType.ERROR,
                {
                    "code": "duplicate_wake_up_detected",
                    "message": "Duplicate wake-up detected by satellite arbitration",
                },
            )
            on_event(event)
            return True
        except Exception:
            return False

    async def admit_run(self, candidate: ArbitrationCandidate, group_key: str) -> bool:
        self.actions.append(
            {
                "action": "admit",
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
        component = self._get_component()
        if component is None or not hasattr(component, "get_entity"):
            self._notify_degraded(True, "assist_satellite_component_unavailable")
            raise RuntimeError("assist_satellite_component_unavailable")

        entity_id = candidate.entity_id or candidate.satellite_key
        entity = component.get_entity(entity_id)
        if entity is None:
            self.actions.append(
                {
                    "action": "cancel_skipped_entity_missing",
                    "run_id": candidate.run_id,
                    "satellite_key": candidate.satellite_key,
                    "group_key": group_key,
                    "winner_run_id": winner_run_id,
                }
            )
            return

        # Never cancel a satellite that is already processing, responding, or executing tools.
        live_phase = getattr(entity, "state", None)
        if not isinstance(live_phase, str) and hasattr(self._hass, "states"):
            st_obj = self._hass.states.get(entity_id)
            live_phase = getattr(st_obj, "state", None) if st_obj is not None else None
        if live_phase in ("processing", "responding"):
            self.actions.append(
                {
                    "action": f"cancel_blocked_active_{live_phase}",
                    "run_id": candidate.run_id,
                    "satellite_key": candidate.satellite_key,
                    "group_key": group_key,
                    "winner_run_id": winner_run_id,
                }
            )
            return
        if callable(self._is_tool_active):
            try:
                if self._is_tool_active(entity_id):
                    self.actions.append(
                        {
                            "action": "cancel_blocked_tool_execution",
                            "run_id": candidate.run_id,
                            "satellite_key": candidate.satellite_key,
                            "group_key": group_key,
                            "winner_run_id": winner_run_id,
                        }
                    )
                    return
            except Exception:
                pass

        cancel_method = getattr(entity, "_cancel_running_pipeline", None)
        has_task_attr = hasattr(entity, "_pipeline_task")
        if not callable(cancel_method) and not has_task_attr:
            self._notify_degraded(True, f"pipeline_cancel_hook_missing:{entity_id}")
            raise RuntimeError("pipeline_cancel_hook_missing")

        task = getattr(entity, "_pipeline_task", None)
        if task is not None and task is asyncio.current_task():
            # Called from inside the losing satellite's own STT coroutine: emit the silent
            # duplicate_wake_up_detected event without awaiting self-cancellation (which would deadlock).
            event_emitted = self._emit_duplicate_wake_event(entity)
            self.actions.append(
                {
                    "action": "cancel",
                    "run_id": candidate.run_id,
                    "satellite_key": candidate.satellite_key,
                    "group_key": group_key,
                    "winner_run_id": winner_run_id,
                    "event_emitted": event_emitted,
                    "cancelled": True,
                    "self_task": True,
                }
            )
            return
        task_active = task is not None and (not callable(getattr(task, "done", None)) or not task.done())
        event_emitted = False
        cancelled = False

        try:
            if task_active or not has_task_attr:
                event_emitted = self._emit_duplicate_wake_event(entity)
                if callable(cancel_method):
                    # Core's async hook cancels and drains the pipeline. Calling
                    # it without awaiting leaves the losing satellite running.
                    result = cancel_method()
                    if isawaitable(result):
                        await result
                    cancelled = True
                elif callable(getattr(task, "cancel", None)):
                    task.cancel()
                    cancelled = True
        except Exception as exc:
            self._notify_degraded(True, f"pipeline_cancel_failed:{type(exc).__name__}")
            raise

        self._notify_degraded(False, "")
        self.actions.append(
            {
                "action": "cancel_active_pipeline" if cancelled else "cancel_noop_no_active_task",
                "run_id": candidate.run_id,
                "satellite_key": candidate.satellite_key,
                "group_key": group_key,
                "winner_run_id": winner_run_id,
                "duplicate_event_emitted": event_emitted,
            }
        )


def resolve_satellite_areas(hass: Any, entities: list[str]) -> dict[str, tuple[str | None, str | None]]:
    """Resolve (area_id, floor_id) for each assist_satellite entity using HA registries."""
    result: dict[str, tuple[str | None, str | None]] = {e: (None, None) for e in entities}
    try:
        from homeassistant.helpers import (
            area_registry as ar,
            device_registry as dr,
            entity_registry as er,
        )

        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)
        area_reg = ar.async_get(hass)
    except Exception:
        return result

    for entity_id in entities:
        area_id: str | None = None
        floor_id: str | None = None
        try:
            ent = ent_reg.async_get(entity_id)
            if ent is not None:
                area_id = getattr(ent, "area_id", None)
                if not area_id and getattr(ent, "device_id", None):
                    dev = dev_reg.async_get(ent.device_id)
                    if dev is not None:
                        area_id = getattr(dev, "area_id", None)
            if area_id:
                area = area_reg.async_get_area(area_id)
                if area is not None:
                    floor_id = getattr(area, "floor_id", None)
        except Exception:
            area_id, floor_id = None, None
        result[entity_id] = (area_id, floor_id)
    return result


_OCCUPANCY_DEVICE_CLASSES = frozenset({"motion", "occupancy", "presence"})
_UNSET_STATES = frozenset({"", "unknown", "unavailable", "none"})


def _parse_area_lookup(hass: Any) -> tuple[dict[str, tuple[str, str | None]], dict[str, str]]:
    """Return (by_area_id -> (area_id, floor_id), by_casefold_name -> area_id)."""
    by_id: dict[str, tuple[str, str | None]] = {}
    by_name: dict[str, str] = {}
    try:
        from homeassistant.helpers import area_registry as ar

        area_reg = ar.async_get(hass)
        for area in area_reg.async_list_areas():
            aid = getattr(area, "id", None)
            if not aid:
                continue
            fid = getattr(area, "floor_id", None)
            by_id[aid] = (aid, fid)
            by_name[aid.casefold()] = aid
            name = getattr(area, "name", None)
            if isinstance(name, str) and name.strip():
                by_name[name.strip().casefold()] = aid
    except Exception:
        pass
    return by_id, by_name


def _state_age_seconds(state: Any, now_utc: datetime) -> float | None:
    for attr in ("last_changed", "last_updated"):
        ts = getattr(state, attr, None)
        if isinstance(ts, datetime):
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            return max(0.0, (now_utc - ts).total_seconds())
    return None


def resolve_live_presence_signal(
    hass: Any,
    *,
    presence_mode: str,
    presence_entity_id: str | None,
    satellite_areas: dict[str, tuple[str | None, str | None]],
    now_monotonic: float,
    occupancy_entry_window_seconds: float = 15.0,
    presence_max_age_seconds: float = 120.0,
    now_utc: datetime | None = None,
) -> PresenceSignal | None:
    """Resolve live room presence, optionally overriding lagging Bermuda with instant room-entry occupancy."""
    if presence_mode == "off":
        return None
    utc_now = now_utc or datetime.now(timezone.utc)
    area_by_id, area_by_name = _parse_area_lookup(hass)
    tracked_areas = {aid for aid, _ in satellite_areas.values() if aid}

    # Step 1 (occupancy_then_presence): check instant HA Area motion/occupancy/presence binary_sensors
    # so walking into a room overrides Bermuda's 3-10s BLE smoothing lag.
    if presence_mode == "occupancy_then_presence" and tracked_areas:
        freshest_match: tuple[float, str, str | None] | None = None
        try:
            from homeassistant.helpers import device_registry as dr, entity_registry as er

            ent_reg = er.async_get(hass)
            dev_reg = dr.async_get(hass)
            states_all = hass.states.async_all("binary_sensor") if hasattr(hass.states, "async_all") else []
            for st in states_all:
                if getattr(st, "state", None) != "on":
                    continue
                attrs = getattr(st, "attributes", None) or {}
                dclass = str(attrs.get("device_class") or "").casefold()
                if dclass not in _OCCUPANCY_DEVICE_CLASSES:
                    continue
                age = _state_age_seconds(st, utc_now)
                if age is None or age > occupancy_entry_window_seconds:
                    continue
                ent = ent_reg.async_get(st.entity_id)
                if ent is None:
                    continue
                aid = getattr(ent, "area_id", None)
                if not aid and getattr(ent, "device_id", None):
                    dev = dev_reg.async_get(ent.device_id)
                    if dev is not None:
                        aid = getattr(dev, "area_id", None)
                if not aid or aid not in tracked_areas:
                    continue
                fid = area_by_id.get(aid, (aid, None))[1]
                if freshest_match is None or age < freshest_match[0]:
                    freshest_match = (age, aid, fid)
        except Exception:
            freshest_match = None

        if freshest_match is not None:
            age, aid, fid = freshest_match
            return PresenceSignal(
                area_id=aid,
                floor_id=fid,
                observed_monotonic=max(0.0, now_monotonic - age),
                source="ha_area_occupancy",
                is_resident=True,
                is_instant_occupancy=True,
            )

    # Step 2: live reading of configured presence entity (e.g. Bermuda area sensor or device_tracker)
    if not presence_entity_id:
        return None
    st = hass.states.get(presence_entity_id)
    if st is None:
        return None
    raw_state = str(getattr(st, "state", "") or "").strip()
    if raw_state.casefold() in _UNSET_STATES or raw_state.casefold() in ("not_home", "away"):
        return None
    # Prefer HA's last_reported (refreshed on every tracker report even while staying in the same room)
    # before falling back to last_updated / last_changed.
    ts = (
        getattr(st, "last_reported", None)
        or getattr(st, "last_updated", None)
        or getattr(st, "last_changed", None)
    )
    age = 0.0
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        age = max(0.0, (utc_now - ts).total_seconds())
        if age > presence_max_age_seconds:
            return None

    # Resolve area from entity state (sensor.bermuda_*_area) OR attributes (device_tracker.bermuda_* where state="home").
    attrs = getattr(st, "attributes", None) or {}
    area_candidates: list[str] = [raw_state]
    for attr_key in ("area_id", "area", "room"):
        attr_val = attrs.get(attr_key)
        if isinstance(attr_val, str) and attr_val.strip():
            cand = attr_val.strip()
            if cand.casefold() not in _UNSET_STATES and cand not in area_candidates:
                area_candidates.append(cand)

    aid: str | None = None
    for cand in area_candidates:
        aid = area_by_name.get(cand.casefold())
        if aid is not None:
            break
    if aid is None:
        # Allow matching against known satellite areas even in pure-Python mocks without area_registry.
        for cand in area_candidates:
            cand_cf = cand.casefold()
            for sat_aid, sat_fid in satellite_areas.values():
                if sat_aid and sat_aid.casefold() == cand_cf:
                    return PresenceSignal(
                        area_id=sat_aid,
                        floor_id=sat_fid,
                        observed_monotonic=max(0.0, now_monotonic - age),
                        source="ha_presence",
                        is_resident=True,
                        is_instant_occupancy=False,
                    )
        return None
    fid = area_by_id.get(aid, (aid, None))[1]
    return PresenceSignal(
        area_id=aid,
        floor_id=fid,
        observed_monotonic=max(0.0, now_monotonic - age),
        source="ha_presence",
        is_resident=True,
        is_instant_occupancy=False,
    )


class HaSatelliteArbitrationObserver:
    """HA state observer driving SatelliteArbitrationCoordinator for both dry-run and active modes.

    Uses lazy Home Assistant imports so this module stays pure-Python testable.
    Tracks listening -> processing -> responding -> idle across any number of configured satellites.
    """

    def __init__(
        self,
        hass: Any,
        entry: Any,
        coordinator: SatelliteArbitrationCoordinator,
        entities: list[str],
        *,
        clock: Callable[[], float] | None = None,
        presence_mode: str = "off",
        presence_entity_id: str | None = None,
        presence_max_age_seconds: float = 120.0,
        occupancy_entry_window_seconds: float = 15.0,
        satellite_areas: dict[str, tuple[str | None, str | None]] | None = None,
        presence_resolver: Callable[..., PresenceSignal | None] | None = None,
        session_for: Callable[[str], str | None] | None = None,
        voice_bridge: Any = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.entities = list(entities)
        self._clock = clock or coordinator._clock
        self._presence_mode = presence_mode
        self._presence_entity_id = presence_entity_id
        self._presence_max_age_seconds = float(presence_max_age_seconds)
        self._occupancy_entry_window_seconds = float(occupancy_entry_window_seconds)
        self._satellite_areas = dict(satellite_areas or {})
        self._presence_resolver = presence_resolver or resolve_live_presence_signal
        self._session_for = session_for
        self._voice_bridge = voice_bridge
        self._unsubscribe: Any = None
        self._seq_by_entity: dict[str, int] = {}
        self._active_run_by_entity: dict[str, str] = {}
        self._last_phase_by_entity: dict[str, str] = {}
        self._entity_locks: dict[str, asyncio.Lock] = {e: asyncio.Lock() for e in self.entities}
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
            previous = event.data.get("old_state")
            # Attribute updates while listening are still the same pipeline.
            if state is None or (previous is not None and previous.state == state.state):
                return
            session = self._session_for(state.entity_id) if self._session_for and state.state == "listening" else None
            self.hass.async_create_task(self._handle_state(state.entity_id, state.state, session))

        self._unsubscribe = async_track_state_change_event(self.hass, self.entities, _on_state_changed)
        self.entry.async_on_unload(self.close)

    async def _handle_state(self, entity_id: str, phase: str, session: str | None = None) -> None:
        if self._closed or entity_id not in self.entities:
            return
        lock = self._entity_locks.setdefault(entity_id, asyncio.Lock())
        async with lock:
            if self._closed:
                return
            now = self._clock()
            prev_phase = self._last_phase_by_entity.get(entity_id)
            self._last_phase_by_entity[entity_id] = phase
            if phase == "listening":
                prev_run = self._active_run_by_entity.pop(entity_id, None)
                if prev_run:
                    await self.coordinator.release_run(
                        prev_run,
                        reason="followup_listening" if prev_phase == "responding" else "superseded_by_new_listening",
                    )
                seq = self._seq_by_entity.get(entity_id, 0) + 1
                self._seq_by_entity[entity_id] = seq
                run_id = f"obs-{self.coordinator.generation}-{entity_id}-{seq}"
                self._active_run_by_entity[entity_id] = run_id
                presence_signal = self._presence_resolver(
                    self.hass,
                    presence_mode=self._presence_mode,
                    presence_entity_id=self._presence_entity_id,
                    satellite_areas=self._satellite_areas,
                    now_monotonic=now,
                    occupancy_entry_window_seconds=self._occupancy_entry_window_seconds,
                    presence_max_age_seconds=self._presence_max_age_seconds,
                )
                trigger_type = "followup" if prev_phase == "responding" else "wake_word"
                # Keep any sibling satellite that is genuinely still in HA 'listening' alive in arbitration
                # (e.g. continuous-conversation follow-up listening > 2.5 s) so both never answer in parallel.
                refresh_fn = getattr(self.coordinator, "refresh_active_listening", None)
                if callable(refresh_fn):
                    for other_eid, other_phase in list(self._last_phase_by_entity.items()):
                        if other_eid != entity_id and other_phase == "listening":
                            refresh_fn(other_eid)
                if self._voice_bridge is not None and hasattr(self._voice_bridge, "bind_arbitration_run"):
                    self._voice_bridge.bind_arbitration_run(entity_id, run_id)
                candidate = ArbitrationCandidate(
                    run_id=run_id,
                    satellite_key=entity_id,
                    session_id=session,
                    entity_id=entity_id,
                    monotonic_arrival=now,
                    sequence=seq,
                    trigger_type=trigger_type,
                    generation=self.coordinator.generation,
                    presence_signal=presence_signal,
                    observation_quality="measured",
                )
                decision = await self.coordinator.submit_and_wait(candidate)
                if (
                    self._voice_bridge is not None
                    and hasattr(self._voice_bridge, "async_register_arbitration_decision")
                    and hasattr(self.coordinator, "confirmed_wake_evidence_for")
                ):
                    evidence = self.coordinator.confirmed_wake_evidence_for(run_id)
                    if evidence is not None:
                        await self._voice_bridge.async_register_arbitration_decision(
                            entity_id,
                            wake_id=evidence["wake_id"],
                            decision=evidence["decision"],
                            arb_run_id=run_id,
                            winner_entity=evidence.get("winner_satellite_key"),
                            winner_run_id=evidence.get("winner_run_id"),
                        )
            elif phase == "processing":
                run_id = self._active_run_by_entity.get(entity_id)
                if run_id:
                    await self.coordinator.mark_processing(run_id)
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


# Backward-compatible alias for existing callers/tests.
HaDryRunStateObserver = HaSatelliteArbitrationObserver


def build_arbitration_config(
    entry_id: str,
    satellites: list[str],
    *,
    mode: str = "dry_run",
    collection_window_ms: int = 250,
    listening_overlap_window_seconds: float = 2.0,
    preferred_satellites: list[str] | tuple[str, ...] | set[str] = (),
    satellite_areas: dict[str, tuple[str | None, str | None]] | None = None,
    presence_stale_seconds: float = 120.0,
    audio_tie_epsilon: float = float(DEFAULT_ARBITRATION_AUDIO_TIE_EPSILON_DB),
    audio_metric_wait_ms: int = DEFAULT_ARBITRATION_AUDIO_WAIT_MS,
    timing_mode: str = DEFAULT_ARBITRATION_TIMING,
    endpoint_sibling_grace_ms: int = DEFAULT_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS,
    endpoint_wait_ms: int = DEFAULT_ARBITRATION_ENDPOINT_WAIT_MS,
    endpoint_prune_losers: bool = DEFAULT_ARBITRATION_ENDPOINT_PRUNE_LOSERS,
    group_key: str = "default",
) -> ArbitrationConfig:
    """Build an ArbitrationConfig for dry_run or opt-in active early-cancellation mode."""
    clamped_ms = max(0, min(500, int(collection_window_ms)))
    clamped_audio_wait_ms = max(0, min(5000, int(audio_metric_wait_ms)))
    eff_timing = timing_mode if timing_mode in ("mid_speech", "first_to_endpoint") else DEFAULT_ARBITRATION_TIMING
    clamped_ep_grace_ms = max(0, min(3000, int(endpoint_sibling_grace_ms)))
    clamped_ep_wait_ms = max(0, min(5000, int(endpoint_wait_ms)))
    sat_tuple = tuple(dict.fromkeys(s for s in satellites if s))
    preferred_set = set(preferred_satellites or ())
    areas = satellite_areas or {}
    sat_configs = {
        s: SatelliteConfig(
            satellite_key=s,
            entity_id=s,
            group_key=group_key,
            area_id=areas.get(s, (None, None))[0],
            floor_id=areas.get(s, (None, None))[1],
            priority=1 if s in preferred_set else 0,
        )
        for s in sat_tuple
    }
    groups = (
        {group_key: OverlapGroupConfig(group_key=group_key, satellites=sat_tuple, enabled=True)}
        if sat_tuple
        else {}
    )
    active = mode == "active"
    return ArbitrationConfig(
        enabled=active,
        dry_run=not active,
        collection_window_ms=clamped_ms,
        listening_overlap_window_seconds=max(0.0, float(listening_overlap_window_seconds)),
        presence_stale_seconds=max(0.0, float(presence_stale_seconds)),
        audio_tie_epsilon=max(0.0, float(audio_tie_epsilon)),
        audio_metric_wait_ms=clamped_audio_wait_ms,
        timing_mode=eff_timing,
        endpoint_sibling_grace_ms=clamped_ep_grace_ms,
        endpoint_wait_ms=clamped_ep_wait_ms,
        endpoint_prune_losers=bool(endpoint_prune_losers),
        groups=groups,
        satellites=sat_configs,
        entry_scope_id=entry_id,
    )


def build_dry_run_arbitration_config(
    entry_id: str,
    satellites: list[str],
    *,
    collection_window_ms: int = 200,
    group_key: str = "default",
) -> ArbitrationConfig:
    """Build an explicitly diagnostics-only dry-run ArbitrationConfig from HA options."""
    return build_arbitration_config(
        entry_id,
        satellites,
        mode="dry_run",
        collection_window_ms=collection_window_ms,
        group_key=group_key,
    )
