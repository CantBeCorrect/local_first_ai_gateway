from homeassistant.components.switch import SwitchEntity
from .entities import SETTINGS, SettingEntity

class GatewaySwitch(SettingEntity, SwitchEntity):
    @property
    def is_on(self):
        return self.value

    async def async_turn_on(self, **kwargs):
        await self.set_value(True)

    async def async_turn_off(self, **kwargs):
        await self.set_value(False)

async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(GatewaySwitch(entry, spec) for spec in SETTINGS if spec.kind == "switch")
