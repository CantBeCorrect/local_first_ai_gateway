from homeassistant.components.text import TextEntity, TextMode
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import slugify

from .dynamic_entities.scope import ENTITY_ID_RE
from .entity_lists import LIST_KEYS, edit_list, members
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


class GatewayListText(GatewayOptionText):
    """Short edits on the device, full multi-select via the list action."""

    def __init__(self, entry, spec):
        super().__init__(entry, spec)
        self._members = members(entry.options, spec.option_key)
        self._attr_extra_state_attributes = {"list_revision": 0}

    async def _options_updated(self, hass, entry):
        # Notify the card even when a replacement keeps the same count.
        current = members(entry.options, self.spec.option_key)
        if current != self._members:
            self._members = current
            self._attr_extra_state_attributes = {
                "list_revision": self._attr_extra_state_attributes["list_revision"] + 1
            }
            self.async_write_ha_state()

    @property
    def native_value(self):
        # Never put private membership or a truncated list in recorder state.
        return f"{len(members(self._entry.options, self.spec.option_key))} selected"

    async def async_set_value(self, value):
        await self._require_admin()
        value = value.strip()
        if value == self.native_value:
            return
        if not value.startswith(("+", "-")):
            raise HomeAssistantError("Use +entity.id to add or -entity.id to remove. Separate IDs with commas.")
        try:
            updated = edit_list(self._entry.options, self.spec.option_key,
                                "add" if value[0] == "+" else "remove", value[1:].split(","))
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from None
        self.hass.config_entries.async_update_entry(self._entry, options=updated)
        await self._options_updated(self.hass, self._entry)


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [GatewayText(entry, spec) for spec in SETTINGS if spec.kind == "text"]
    for spec in OPTION_SETTINGS:
        if spec.kind == "text":
            cls = GatewayListText if spec.option_key in LIST_KEYS else GatewayOptionText
            entities.append(cls(entry, spec))
    async_add_entities(entities)
