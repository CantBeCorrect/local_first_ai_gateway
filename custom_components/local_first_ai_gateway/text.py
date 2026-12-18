from homeassistant.components.text import TextEntity, TextMode
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import slugify

from .dynamic_entities.scope import ENTITY_ID_RE
from .entities import OPTION_SETTINGS, SETTINGS, OptionSettingEntity, SettingEntity


class GatewayText(SettingEntity, TextEntity):
    _attr_mode = TextMode.TEXT
    _attr_native_min = 0
    _attr_native_max = 255

    @property
    def native_value(self):
        return self.value

    async def async_set_value(self, value):
        await self.set_value(value.strip())


class GatewayOptionText(OptionSettingEntity, TextEntity):
    _attr_mode = TextMode.TEXT

    def __init__(self, entry, spec):
        super().__init__(entry, spec)
        self._attr_native_min = spec.minimum
        self._attr_native_max = spec.maximum

    @property
    def native_value(self):
        return self.value

    async def async_set_value(self, value):
        value = value.strip()
        if not self.spec.minimum <= len(value) <= self.spec.maximum:
            raise HomeAssistantError("Enter a value within the allowed length.")
        if self.spec.option_key.startswith("dynamic_label_"):
            if slugify(value) != value:
                raise HomeAssistantError("Enter a valid Home Assistant label ID.")
        elif value and not ENTITY_ID_RE.fullmatch(value):
            raise HomeAssistantError("Enter an entity ID or leave blank to clear it.")
        await self.set_value(value)


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [GatewayText(entry, spec) for spec in SETTINGS if spec.kind == "text"]
    entities.extend(GatewayOptionText(entry, spec) for spec in OPTION_SETTINGS if spec.kind == "text")
    async_add_entities(entities)
