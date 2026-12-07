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
        GatewayBinarySensor(entry, "status", "deferred_store_healthy", "Deferred store healthy", lambda d: d.get("deferred", {}).get("healthy")),
        GatewayBinarySensor(entry, "status", "maintenance_active", "Maintenance active", lambda d: d.get("deployment", {}).get("maintenanceActive")),
        GatewayBinarySensor(entry, "status", "windows_update_active", "Windows update active", lambda d: d.get("deployment", {}).get("windowsUpdateActive")),
        GatewayBinarySensor(entry, "status", "deployment_active", "Deployment active", lambda d: d.get("deployment", {}).get("deploymentActive")),
        GatewayBinarySensor(entry, "status", "update_check_requested", "Update check requested", lambda d: d.get("deployment", {}).get("checkRequested")),
        GatewayBinarySensor(entry, "status", "usage_ledger_healthy", "Usage ledger healthy", lambda d: d.get("usage", {}).get("healthy")),
        GatewayBinarySensor(entry, "status", "cloud_daily_budget_reached", "Cloud daily budget reached", lambda d: d.get("usage", {}).get("dailyBudgetReached")),
        GatewayBinarySensor(entry, "status", "cloud_monthly_budget_reached", "Cloud monthly budget reached", lambda d: d.get("usage", {}).get("monthlyBudgetReached")),
        GatewayConnectivity(entry, "queue", "connected", "Connected", lambda d: True, BinarySensorDeviceClass.CONNECTIVITY),
        GatewayBinarySensor(entry, "status", "ollama_reachable", "Ollama reachable", lambda d: d["ollamaReachable"], BinarySensorDeviceClass.CONNECTIVITY),
        GatewayBinarySensor(entry, "queue", "local_model_ready", "Local model ready", lambda d: d["localModelReady"]),
        GatewayBinarySensor(entry, "queue", "active", "Active", lambda d: d["active"]),
        GatewayBinarySensor(entry, "status", "agent_configured", "Agent configured", lambda d: d.get("power", {}).get("agentConfigured")),
        GatewayBinarySensor(entry, "status", "agent_online", "Agent online", lambda d: d.get("power", {}).get("agentOnline"), BinarySensorDeviceClass.CONNECTIVITY),
        GatewayBinarySensor(entry, "status", "agent_raw_safe_to_restore", "Agent raw safe to restore", lambda d: d.get("power", {}).get("agentRawSafeToRestore")),
        GatewayBinarySensor(entry, "status", "wake_claimed", "Wake claimed", lambda d: d.get("power", {}).get("wakeClaimed")),
        GatewayBinarySensor(entry, "status", "safe_to_restore", "Safe to restore", lambda d: d.get("power", {}).get("safeToRestore")),
        GatewayBinarySensor(entry, "status", "inhibition_active", "Inhibition active", lambda d: d.get("power", {}).get("inhibitionActive")),
        GatewayBinarySensor(entry, "status", "agent_ollama_reachable", "Agent Ollama reachable", lambda d: d.get("power", {}).get("agentOllamaReachable"), BinarySensorDeviceClass.CONNECTIVITY),
        GatewayBinarySensor(entry, "status", "inference_auth_required", "Inference auth required", lambda d: d.get("inferenceAuthRequired")),
        GatewayBinarySensor(entry, "status", "manual_restore_requested", "Manual restore requested", lambda d: d.get("power", {}).get("manualRestoreRequested")),
        GatewayBinarySensor(entry, "status", "power_transition_pending", "Power transition pending", lambda d: d.get("power", {}).get("transitionPending")),
    ])
