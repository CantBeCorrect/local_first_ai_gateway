from homeassistant.components.text import TextEntity, TextMode
from .entities import SETTINGS, SettingEntity

class GatewayText(SettingEntity, TextEntity):
    _attr_mode = TextMode.TEXT
    _attr_native_min = 0
    _attr_native_max = 255

    @property
    def native_value(self):
        return self.value

    async def async_set_value(self, value):
        await self.set_value(value.strip())

async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(GatewayText(entry, spec) for spec in SETTINGS if spec.kind == "text")
