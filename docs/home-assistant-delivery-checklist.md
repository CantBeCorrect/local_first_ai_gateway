# Local First AI Gateway — Home Assistant delivery checklist

Status: cumulative requirements for the final Home Assistant delivery, established during v0.2.0 planning. This is a specification, not a ready-to-install package. Update it as broker endpoints, schemas and integration entities are implemented. The user owns all Git commits; do not create PRs or modify the remote repository.

## Final deliverables (required before project completion)

- One complete Home Assistant YAML package, e.g. `packages/local_first_ai_gateway.yaml`, containing all YAML-defined helpers, template entities, automations, scripts and other necessary YAML configuration for the final gateway version.
- A dedicated Home Assistant custom integration (`custom_components/local_first_ai_gateway/`) with config flow, native entities, actions and documentation as appropriate. Do not duplicate integration-owned entities in the YAML package. Bundle all needed files and provide a consolidated entity inventory with actual IDs or instructions for resolving generated IDs.
- Complete updated existing Home Assistant dashboard YAML, preserving unrelated existing cards, templates and functionality. Obtain the latest dashboard YAML before merging; do not invent or replace unrelated dashboard configuration.
- Installation and migration instructions: official Ollama integration / AI Task and conversation agent setup; how to choose virtual profiles; required secrets, configuration entry and dashboard steps; remove any temporary REST queue sensor if replaced. No actual secrets or prompts in release artifacts.
- Verify all package/dashboard entity references match the actual implemented integration and management API. Test configuration persistence, offline behavior, queue updates, permissions and privacy policy.

## Cumulative scope

### Routing and AI entities
- Virtual routing profiles: instant, balanced, background, private, and optional private interactive; configurable latency budgets. Unspecified cloud permission defaults to prohibited. Cloud consent and priority are independent. Private requests never use cloud even after aging, timeout, failure, or configuration changes; a private request errors if local execution is unavailable beyond its limit.
- Configure suitable AI Task entities and conversation agents via the official Ollama integration where supported; document UI/config flow steps rather than assuming these entities can be declared in a package.
- Example usage: interactive voice, nonurgent Roborock planning, private household/calendar data.

### Settings and controls
- Runtime configuration via authenticated broker management API; broker is source of truth; persistence across restarts. No API keys displayed in HA state or dashboard.
- Gateway admission/enabled state, cloud enablement, automatic wake, default routing profile, per-profile wait budgets/priority/cloud permission (private restriction cannot be relaxed), queue limit, priority aging interval, wake timeout, model keep-alive, desktop idle timeout, power policy, cloud provider and budget where implemented.
- Queue cancel by ID, reprioritize without altering cloud permission, pause/resume, safe clear, wake PC, preload model and maintenance/drain where implemented. Explicit confirmation for destructive controls where suitable.
- Updates: installed/available version, update status, last deployment, failure, automatic update switch and manual check where implemented. Use a least-privilege mechanism for systemd updater controls; do not grant the HA integration unrestricted root access.

### Telemetry and dashboard
- Gateway health; desktop power/reachability, Ollama reachability, model readiness/loaded model, warm-up stage/estimated readiness, current execution route, queue length/capacity, active request, and ordered waiting entries.
- Show request ID, optional safe client/task label, original/effective priority, privacy policy, wait duration and remaining waiting budget; do not expose prompts, history, credentials or sensitive metadata by default.
- Local/cloud usage, fallback reasons, latencies, wake/load durations, cloud cost/budget and power statistics when available.
- Dashboard: overview, live active/waiting queue with controls, routing/profile settings, power controls, update and health status, usage statistics. Preserve existing dashboard and entity naming conventions.
- Current v0.2.0 temporary REST option: `GET /gateway/queue`, queue count as state, attributes `active`, `queueLimit`, `activeRequest`, `waiting`, 5-second scan. Replace with native coordinator when available. v0.2.0 status contract is preserved for the release updater.

## Completion gate

Do not treat broker implementation as the end of the project until the final complete HA package, integration files, and updated dashboard are delivered and their references are checked. Maintain this checklist as implementation proceeds; distinguish implemented from proposed settings and omit unsupported controls from the installable package until implemented.

## v0.3.0 implementation delta (pending build and deployment verification)

- `GET /gateway/profiles`: alias name (`gateway-instant:latest`, `gateway-balanced:latest`, `gateway-background:latest`, `gateway-private:latest`, `gateway-private-interactive:latest`), profile, priority, localWaitSeconds, allowCloud, cloudEnabled, localModel. Plain models remain local-only. Private aliases have immutable cloud prohibition. `X-Gateway-Privacy: local-only` tightens permission.
- `GET /gateway/status`: existing fields plus `localModelReady`, `warmupStage`, `cloudActive`, `cloudEnabled`.
- `GET /gateway/queue`: existing fields plus `localModelReady`, `warmupStage`, `cloudActive`, `cloudRequests`; local entries include `profile`, `allowCloud`, `remainingLocalWaitSeconds`. Cloud entries include `id`, `profile`, `privacy`, `stage`, `reason`, `startedAt`. Present local and cloud work separately.
- Static settings to expose in future authenticated management API and HA controls: `Routing:LocalModel`, `CloudEnabled`, `CloudModel`, `CloudEndpoint` (administrator-controlled), `KeepAliveSeconds`, `WarmupTimeoutSeconds`, `CloudTimeoutSeconds`, `CloudConcurrency`, `Profiles:<name>:LocalWaitSeconds`. Cloud API key must be write-only or configured outside HA. Do not expose keys in entities or state attributes. Profile privacy and priority restrictions must be enforced by broker, not HA.
- Warm-up stages: idle, waiting_for_local_slot, waking_desktop, loading_model, ready, wake_failed, load_failed, warmup_failed. `localModelReady` is authoritative for observed readiness; last stage alone is not.
- Still required: runtime persistence, authentication, queue actions, native HA integration, final YAML package, current dashboard merge, Windows agent, budgets and statistics. Do not claim completion based on v0.3.0.
