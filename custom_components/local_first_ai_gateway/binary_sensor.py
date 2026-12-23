from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass
from homeassistant.helpers.device_registry import DeviceInfo
from .const import DOMAIN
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

class VoiceProgressCueBinarySensor(BinarySensorEntity):
    """Visual indicator active while a voice satellite is waiting on a slow tool/intent turn."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, entry, manager):
        self._manager = manager
        self._attr_unique_id = f"{entry.entry_id}_voice_progress_cue_active"
        self._attr_name = "Voice progress cue active"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Local First AI Gateway",
            manufacturer="Local First AI Gateway",
        )

    @property
    def is_on(self):
        return bool(self._manager.active_satellites)

    @property
    def extra_state_attributes(self):
        return {
            "active_satellites": sorted(self._manager.active_satellites),
            "threshold_ms": self._manager.threshold_ms,
            "sound": self._manager.sound,
        }

    async def async_added_to_hass(self):
        self.async_on_remove(self._manager.add_listener(self.async_write_ha_state))


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [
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
        GatewayBinarySensor(entry, "status", "audio_gpu_tse_active", "Audio GPU TSE active", lambda d: d.get("audio", {}).get("gpuTseActive")),
        GatewayBinarySensor(entry, "status", "audio_desktop_stt_ready", "Audio desktop STT ready", lambda d: d.get("audio", {}).get("desktopSttReady")),
    ]
    progress_cue = getattr(getattr(entry, "runtime_data", None), "progress_cue", None)
    if progress_cue is not None:
        entities.append(VoiceProgressCueBinarySensor(entry, progress_cue))
    async_add_entities(entities)
