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
                    CONF_ARBITRATION_TIMING, CONF_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS,
                    CONF_ARBITRATION_ENDPOINT_WAIT_MS, CONF_ARBITRATION_ENDPOINT_PRUNE_LOSERS,
                    CONF_ARBITRATION_WINDOW_MS,
                    CONF_ARBITRATION_PREFERRED_SATELLITES, CONF_ARBITRATION_PRESENCE_MODE,
                    CONF_ARBITRATION_PRESENCE_ENTITY, CONF_ARBITRATION_PRESENCE_MAX_AGE,
                    CONF_ARBITRATION_AUDIO_ENABLED, CONF_ARBITRATION_AUDIO_WAIT_MS,
                    CONF_ARBITRATION_AUDIO_TIE_EPSILON_DB,
                    DEFAULT_ARBITRATION_TIMING, DEFAULT_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS,
                    DEFAULT_ARBITRATION_ENDPOINT_WAIT_MS, DEFAULT_ARBITRATION_ENDPOINT_PRUNE_LOSERS,
                    DEFAULT_ARBITRATION_WINDOW_MS,
                    DEFAULT_ARBITRATION_PRESENCE_MODE, DEFAULT_ARBITRATION_PRESENCE_MAX_AGE,
                    DEFAULT_ARBITRATION_AUDIO_ENABLED, DEFAULT_ARBITRATION_AUDIO_WAIT_MS,
                    DEFAULT_ARBITRATION_AUDIO_TIE_EPSILON_DB,
                    CONF_DYNAMIC_PRESENCE_ENTITY,
                    CONF_VOICE_PROGRESS_CUE_THRESHOLD_MS, DEFAULT_VOICE_PROGRESS_CUE_THRESHOLD_MS,
                    CONF_VOICE_PROGRESS_CUE_SOUND, DEFAULT_VOICE_PROGRESS_CUE_SOUND)
from .entity_lists import entity_ids
from .coordinator import GatewayCoordinator
from .entities import effective_arbitration_mode

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SWITCH, Platform.SELECT, Platform.TEXT, Platform.BUTTON, Platform.STT]


@dataclass
class RuntimeData:
    settings: GatewayCoordinator
    queue: GatewayCoordinator
    status: GatewayCoordinator
    arbitration: Any = None
    dynamic_entities: Any = None
    learned_sentences: Any = None
    progress_cue: Any = None
    voice_sessions: Any = None
    electricity: Any = None
    voice_options_snapshot: tuple[Any, ...] = ()


def _voice_options_snapshot(options: Any) -> tuple[Any, ...]:
    satellites = tuple(s for s in entity_ids(options.get("voice_satellites")) if s.startswith("assist_satellite."))
    estimate_only = tuple(s for s in entity_ids(options.get("voice_estimate_only")) if s.startswith("assist_satellite."))
    voice_extended = bool(options.get("voice_extended_events", False))
    arb_mode = effective_arbitration_mode(options)
    arb_window = int(options.get(CONF_ARBITRATION_WINDOW_MS, DEFAULT_ARBITRATION_WINDOW_MS))
    arb_preferred = tuple(s for s in entity_ids(options.get(CONF_ARBITRATION_PREFERRED_SATELLITES)) if s in satellites)
    arb_pres_mode = str(options.get(CONF_ARBITRATION_PRESENCE_MODE, DEFAULT_ARBITRATION_PRESENCE_MODE))
    arb_pres_entity = str(options.get(CONF_ARBITRATION_PRESENCE_ENTITY) or "").strip()
    if satellites and arb_mode != "off" and arb_pres_mode != "off" and not arb_pres_entity:
        arb_pres_entity = str(options.get(CONF_DYNAMIC_PRESENCE_ENTITY) or "").strip()
    arb_pres_age = int(options.get(CONF_ARBITRATION_PRESENCE_MAX_AGE, DEFAULT_ARBITRATION_PRESENCE_MAX_AGE))
    arb_audio_enabled = bool(options.get(CONF_ARBITRATION_AUDIO_ENABLED, DEFAULT_ARBITRATION_AUDIO_ENABLED))
    arb_audio_wait_ms = int(options.get(CONF_ARBITRATION_AUDIO_WAIT_MS, DEFAULT_ARBITRATION_AUDIO_WAIT_MS))
    arb_audio_tie_db = int(options.get(CONF_ARBITRATION_AUDIO_TIE_EPSILON_DB, DEFAULT_ARBITRATION_AUDIO_TIE_EPSILON_DB))
    arb_timing = str(options.get(CONF_ARBITRATION_TIMING, DEFAULT_ARBITRATION_TIMING))
    arb_ep_grace_ms = int(options.get(CONF_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS, DEFAULT_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS))
    arb_ep_wait_ms = int(options.get(CONF_ARBITRATION_ENDPOINT_WAIT_MS, DEFAULT_ARBITRATION_ENDPOINT_WAIT_MS))
    arb_ep_prune = bool(options.get(CONF_ARBITRATION_ENDPOINT_PRUNE_LOSERS, DEFAULT_ARBITRATION_ENDPOINT_PRUNE_LOSERS))
    return (satellites, estimate_only, voice_extended, arb_mode, arb_window, arb_preferred, arb_pres_mode, arb_pres_entity, arb_pres_age, arb_audio_enabled, arb_audio_wait_ms, arb_audio_tie_db, arb_timing, arb_ep_grace_ms, arb_ep_wait_ms, arb_ep_prune)


async def async_setup(hass, config):
    from .services import register_services
    register_services(hass)
    from .model_library import register_model_library
    register_model_library(hass)
    from .frontend import async_register_frontend
    await async_register_frontend(hass)
    from .voice_progress_cue import register_progress_cue_sounds
    register_progress_cue_sounds(hass)
    return True


async def async_setup_entry(hass, entry):
    from .frontend import async_register_frontend
    await async_register_frontend(hass)
    from .voice_progress_cue import VoiceProgressCueManager, register_progress_cue_sounds
    register_progress_cue_sounds(hass)
    api = GatewayApi(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN])
    from .frontend import get_version
    from .dynamic_entities.scope import effective_dynamic_tool_schema

    def update_headers(options):
        api.telemetry_headers = {
            "X-Gateway-Integration": "v" + get_version(),
            "X-Gateway-Entity-Schema": effective_dynamic_tool_schema(options)
            if options.get("dynamic_entity_api_enabled") else "off",
        }

    update_headers(entry.options)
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
                learned = getattr(runtime, "learned_sentences", None)
                if learned is not None and event.get("job_id") and event.get("job_id") == learned._advisor_job_id:
                    dyn = getattr(runtime, "dynamic_entities", None)
                    hass.async_create_task(
                        learned.async_collect_advisor_job(
                            api,
                            job_id=event["job_id"],
                            suite=getattr(dyn, "_public_suite", None),
                        )
                    )

    entry.async_on_unload(runtime.status.async_add_listener(deferred_status_updated))
    from .voice_sessions import VoiceSessionBridge
    from .repairs import register_repairs, report_arbitration_degraded
    snap = _voice_options_snapshot(entry.options)
    satellites, estimate_only, voice_extended, arb_mode, arb_window, arb_preferred, arb_pres_mode, arb_pres_entity, arb_pres_age, arb_audio_enabled, arb_audio_wait_ms, arb_audio_tie_db, arb_timing, arb_ep_grace_ms, arb_ep_wait_ms, arb_ep_prune = snap
    runtime.voice_options_snapshot = snap
    if not satellites or arb_mode != "active":
        report_arbitration_degraded(hass, entry.entry_id, False)
    if satellites:
        sat_list = list(satellites)
        def _is_tool_active(satellite_entity_id: str) -> bool:
            dyn = getattr(runtime, "dynamic_entities", None)
            return bool(dyn is not None and dyn.has_active_tool_for_satellite(satellite_entity_id))

        voice_bridge = VoiceSessionBridge(
            hass,
            entry,
            api,
            sat_list,
            list(estimate_only),
            extended_events=voice_extended,
            active_tool_check=_is_tool_active,
        )
        runtime.voice_sessions = voice_bridge
        voice_bridge.start()
        if arb_mode in ("dry_run", "active"):
            from .satellite_arbitration import SatelliteArbitrationCoordinator
            from .satellite_arbitration_adapters import (
                DryRunObserverAdapter,
                HaActiveSatelliteAdapter,
                HaSatelliteArbitrationObserver,
                build_arbitration_config,
                make_voice_bridge_event_sink,
                noop_voice_run_event_sink,
                resolve_satellite_areas,
            )

            satellite_areas = resolve_satellite_areas(hass, sat_list)
            arb_config = build_arbitration_config(
                entry.entry_id,
                sat_list,
                mode=arb_mode,
                collection_window_ms=arb_window,
                preferred_satellites=arb_preferred,
                satellite_areas=satellite_areas,
                presence_stale_seconds=arb_pres_age,
                audio_tie_epsilon=float(arb_audio_tie_db),
                audio_metric_wait_ms=arb_audio_wait_ms if arb_audio_enabled else 0,
                timing_mode=arb_timing,
                endpoint_sibling_grace_ms=arb_ep_grace_ms,
                endpoint_wait_ms=arb_ep_wait_ms if arb_audio_enabled else 0,
                endpoint_prune_losers=arb_ep_prune,
            )
            event_sink = (
                make_voice_bridge_event_sink(voice_bridge, entry.entry_id, sat_list, state_tracked=True)
                if voice_bridge.extended_events
                else noop_voice_run_event_sink
            )
            if arb_mode == "active":
                adapter = HaActiveSatelliteAdapter(
                    hass,
                    on_degraded=lambda degraded, reason: report_arbitration_degraded(
                        hass, entry.entry_id, degraded, reason=reason
                    ),
                    is_tool_active=_is_tool_active,
                )
            else:
                adapter = DryRunObserverAdapter()
            arb_coordinator = SatelliteArbitrationCoordinator(
                arb_config,
                adapter,
                event_sink=event_sink,
            )
            runtime.arbitration = arb_coordinator
            HaSatelliteArbitrationObserver(
                hass,
                entry,
                arb_coordinator,
                sat_list,
                session_for=lambda entity: (voice_bridge.sessions.get(entity) or (None,))[0],
                voice_bridge=voice_bridge,
                presence_mode=arb_pres_mode,
                presence_entity_id=arb_pres_entity or None,
                presence_max_age_seconds=arb_pres_age,
                satellite_areas=satellite_areas,
            ).start()
    progress_cue = VoiceProgressCueManager(
        hass,
        threshold_ms=int(entry.options.get(CONF_VOICE_PROGRESS_CUE_THRESHOLD_MS, DEFAULT_VOICE_PROGRESS_CUE_THRESHOLD_MS)),
        sound=str(entry.options.get(CONF_VOICE_PROGRESS_CUE_SOUND, DEFAULT_VOICE_PROGRESS_CUE_SOUND)),
        satellites=satellites or None,
    )
    progress_cue.start()
    entry.async_on_unload(progress_cue.close)
    runtime.progress_cue = progress_cue
    from .electricity import ElectricityTelemetryBridge

    electricity_bridge = ElectricityTelemetryBridge(hass, entry, api)
    electricity_bridge.start()
    entry.async_on_unload(electricity_bridge.close)
    runtime.electricity = electricity_bridge
    from .learned_sentences import LearnedSentencesManager

    learned_mgr = LearnedSentencesManager(hass, entry.entry_id, options=entry.options)
    await learned_mgr.async_load()
    runtime.learned_sentences = learned_mgr
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    from .dynamic_entities import DynamicEntityRuntime
    from .dynamic_entities.scope import DynamicEntitiesConfig

    dyn_cfg = DynamicEntitiesConfig.from_options(
        {**entry.options, "dynamic_gateway_local_url": entry.data[CONF_URL]}
    )
    runtime.dynamic_entities = await DynamicEntityRuntime.async_attach(
        hass,
        entry.entry_id,
        dyn_cfg,
        api=api,
        learned_sentences=learned_mgr,
    )
    learned_mgr.start_advisor_scheduler(
        api,
        lambda: getattr(getattr(runtime, "dynamic_entities", None), "_public_suite", None),
    )

    async def _async_options_updated(hass_inner, updated_entry):
        update_headers(updated_entry.options)
        rt = getattr(updated_entry, "runtime_data", None)
        if rt is None:
            return
        if _voice_options_snapshot(updated_entry.options) != rt.voice_options_snapshot:
            await hass_inner.config_entries.async_reload(updated_entry.entry_id)
            return
        rt.settings.update_interval = timedelta(seconds=int(updated_entry.options.get(CONF_SETTINGS_INTERVAL, DEFAULT_SETTINGS_INTERVAL)))
        rt.queue.update_interval = timedelta(seconds=int(updated_entry.options.get(CONF_QUEUE_INTERVAL, DEFAULT_QUEUE_INTERVAL)))
        rt.status.update_interval = timedelta(seconds=int(updated_entry.options.get(CONF_STATUS_INTERVAL, DEFAULT_STATUS_INTERVAL)))
        if rt.progress_cue is not None:
            new_satellites = tuple(
                s for s in entity_ids(updated_entry.options.get("voice_satellites"))
                if s.startswith("assist_satellite.")
            )
            rt.progress_cue.reconfigure(
                threshold_ms=int(updated_entry.options.get(CONF_VOICE_PROGRESS_CUE_THRESHOLD_MS, DEFAULT_VOICE_PROGRESS_CUE_THRESHOLD_MS)),
                sound=str(updated_entry.options.get(CONF_VOICE_PROGRESS_CUE_SOUND, DEFAULT_VOICE_PROGRESS_CUE_SOUND)),
                satellites=new_satellites or None,
            )
        if rt.learned_sentences is not None:
            rt.learned_sentences.configure(updated_entry.options)
        if rt.electricity is not None:
            rt.electricity.reconfigure(updated_entry.options)
        if rt.dynamic_entities is not None:
            new_dyn_cfg = DynamicEntitiesConfig.from_options(
                {**updated_entry.options, "dynamic_gateway_local_url": updated_entry.data[CONF_URL]}
            )
            # Report-only options should leave active Assist tools and sessions intact.
            if rt.dynamic_entities.entries.get(updated_entry.entry_id) != (new_dyn_cfg, rt.settings.api):
                await rt.dynamic_entities.async_reconfigure(new_dyn_cfg, api=rt.settings.api, entry_id=updated_entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    register_repairs(hass, entry)
    return True


async def async_unload_entry(hass, entry):
    runtime = getattr(entry, "runtime_data", None)
    dyn = getattr(runtime, "dynamic_entities", None)
    if dyn is not None:
        await dyn.async_detach(entry.entry_id)
    learned = getattr(runtime, "learned_sentences", None)
    if learned is not None:
        await learned.async_shutdown()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass, entry):
    from .snapshots import snapshot_store
    from .dynamic_entities.durable import ha_store
    from .learned_sentences import LearnedSentencesManager
    await ha_store(hass, entry.entry_id).async_remove()
    await snapshot_store(hass, entry.entry_id).async_remove()
    await LearnedSentencesManager(hass, entry.entry_id).async_remove_all()
