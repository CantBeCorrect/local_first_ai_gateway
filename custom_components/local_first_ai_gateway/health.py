"""Conservative health classification shared by repairs and diagnostics."""
from datetime import datetime, timezone

FAILURES = {"failed", "recovery_required", "signature_failed", "updater_refresh_failed"}
ISSUES = ("gateway_unreachable", "linux_update_failed", "windows_update_failed", "signature_failed", "protocol_incompatible", "certificate_expiring", "certificate_mismatch", "version_mismatch", "active_model_missing", "model_job_failed")

def assess(status, now=None):
    now = now or datetime.now(timezone.utc)
    power, deploy = status.get("power", {}), status.get("deployment", {})
    issues = set()
    linux_state, windows_state = deploy.get("updateState"), deploy.get("windowsUpdateState")
    if linux_state in FAILURES: issues.add("linux_update_failed")
    if windows_state in FAILURES: issues.add("windows_update_failed")
    if "signature_failed" in (linux_state, windows_state): issues.add("signature_failed")
    events = deploy.get("updateEvents", [])
    if isinstance(events, list):
        for component, state in (("linux", linux_state), ("windows", windows_state)):
            last = next((e for e in events if isinstance(e, dict) and e.get("component") == component), {})
            if state not in {"installed", "up_to_date"} and last.get("state") in FAILURES:
                issues.add(component + "_update_failed")
                if last.get("state") == "signature_failed": issues.add("signature_failed")
    model_health = status.get("modelHealth", {})
    if model_health.get("activeModelMissing") is True: issues.add("active_model_missing")
    if model_health.get("jobFailed") is True: issues.add("model_job_failed")
    if power.get("agentProtocolCompatibility") == "incompatible": issues.add("protocol_incompatible")
    for key in ("linuxCertificateExpiry", "windowsCertificateExpiry"):
        try:
            expiry = datetime.fromisoformat(str(deploy.get(key)).replace("Z", "+00:00"))
            if expiry.tzinfo is not None and (expiry - now).total_seconds() <= 30*86400: issues.add("certificate_expiring")
        except (ValueError, TypeError, OverflowError): pass
    linux_fp, windows_fp = deploy.get("linuxCertificateFingerprint"), deploy.get("windowsCertificateFingerprint")
    if isinstance(linux_fp, str) and isinstance(windows_fp, str) and linux_fp and windows_fp and linux_fp.lower() != windows_fp.lower(): issues.add("certificate_mismatch")
    installed, agent = deploy.get("installedVersion"), deploy.get("windowsInstalledVersion")
    mismatch = bool(installed and agent and installed != agent and power.get("agentOnline") is True)
    # A sleeping PC is normal. Version skew during a healthy deployment is not an immediate repair.
    if mismatch: issues.add("version_mismatch")
    if issues - {"version_mismatch"}: health = "degraded"
    elif deploy.get("deploymentActive") or deploy.get("windowsUpdateActive"): health = "updating"
    elif mismatch: health = "version_skew"
    elif power.get("agentOnline") is True and not status.get("ollamaReachable"): health = "degraded"
    else: health = "ready" if status.get("ollamaReachable") else "local_standby"
    return health, issues

def diagnostics(status):
    # Explicit safe field allowlists; exclude conversations, requests, credentials, IPs, provider IDs and transition IDs.
    sections = {
        "desktopProtection": ("state", "blockLocal", "externalPercent", "managedOllamaPercent", "unidentifiedPercent", "protectedPercent", "attributionVersion", "ageSeconds", "reason", "vramTotalBytes", "vramUsedBytes", "ramTotalBytes", "ramUsedBytes", "memoryBreakdown"),
        "power": ("agentConfigured", "agentOnline", "agentProtocolVersion", "agentProtocolCompatibility", "agentVersion", "agentSafetyState", "agentSafetyReason", "ownershipState", "ownershipReason", "restoreBlockReason", "restoreEligibleAction", "restoreCountdownSeconds", "previousState"),
        "deployment": ("installedVersion", "availableVersion", "failedVersion", "updateState", "lastCheckUtc", "windowsInstalledVersion", "windowsTargetVersion", "windowsUpdateState", "windowsLastCheckUtc", "windowsUpdateActive", "windowsLastVerifiedVersion", "linuxLastVerifiedVersion", "linuxCertificateFingerprint", "windowsCertificateFingerprint", "linuxCertificateExpiry", "windowsCertificateExpiry", "windowsUpdaterRuntimeVersion", "windowsFailureStage", "deploymentActive", "maintenanceActive"),
    }
    result = {key: {k: status.get(key, {}).get(k) for k in keys} for key, keys in sections.items()}
    result.update({k: status.get(k) for k in ("ollamaReachable", "cloudEnabled", "inferenceAuthRequired")})
    events = status.get("deployment", {}).get("updateEvents", [])
    result["update_events"] = [{k: v.get(k) for k in ("timestamp", "component", "state", "version")} for v in events[:100] if isinstance(v, dict)] if isinstance(events, list) else []
    result["health"], issues = assess(status)
    result["issues"] = sorted(issues)
    return result


def dashboard_checks(status, queue, document):
    """Return only diagnostic flags. No provider, queue or conversation payloads."""
    power = (status or {}).get("power", {})
    settings = (document or {}).get("settings", {})
    keys = (document or {}).get("configuredKeys", [])
    providers = [p for p in settings.get("providers", []) if p.get("enabled")]
    cloud_ready = bool(settings.get("localModel")) and all(p["id"] in keys for p in providers) and any(
        m.get("enabled") for p in providers for m in p.get("models", [])
    )
    return {
        "gateway": status is not None,
        "ollama": (status or {}).get("ollamaReachable"),
        "ready": (queue or {}).get("localModelReady"),
        "missing": (status or {}).get("modelHealth", {}).get("activeModelMissing"),
        "protected": (status or {}).get("desktopProtection", {}).get("blockLocal"),
        "agent_configured": power.get("agentConfigured"),
        "agent_online": power.get("agentOnline"),
        "incompatible": power.get("agentProtocolCompatibility") == "incompatible",
        "cloud": settings.get("cloudEnabled"),
        "cloud_ready": cloud_ready if document is not None else None,
        "inference": settings.get("inferenceEnabled"),
    }
