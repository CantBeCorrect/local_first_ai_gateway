from homeassistant.components.select import SelectEntity
from .entities import OPTION_SETTINGS, SETTINGS, OptionSettingEntity, SettingEntity


class GatewaySelect(SettingEntity, SelectEntity):
    def __init__(self, entry, spec):
        super().__init__(entry, spec)
        self._attr_options = list(spec.choices)

    @property
    def current_option(self):
        return self.value

    async def async_select_option(self, option):
        await self.set_value(option)


class GatewayOptionSelect(OptionSettingEntity, SelectEntity):
    def __init__(self, entry, spec):
        super().__init__(entry, spec)
        self._attr_options = list(spec.choices)

    @property
    def current_option(self):
        return self.value

    async def async_select_option(self, option):
        if option not in self.spec.choices:
            from homeassistant.exceptions import HomeAssistantError
            raise HomeAssistantError("Unsupported option.")
        await self.set_value(option)


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [GatewaySelect(entry, spec) for spec in SETTINGS if spec.kind == "select"]
    entities.extend(GatewayOptionSelect(entry, spec) for spec in OPTION_SETTINGS if spec.kind == "select")
    async_add_entities(entities)
