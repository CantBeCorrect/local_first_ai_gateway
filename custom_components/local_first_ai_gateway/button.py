"""Authenticated bounded management operations."""
from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError
from .entities import GatewayEntity
from .api import GatewayError


class GatewayButton(GatewayEntity, ButtonEntity):
    def __init__(self, entry, key, name, section):
        super().__init__(entry.runtime_data.status, entry, key, name)
        self.key = key
        self.section = section

    @property
    def available(self):
        return super().available and bool((self.coordinator.data or {}).get(self.section))

    async def async_press(self):
        try:
            await self.coordinator.api.manage_action(self.key)
        except GatewayError as exc:
            raise HomeAssistantError("Gateway management action failed: " + exc.code) from None
        await self.coordinator.async_request_refresh()


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([
        GatewayButton(entry, "refresh_prices", "Refresh prices", "pricing"),
        GatewayButton(entry, "maintenance_start", "Maintenance start", "deployment"),
        GatewayButton(entry, "maintenance_stop", "Maintenance stop", "deployment"),
        GatewayButton(entry, "check_update", "Check update", "deployment"),
        GatewayButton(entry, "check_windows_update", "Check Windows update", "deployment"),
        GatewayButton(entry, "audio_download_models", "Audio download models", "audio"),
    ])
