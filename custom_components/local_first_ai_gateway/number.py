from homeassistant.components.number import NumberEntity, NumberMode
from .entities import OPTION_SETTINGS, SETTINGS, OptionSettingEntity, SettingEntity


class GatewayNumber(SettingEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1
    def __init__(self, entry, spec):
        super().__init__(entry, spec)
        if spec.key == "audio_voxlock_chunk_ms":
            self._attr_native_step = spec.step
        self._attr_native_min_value = spec.minimum
        self._attr_native_max_value = spec.maximum
        self._attr_native_unit_of_measurement = spec.unit

    @property
    def native_unit_of_measurement(self):
        if self.spec.path[-1] in ("cloudDailyBudgetCents", "cloudMonthlyBudgetCents"):
            currency = (self.coordinator.data or {}).get("settings", {}).get("currency", "USD")
            return f"{currency} cents"
        return self._attr_native_unit_of_measurement

    @property
    def native_value(self):
        return self.value

    async def async_set_native_value(self, value):
        if not float(value).is_integer() or not self.spec.minimum <= value <= self.spec.maximum:
            from homeassistant.exceptions import HomeAssistantError
            raise HomeAssistantError("Enter an integer within the allowed range.")
        if self.spec.key == "audio_voxlock_chunk_ms" and int(value) % self.spec.step:
            from homeassistant.exceptions import HomeAssistantError
            raise HomeAssistantError("VoxLock batch duration must be a multiple of 10 ms.")
        await self.set_value(int(value))


class GatewayOptionNumber(OptionSettingEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1

    def __init__(self, entry, spec):
        super().__init__(entry, spec)
        self._attr_native_min_value = spec.minimum
        self._attr_native_max_value = spec.maximum
        self._attr_native_step = spec.step
        self._attr_native_unit_of_measurement = spec.unit

    @property
    def native_value(self):
        return self.value

    async def async_set_native_value(self, value):
        if not float(value).is_integer() or not self.spec.minimum <= value <= self.spec.maximum:
            from homeassistant.exceptions import HomeAssistantError
            raise HomeAssistantError("Enter an integer within the allowed range.")
        await self.set_value(int(value))


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [GatewayNumber(entry, spec) for spec in SETTINGS if spec.kind == "number"]
    entities.extend(GatewayOptionNumber(entry, spec) for spec in OPTION_SETTINGS if spec.kind == "number")
    async_add_entities(entities)
