"""Native Home Assistant config-entry diagnostics, metadata only."""
from .api import voice_timing_summary
from .health import diagnostics

async def async_get_config_entry_diagnostics(hass, config_entry):
    runtime = config_entry.runtime_data
    result = diagnostics(runtime.status.data or {})
    result["gateway_reachable"] = runtime.status.last_update_success
    arbitration = getattr(runtime, "arbitration", None)
    if arbitration is not None:
        result["satellite_arbitration"] = arbitration.diagnostics_snapshot()
    voice_sessions = getattr(runtime, "voice_sessions", None)
    if voice_sessions is not None:
        result["voice_sessions"] = voice_sessions.diagnostics_snapshot()
        result["voice_timing"] = voice_timing_summary((runtime.status.data or {}).get("voiceTelemetry"))
    progress_cue = getattr(runtime, "progress_cue", None)
    if progress_cue is not None:
        result["voice_progress_cue"] = progress_cue.diagnostics_snapshot()
    dyn = getattr(runtime, "dynamic_entities", None)
    if dyn is not None:
        result["dynamic_entities"] = dyn.diagnostics_snapshot()
    learned = getattr(runtime, "learned_sentences", None)
    if learned is not None:
        result["learned_sentences"] = learned.diagnostics_snapshot()
    return result
