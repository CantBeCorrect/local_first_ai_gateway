"""One declarative list for all editable fields supported by broker v1.1."""
from dataclasses import dataclass
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN, PROFILE_NAMES, PRIORITIES


@dataclass(frozen=True)
class Setting:
    key: str
    name: str
    path: tuple[str, ...]
    kind: str
    minimum: int = 0
    maximum: int = 0
    unit: str | None = None
    choices: tuple[str, ...] = ()


def number(key, name, field, minimum, maximum, unit="s"):
    return Setting(key, name, (field,), "number", minimum, maximum, unit)


SETTINGS = [
    Setting("speculative_handover_enabled", "Speculative handover enabled", ("speculativeHandoverEnabled",), "switch"),
    Setting("conversation_affinity_enabled", "Conversation affinity enabled", ("conversationAffinityEnabled",), "switch"),
    number("cloud_penalty_percent", "Cloud penalty percent", "cloudPenaltyPercent", 0, 100, "%"),
    number("max_cloud_grace_milliseconds", "Max cloud grace milliseconds", "maxCloudGraceMilliseconds", 0, 10000, "ms"),
    number("local_fallback_milliseconds", "Local fallback milliseconds", "localFallbackMilliseconds", 0, 60000, "ms"),
    number('local_generation_stall_seconds', 'Local generation stall seconds', 'localGenerationStallSeconds', 1, 120, 's'),
    number('local_maximum_execution_seconds', 'Local maximum execution seconds', 'localMaximumExecutionSeconds', 1, 1800, 's'),
    number('local_affinity_failure_tolerance', 'Local affinity failure tolerance', 'localAffinityFailureTolerance', 1, 10, None),
    number('readiness_failure_tolerance', 'Readiness failure tolerance', 'readinessFailureTolerance', 1, 10, None),
    Setting("retain_affinity_on_cloud_win", "Retain affinity on cloud win", ("retainAffinityOnCloudWin",), "switch"),
    number("handover_queue_wait_milliseconds", "Handover queue wait milliseconds", "handoverQueueWaitMilliseconds", 0, 60000, "ms"),
    number("handover_loser_warmup_milliseconds", "Handover loser warmup milliseconds", "handoverLoserWarmupMilliseconds", 0, 60000, "ms"),
    number("conversation_affinity_minutes", "Conversation affinity minutes", "conversationAffinityMinutes", 1, 240, "min"),
    Setting("history_enabled", "History enabled", ("historyEnabled",), "switch"),
    Setting("history_content_enabled", "History content enabled", ("historyContentEnabled",), "switch"),
    Setting("history_infer_conversations", "History infer conversations", ("historyInferConversations",), "switch"),
    number("history_retention_days", "History retention days", "historyRetentionDays", 1, 365, "d"),
    number("history_max_rows", "History max rows", "historyMaxRows", 100, 100000, None),
    Setting("deferred_enabled", "Deferred enabled", ("deferredEnabled",), "switch"),
    Setting("deferred_wake_at_deadline", "Deferred wake at deadline", ("deferredWakeAtDeadline",), "switch"),
    number("deferred_capacity", "Deferred capacity", "deferredCapacity", 1, 128, None),
    number("deferred_default_wait_seconds", "Deferred default wait seconds", "deferredDefaultWaitSeconds", 1, 604800),
    number("deferred_deadline_grace_seconds", "Deferred deadline grace seconds", "deferredDeadlineGraceSeconds", 1, 3600),
    number("deferred_poll_seconds", "Deferred poll seconds", "deferredPollSeconds", 1, 60),
    number("deferred_execution_timeout_seconds", "Deferred execution timeout seconds", "deferredExecutionTimeoutSeconds", 1, 1800),
    number("deferred_retention_hours", "Deferred retention hours", "deferredRetentionHours", 1, 720, "h"),
    number("deferred_max_output_tokens", "Deferred max output tokens", "deferredMaxOutputTokens", 1, 32768, None),
    number("queue_limit", "Queue limit", "queueLimit", 0, 1024, None),
    number("priority_aging_seconds", "Priority aging seconds", "priorityAgingSeconds", 1, 3600),
    Setting("default_priority", "Default priority", ("defaultPriority",), "select", choices=PRIORITIES),
    Setting("inference_enabled", "Inference enabled", ("inferenceEnabled",), "switch"),
    number("metadata_cache_seconds", "Metadata cache seconds", "metadataCacheSeconds", 0, 86400),
    number("probe_timeout_seconds", "Probe timeout seconds", "probeTimeoutSeconds", 1, 60),
    number("metadata_timeout_seconds", "Metadata timeout seconds", "metadataTimeoutSeconds", 1, 60),
    Setting("wake_enabled", "Wake enabled", ("wakeEnabled",), "switch"),
    number("wake_timeout_seconds", "Wake timeout seconds", "wakeTimeoutSeconds", 1, 1800),
    number("wake_retry_seconds", "Wake retry seconds", "wakeRetrySeconds", 1, 120),
    number("wake_poll_seconds", "Wake poll seconds", "wakePollSeconds", 1, 60),
    Setting("local_model", "Local model", ("localModel",), "text"),
    Setting("cloud_enabled", "Cloud enabled", ("cloudEnabled",), "switch"),
    number("keep_alive_seconds", "Keep alive seconds", "keepAliveSeconds", 1, 3600),
    number("warmup_timeout_seconds", "Warmup timeout seconds", "warmupTimeoutSeconds", 1, 1800),
    number("warmup_cooldown_seconds", "Warmup cooldown seconds", "warmupCooldownSeconds", 0, 3600),
    number("readiness_poll_seconds", "Readiness poll seconds", "readinessPollSeconds", 1, 60),
    number("cloud_timeout_seconds", "Cloud timeout seconds", "cloudTimeoutSeconds", 1, 600),
    number("cloud_daily_budget_cents", "Cloud daily budget cents", "cloudDailyBudgetCents", 0, 10000000, None),
    number("cloud_monthly_budget_cents", "Cloud monthly budget cents", "cloudMonthlyBudgetCents", 0, 10000000, None),
    number("usage_retention_days", "Usage retention days", "usageRetentionDays", 32, 366, "d"),
    number("cost_input_weight", "Cost input weight", "costInputWeight", 1, 100, None),
    Setting("automatic_pricing_enabled", "Automatic pricing enabled", ("automaticPricingEnabled",), "switch"),
    number("pricing_refresh_hours", "Pricing refresh hours", "pricingRefreshHours", 1, 168, "h"),
    number("pricing_max_age_hours", "Pricing max age hours", "pricingMaxAgeHours", 1, 720, "h"),
    number("maintenance_lease_seconds", "Maintenance lease seconds", "maintenanceLeaseSeconds", 30, 3600),
    number("windows_update_check_interval_seconds", "Windows update check interval seconds", "windowsUpdateCheckIntervalSeconds", 60, 900),
    Setting("windows_update_before_restore", "Windows update before restore", ("windowsUpdateBeforeRestore",), "switch"),
    Setting("windows_automatic_updates_enabled", "Windows automatic updates enabled", ("windowsAutomaticUpdatesEnabled",), "switch"),
    Setting("automatic_updates_enabled", "Automatic updates enabled", ("automaticUpdatesEnabled",), "switch"),
    number("update_check_interval_seconds", "Update check interval seconds", "updateCheckIntervalSeconds", 60, 86400),
    number("cloud_concurrency", "Cloud concurrency", "cloudConcurrency", 1, 64, None),
    Setting("power_management_enabled", "Power management enabled", ("powerManagementEnabled",), "switch"),
    Setting("power_restore_policy", "Power restore policy", ("powerRestorePolicy",), "select", choices=("never", "restore_sleep_only", "restore_previous")),
    number("power_idle_seconds", "Power idle seconds", "powerIdleSeconds", 10, 7200),
    number("power_minimum_awake_seconds", "Power minimum awake seconds", "powerMinimumAwakeSeconds", 0, 7200),
    number("power_agent_poll_seconds", "Power agent poll seconds", "powerAgentPollSeconds", 1, 10),
    number("power_lease_seconds", "Power lease seconds", "powerLeaseSeconds", 15, 300),
    number("power_wake_claim_seconds", "Power wake claim seconds", "powerWakeClaimSeconds", 30, 1800),
    number("power_transition_seconds", "Power transition seconds", "powerTransitionSeconds", 10, 120),
]
for profile in PROFILE_NAMES:
    key = profile.replace("-", "_")
    name = profile.replace("-", " ").capitalize()
    SETTINGS.extend([
        Setting(f"{key}_priority", f"{name} priority", ("profiles", profile, "priority"), "select", choices=PRIORITIES),
        Setting(f"{key}_local_wait_seconds", f"{name} local wait seconds", ("profiles", profile, "localWaitSeconds"), "number", 1 if profile.startswith("private") else 0, 1800, "s"),
    ])
    if not profile.startswith("private"):
        SETTINGS.append(Setting(f"{key}_allow_cloud", f"{name} allow cloud", ("profiles", profile, "allowCloud"), "switch"))
        SETTINGS.append(Setting(f"{key}_selection_strategy", f"{name} selection strategy", ("profiles", profile, "selectionStrategy"), "select", choices=("ordered", "cheapest", "fastest")))


class GatewayEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, key, name):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Local First AI Gateway", manufacturer="Local First AI Gateway")


class SettingEntity(GatewayEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry, spec):
        super().__init__(entry.runtime_data.settings, entry, spec.key, spec.name)
        self.spec = spec

    @property
    def value(self):
        value = (self.coordinator.data or {}).get("settings", {})
        for part in self.spec.path:
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value

    @property
    def available(self):
        # Allow HA and broker releases to be installed in either order.
        return super().available and self.value is not None

    async def set_value(self, value):
        await self.coordinator.set_field(self.spec.path, value)
