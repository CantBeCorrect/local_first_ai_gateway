"""Native Home Assistant config-entry diagnostics, metadata only."""
from .health import diagnostics

async def async_get_config_entry_diagnostics(hass, config_entry):
    runtime = config_entry.runtime_data
    result = diagnostics(runtime.status.data or {})
    result["gateway_reachable"] = runtime.status.last_update_success
    arbitration = getattr(runtime, "arbitration", None)
    if arbitration is not None:
        result["satellite_arbitration"] = arbitration.diagnostics_snapshot()
    return result
