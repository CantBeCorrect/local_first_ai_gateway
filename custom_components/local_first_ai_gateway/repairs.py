"""Native HA repair issues; one issue per entry and condition, cleared on recovery."""
from time import monotonic
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from .const import DOMAIN
from .health import ISSUES, assess

ARBITRATION_DEGRADED_ISSUE = "satellite_arbitration_degraded"


def report_arbitration_degraded(hass, entry_id: str, degraded: bool, *, reason: str = "") -> None:
    """Create or clear the HA repair warning when active satellite arbitration is degraded."""
    issue_id = f"{entry_id}_{ARBITRATION_DEGRADED_ISSUE}"
    if degraded:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ARBITRATION_DEGRADED_ISSUE,
            translation_placeholders={"reason": reason or "unknown"},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def register_repairs(hass, entry):
    coordinator = entry.runtime_data.status
    active = set()
    cancel_offline = None
    mismatch_since = None
    initialized = False

    def reconcile(wanted, full=False):
        nonlocal active, initialized
        for key in wanted - active:
            ir.async_create_issue(hass, DOMAIN, f"{entry.entry_id}_{key}", is_fixable=False,
                severity=ir.IssueSeverity.ERROR if key in {"signature_failed", "protocol_incompatible", "certificate_mismatch"} else ir.IssueSeverity.WARNING,
                translation_key=key)
        for key in ((set(ISSUES) if full and not initialized else active) - wanted):
            ir.async_delete_issue(hass, DOMAIN, f"{entry.entry_id}_{key}")
        if full: initialized = True
        active = wanted

    @callback
    def offline_expired(_now):
        nonlocal cancel_offline
        cancel_offline = None
        if not coordinator.last_update_success: reconcile(active | {"gateway_unreachable"})

    @callback
    def refresh():
        nonlocal cancel_offline, mismatch_since
        if not coordinator.last_update_success:
            if cancel_offline is None and "gateway_unreachable" not in active:
                cancel_offline = async_call_later(hass, 45, offline_expired)
            return
        if cancel_offline is not None:
            cancel_offline(); cancel_offline = None
        _, wanted = assess(coordinator.data or {})
        if "version_mismatch" in wanted:
            if mismatch_since is None: mismatch_since = monotonic()
            if monotonic() - mismatch_since < 900: wanted.discard("version_mismatch")
        else: mismatch_since = None
        # An update recheck is not evidence that an earlier security failure is resolved.
        if "active_model_missing" in active and (coordinator.data or {}).get("modelHealth", {}).get("inventoryFresh") is not True: wanted.add("active_model_missing")
        deployment = (coordinator.data or {}).get("deployment", {})
        pending = {None, "checking", "downloading", "deferred", "installing", "disabled", "skipped"}
        if "linux_update_failed" in active and deployment.get("updateState") in pending: wanted.add("linux_update_failed")
        if "windows_update_failed" in active and deployment.get("windowsUpdateState") in pending: wanted.add("windows_update_failed")
        if "signature_failed" in active and ({"linux_update_failed", "windows_update_failed"} & wanted): wanted.add("signature_failed")
        reconcile(wanted, full=True)

    remove = coordinator.async_add_listener(refresh)
    refresh()
    @callback
    def unload():
        remove()
        if cancel_offline is not None: cancel_offline()
        for key in ISSUES: ir.async_delete_issue(hass, DOMAIN, f"{entry.entry_id}_{key}")
        ir.async_delete_issue(hass, DOMAIN, f"{entry.entry_id}_{ARBITRATION_DEGRADED_ISSUE}")
    entry.async_on_unload(unload)
