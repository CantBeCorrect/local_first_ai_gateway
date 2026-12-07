"""Explicit deferred jobs. Never store prompt or result in entity state."""
import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from .api import GatewayError
from .const import DOMAIN


def register_services(hass):
    async def entry_runtime(call):
        # Management token authorizes all job contents. Restrict explicit user calls to admins;
        # trusted HA automations/scripts may run without a user_id.
        if call.context.user_id is not None:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise HomeAssistantError("Deferred job management requires an administrator.")
        entries = [e for e in hass.config_entries.async_entries(DOMAIN) if e.state == ConfigEntryState.LOADED]
        if (entry_id := call.data.get("config_entry_id")) is not None:
            entries = [e for e in entries if e.entry_id == entry_id]
        if len(entries) != 1:
            raise HomeAssistantError("Select exactly one loaded gateway configuration entry.")
        return entries[0].runtime_data

    async def handler(call):
        runtime = await entry_runtime(call)
        api = runtime.status.api
        try:
            if call.service == "list_history":
                return await api.history(call.data["limit"], call.data["offset"], **{k: call.data[k] for k in ("conversation", "source", "route", "outcome") if k in call.data})
            if call.service == "delete_history":
                return await api.delete_history(call.data.get("request_id"), call.data["confirm"])
            if call.service == "manage_waiting_request":
                if not call.data["confirm"]:
                    raise HomeAssistantError("Confirm the queue operation first.")
                result = await api.queue_action(call.data["request_id"], call.data["operation"])
                await runtime.queue.async_request_refresh()
                return result
            if call.service == "clear_waiting_queue":
                if not call.data["confirm"]:
                    raise HomeAssistantError("Confirm clearing waiting requests first.")
                result = await api.manage_action("clear_queue")
                await runtime.queue.async_request_refresh()
                return result
            if call.service == "submit_deferred":
                return await api.deferred_submit(call.data["prompt"], call.data.get("system"), call.data.get("wait_seconds"), call.data.get("delay_seconds", 0), call.data.get("job_id"))
            if call.service == "list_deferred":
                return await api.deferred_list()
            if call.service == "get_deferred_result":
                return await api.deferred_result(call.data["job_id"])
            if call.service in ("cancel_deferred", "delete_deferred"):
                return await api.deferred_mutate(call.data["job_id"], "cancel" if call.service == "cancel_deferred" else "delete")
            raise HomeAssistantError("Unknown deferred job action.")
        except GatewayError as exc:
            raise HomeAssistantError("Deferred job action failed: " + exc.code) from None

    base = {vol.Optional("config_entry_id"): cv.string}
    by_id = vol.Schema(base | {vol.Required("job_id"): cv.string})
    schemas = {
        "list_history": vol.Schema(base | {vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1,max=200)),
            vol.Optional("offset", default=0): vol.All(vol.Coerce(int), vol.Range(min=0,max=100000)),
            **{vol.Optional(k): cv.string for k in ("conversation", "source", "route", "outcome")}}),
        "delete_history": vol.Schema(base | {vol.Optional("request_id"): cv.string, vol.Required("confirm"): cv.boolean}),
        "manage_waiting_request": vol.Schema(base | {vol.Required("request_id"): cv.string, vol.Required("operation"): vol.In(["cancel", "background", "normal", "interactive"]), vol.Required("confirm"): cv.boolean}),
        "clear_waiting_queue": vol.Schema(base | {vol.Required("confirm"): cv.boolean}),
        "submit_deferred": vol.Schema(base | {vol.Required("prompt"): cv.string, vol.Optional("system"): cv.string,
            vol.Optional("wait_seconds"): vol.All(vol.Coerce(int), vol.Range(min=1, max=604800)),
            vol.Optional("delay_seconds", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=604799)),
            vol.Optional("job_id"): cv.string}),
        "list_deferred": vol.Schema(base), "get_deferred_result": by_id,
        "cancel_deferred": by_id, "delete_deferred": by_id,
    }
    for name, schema in schemas.items():
        hass.services.async_register(DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.OPTIONAL if name in ("manage_waiting_request", "clear_waiting_queue", "delete_history") else SupportsResponse.ONLY)
