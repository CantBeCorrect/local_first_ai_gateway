from homeassistant.components.sensor import SensorEntity
from .entities import GatewayEntity
from .const import PROFILE_NAMES

class GatewaySensor(GatewayEntity, SensorEntity):
    # Queue changes can be frequent; never write request lists to recorder history.
    _unrecorded_attributes = frozenset({"active_request", "waiting", "cloud_requests", "providers", "profiles"})

    def __init__(self, entry, source, key, name, getter, attributes=None):
        super().__init__(getattr(entry.runtime_data, source), entry, key, name)
        self.getter = getter
        self.attribute_getter = attributes

    @property
    def native_value(self):
        return self.getter(self.coordinator.data)

    @property
    def extra_state_attributes(self):
        return self.attribute_getter(self.coordinator.data) if self.attribute_getter else None


def queue_attributes(doc):
    return {"queue_limit": doc["queueLimit"], "active": doc["active"], "active_request": doc["activeRequest"],
            "waiting": doc["waiting"], "cloud_active": doc["cloudActive"], "cloud_requests": doc["cloudRequests"]}


def provider_attributes(doc):
    # Explicit public fields only, never raw config or credentials.
    keys = set(doc["configuredKeys"])
    providers = [{"id": p["id"], "enabled": p["enabled"], "key_configured": p["id"] in keys,
                  "concurrency": p["concurrency"], "models": [{"id": m["id"], "model": m["model"], "enabled": m["enabled"]} for m in p["models"]]}
                 for p in doc["settings"]["providers"]]
    profiles = {name: {"priority": p["priority"], "local_wait_seconds": p["localWaitSeconds"],
                       "allow_cloud": p["allowCloud"], "model_order": p["modelOrder"]}
                for name, p in doc["settings"]["profiles"].items() if name in PROFILE_NAMES}
    return {"providers": providers, "profiles": profiles}

async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([
        GatewaySensor(entry, "queue", "queue", "Queue", lambda d: d["queue"], queue_attributes),
        GatewaySensor(entry, "queue", "queue_capacity", "Queue capacity", lambda d: d["queueLimit"]),
        GatewaySensor(entry, "queue", "cloud_active", "Cloud active", lambda d: d["cloudActive"]),
        GatewaySensor(entry, "queue", "warmup_stage", "Warmup stage", lambda d: d["warmupStage"]),
        GatewaySensor(entry, "queue", "execution_route", "Execution route", lambda d: "local and cloud" if d["activeRequest"] and d["cloudActive"] else "local" if d["activeRequest"] else "cloud" if d["cloudActive"] else "warming" if d["active"] else "idle"),
        GatewaySensor(entry, "settings", "configuration_revision", "Configuration revision", lambda d: d["revision"]),
        GatewaySensor(entry, "settings", "providers", "Providers", lambda d: len(d["settings"]["providers"]), provider_attributes),
        GatewaySensor(entry, "settings", "cloud_models", "Cloud models", lambda d: sum(len(p["models"]) for p in d["settings"]["providers"])),
        GatewaySensor(entry, "status", "power_previous_state", "Power previous state", lambda d: d.get("power", {}).get("previousState")),
        GatewaySensor(entry, "status", "power_last_action", "Power last action", lambda d: d.get("power", {}).get("lastAction")),
        GatewaySensor(entry, "status", "agent_last_seen_seconds", "Agent last seen seconds", lambda d: d.get("power", {}).get("agentLastSeenSeconds")),
        GatewaySensor(entry, "status", "power_observed_idle_seconds", "Power observed idle seconds", lambda d: d.get("power", {}).get("idleSeconds")),
    ])
