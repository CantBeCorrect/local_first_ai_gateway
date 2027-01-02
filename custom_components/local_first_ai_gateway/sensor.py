from .health import assess
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.device_registry import DeviceInfo
from .entities import GatewayEntity
from .const import DOMAIN, PROFILE_NAMES
from . import frontend

class GatewayLocalSensor(SensorEntity):
    """HA-local sensor backed by integration runtime state without gateway polling."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({"languages", "sync_error", "prefer_local_intents_ok"})

    def __init__(self, entry, key, name, getter, attributes=None, precision=None, icon=None):
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Local First AI Gateway",
            manufacturer="Local First AI Gateway",
        )
        if precision is not None:
            self._attr_suggested_display_precision = precision
        if icon is not None:
            self._attr_icon = icon
        self._getter = getter
        self._attribute_getter = attributes

    async def async_added_to_hass(self):
        runtime = getattr(self._entry, "runtime_data", None)
        manager = getattr(runtime, "learned_sentences", None)
        if manager is not None:
            self.async_on_remove(manager.add_listener(self.async_write_ha_state))

    @property
    def native_value(self):
        runtime = getattr(self._entry, "runtime_data", None)
        return self._getter(runtime)

    @property
    def extra_state_attributes(self):
        runtime = getattr(self._entry, "runtime_data", None)
        return self._attribute_getter(runtime) if self._attribute_getter else None


class GatewaySensor(GatewayEntity, SensorEntity):
    # Queue changes can be frequent; never write request lists to recorder history.
    _unrecorded_attributes = frozenset({"sampled_at", "active_request", "waiting", "cloud_requests", "providers", "profiles", "models", "fallback_reasons", "sources", "jobs", "update_events", "loaded_models", "unloaded_models"})

    def __init__(self, entry, source, key, name, getter, attributes=None, unit=None, precision=None, icon=None, unit_getter=None):
        super().__init__(getattr(entry.runtime_data, source), entry, key, name)
        self._attr_native_unit_of_measurement = unit
        self._unit_getter = unit_getter
        if precision is not None:
            self._attr_suggested_display_precision = precision
        if icon is not None:
            self._attr_icon = icon
        self.getter = getter
        self.attribute_getter = attributes

    @property
    def native_unit_of_measurement(self):
        if self._unit_getter is not None and self.coordinator.data:
            return self._unit_getter(self.coordinator.data) or self._attr_native_unit_of_measurement
        return self._attr_native_unit_of_measurement

    @property
    def native_value(self):
        return self.getter(self.coordinator.data)

    @property
    def extra_state_attributes(self):
        return self.attribute_getter(self.coordinator.data) if self.attribute_getter else None


def queue_attributes(doc):
    return {"sampled_at": doc.get("sampledAt"), "queue_limit": doc["queueLimit"], "active": doc["active"], "active_request": doc["activeRequest"],
            "instant_queue_reserve": doc.get("instantQueueReserve"), "instant_displacements": doc.get("instantDisplacements"),
            "instant_rejections": doc.get("instantRejections"), "ready_queue": doc.get("readyQueue"),
            "displaced_queue": doc.get("displacedQueue"), "durable_queue": doc.get("durableQueue"), "voice_hold_remaining_seconds": doc.get("voiceHoldRemainingSeconds"), "voice_session_count": doc.get("voiceSessionCount"), "desktop_work_active": doc.get("desktopWorkActive"), "instant_restorations": doc.get("instantRestorations"), "waiting": doc["waiting"], "cloud_active": doc["cloudActive"], "cloud_requests": doc["cloudRequests"]}


def provider_attributes(doc):
    # Explicit public fields only, never raw config or credentials.
    keys = set(doc["configuredKeys"])
    providers = [{"id": p["id"], "enabled": p["enabled"], "key_configured": p["id"] in keys,
                  "concurrency": p["concurrency"], "daily_budget_cents": p.get("dailyBudgetCents"), "monthly_budget_cents": p.get("monthlyBudgetCents"), "models": [{"id": m["id"], "model": m["model"], "enabled": m["enabled"],
                      "input_usd_per_million": m.get("inputUsdPerMillion"), "output_usd_per_million": m.get("outputUsdPerMillion"), "daily_budget_cents": m.get("dailyBudgetCents"), "monthly_budget_cents": m.get("monthlyBudgetCents")} for m in p["models"]]}
                 for p in doc["settings"]["providers"]]
    profiles = {name: {"priority": p["priority"], "local_wait_seconds": p["localWaitSeconds"],
                       "allow_cloud": p["allowCloud"], "model_order": p["modelOrder"], "selection_strategy": p.get("selectionStrategy")}
                for name, p in doc["settings"]["profiles"].items() if name in (*PROFILE_NAMES, "balanced")}
    return {"providers": providers, "profiles": profiles, "budget_currency": doc["settings"].get("currency", "USD")}

def usage_value(period, route, key):
    return lambda d: d.get("usage", {}).get(period, {}).get(route, {}).get(key)


def usage_attributes(d, period="today"):
    data = d.get("usage", {}).get(period, {})
    return {"models": data.get("models", []), "fallback_reasons": data.get("fallbackReasons", {})}


async def async_setup_entry(hass, entry, async_add_entities):
    stats = []
    for period in ("today", "month"):
        for route in ("local", "cloud"):
            for key, suffix, unit, prec, ico in (
                ("attempts", "attempts", None, 0, "mdi:counter"),
                ("successes", "successes", None, 0, "mdi:check-circle-outline"),
                ("failures", "failures", None, 0, "mdi:alert-circle-outline"),
                ("averageLatencySeconds", "average_latency_seconds", "s", 2, "mdi:timer-outline"),
            ):
                stats.append(GatewaySensor(entry, "status", f"{route}_{period}_{suffix}", f"{route.capitalize()} {period} {suffix.replace('_', ' ')}", usage_value(period, route, key), unit=unit, precision=prec, icon=ico))
        def local_currency(d, period=period):
            return (
                d.get("usage", {}).get(period, {}).get("local", {}).get("localCostCurrency")
                or d.get("electricity", {}).get("currency")
                or d.get("usage", {}).get("displayCurrency")
                or "USD"
            )
        for key, suffix, prec, ico in (
            ("localActiveCost", "active_electricity_cost", 4, "mdi:flash-outline"),
            ("localWakeCooldownCost", "wake_cooldown_electricity_cost", 4, "mdi:power-sleep"),
            ("localBasePriceShare", "base_price_share", 4, "mdi:home-lightning-bolt-outline"),
            ("localTotalCost", "total_electricity_cost", 4, "mdi:lightning-bolt"),
        ):
            stats.append(GatewaySensor(entry, "status", f"local_{period}_{suffix}", f"Local {period} {suffix.replace('_', ' ')}", usage_value(period, "local", key), precision=prec, icon=ico, unit_getter=local_currency))
        for key, suffix, prec, ico in (
            ("localActiveKwh", "active_kwh", 4, "mdi:flash-outline"),
            ("localWakeCooldownKwh", "wake_cooldown_kwh", 4, "mdi:power-sleep"),
            ("localTotalKwh", "total_kwh", 4, "mdi:lightning-bolt-outline"),
        ):
            stats.append(GatewaySensor(entry, "status", f"local_{period}_{suffix}", f"Local {period} {suffix.replace('_', ' ')}", usage_value(period, "local", key), unit="kWh", precision=prec, icon=ico))
        for key, suffix, unit, prec, ico in (
            ("knownCostUsd", "known_cost_usd", "USD", 4, "mdi:currency-usd"),
            ("knownCostEur", "known_cost_eur", "EUR", 4, "mdi:currency-eur"),
            ("unknownCost", "unknown_cost", None, 0, "mdi:help-circle-outline"),
            ("inputTokens", "input_tokens", None, 0, "mdi:text-box-outline"),
            ("outputTokens", "output_tokens", None, 0, "mdi:text-box-check-outline"),
        ):
            stats.append(GatewaySensor(entry, "status", f"cloud_{period}_{suffix}", f"Cloud {period} {suffix.replace('_', ' ')}", usage_value(period, "cloud", key), (usage_attributes if period == "today" else (lambda d: usage_attributes(d, "month"))) if key in ("knownCostUsd", "knownCostEur") else None, unit, precision=prec, icon=ico))
    for key, name, ico in (
        ("waiting", "Waiting", "mdi:clock-outline"),
        ("running", "Running", "mdi:play-circle-outline"),
        ("completed", "Completed", "mdi:check-circle-outline"),
        ("terminal", "Terminal", "mdi:flag-checkered"),
    ):
        stats.append(GatewaySensor(entry, "status", f"deferred_{key}", f"Deferred {name.lower()}",
            lambda d, key=key: d.get("deferred", {}).get(key),
            (lambda d: {"jobs": d.get("deferred", {}).get("jobs", [])}) if key == "waiting" else None,
            precision=0, icon=ico))
    async_add_entities(stats + [
        GatewaySensor(entry, "status", "gaming_eviction_state", "Gaming eviction state", lambda d: d.get("gamingEviction", {}).get("state"), lambda d: d.get("gamingEviction", {}), icon="mdi:gamepad-variant-outline"),
        GatewaySensor(entry, "status", "desktop_protection_state", "Desktop protection state", lambda d: d.get("desktopProtection", {}).get("state"), lambda d: d.get("desktopProtection", {}), icon="mdi:shield-check-outline"),
        GatewaySensor(entry, "status", "external_gpu_utilization_percent", "External GPU utilization percent", lambda d: d.get("desktopProtection", {}).get("externalPercent"), unit="%", precision=0, icon="mdi:expansion-card-variant"),
        GatewaySensor(entry, "status", "managed_ollama_gpu_utilization_percent", "Managed Ollama GPU utilization percent", lambda d: d.get("desktopProtection", {}).get("managedOllamaPercent"), unit="%", precision=0, icon="mdi:chip"),
        GatewaySensor(entry, "status", "unidentified_gpu_utilization_percent", "Unidentified GPU utilization percent", lambda d: d.get("desktopProtection", {}).get("unidentifiedPercent"), unit="%", precision=0, icon="mdi:help-network-outline"),
        GatewaySensor(entry, "status", "protected_gpu_utilization_percent", "Protected GPU utilization percent", lambda d: d.get("desktopProtection", {}).get("protectedPercent"), unit="%", precision=0, icon="mdi:shield-outline"),
        GatewaySensor(entry, "status", "gpu_attribution_age_seconds", "GPU attribution age seconds", lambda d: d.get("desktopProtection", {}).get("ageSeconds"), unit="s", precision=0, icon="mdi:clock-outline"),
        GatewaySensor(entry, "status", "pool_vram_free_mib", "Pool VRAM free MiB", lambda d: (d["desktopProtection"]["vramTotalBytes"]-d["desktopProtection"]["vramUsedBytes"])/1048576 if d.get("desktopProtection", {}).get("vramTotalBytes") is not None and d.get("desktopProtection", {}).get("vramUsedBytes") is not None else None, unit="MiB", precision=0, icon="mdi:memory"),
        GatewaySensor(entry, "status", "pool_ram_free_mib", "Pool RAM free MiB", lambda d: (d["desktopProtection"]["ramTotalBytes"]-d["desktopProtection"]["ramUsedBytes"])/1048576 if d.get("desktopProtection", {}).get("ramTotalBytes") is not None and d.get("desktopProtection", {}).get("ramUsedBytes") is not None else None, unit="MiB", precision=0, icon="mdi:memory"),
        GatewaySensor(entry, "status", "usd_to_eur_rate", "USD to EUR rate", lambda d: d.get("exchangeRate", {}).get("usdToEur"), lambda d: d.get("exchangeRate", {}), precision=4, icon="mdi:swap-horizontal"),
        GatewaySensor(entry, "status", "electricity_status", "Electricity status", lambda d: "configured" if d.get("electricity", {}).get("configured") else "not_configured", lambda d: d.get("electricity", {}), icon="mdi:lightning-bolt-circle"),
        GatewaySensor(entry, "status", "pricing_unknown_models", "Pricing unknown models", lambda d: sum(m.get("quote", {}).get("input") is None or m.get("quote", {}).get("output") is None for m in d.get("pricing", {}).get("models", [])) if d.get("pricing") else None, lambda d: {"models": d.get("pricing", {}).get("models", []), "sources": d.get("pricing", {}).get("sources", [])}, precision=0, icon="mdi:tag-off-outline"),
        GatewaySensor(entry, "status", "pricing_stale_models", "Pricing stale models", lambda d: sum(m.get("quote", {}).get("stale") is True for m in d.get("pricing", {}).get("models", [])) if d.get("pricing") else None, precision=0, icon="mdi:tag-alert-outline"),
        GatewaySensor(entry, "status", "system_health", "System health", lambda d: assess(d)[0], icon="mdi:heart-pulse"),
        GatewaySensor(entry, "status", "ha_integration_version", "HA integration version", lambda d: frontend.get_version(), icon="mdi:tag-outline"),
        GatewaySensor(entry, "status", "agent_protocol_compatibility", "Agent protocol compatibility", lambda d: d.get("power", {}).get("agentProtocolCompatibility"), icon="mdi:handshake-outline"),
        GatewaySensor(entry, "status", "linux_last_verified_version", "Linux last verified version", lambda d: d.get("deployment", {}).get("linuxLastVerifiedVersion")),
        GatewaySensor(entry, "status", "windows_last_verified_version", "Windows last verified version", lambda d: d.get("deployment", {}).get("windowsLastVerifiedVersion")),
        GatewaySensor(entry, "status", "linux_certificate_fingerprint", "Linux certificate fingerprint", lambda d: d.get("deployment", {}).get("linuxCertificateFingerprint")),
        GatewaySensor(entry, "status", "windows_certificate_fingerprint", "Windows certificate fingerprint", lambda d: d.get("deployment", {}).get("windowsCertificateFingerprint")),
        GatewaySensor(entry, "status", "linux_certificate_expiry", "Linux certificate expiry", lambda d: d.get("deployment", {}).get("linuxCertificateExpiry")),
        GatewaySensor(entry, "status", "windows_certificate_expiry", "Windows certificate expiry", lambda d: d.get("deployment", {}).get("windowsCertificateExpiry")),
        GatewaySensor(entry, "status", "windows_updater_runtime_version", "Windows updater runtime version", lambda d: d.get("deployment", {}).get("windowsUpdaterRuntimeVersion")),
        GatewaySensor(entry, "status", "windows_failure_stage", "Windows failure stage", lambda d: d.get("deployment", {}).get("windowsFailureStage")),
        GatewaySensor(entry, "status", "update_security_events", "Update security events", lambda d: len(d.get("deployment", {}).get("updateEvents", [])), lambda d: {"update_events": d.get("deployment", {}).get("updateEvents", [])}, precision=0),
        GatewaySensor(entry, "status", "windows_installed_version", "Windows installed version", lambda d: d.get("deployment", {}).get("windowsInstalledVersion")),
        GatewaySensor(entry, "status", "windows_target_version", "Windows target version", lambda d: d.get("deployment", {}).get("windowsTargetVersion")),
        GatewaySensor(entry, "status", "windows_update_state", "Windows update state", lambda d: d.get("deployment", {}).get("windowsUpdateState")),
        GatewaySensor(entry, "status", "windows_last_update_check", "Windows last update check", lambda d: d.get("deployment", {}).get("windowsLastCheckUtc")),
        GatewaySensor(entry, "status", "installed_version", "Installed version", lambda d: d.get("deployment", {}).get("installedVersion")),
        GatewaySensor(entry, "status", "available_version", "Available version", lambda d: d.get("deployment", {}).get("availableVersion")),
        GatewaySensor(entry, "status", "failed_version", "Failed version", lambda d: d.get("deployment", {}).get("failedVersion")),
        GatewaySensor(entry, "status", "update_state", "Update state", lambda d: d.get("deployment", {}).get("updateState")),
        GatewaySensor(entry, "status", "last_update_check", "Last update check", lambda d: d.get("deployment", {}).get("lastCheckUtc")),
        GatewaySensor(entry, "status", "maintenance_remaining_seconds", "Maintenance remaining seconds", lambda d: d.get("deployment", {}).get("maintenanceRemainingSeconds"), unit="s", precision=0, icon="mdi:wrench-clock"),
        GatewaySensor(entry, "queue", "queue", "Queue", lambda d: d["queue"], queue_attributes, precision=0, icon="mdi:format-list-numbered"),
        GatewaySensor(entry, "queue", "voice_hold_remaining_seconds", "Voice hold remaining seconds", lambda d: d.get("voiceHoldRemainingSeconds"), precision=0, icon="mdi:microphone-outline"),
        GatewaySensor(entry, "queue", "voice_session_count", "Voice session count", lambda d: d.get("voiceSessionCount"), precision=0, icon="mdi:account-voice"),
        GatewaySensor(entry, "status", "voice_preparation_state", "Voice preparation state", lambda d: d.get("voicePreparation", {}).get("lastOutcome"), lambda d: d.get("voicePreparation", {}), icon="mdi:microphone-settings"),
        GatewaySensor(entry, "status", "voice_runs_total", "Voice runs total", lambda d: d.get("voiceTelemetry", {}).get("totalRuns"), lambda d: d.get("voiceTelemetry", {}), precision=0, icon="mdi:microphone-message"),
        GatewaySensor(entry, "status", "voice_p50_gateway_ms", "Voice p50 gateway ms", lambda d: d.get("voiceTelemetry", {}).get("percentiles", {}).get("gatewayTotalMs", {}).get("p50"), unit="ms", precision=0, icon="mdi:speedometer-medium"),
        GatewaySensor(entry, "status", "voice_p95_gateway_ms", "Voice p95 gateway ms", lambda d: d.get("voiceTelemetry", {}).get("percentiles", {}).get("gatewayTotalMs", {}).get("p95"), unit="ms", precision=0, icon="mdi:speedometer"),
        GatewaySensor(entry, "status", "audio_last_endpoint_reason", "Audio last endpoint reason", lambda d: d.get("audio", {}).get("lastEndpointReason"), lambda d: d.get("audio", {}), icon="mdi:waveform"),
        GatewaySensor(entry, "status", "audio_last_endpoint_latency_ms", "Audio last endpoint latency ms", lambda d: d.get("audio", {}).get("lastEndpointLatencyMs"), unit="ms", precision=0, icon="mdi:timer-outline"),
        GatewaySensor(entry, "status", "audio_last_stt_backend", "Audio last STT backend", lambda d: d.get("audio", {}).get("lastSttBackend"), icon="mdi:microphone-variant"),
        GatewaySensor(entry, "status", "audio_last_smart_turn_backend", "Audio last Smart Turn backend", lambda d: d.get("audio", {}).get("lastSmartTurnBackend"), icon="mdi:brain"),
        GatewaySensor(entry, "status", "runner_cancellation_evidence", "Runner cancellation evidence", lambda d: d.get("cancellationEvidence", {}).get("state"), lambda d: d.get("cancellationEvidence", {})),
        GatewaySensor(entry, "queue", "queue_capacity", "Queue capacity", lambda d: d["queueLimit"], precision=0),
        GatewaySensor(entry, "queue", "cloud_active", "Cloud active", lambda d: d["cloudActive"], precision=0, icon="mdi:cloud-sync-outline"),
        GatewaySensor(entry, "queue", "warmup_stage", "Warmup stage", lambda d: d["warmupStage"], icon="mdi:fire"),
        GatewaySensor(entry, "status", "runner_loaded_context", "Runner loaded context", lambda d: d.get("runnerContext", {}).get("loadedContext"), lambda d: d.get("runnerContext", {}), precision=0),
        GatewaySensor(entry, "status", "loaded_local_models", "Loaded local models", lambda d: sum(1 for m in d.get("localModels", []) if m.get("running")), lambda d: {"loaded_models": [m for m in d.get("localModels", []) if m.get("running")], "unloaded_models": [m["id"] for m in d.get("localModels", []) if not m.get("running")]}, precision=0, icon="mdi:brain"),
        GatewaySensor(entry, "status", "runner_requested_context", "Runner requested context", lambda d: d.get("runnerContext", {}).get("requestedContext"), precision=0),
        GatewaySensor(entry, "status", "runner_preparation_loads", "Runner preparation loads", lambda d: d.get("runnerContext", {}).get("preparationLoads"), precision=0),
        GatewaySensor(entry, "queue", "execution_route", "Execution route", lambda d: "local and cloud" if d["activeRequest"] and d["cloudActive"] else "local" if d["activeRequest"] else "cloud" if d["cloudActive"] else "warming" if d["active"] else "idle", icon="mdi:directions-fork"),
        GatewaySensor(entry, "settings", "configuration_revision", "Configuration revision", lambda d: d["revision"], precision=0),
        GatewaySensor(entry, "settings", "providers", "Providers", lambda d: len(d["settings"]["providers"]), provider_attributes, precision=0, icon="mdi:cloud-outline"),
        GatewaySensor(entry, "settings", "cloud_models", "Cloud models", lambda d: sum(len(p["models"]) for p in d["settings"]["providers"]), precision=0, icon="mdi:cloud-tags"),
        GatewaySensor(entry, "status", "power_ownership_state", "Power ownership state", lambda d: d.get("power", {}).get("ownershipState")),
        GatewaySensor(entry, "status", "power_ownership_reason", "Power ownership reason", lambda d: d.get("power", {}).get("ownershipReason")),
        GatewaySensor(entry, "status", "power_wake_id", "Power wake id", lambda d: d.get("power", {}).get("wakeId")),
        GatewaySensor(entry, "status", "power_transition_id", "Power transition id", lambda d: d.get("power", {}).get("transitionId")),
        GatewaySensor(entry, "status", "agent_safety_state", "Agent safety state", lambda d: d.get("power", {}).get("agentSafetyState")),
        GatewaySensor(entry, "status", "agent_safety_reason", "Agent safety reason", lambda d: d.get("power", {}).get("agentSafetyReason")),
        GatewaySensor(entry, "status", "agent_protocol_version", "Agent protocol version", lambda d: d.get("power", {}).get("agentProtocolVersion")),
        GatewaySensor(entry, "status", "power_manual_block_reason", "Power manual block reason", lambda d: d.get("power", {}).get("manualPowerBlockReason")),
        GatewaySensor(entry, "status", "power_previous_state", "Power previous state", lambda d: d.get("power", {}).get("previousState")),
        GatewaySensor(entry, "status", "power_restore_block_reason", "Power restore block reason", lambda d: d.get("power", {}).get("restoreBlockReason")),
        GatewaySensor(entry, "status", "power_restore_eligible_action", "Power restore eligible action", lambda d: d.get("power", {}).get("restoreEligibleAction")),
        GatewaySensor(entry, "status", "power_restore_countdown_seconds", "Power restore countdown seconds", lambda d: d.get("power", {}).get("restoreCountdownSeconds"), unit="s", precision=0),
        GatewaySensor(entry, "status", "power_last_action", "Power last action", lambda d: d.get("power", {}).get("lastAction")),
        GatewaySensor(entry, "status", "agent_last_seen_seconds", "Agent last seen seconds", lambda d: d.get("power", {}).get("agentLastSeenSeconds"), precision=0),
        GatewaySensor(entry, "status", "power_observed_idle_seconds", "Power observed idle seconds", lambda d: d.get("power", {}).get("idleSeconds"), precision=0),
        GatewayLocalSensor(
            entry,
            "learned_sentence_recommendations",
            "Learned sentence recommendations",
            lambda rt: rt.learned_sentences.sensor_value() if getattr(rt, "learned_sentences", None) else 0,
            lambda rt: rt.learned_sentences.sensor_attributes() if getattr(rt, "learned_sentences", None) else {},
            precision=0,
            icon="mdi:lightbulb-auto-outline",
        ),
    ])
