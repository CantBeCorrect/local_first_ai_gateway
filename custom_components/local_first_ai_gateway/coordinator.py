"""Separate queue, configuration, and reachability polls."""
import asyncio
from copy import deepcopy
from datetime import timedelta
import logging
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from .api import GatewayError
from .entities import SETTINGS
from .snapshots import Snapshots, capture, restore, snapshot_store

_LOGGER = logging.getLogger(__name__)
ERROR_TEXT = {
    "invalid_name": "Enter a snapshot name of 1–60 characters.",
    "duplicate_name": "Choose a name that is not already in use.",
    "snapshot_limit": "Remove a named snapshot before saving another. The limit is 10.",
    "snapshot_missing": "Snapshot no longer available. Refresh the list.",
    "conflict": "Gateway busy or settings changed. Retry when idle; reopen the form if necessary.",
    "invalid_auth": "Management token rejected.", "forbidden": "Gateway denied access from this network.",
    "unavailable": "Management API disabled or unavailable.", "invalid_settings": "Gateway rejected these settings; check ranges and dependent fields.",
    "cannot_connect": "Cannot connect to the gateway.", "unsupported_version": "Gateway does not expose the required v0.4 management API.",
    "invalid_response": "Unexpected response from gateway.", "http_error": "Gateway request failed.",
    "keyed_endpoint": "Use Configure to replace or clear the provider key when changing its endpoint.",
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
        if kind == "settings":
            self.snapshots = Snapshots(snapshot_store(hass, entry.entry_id), SETTINGS)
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
            await self._mutate_locked(change, expected_revision)

    async def _mutate_locked(self, change, expected_revision):
        doc = await self.api.settings()
        self.async_set_updated_data(doc)
        if expected_revision is not None and doc["revision"] != expected_revision:
            raise GatewayError("conflict")
        settings = deepcopy(doc["settings"])
        change(settings)
        if capture(settings, SETTINGS) != capture(doc["settings"], SETTINGS):
            await self.snapshots.save(doc)
        updated = await self.api.replace(doc["revision"], settings)
        self.async_set_updated_data(updated)
        return updated

    async def manage_snapshots(self, data):
        async with self.lock:
            operation = data["operation"]
            if operation == "restore":
                record = await self.snapshots.find(data.get("snapshot_id"))
                doc = await self._mutate_locked(
                    lambda settings: restore(settings, SETTINGS, record["data"]), data["revision"]
                )
            else:
                doc = await self.api.settings()
                self.async_set_updated_data(doc)
                if operation == "save":
                    await self.snapshots.save(doc, data.get("name", ""))
                elif operation == "delete":
                    await self.snapshots.delete(data.get("snapshot_id"))
            return {"revision": doc["revision"], "current": capture(doc["settings"], SETTINGS),
                    "records": await self.snapshots.records()}

    async def set_field(self, path, value):
        from .settings_ops import update_field
        try:
            await self.mutate(lambda s: update_field(s, path, value))
        except GatewayError as exc:
            raise HomeAssistantError(ERROR_TEXT.get(exc.code, "Gateway request failed.")) from None
