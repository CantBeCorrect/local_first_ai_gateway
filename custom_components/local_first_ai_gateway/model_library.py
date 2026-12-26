"""Admin-only WebSocket bridge. API keys do not pass through HA service events."""
import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from .const import DOMAIN, PROFILE_NAMES
from .api import GatewayError


def comparison_settings(doc):
    """Allowlist the profile references and GPU reservations shown to administrators."""
    cfg = doc["settings"]
    return {
        "revision": doc["revision"],
        "headroomMiB": cfg.get("localPoolHeadroomMiB"),
        "plans": cfg.get("localPoolColdLoadPlans", ""),
        "defaultModel": cfg.get("localModel", ""),
        "profiles": {
            name: {"override": profile.get("localModelOverride", ""),
                   "pool": profile.get("localPool", "")}
            for name, profile in cfg.get("profiles", {}).items()
            if name in (*PROFILE_NAMES, "balanced") and name != "eventually"
        },
    }


@websocket_api.websocket_command({
    vol.Required("type"): DOMAIN + "/models",
    vol.Required("operation"): vol.In(("list", "voice", "voice_reference", "discover", "add", "detail", "job", "cancel", "browse", "remote_size", "load", "unload")),
    vol.Optional("config_entry_id"): str,
    vol.Optional("provider"): str,
    vol.Optional("model"): str,
    vol.Optional("agent"): str,
    vol.Optional("speech"): str,
    vol.Optional("overlap_ms", default=1000): vol.All(int, vol.Range(min=0, max=5000)),
    vol.Optional("api_key"): str,
    vol.Optional("kind"): vol.In(("select", "pull", "benchmark", "compare", "delete", "calibrate")),
    vol.Optional("confirm", default=False): bool,
    vol.Optional("wake", default=False): bool,
    vol.Optional("job_id"): str,
    vol.Optional("query"): str,
    vol.Optional("family"): str,
    vol.Optional("enable", default=False): bool,
    vol.Optional("supports_tools"): bool,
    vol.Optional("supports_json"): bool,
    vol.Optional("benchmark", default=False): bool,
    vol.Optional("calibration_context"): vol.All(int, vol.Range(min=128, max=65536)),
    vol.Optional("calibration_budget_mib"): vol.All(int, vol.Range(min=1, max=131072)),
    vol.Optional("apply_calibration", default=False): bool,
    vol.Optional("scenario", default="simple"): vol.In(("simple", "json", "tool", "context")),
    vol.Optional("context"): vol.All(int, vol.Range(min=128, max=65536)),
    vol.Optional("keep_alive_seconds"): vol.All(int, vol.Range(min=1, max=86400)),
    vol.Optional("unload_others", default=False): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def async_models(hass, connection, msg):
    entries = [e for e in hass.config_entries.async_entries(DOMAIN) if e.state == ConfigEntryState.LOADED and getattr(e, "runtime_data", None)]
    entry_id = msg.get("config_entry_id")
    if entry_id:
        entries = [e for e in entries if e.entry_id == entry_id]
    if len(entries) != 1:
        connection.send_error(msg["id"], "invalid_entry", "Select a single loaded gateway entry.")
        return
    runtime = entries[0].runtime_data
    api = runtime.settings.api
    op = msg["operation"]
    try:
        if op == "voice":
            from .voice_benchmark import start
            if not msg.get("model"):
                raise GatewayError("invalid_value")
            result = await start(hass, entries[0], connection.user.id, msg)
        elif op == "voice_reference":
            reference = await api.voice_runs(limit=1, route="local", model=msg.get("model"))
            timings = reference["summary"].get("percentiles", {})
            result = {key: {k: v for k, v in timings.get(key, {}).items()
                            if k in ("p50", "p95", "count") and type(v) in (float, int)}
                      for key in ("sttFinalToFirstAudioMs", "sttFinalToPlaybackMs")}
        elif op == "list":
            result = await api.request("/gateway/manage/models", timeout=15)
            if result.get("canBenchmarkVoice"):
                from .voice_benchmark import choices
                result["voiceChoices"] = choices(hass, api.url)
            # Only expose routing references needed to compare and assign local models.
            doc = runtime.settings.data
            if doc and runtime.settings.last_update_success:
                result["routing"] = comparison_settings(doc)
        elif op in ("discover", "add"):
            data = {"provider": msg.get("provider"), "apiKey": msg.get("api_key") or None}
            if op == "add":
                data.update(model=msg.get("model"), confirm=msg["confirm"], enable=msg["enable"], supportsTools=msg.get("supports_tools"), supportsJson=msg.get("supports_json"))
            result = await api.request("/gateway/manage/models/" + ("discover" if op == "discover" else "cloud"), method="POST", data=data, timeout=30)
            if op == "add":
                # Never forward a settings document, including future fields, to the card.
                await runtime.settings.async_request_refresh()
                result = {"added": True}
        elif op == "browse":
            result = await api.request("/gateway/manage/models/browse", method="POST", data={"query": msg.get("query"), "family": msg.get("family")}, timeout=20)
        elif op == "remote_size":
            result = await api.request("/gateway/manage/models/remote-size", method="POST", data={"model": msg.get("model")}, timeout=15)
        elif op == "detail":
            result = await api.request("/gateway/manage/models/detail", method="POST", data={"model": msg.get("model")}, timeout=15)
        elif op == "job":
            result = await api.request("/gateway/manage/models/job", method="POST", data={"model": msg.get("model"), "kind": msg.get("kind"), "confirm": msg["confirm"], "wake": msg["wake"], "benchmark": msg["benchmark"], "scenario": msg["scenario"], "calibrationContext": msg.get("calibration_context"), "calibrationBudgetMiB": msg.get("calibration_budget_mib"), "applyCalibration": msg["apply_calibration"]})
        elif op == "load":
            result = await api.load_model(
                msg.get("model"),
                context=msg.get("context"),
                keep_alive_seconds=msg.get("keep_alive_seconds"),
                wake=msg["wake"],
                unload_others=msg["unload_others"],
                confirm=msg["confirm"],
            )
            await runtime.status.async_request_refresh()
        elif op == "unload":
            result = await api.unload_model(msg.get("model"), confirm=msg["confirm"])
            await runtime.status.async_request_refresh()
        else:
            job = api.deferred_id(msg.get("job_id"))
            result = await api.request("/gateway/manage/models/job/" + job + "/cancel", method="POST")
        connection.send_result(msg["id"], result)
    except GatewayError as exc:
        if exc.code == "voice_configuration":
            connection.send_error(msg["id"], exc.code, "Check the selected Ollama agent, tool permissions and Wyoming TTS entity.")
            return
        connection.send_error(msg["id"], exc.code, "Model operation failed. Check credentials, model availability and gateway activity.")


def register_model_library(hass):
    websocket_api.async_register_command(hass, async_models)
