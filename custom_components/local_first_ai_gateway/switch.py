from homeassistant.components.switch import SwitchEntity
from .entities import OPTION_SETTINGS, SETTINGS, OptionSettingEntity, SettingEntity


class GatewaySwitch(SettingEntity, SwitchEntity):
    @property
    def is_on(self):
        return self.value

    async def async_turn_on(self, **kwargs):
        await self.set_value(True)

    async def async_turn_off(self, **kwargs):
        await self.set_value(False)


class GatewayOptionSwitch(OptionSettingEntity, SwitchEntity):
    @property
    def is_on(self):
        return bool(self.value)

    async def async_turn_on(self, **kwargs):
        await self.set_value(True)

    async def async_turn_off(self, **kwargs):
        await self.set_value(False)


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [GatewaySwitch(entry, spec) for spec in SETTINGS if spec.kind == "switch"]
    entities.extend(GatewayOptionSwitch(entry, spec) for spec in OPTION_SETTINGS if spec.kind == "switch")
    async_add_entities(entities)
