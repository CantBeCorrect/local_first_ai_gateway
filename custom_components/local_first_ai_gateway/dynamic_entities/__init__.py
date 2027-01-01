"""Lifecycle coordinator for opt-in HA-local dynamic entity discovery APIs."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .actions import ActionController, ActionReplayGuard
from .ha_adapter import (
    HA_AVAILABLE,
    ConversationIdleResetManager,
    DynamicHomeControlAPI,
    HaActionExecutor,
    HaHistoryProvider,
    HaStateReader,
    HaToolRouteChecker,
    detect_ha_capabilities,
    light_color_to_rgb,
    load_entity_records_from_hass,
)
from .history import BoundedHistoryService
from .index import EntityMetadataIndex
from .lights import LightPrograms
from .metrics import MetricsRecorder
from .schedules import ScheduledActions
from .scope import (
    PUBLIC_API_ID,
    PUBLIC_API_NAME,
    CapabilityState,
    ConversationTaintTracker,
    DynamicEntitiesConfig,
    ScopeKind,
    ScopePolicy,
)
from .tools import DynamicToolSuite

DATA_DYNAMIC_RUNTIME = "local_first_ai_gateway_dynamic_runtime"


class DynamicEntityRuntime:
    """Singleton per HA instance owning API registration, index lifecycle, and cleanup."""

    def __init__(self, hass: Any, config: DynamicEntitiesConfig, api: Any = None, learned_sentences: Any = None) -> None:
        self.hass = hass
        self.config = config
        self.api = api
        self.learned_sentences = learned_sentences
        self._route_checker = HaToolRouteChecker(api) if api is not None else None
        self.owner_entry_ids: set[str] = set()
        self.entries = {}
        self.entry_id = None
        self.v2 = None
        self.metrics = MetricsRecorder()
        self.policy = ScopePolicy(config)
        self.replay_guard = ActionReplayGuard()
        self.taint_tracker = ConversationTaintTracker()
        self.idle_reset = ConversationIdleResetManager(hass, taint_tracker=self.taint_tracker)
        self.index = EntityMetadataIndex(
            lambda: load_entity_records_from_hass(hass) if HA_AVAILABLE else ()
        )
        self._unregisters: list[Callable[[], None]] = []
        self._listeners: list[Callable[[], None]] = []
        self._public_suite: DynamicToolSuite | None = None
        self._light_programs: LightPrograms | None = None
        self._scheduled_actions: ScheduledActions | None = None
        self.public_state: CapabilityState = CapabilityState.DISABLED
        self.private_state: CapabilityState = CapabilityState.DISABLED
        self.private_blocker_reason: str | None = None

    @classmethod
    async def async_attach(
        cls,
        hass: Any,
        entry_id: str,
        config: DynamicEntitiesConfig,
        *,
        api: Any = None,
        learned_sentences: Any = None,
    ) -> "DynamicEntityRuntime":
        """Attach or reconfigure the singleton runtime safely across multiple config entries."""
        runtime: DynamicEntityRuntime | None = hass.data.get(DATA_DYNAMIC_RUNTIME)
        if runtime is None:
            runtime = cls(hass, config, api=api, learned_sentences=learned_sentences)
            hass.data[DATA_DYNAMIC_RUNTIME] = runtime
        elif learned_sentences is not None and (runtime.entry_id is None or runtime.entry_id == entry_id):
            runtime.learned_sentences = learned_sentences
        runtime.owner_entry_ids.add(entry_id)
        runtime.entries[entry_id] = (config, api)
        if runtime.entry_id is None or not runtime.config.v2:
            runtime.entry_id = entry_id
            if learned_sentences is not None:
                runtime.learned_sentences = learned_sentences
            await runtime.async_reconfigure(config, api=api, entry_id=entry_id)
        return runtime

    async def async_detach(self, entry_id: str) -> None:
        """Detach config entry ownership and unregister all APIs when the last owner unloads."""
        self.owner_entry_ids.discard(entry_id)
        self.entries.pop(entry_id, None)
        if entry_id == self.entry_id and self.v2:
            await self.v2.close()
            self.v2 = None
            self._close_light_programs()
        if self.entries and entry_id == self.entry_id:
            self.entry_id = next(iter(self.entries))
            config, api = self.entries[self.entry_id]
            await self.async_reconfigure(config, api=api, entry_id=self.entry_id)
        if not self.owner_entry_ids:
            self.shutdown()
            if isinstance(self.hass.data, dict):
                self.hass.data.pop(DATA_DYNAMIC_RUNTIME, None)

    async def async_reconfigure(self, config: DynamicEntitiesConfig, *, api: Any = None, entry_id=None) -> None:
        if entry_id:
            self.entries[entry_id] = (config, api)
            if self.entry_id != entry_id:
                return
        if self.v2:
            await self.v2.close(disable=not (config.v2 and config.enabled and config.config_valid))
            self.v2 = None
        if config.v2 != self.config.v2:
            self._close_light_programs()
        self.config = config
        self.policy = ScopePolicy(config)
        if api is not None:
            self.api = api
            self._route_checker = HaToolRouteChecker(api)
        await self.async_sync_registration()

    async def async_sync_registration(self) -> None:
        """Register or unregister the unified HA LLM API with dynamic tainting."""
        self._unregister_apis()
        self._detach_listeners()

        if not self.config.enabled:
            self._close_light_programs()
            self.public_state = CapabilityState.DISABLED
            self.private_state = CapabilityState.DISABLED
            self.private_blocker_reason = None
            return

        if not self.config.config_valid:
            self._close_light_programs()
            self.public_state = CapabilityState.BLOCKED
            self.private_state = CapabilityState.BLOCKED
            self.private_blocker_reason = self.config.validation_error
            return

        detect_ha_capabilities()
        if not HA_AVAILABLE:
            self._close_light_programs()
            self.public_state = CapabilityState.BLOCKED
            self.private_state = CapabilityState.PRIVATE_UNVERIFIED
            self.private_blocker_reason = "home_assistant_runtime_unavailable"
            return

        from homeassistant.helpers import intent, llm
        from .light_intent import GatewayLightIntent

        snap = await self.index.async_rebuild_now()
        self.metrics.record_index_build(snap.build_ms, len(snap.sorted_records))

        state_reader = HaStateReader(self.hass)
        executor = HaActionExecutor(self.hass)
        # Preserve running light programs and delayed/auto-off schedules across non-destructive reconfigures.
        if self._light_programs is None:
            self._light_programs = LightPrograms(
                executor, self.hass.states.get, light_color_to_rgb, self.hass.async_create_background_task
            )
        if self._scheduled_actions is None:
            self._scheduled_actions = ScheduledActions(executor, self.hass.async_create_background_task)
        action_ctrl = ActionController(executor, self.replay_guard, self._light_programs, self._scheduled_actions)
        history_svc = BoundedHistoryService(
            HaHistoryProvider(self.hass), self.config, timezone_name=self.hass.config.time_zone
        )
        hist_enabled = self.config.history_enabled_public or self.config.history_enabled_private

        self._public_suite = DynamicToolSuite(
            scope=ScopeKind.PUBLIC,
            policy=self.policy,
            index=self.index,
            state_reader=state_reader,
            action_controller=action_ctrl,
            history_service=history_svc if hist_enabled else None,
            metrics=self.metrics,
            route_checker=self._route_checker,
            taint_tracker=self.taint_tracker,
        )
        self._public_suite.learned_sentences = self.learned_sentences
        if self.config.v2:
            from .v2 import EntityAPI
            self.v2 = EntityAPI(self._public_suite, self.hass, self.entry_id)
            await self.v2.open()
        self.idle_reset.on_expire = self.v2.expire if self.v2 else None
        intent.async_register(self.hass, GatewayLightIntent(self._public_suite))
        self._unregisters.append(lambda: intent.async_remove(self.hass, GatewayLightIntent.intent_type))
        if self.learned_sentences is not None:
            from ..learned_sentences.intent_handler import GatewayLearnedActionIntent

            intent.async_register(self.hass, GatewayLearnedActionIntent(self._public_suite, self.learned_sentences))
            self._unregisters.append(lambda: intent.async_remove(self.hass, GatewayLearnedActionIntent.intent_type))
        pub_api = DynamicHomeControlAPI(
            self.hass,
            api_id=PUBLIC_API_ID,
            name=PUBLIC_API_NAME,
            suite=self._public_suite,
            idle_reset=self.idle_reset,
        )
        self._unregisters.append(llm.async_register_api(self.hass, pub_api))
        self.public_state = CapabilityState.PUBLIC_READY

        if self._route_checker is not None:
            self.private_state = CapabilityState.PRIVATE_READY
            self.private_blocker_reason = None
        else:
            self.private_state = CapabilityState.PRIVATE_UNVERIFIED
            self.private_blocker_reason = "gateway_route_checker_unavailable"

        self._attach_listeners()

    def _attach_listeners(self) -> None:
        if not HA_AVAILABLE or not hasattr(self.hass, "bus"):
            return
        for event_name in (
            "homeassistant_started",
            "entity_registry_updated",
            "device_registry_updated",
            "area_registry_updated",
            "floor_registry_updated",
            "label_registry_updated",
        ):
            unsub = self.hass.bus.async_listen(event_name, lambda _ev: self.index.schedule_rebuild())
            self._listeners.append(unsub)
        try:
            from homeassistant.components.homeassistant.exposed_entities import async_listen_entity_updates

            unsub_exp = async_listen_entity_updates(
                self.hass, "conversation", lambda: self.index.schedule_rebuild()
            )
            self._listeners.append(unsub_exp)
        except Exception:  # noqa: BLE001
            pass

    def _unregister_apis(self) -> None:
        if self._public_suite:
            self._public_suite.active = False
        for unreg in self._unregisters:
            try:
                unreg()
            except Exception:  # noqa: BLE001
                pass
        self._unregisters.clear()

    def _detach_listeners(self) -> None:
        for unsub in self._listeners:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._listeners.clear()

    def shutdown(self) -> None:
        self._detach_listeners()
        self._unregister_apis()
        self._close_light_programs()
        self.index.invalidate()
        self.policy.reset_isolation()
        self.idle_reset.cancel_all()

    def _close_light_programs(self) -> None:
        if self._light_programs is not None:
            self._light_programs.close()
            self._light_programs = None
        if self._scheduled_actions is not None:
            self._scheduled_actions.close()
            self._scheduled_actions = None
        self.taint_tracker.clear()
        self.public_state = CapabilityState.DISABLED
        self.private_state = CapabilityState.DISABLED

    def diagnostics_snapshot(self) -> dict[str, Any]:
        """Return content-free operational diagnostics (no entity names/values/private IDs)."""
        snap = self.index.snapshot
        return {
            "enabled": self.config.enabled,
            "contract_version": 2 if self.config.v2 else 1,
            "tool_schema": self.config.tool_schema,
            "profile_tool_schemas": dict(self.config.profile_tool_schemas),
            "storage_error": bool(self.v2 and self.v2.journal.failed),
            "dynamic_taint_enabled": self._route_checker is not None,
            "context_mode": self.config.context_mode,
            "public_state": self.public_state.value,
            "private_state": self.private_state.value,
            "private_blocker_reason": self.private_blocker_reason,
            "history_enabled_public": self.config.history_enabled_public,
            "history_enabled_private": self.config.history_enabled_private,
            "presence_enabled": self.config.presence_enabled,
            "private_classification_count": len(self.config.private_entities),
            "quarantined_count": len(self.config.quarantined_entity_ids),
            "index": {
                "generation": snap.generation if snap else 0,
                "entity_count": len(snap.sorted_records) if snap else 0,
                "age_seconds": self.index.age_seconds(),
                "build_ms": snap.build_ms if snap else None,
                "rebuild_failures": self.index.rebuild_failures,
                "last_error": self.index.last_error,
            },
            "metrics": self.metrics.snapshot(),
            "tool_lifecycle": self.v2.tool_lifecycle_diagnostics() if self.v2 else None,
        }

    def has_active_tool_for_satellite(self, satellite_entity_id: str) -> bool:
        """Return True if a dynamic entity tool call is currently executing for this satellite."""
        if not self.v2 and self._public_suite is None:
            return False
        device_id = None
        if HA_AVAILABLE:
            try:
                from homeassistant.helpers import entity_registry as er

                ent = er.async_get(self.hass).async_get(satellite_entity_id)
                device_id = getattr(ent, "device_id", None) if ent is not None else None
            except Exception:
                device_id = None
        if self.v2 and self.v2.has_active_tool_for_device(device_id):
            return True
        return bool(self._public_suite and self._public_suite.has_active_tool_for_device(device_id))
