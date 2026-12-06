"""Separate queue, configuration, and reachability polls."""
import asyncio
from copy import deepcopy
from datetime import timedelta
import logging
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from .api import GatewayError

_LOGGER = logging.getLogger(__name__)
ERROR_TEXT = {
    "conflict": "Gateway busy or settings changed. Retry when idle; reopen the form if necessary.",
    "invalid_auth": "Management token rejected.", "forbidden": "Gateway denied access from this network.",
    "unavailable": "Management API disabled or unavailable.", "invalid_settings": "Gateway rejected these settings; check ranges and dependent fields.",
    "cannot_connect": "Cannot connect to the gateway.", "unsupported_version": "Gateway does not expose the required v0.4 management API.",
    "invalid_response": "Unexpected response from gateway.", "http_error": "Gateway request failed.",
    "model_referenced": "Remove this model from all explicit profile orders before deleting it.",
    "not_found": "Provider or model no longer exists.", "invalid_order": "Use unique existing provider/model IDs.",
    "private_profile": "Local-only profiles cannot have a cloud model order.",
    "duplicate_id": "ID already exists.", "invalid_key": "Enter a valid replacement key or explicitly choose clear.",
    "invalid_value": "Invalid numeric value or identifier."
}


class GatewayCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, api, kind, seconds):
        super().__init__(hass, _LOGGER, config_entry=entry, name=f"Local First AI Gateway {kind}",
                         update_interval=timedelta(seconds=seconds))
        self.api = api
        self.kind = kind
        self.lock = asyncio.Lock()

    async def _async_update_data(self):
        try:
            async with self.lock:
                return await getattr(self.api, self.kind)()
        except GatewayError as exc:
            if exc.code == "invalid_auth" and self.kind == "settings":
                raise ConfigEntryAuthFailed("Management token rejected") from None
            raise UpdateFailed(ERROR_TEXT.get(exc.code, "Gateway request failed.")) from None

    async def document(self):
        async with self.lock:
            doc = await self.api.settings()
            self.async_set_updated_data(doc)
            return deepcopy(doc)

    async def mutate(self, change, expected_revision=None):
        """Read latest revision, modify a copy, send only the accepted PUT contract."""
        async with self.lock:
            doc = await self.api.settings()
            self.async_set_updated_data(doc)
            if expected_revision is not None and doc["revision"] != expected_revision:
                raise GatewayError("conflict")
            settings = deepcopy(doc["settings"])
            change(settings)
            updated = await self.api.replace(doc["revision"], settings)
            self.async_set_updated_data(updated)

    async def set_field(self, path, value):
        from .settings_ops import update_field
        try:
            await self.mutate(lambda s: update_field(s, path, value))
        except GatewayError as exc:
            raise HomeAssistantError(ERROR_TEXT.get(exc.code, "Gateway request failed.")) from None
