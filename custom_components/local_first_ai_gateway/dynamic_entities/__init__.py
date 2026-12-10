"""Lifecycle coordinator for opt-in HA-local dynamic entity discovery APIs."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .actions import ActionController, ActionReplayGuard
from .ha_adapter import (
    HA_AVAILABLE,
    DynamicHomeControlAPI,
    HaActionExecutor,
    HaHistoryProvider,
    HaStateReader,
    detect_ha_capabilities,
    load_entity_records_from_hass,
)
from .history import BoundedHistoryService
from .index import EntityMetadataIndex
from .metrics import MetricsRecorder
from .scope import (
    PRIVATE_API_ID,
    PRIVATE_API_NAME,
    PUBLIC_API_ID,
    PUBLIC_API_NAME,
    CapabilityState,
    DynamicEntitiesConfig,
    ScopeKind,
    ScopePolicy,
)
from .tools import DynamicToolSuite

DATA_DYNAMIC_RUNTIME = "local_first_ai_gateway_dynamic_runtime"


class DynamicEntityRuntime:
    """Singleton per HA instance owning API registration, index lifecycle, and cleanup."""

    def __init__(self, hass: Any, config: DynamicEntitiesConfig) -> None:
        self.hass = hass
        self.config = config
        self.owner_entry_ids: set[str] = set()
        self.metrics = MetricsRecorder()
        self.policy = ScopePolicy(config)
        self.replay_guard = ActionReplayGuard()
        self.index = EntityMetadataIndex(
            lambda: load_entity_records_from_hass(hass) if HA_AVAILABLE else ()
        )
        self._unregisters: list[Callable[[], None]] = []
        self._listeners: list[Callable[[], None]] = []
        self._public_suite: DynamicToolSuite | None = None
        self._private_suite: DynamicToolSuite | None = None
        self.public_state: CapabilityState = CapabilityState.DISABLED
        self.private_state: CapabilityState = CapabilityState.DISABLED
        self.private_blocker_reason: str | None = None

    @classmethod
    async def async_attach(cls, hass: Any, entry_id: str, config: DynamicEntitiesConfig) -> "DynamicEntityRuntime":
        """Attach or reconfigure the singleton runtime safely across multiple config entries."""
        runtime: DynamicEntityRuntime | None = hass.data.get(DATA_DYNAMIC_RUNTIME)
        if runtime is None:
            runtime = cls(hass, config)
            hass.data[DATA_DYNAMIC_RUNTIME] = runtime
        else:
            await runtime.async_reconfigure(config)
        runtime.owner_entry_ids.add(entry_id)
        await runtime.async_sync_registration()
        return runtime

    async def async_detach(self, entry_id: str) -> None:
        """Detach config entry ownership and unregister all APIs when the last owner unloads."""
        self.owner_entry_ids.discard(entry_id)
        if not self.owner_entry_ids:
            self.shutdown()
            if isinstance(self.hass.data, dict):
                self.hass.data.pop(DATA_DYNAMIC_RUNTIME, None)

    async def async_reconfigure(self, config: DynamicEntitiesConfig) -> None:
        self.config = config
        self.policy = ScopePolicy(config)
        await self.async_sync_registration()

    async def async_sync_registration(self) -> None:
        """Register or unregister HA LLM APIs idempotently according to validated capabilities."""
        self._unregister_apis()
        self._detach_listeners()

        if not self.config.enabled:
            self.public_state = CapabilityState.DISABLED
            self.private_state = CapabilityState.DISABLED
            self.private_blocker_reason = None
            return

        if not self.config.config_valid:
            self.public_state = CapabilityState.BLOCKED
            self.private_state = CapabilityState.BLOCKED
            self.private_blocker_reason = self.config.validation_error
            return

        caps = detect_ha_capabilities()
        if not HA_AVAILABLE:
            self.public_state = CapabilityState.BLOCKED
            self.private_state = CapabilityState.PRIVATE_UNVERIFIED
            self.private_blocker_reason = "home_assistant_runtime_unavailable"
            return

        from homeassistant.helpers import llm

        snap = await self.index.async_rebuild_now()
        self.metrics.record_index_build(snap.build_ms, len(snap.sorted_records))

        state_reader = HaStateReader(self.hass)
        executor = HaActionExecutor(self.hass)
        action_ctrl = ActionController(executor, self.replay_guard)
        history_svc = BoundedHistoryService(HaHistoryProvider(self.hass), self.config)

        self._public_suite = DynamicToolSuite(
            scope=ScopeKind.PUBLIC,
            policy=self.policy,
            index=self.index,
            state_reader=state_reader,
            action_controller=action_ctrl,
            history_service=history_svc if self.config.history_enabled_public else None,
            metrics=self.metrics,
        )
        pub_api = DynamicHomeControlAPI(
            self.hass, api_id=PUBLIC_API_ID, name=PUBLIC_API_NAME, suite=self._public_suite
        )
        self._unregisters.append(llm.async_register_api(self.hass, pub_api))
        self.public_state = CapabilityState.PUBLIC_READY

        # Strict Private Scope feasibility gate: never register private API unless verified safe.
        if not caps["llm_context_has_agent_id"]:
            self.private_state = CapabilityState.PRIVATE_UNVERIFIED
            self.private_blocker_reason = "ha_llm_context_missing_agent_id"
        elif not caps["chat_log_partitioned_by_agent"]:
            self.private_state = CapabilityState.PRIVATE_UNVERIFIED
            self.private_blocker_reason = "ha_chat_log_not_partitioned_by_agent"
        elif not self.config.private_api_enabled or not self.config.private_agent:
            self.private_state = CapabilityState.PRIVATE_UNVERIFIED
            self.private_blocker_reason = "private_api_not_enabled_or_agent_unset"
        else:
            self._private_suite = DynamicToolSuite(
                scope=ScopeKind.PRIVATE,
                policy=self.policy,
                index=self.index,
                state_reader=state_reader,
                action_controller=action_ctrl,
                history_service=history_svc if self.config.history_enabled_private else None,
                metrics=self.metrics,
            )
            priv_api = DynamicHomeControlAPI(
                self.hass, api_id=PRIVATE_API_ID, name=PRIVATE_API_NAME, suite=self._private_suite
            )
            self._unregisters.append(llm.async_register_api(self.hass, priv_api))
            self.private_state = CapabilityState.PRIVATE_READY
            self.private_blocker_reason = None

        self._attach_listeners()

    def _attach_listeners(self) -> None:
        if not HA_AVAILABLE or not hasattr(self.hass, "bus"):
            return
        for event_name in (
            "entity_registry_updated",
            "device_registry_updated",
            "area_registry_updated",
            "floor_registry_updated",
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
        self.index.invalidate()
        self.policy.reset_isolation()
        self.public_state = CapabilityState.DISABLED
        self.private_state = CapabilityState.DISABLED

    def diagnostics_snapshot(self) -> dict[str, Any]:
        """Return content-free operational diagnostics (no entity names/values/private IDs)."""
        snap = self.index.snapshot
        return {
            "enabled": self.config.enabled,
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
        }
