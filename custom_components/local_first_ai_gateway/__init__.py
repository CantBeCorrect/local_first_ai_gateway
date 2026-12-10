"""Management companion to Home Assistant's official Ollama integration."""
from dataclasses import dataclass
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
    satellites = entry.options.get("voice_satellites", "").split(",")
    satellites = [s.strip() for s in satellites if s.strip().startswith("assist_satellite.")]
    if satellites:
        voice_bridge = VoiceSessionBridge(
            hass,
            entry,
            api,
            satellites,
            entry.options.get("voice_estimate_only", "").split(","),
            extended_events=bool(entry.options.get("voice_extended_events", False)),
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
    from .repairs import register_repairs
    register_repairs(hass, entry)
    return True


async def async_unload_entry(hass, entry):
    runtime = getattr(entry, "runtime_data", None)
    dyn = getattr(runtime, "dynamic_entities", None)
    if dyn is not None:
        await dyn.async_detach(entry.entry_id)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
