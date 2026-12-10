"""Management companion to Home Assistant's official Ollama integration."""
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from homeassistant.const import Platform
from homeassistant.core import callback
from .deferred_events import DeferredTerminalEvents
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .api import GatewayApi
from .const import (CONF_URL, CONF_TOKEN, CONF_QUEUE_INTERVAL, CONF_SETTINGS_INTERVAL,
                    CONF_STATUS_INTERVAL, DEFAULT_QUEUE_INTERVAL, DEFAULT_SETTINGS_INTERVAL, DEFAULT_STATUS_INTERVAL,
                    CONF_ARBITRATION_DRY_RUN, CONF_ARBITRATION_WINDOW_MS, DEFAULT_ARBITRATION_WINDOW_MS)
from .coordinator import GatewayCoordinator

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SWITCH, Platform.SELECT, Platform.TEXT, Platform.BUTTON]


@dataclass
class RuntimeData:
    settings: GatewayCoordinator
    queue: GatewayCoordinator
    status: GatewayCoordinator
    arbitration: Any = None
    dynamic_entities: Any = None
    voice_options_snapshot: tuple[tuple[str, ...], tuple[str, ...], bool] = ((), (), False)


def _entity_list_option(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [s.strip() for s in raw.split(",") if s.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(s).strip() for s in raw if str(s).strip()]
    else:
        return []
    return list(dict.fromkeys(items))


async def async_setup(hass, config):
    from .services import register_services
    register_services(hass)
    from .model_library import register_model_library
    register_model_library(hass)
    from .frontend import async_register_frontend
    await async_register_frontend(hass)
    return True


async def async_setup_entry(hass, entry):
    from .frontend import async_register_frontend
    await async_register_frontend(hass)
    api = GatewayApi(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN])
    runtime = RuntimeData(
        GatewayCoordinator(hass, entry, api, "settings", entry.options.get(CONF_SETTINGS_INTERVAL, DEFAULT_SETTINGS_INTERVAL)),
        GatewayCoordinator(hass, entry, api, "queue", entry.options.get(CONF_QUEUE_INTERVAL, DEFAULT_QUEUE_INTERVAL)),
        GatewayCoordinator(hass, entry, api, "status", entry.options.get(CONF_STATUS_INTERVAL, DEFAULT_STATUS_INTERVAL)),
    )
    # Authenticated settings first; other endpoints alone cannot authorize setup.
    await runtime.settings.async_config_entry_first_refresh()
    await runtime.queue.async_config_entry_first_refresh()
    await runtime.status.async_config_entry_first_refresh()
    entry.runtime_data = runtime
    tracker = DeferredTerminalEvents(entry.entry_id)
    tracker.observe(runtime.status.data)  # establish a baseline, never replay retained old results

    @callback
    def deferred_status_updated():
        if runtime.status.last_update_success:
            for event in tracker.observe(runtime.status.data):
                hass.bus.async_fire("local_first_ai_gateway_deferred_finished", event)

    entry.async_on_unload(runtime.status.async_add_listener(deferred_status_updated))
    from .voice_sessions import VoiceSessionBridge
    satellites = [s for s in _entity_list_option(entry.options.get("voice_satellites")) if s.startswith("assist_satellite.")]
    estimate_only = [s for s in _entity_list_option(entry.options.get("voice_estimate_only")) if s.startswith("assist_satellite.")]
    voice_extended = bool(entry.options.get("voice_extended_events", False))
    runtime.voice_options_snapshot = (tuple(satellites), tuple(estimate_only), voice_extended)
    if satellites:
        voice_bridge = VoiceSessionBridge(
            hass,
            entry,
            api,
            satellites,
            estimate_only,
            extended_events=voice_extended,
        )
        voice_bridge.start()
        if entry.options.get(CONF_ARBITRATION_DRY_RUN):
            from .satellite_arbitration import SatelliteArbitrationCoordinator
            from .satellite_arbitration_adapters import (
                DryRunObserverAdapter,
                HaDryRunStateObserver,
                build_dry_run_arbitration_config,
                make_voice_bridge_event_sink,
                noop_voice_run_event_sink,
            )

            arb_config = build_dry_run_arbitration_config(
                entry.entry_id,
                satellites,
                collection_window_ms=entry.options.get(CONF_ARBITRATION_WINDOW_MS, DEFAULT_ARBITRATION_WINDOW_MS),
            )
            event_sink = (
                make_voice_bridge_event_sink(voice_bridge, entry.entry_id, satellites)
                if voice_bridge.extended_events
                else noop_voice_run_event_sink
            )
            arb_coordinator = SatelliteArbitrationCoordinator(
                arb_config,
                DryRunObserverAdapter(),
                event_sink=event_sink,
            )
            runtime.arbitration = arb_coordinator
            HaDryRunStateObserver(hass, entry, arb_coordinator, satellites).start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    from .dynamic_entities import DynamicEntityRuntime
    from .dynamic_entities.scope import DynamicEntitiesConfig

    dyn_cfg = DynamicEntitiesConfig.from_options(
        {**entry.options, "dynamic_gateway_local_url": entry.data[CONF_URL]}
    )
    runtime.dynamic_entities = await DynamicEntityRuntime.async_attach(hass, entry.entry_id, dyn_cfg, api=api)

    async def _async_options_updated(hass_inner, updated_entry):
        rt = getattr(updated_entry, "runtime_data", None)
        if rt is None:
            return
        new_sat = tuple(s for s in _entity_list_option(updated_entry.options.get("voice_satellites")) if s.startswith("assist_satellite."))
        new_est = tuple(s for s in _entity_list_option(updated_entry.options.get("voice_estimate_only")) if s.startswith("assist_satellite."))
        new_ext = bool(updated_entry.options.get("voice_extended_events", False))
        if (new_sat, new_est, new_ext) != rt.voice_options_snapshot:
            await hass_inner.config_entries.async_reload(updated_entry.entry_id)
            return
        rt.settings.update_interval = timedelta(seconds=int(updated_entry.options.get(CONF_SETTINGS_INTERVAL, DEFAULT_SETTINGS_INTERVAL)))
        rt.queue.update_interval = timedelta(seconds=int(updated_entry.options.get(CONF_QUEUE_INTERVAL, DEFAULT_QUEUE_INTERVAL)))
        rt.status.update_interval = timedelta(seconds=int(updated_entry.options.get(CONF_STATUS_INTERVAL, DEFAULT_STATUS_INTERVAL)))
        if rt.dynamic_entities is not None:
            new_dyn_cfg = DynamicEntitiesConfig.from_options(
                {**updated_entry.options, "dynamic_gateway_local_url": updated_entry.data[CONF_URL]}
            )
            await rt.dynamic_entities.async_reconfigure(new_dyn_cfg, api=rt.settings.api)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    from .repairs import register_repairs
    register_repairs(hass, entry)
    return True


async def async_unload_entry(hass, entry):
    runtime = getattr(entry, "runtime_data", None)
    dyn = getattr(runtime, "dynamic_entities", None)
    if dyn is not None:
        await dyn.async_detach(entry.entry_id)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
