from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass
from .entities import GatewayEntity

class GatewayBinarySensor(GatewayEntity, BinarySensorEntity):
    def __init__(self, entry, source, key, name, getter, device_class=None):
        super().__init__(getattr(entry.runtime_data, source), entry, key, name)
        self.getter = getter
        self._attr_device_class = device_class

    @property
    def is_on(self):
        return self.getter(self.coordinator.data)


class GatewayConnectivity(GatewayBinarySensor):
    @property
    def available(self):
        # Distinguish gateway being unreachable from unknown downstream status.
        return True

    @property
    def is_on(self):
        return self.coordinator.last_update_success

async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([
        GatewayConnectivity(entry, "queue", "connected", "Connected", lambda d: True, BinarySensorDeviceClass.CONNECTIVITY),
        GatewayBinarySensor(entry, "status", "ollama_reachable", "Ollama reachable", lambda d: d["ollamaReachable"], BinarySensorDeviceClass.CONNECTIVITY),
        GatewayBinarySensor(entry, "queue", "local_model_ready", "Local model ready", lambda d: d["localModelReady"]),
        GatewayBinarySensor(entry, "queue", "active", "Active", lambda d: d["active"]),
    ])
