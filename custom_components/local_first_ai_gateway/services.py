"""Explicit deferred jobs. Never store prompt or result in entity state."""
import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from .api import GatewayError
from .const import DOMAIN


def register_services(hass):
    async def entry_api(call):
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
        return entries[0].runtime_data.status.api

    async def handler(call):
        api = await entry_api(call)
        try:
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
        "submit_deferred": vol.Schema(base | {vol.Required("prompt"): cv.string, vol.Optional("system"): cv.string,
            vol.Optional("wait_seconds"): vol.All(vol.Coerce(int), vol.Range(min=1, max=604800)),
            vol.Optional("delay_seconds", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=604799)),
            vol.Optional("job_id"): cv.string}),
        "list_deferred": vol.Schema(base), "get_deferred_result": by_id,
        "cancel_deferred": by_id, "delete_deferred": by_id,
    }
    for name, schema in schemas.items():
        hass.services.async_register(DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.ONLY)
