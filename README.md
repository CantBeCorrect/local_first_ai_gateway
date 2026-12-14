# Local First AI Gateway

A lightweight .NET 10 gateway for a remote Ollama server on a computer that can be started using Wake-on-LAN. It forwards supported Ollama and OpenAI-compatible requests, schedules inference by priority, and caches model metadata without waking the computer for discovery. The v1.1 request history uses Microsoft.Data.Sqlite; release artifacts include its native runtime dependencies.

## Current release candidate: v1.2.0

The cumulative v1.1 release candidate adds durable request history with optional bounded text capture, conversation correlation, detailed timings, native queue and power actions, an automatically registered history/provider frontend, independent virtual model discovery, optional inference authentication, Windows installation/upgrade fixes and five linked dashboard views. Follow [the v1.1 upgrade and acceptance guide](docs/v1.1-upgrade.md) for existing deployments. No HA YAML package is required. Existing settings and credentials are preserved; live acceptance and CI remain release gates. Earlier version sections below describe their historical behavior.

v1.1.1 corrects wake-ownership acquisition for short sleep cycles, records precise ownership and Windows safety diagnostics, queries real WTS lock state, adds explicitly confirmed independent manual sleep/shutdown, and makes HA frontend setup ordering explicit. Upgrade the Linux gateway, Windows agent and HACS integration together; see [v1.1.1 upgrade and acceptance](docs/v1.1.1-upgrade.md). Existing settings and model storage remain unchanged.

v1.2.0 adds an opt-in Windows auto-updater: a one-time elevated task registration checks after boot/resume and every 15 minutes while awake, targets the installed stable gateway release, verifies GitHub release assets, and reserves gateway admission durably before swapping agent binaries. The existing upgrade rollback and live heartbeat validation protect the installation. Windows update state and an independent enable switch are exposed in HA. The updater does not wake the PC, upgrade Ollama itself, or force sleep after a service restart. See [v1.2 upgrade and acceptance](docs/v1.2-upgrade.md).

v1.1.2 is a targeted Windows power restoration fix: a `ResumeSuspend` notification within five seconds of an observed `ResumeAutomatic` during a new sleep transition is advisory, extends the settling window, and still requires verified locked/no-user sessions and gateway wake ownership. Late/unpaired resume events, critical resumes, confirmed user activity and unknown session state remain blocking. No dashboard, configuration, or protocol change is required. See [v1.1.2 upgrade and acceptance](docs/v1.1.2-upgrade.md).

## Configuration

Copy `appsettings.Production.example.json` to `appsettings.Production.json` and replace the example values with your own settings. The latter file is intentionally ignored by Git and excluded from publish output.

- `Urls`: gateway listener; bind to a LAN address or all interfaces only if needed.
- `Gateway:Upstream`: the Ollama server URL, with a trailing slash.
- `Gateway:Mac`: target computer MAC address.
- `Gateway:Broadcast`: the appropriate Wake-on-LAN broadcast address.
- `Gateway:AllowedNetworks`: trusted IPv4 CIDR ranges. Loopback is always allowed.
- `Gateway:WakeTimeoutSeconds`, `Gateway:QueueLimit`, `Gateway:DefaultPriority`, `Gateway:PriorityAgingSeconds` and `Gateway:CacheDirectory`: optional overrides of defaults in `appsettings.json`.

The committed base configuration listens on loopback only, allows no remote clients, and requires the upstream, MAC and broadcast to be configured before startup.

## Build and installation

Publish on Windows from this directory:

```powershell
dotnet publish .\LocalFirstAiGateway.csproj -c Release -r linux-x64 --self-contained true -o .\publish
tar.exe -czf local-first-ai-gateway-linux-x64.tar.gz -C publish .
```

Copy the tarball, `install.sh` and your private production configuration to the Debian 13 host or Proxmox container (using `pct push` with your own container ID if applicable). Then run as root:

```bash
bash /tmp/install.sh /tmp/local-first-ai-gateway-linux-x64.tar.gz /tmp/appsettings.Production.json
```

The installer installs native .NET dependencies and starts a restricted systemd service. It stores the private configuration at `/opt/local-first-ai-gateway/appsettings.Production.json` with restricted permissions. For subsequent upgrades, omit the second argument to preserve that configuration. After verifying the installation, remove the temporary configuration copy.

For an existing installation under the legacy name, use the [automatic updater bootstrap](deploy/systemd/README.md) instead of running the fresh installer. It migrates the service, preserves configuration and cache, and retains the old installation for recovery.

## API and behavior

GET /health is gateway-only; GET /gateway/status probes Ollama without waking it. GET /api/tags, /api/version, /v1/models, /v1/models/{id}, POST /api/show cache successful metadata responses for 60 seconds; stale entries are served when the upstream is unreachable. /api/show keys include the request body; v1.0 canonicalizes equivalent model/name and omitted/false verbose requests when routing is enabled. First metadata requests require a running desktop; unseeded requests return 503 when offline. Cached model info can be stale and should be refreshed after model changes. GET /api/ps never wakes the desktop.

Inference endpoints: POST /api/chat, /api/generate, /api/embed, /api/embeddings, /v1/chat/completions, /v1/completions, /v1/embeddings, /v1/responses. Whether they work depends on Ollama and its models. All inference requests pass through a bounded priority queue (one local execution slot, sixteen waiting by default); clients may time out while waiting or booting. Streaming is forwarded as received, with cancellation on client disconnect. No automatic replay of inference POSTs. Administrative endpoints are deliberately blocked. Original request body passes through unchanged, so reasoning and keep_alive are controlled by clients/Ollama. Direct desktop requests bypass this queue.

No TLS or authentication: intended only for explicitly configured trusted IPv4 networks. Every permitted client can submit inference and trigger Wake-on-LAN. Do not expose to the internet; use appropriate network isolation. Windows service, awake inhibition and power-state restoration are intentionally not implemented in this stage. Ollama must already start after wake or boot; a full boot without login may fail until the Windows agent is implemented. Use the GitHub Actions build to verify compilation and smoke tests before deploying.

## Operations

Logs: `journalctl -u local-first-ai-gateway -f`. Stop: `systemctl disable --now local-first-ai-gateway`. Cached metadata stored in `/var/lib/local-first-ai-gateway/cache`; remove those files when the service is stopped if you need to force rediscovery.

## Priority scheduling (v0.2.0)

Clients may supply `X-Gateway-Priority: interactive`, `normal`, or `background` on inference POSTs. Invalid or repeated priority headers return 400. Requests without the header use `Gateway:DefaultPriority` (normal by default). Higher priority waiting requests go first; equal effective priorities are FIFO. Every `Gateway:PriorityAgingSeconds` (30 by default), a waiting request gains one level, up to interactive. Already-running requests are not preempted. The queue limit counts waiting entries, not the active request. Full queues return 429. Client cancellation removes waiting requests, and an active slot is released on completion, failure or disconnect.

Example (replace the URL and model with your own):

```bash
curl http://127.0.0.1:11434/api/generate \
  -H 'Content-Type: application/json' \
  -H 'X-Gateway-Priority: interactive' \
  -d '{"model":"your-model","prompt":"Hello","stream":false}'
curl http://127.0.0.1:11434/gateway/queue
```

`GET /gateway/queue` returns `queue`, `active`, `queueLimit`, `activeRequest`, and `waiting` in current dispatch order. Entries include ID, endpoint, original/effective priority, stage, enqueue/start timestamps, and seconds spent waiting. Active stages are `checking_upstream`, `waiting_for_upstream`, and `forwarding`. This describes gateway activity, not GPU readiness or generation progress. Responses contain no prompt, client IP or request body. `GET /gateway/status` retains its existing schema for the updater. Inference responses include `X-Gateway-Request-Id` once admitted (including some error responses).

Settings are read at startup; editing them requires a service restart. The current Home Assistant Ollama integration can continue using ordinary model names and receives the default priority. Explicit priority headers require a client that supports them; virtual model profiles, runtime settings, authenticated management, cloud fallback and dedicated Home Assistant entities are later work. No requests are sent to a cloud provider by this release. The queue is in memory; no requests survive service restart. A running request that is waiting for the PC to wake still owns the local slot. The existing updater's idle-check race remains until a drain API is implemented.

### Regression tests

```bash
dotnet run --project tests/SchedulerTests/SchedulerTests.csproj -c Release
dotnet publish LocalFirstAiGateway.csproj -c Release -r linux-x64 --self-contained true -o /tmp/gateway-publish
python3 tests/http_regression.py /tmp/gateway-publish/LocalFirstAiGateway
```

CI runs these tests plus the existing smoke test before publishing. The scheduler test runner has no external package dependencies; the HTTP regression test uses a mock upstream and Python's standard library.

## v0.3: opt-in hybrid routing

By default, behavior is unchanged: ordinary model names are local-only. Configure `Routing:LocalModel` in your **private** `appsettings.Production.json` to advertise aliases for an already-installed Ollama model. `Routing:CloudEnabled` defaults to false. Enable it only if you intend to send requests using a cloud-enabled alias to the configured OpenAI-compatible provider. Set `Routing:CloudModel` and `Routing:CloudApiKey` in the private configuration (or use `Routing__CloudApiKey` in a protected systemd environment file). Never commit keys. The default HTTPS endpoint is `https://api.openai.com/v1/chat/completions`; other compatible HTTPS endpoints may be configured by the administrator. Use a cloud model that supports the features/options your client sends. Set up one model at a time; the warm-up is for this configured local model.

| Alias | Initial priority | Local admission wait | Cloud permission |
|---|---|---:|---|
| `gateway-instant:latest` | interactive | 0 s | allowed if enabled |
| `gateway-balanced:latest` | normal | 5 s | allowed if enabled |
| `gateway-background:latest` | background | 120 s | allowed if enabled |
| `gateway-private:latest` | background | 180 s | never |
| `gateway-private-interactive:latest` | interactive | 180 s | never |

`Routing:Profiles:<name>:LocalWaitSeconds` overrides the wait budgets. `X-Gateway-Priority` can override queue priority, not privacy. `X-Gateway-Privacy: local-only` can only tighten privacy. With a zero wait budget this override can produce an immediate local-unavailable error. A private profile never routes to cloud, including after aging, timeout, queue saturation or local failure. The cloud allowance is captured at admission, not inferred from effective priority. Ordinary model names remain local-only, regardless of headers. Aliases require a configured local model; when routing is disabled they are ordinary local names. Aliases are advertised in `/api/tags` and `/v1/models` when the configured model is present in upstream or cached discovery data. `/api/show` for an alias forwards the actual local model name and uses cached metadata; seed discovery and show while the desktop is awake. Individual `/v1/models/{alias}` lookups are not yet translated.

The gateway polls `/api/ps` every two seconds (only when aliases are configured), without waking the PC. A shared, independent warm-up wakes the PC, waits for Ollama, preloads the configured model using an empty `/api/generate` request and verifies `/api/ps`. Warm-up continues after the first cloud response or triggering client disconnect. Warm-up and local forwarding share an execution gate; cloud has its own bounded concurrent slots. A 10-second cooldown follows failed warm-ups. Readiness is an observation, not a guarantee of inference success. Local request admission is bounded by the profile wait budget; after dispatch the upstream response streams normally with client cancellation. No automatic replay after local dispatch, to avoid duplicate work or leaking an already-dispatched request. A request may fall back on queue saturation before its wait budget, if explicitly cloud-allowed. Private requests return an error in this case. No preemption of an executing local request.

Supported aliases: `/api/chat`, `/api/generate`, `/v1/chat/completions`. Native Ollama requests are translated into OpenAI-compatible chat completions for cloud use; text, basic tools and structured JSON format are supported, subject to provider capabilities. Local-specific runtime options and `think` are not carried to cloud. Unsupported native fields (including images, raw prompts and incompatible options) fail closed rather than sending a degraded request. Native cloud streaming currently returns a single final NDJSON record after a non-streaming provider call; OpenAI-compatible chat streaming is passed through. Actual token-by-token native cloud streaming, multimodal support, embeddings and Responses API aliases are deferred. Real Home Assistant/provider interoperability needs validation. Local alias responses may identify the actual upstream model rather than the virtual model. With routing configured, inference JSON is buffered (existing 64 MiB request cap) and compressed inference requests are rejected; original local-only behavior is retained when routing is unconfigured. No API credentials, prompts or raw model output are included in telemetry.

`GET /gateway/profiles` lists aliases, budgets and privacy. `GET /gateway/queue` adds `localModelReady`, `warmupStage`, `cloudActive`, `cloudRequests` and per-local-request `profile`, `allowCloud`, `remainingLocalWaitSeconds`. The existing status `active` includes local inference, warm-up and active cloud inference so the updater defers. The existing updater idle-check race is not yet resolved. Configuration is static until restart; authenticated management and HA controls follow in a later release. The service has no new public authentication mechanism yet; restrict access to a trusted LAN and note that any permitted client can incur cloud charges if cloud is enabled. No cost budget is enforced yet.

### Home Assistant

Use the existing Ollama integration at the gateway URL. With the desktop awake and aliases configured, add distinct AI Task/Conversation subentries selecting the appropriate aliases. Choose `gateway-private:latest` for sensitive scheduled tasks, `gateway-instant:latest` for time-sensitive tasks that are allowed to use cloud. Ensure HA's request timeout exceeds the wait budget plus generation time; actual timeout depends on the client. A zero-wait cloud-enabled alias returns an error when cloud is disabled and the local model cannot be used immediately. Use ordinary model names or a positive-wait private alias for local-only behavior.

See `docs/home-assistant-delivery-checklist.md` for the cumulative, mandatory final HA integration/package/dashboard handover. This is not a ready-to-install HA package yet.

Privacy boundary: the gateway never sends private requests to its configured cloud adapter. Configure an actual locally executed Ollama model and a trusted local upstream; an upstream that itself uses a remote/cloud model would not provide end-to-end local privacy. Cloud-enabled requests may contain full conversation history and tool definitions.

## v0.4.0 — runtime management and cloud provider registry

The existing v0.3.0 configuration remains supported. On startup, if no runtime settings file exists, its `Gateway` operational values and `Routing` settings are imported into revision 0 in memory. The old single cloud model becomes provider `legacy`, model `default` (reference `legacy/default`). No production config is overwritten. The first successful runtime edit saves the entire validated settings document atomically; later starts prefer the saved settings to the legacy operational values. Static listener/upstream/network/MAC/cache path and management token remain administrator configuration. The default saved settings path is the cache directory path plus `.settings.json` (normally `/var/lib/local-first-ai-gateway/cache.settings.json`); override with `Management:StateFile` if needed. The service must be able to write its parent directory. Back up this file separately: it contains provider credentials, is created mode 0600 on Linux, and is not included in the release archive. The existing updater preserves it because it is outside the installation directory. Rollback to v0.3.0 ignores the new file and uses the original production config; a subsequent upgrade resumes saved settings. To reset to legacy configuration, stop the gateway, securely back up the runtime file, remove it, and restart.

### Enable management

Set `Management:Token` in the private production configuration (random secret, at least 32 characters) or via an administrator-provided environment variable. Restart once to enable it. Without a token, the management API is disabled. LAN restrictions still apply. Use HTTPS through a trusted TLS endpoint or a trusted isolated network; native HTTP does not encrypt bearer tokens or cloud keys. Never expose the API to the public internet. The token grants full management privileges, including changing cloud destinations. Keep it separate from inference clients. `/health`, `/gateway/status`, `/gateway/queue` and `/gateway/profiles` retain the existing LAN-only contract for the updater and monitoring. Prompt bodies are never exposed in telemetry.

### Management API

- `GET /gateway/manage/settings`: bearer authenticated; returns `{revision, settings, configuredKeys}`. `apiKey` is always null; `configuredKeys` lists IDs with a nonempty key. Responses are marked `Cache-Control: no-store`.
- `PUT /gateway/manage/settings`: bearer authenticated; send exactly `{revision, settings}` (omit the read-only `configuredKeys` field). Full replacement, so start with the latest GET and edit desired fields. A provider with `apiKey: null` retains the previous key by ID; supply a new string to replace it, or an empty string to clear it. Changing an endpoint requires explicitly replacing/clearing the old credential. Deleted providers are removed; remove their references from all profile `modelOrder` lists as well. Unknown JSON fields or invalid ranges return 400, stale revisions or busy gateway return 409. No changes are persisted on validation or busy failures. Successful edits increment revision and return the redacted document.
- Updates are applied without restarting the process, but only when no proxied requests, queued or active inference, or independent warmup are running. Retry busy conflicts after the gateway is idle. No request observes a partially replaced scheduler/router or newly relaxed privacy. Readiness is re-probed after each edit. This intentionally trades always-immediate updates for in-flight safety; settings edits do not cancel active work.
- Runtime values: `queueLimit`, `priorityAgingSeconds`, `defaultPriority`, `inferenceEnabled`, `metadataCacheSeconds`, `probeTimeoutSeconds`, `metadataTimeoutSeconds`, `wakeEnabled`, `wakeTimeoutSeconds`, `wakeRetrySeconds`, `wakePollSeconds`, `localModel`, `cloudEnabled`, `keepAliveSeconds`, `warmupTimeoutSeconds`, `warmupCooldownSeconds`, `readinessPollSeconds`, `cloudTimeoutSeconds`, `cloudConcurrency`, `profiles`, `providers`. Exactly the existing five profile names are supported. Each profile has `priority`, `localWaitSeconds`, `allowCloud`, `modelOrder`. Private aliases can never enable cloud, even via management. Plain Ollama model names stay local-only. Local execution remains single-slot; do not advertise configurable local concurrency yet.

### Provider registry

Providers use the OpenAI-compatible Chat Completions adapter. Each provider has a unique ID, endpoint (HTTPS; loopback HTTP for tests), write-only API key, enabled flag, concurrency limit, and array of models. Model settings: unique ID within the provider, actual model name, enabled flag, `supportsTools`, `supportsJson`, `supportsStreaming`, optional `reasoningEffort`, `temperature`, `maxCompletionTokens`. Set capability flags to match actual model support. Model options override client values when set; unsupported provider parameters may still be rejected. Direct OpenAI and compatible endpoints (including OpenRouter and Gemini's compatibility endpoint) can be configured; native Anthropic/Google adapters, automatic model discovery and measured price/latency selection are not part of this release. Adding native adapters is future work. Local model aliases share one configured local model; ordinary local Ollama model requests continue to pass through as before.

Example provider object (illustrative, not a live endpoint or key):

```json
{
  "id": "openai",
  "endpoint": "https://api.openai.com/v1/chat/completions",
  "apiKey": null,
  "enabled": false,
  "concurrency": 2,
  "models": [
    {"id":"fast", "model":"your-fast-model", "enabled":true, "supportsTools":true, "supportsJson":true, "supportsStreaming":true, "reasoningEffort":"none"},
    {"id":"quality", "model":"your-quality-model", "enabled":true, "supportsTools":true, "supportsJson":true, "supportsStreaming":true}
  ]
}
```

A profile's ordered `modelOrder` (e.g. `["openai/fast", "other/backup"]`) is an exclusive allowlist and fallback order. Empty order uses all enabled provider/models in registry order. Disable cloud for a profile to prohibit every provider. Global cloud enablement and the captured request permission must both allow the request; `X-Gateway-Privacy: local-only` tightens the policy. Before dispatch, incompatible models and providers with no available slot are skipped. Explicit HTTP 429 responses can advance to the next configured eligible model, sharing one overall cloud timeout. Do not retry after ambiguous failures, other HTTP errors, or a started response (avoid replay and unexpected costs). No failover to a provider outside the profile's list. Native Ollama requests still use buffered cloud responses; native image inputs are unsupported. Provider/model IDs appear in active cloud queue telemetry and successful cloud response headers; no provider secrets or prompt content are returned.

### Testing and remaining work

CI now runs `tests/management_regression.py` against mock upstreams in addition to the v0.2/v0.3 suites. It checks legacy import, authentication, key redaction, invalid changes, stale revision, idle-only edits, persistent state file permissions, multiple providers/models and explicit 429 failover, privacy, restart persistence. The Home Assistant integration in the next release must use this management contract and expose all operational values. Queue mutation, maintenance/drain, native vendor adapters, model discovery, power agent, budgets and statistics remain separate work. The mandatory final Home Assistant package and merged dashboard are tracked in `docs/home-assistant-delivery-checklist.md`.

## v0.5.0 — Home Assistant management integration

The broker's v0.4 API is now managed by a native custom integration under `custom_components/local_first_ai_gateway`. It provides 32 settings entities, 12 telemetry entities, revision-safe editing, provider/model and ordered fallback configuration forms, configurable polling, and a standard dashboard preview. The official Ollama integration remains the inference/AI Task client. The release includes a separate `local-first-ai-gateway-home-assistant.zip`; installing the broker release does not install HA files automatically. See [installation and management instructions](docs/home-assistant.md), [entity inventory](docs/home-assistant-entities.md), and [cumulative delivery checklist](docs/home-assistant-delivery-checklist.md). The final merged dashboard and consolidated HA YAML package remain future completion deliverables. CI includes client regression and HA container import checks; actual installation/UI verification remains required.

## v0.6.0 Windows service and power management

The optional [Windows desktop agent](windows/README.md) runs alongside the gateway. It adds pre-login Ollama service startup, expiring power leases, conservative wake ownership and opt-in automatic restoration. A separate virtual-account Ollama service prevents inference from running as SYSTEM. Agent authentication is independent of management authentication; the Windows service uses outbound heartbeats only. Runtime power settings appear in the v0.6.0 Home Assistant integration. Existing v0.5.0 configurations retain all provider and profile settings; restore defaults to `never`. The release workflow now builds a Windows x64 archive and checksum in addition to the Linux gateway and HA integration. Refer to the Windows guide for install, validation and rollback. Windows headless GPU operation and power-event handling require real-hardware testing.

## v0.7: estimated usage, budgets and cloud model selection

The gateway records daily UTC aggregates for dispatched local inference and cloud provider attempts (including explicit 429 rejections). Successful latency measures forwarding/provider time, not total queue/wake latency. Cloud token counts are taken from the provider's `usage.prompt_tokens` and `usage.completion_tokens`. For direct Chat Completions streaming, usage is extracted if included in a valid SSE response no larger than 4 MiB; the gateway does not alter streaming options to force usage. Ollama-native fallback remains non-streaming at the provider. No prompt, response, credential or client address is saved. The usage ledger defaults to `<Gateway:CacheDirectory>.usage.json` (normally `/var/lib/local-first-ai-gateway/cache.usage.json`); the optional static `Management:UsageFile` overrides this path. It is separate from application files, uses restricted permissions, and is retained across releases. Ledger starts empty on upgrade. Retention is 32–366 days (default 90); old rows are pruned on writes. Counts are attempts, not unique logical requests; one rate-limited fallback may count as multiple attempts.

New scalar runtime settings:
- `cloudDailyBudgetCents`, `cloudMonthlyBudgetCents`: US cents; 0 disables the respective global budget. Defaults to 0.
- `usageRetentionDays`: 32–366, default 90.
- `costInputWeight`: 1–100, default 4. In cheapest mode, rank by input price × this weight + output price (a simple configurable token-mix heuristic, not a quotation for a specific prompt).
- For each cloud-eligible profile, `selectionStrategy`: `ordered` (default), `cheapest`, `fastest`. The existing ordered list remains the allowlist. Cheapest ranks priced models first, unknown prices last; fastest uses retained mean successful cloud response duration, unmeasured models last. Stable ties keep manual order. No probing or deliberate paid benchmarking. Provider availability, compatibility, concurrency and budgets still filter candidates. Private requests never enter cloud selection.
- Each provider and model: `dailyBudgetCents`, `monthlyBudgetCents`, same units/defaults as global limits. Each model: `inputUsdPerMillion`, `outputUsdPerMillion` nullable nonnegative decimal USD/million tokens. Blank = unknown, zero = explicitly free. In v0.7 these rates were manual only; v0.8 adds optional automatic catalogue pricing (see below). Old charges are not recalculated.

**Budget semantics:** these are gateway-side admission thresholds, not hard billing caps or account-wide caps. A request can overshoot a threshold by its final charge. Provider pricing tiers, caching, discounts, reasoning-specific charges, taxes, and other apps may make actual bills differ. Recorded known cost is an estimate using configured flat rates, never an assertion of the total bill. With any applicable budget enabled, unknown prices and unresolved charges in that scope's UTC period block further cloud dispatch; an in-flight attempt is unresolved until accounted, so budgeted requests sharing a scope are serialized. Ambiguous failures, missing token usage, unpriced historical calls and interrupted attempts remain unresolved; explicit HTTP 429 releases its unresolved charge as a rejected attempt. Scope may remain blocked until next UTC day/month or until the operator changes the budget. There is no automatic estimate/forgiveness for unknown cost. If ledger storage fails, configured budgets fail closed. Local execution is unaffected. Set prices before enabling budgets and before the first cloud request if possible. Check actual provider invoices and provider-side controls for hard limits.

`GET /gateway/statistics` and the `usage` member of `GET /gateway/status` expose aggregate today/month counters, cost, unknown-cost count, model-level details, fallback reasons, and ledger health. They are read-only and available to the same trusted LAN clients as status; no secret is returned. HA entities are listed in `docs/home-assistant-entities.md`; provider/model rates and budgets are editable through the integration's configuration menu. No extra production JSON edits are required. The HA integration version is 0.7.0. Update gateway first; older brokers reject newly introduced fields in provider/model forms. A new gateway accepts existing v0.6 settings with defaults; once saved, v0.6 cannot deserialize the extended settings without a backup/migration. Back up `cache.settings.json` and `cache.usage.json` in the state directory before updates; don't delete usage to bypass budgets. Automatic updater does not roll back persistent state.

Durable deferred jobs, multi-minute batching, opportunistic execution, exact energy cost, provider billing reconciliation, queue mutation and update controls remain future work. Do not equate this release with final Home Assistant delivery.

## v0.8 — automatic pricing, queue controls, and managed deployments

Upgrade the gateway to v0.8.0 first, then update the existing HACS integration and restart HA. For deployment controls to have effect, replace the installed root-owned updater script **after** v0.8.0 is running, following [the updater migration guide](deploy/systemd/README.md#v08-managed-updater-migration). The original updater cannot use the new admission reservation or HA settings. The Windows agent is unchanged; do not reinstall it merely for this release.

### Prices

Automatic pricing is enabled by default. Clear **both** optional prices in Configure → Edit model to opt a model into catalogue pricing; any existing explicit price remains a manual override, including zero. A partial override is incomplete, not combined with an automatic price. Supported canonical direct provider HTTPS hosts use the public [LiteLLM model price map](https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json); `openrouter.ai` uses the public [OpenRouter models API](https://openrouter.ai/api/v1/models). Exact provider/model matching only; custom endpoints and unmatched models need manual prices. No provider credentials, prompts, model IDs or inference data are sent to catalogue services. Fetches use a fixed public URL, only for enabled models with blank prices. Estimates use flat prompt and completion rates, not provider-specific caching/tiers/fees or actual invoices. Existing historical charges never change; each in-flight cloud attempt uses a single captured rate.

Runtime settings: `automaticPricingEnabled` (default true), `pricingRefreshHours` (1–168, default 24), `pricingMaxAgeHours` (1–720, default 168; must be at least refresh interval). Last successful public snapshots are stored atomically in `<Gateway:CacheDirectory>.pricing.json` (static override `Management:PricingFile`). Failed refresh retains last successful snapshot; expired prices are treated as unknown, not zero. Missing/stale rates block budgeted execution as in v0.7. Unbudgeted cloud use remains possible. `GET /gateway/manage/pricing` returns sources and per-model effective quote (source, time, stale flag); `POST /gateway/manage/pricing/refresh` requests a refresh, returning current status. An already-running refresh is not duplicated. Same data is available in read-only `GET /gateway/status` under `pricing`. Refresh attempts back off for five minutes after failure; periodic refresh runs without waking desktop. Catalogue values are third-party estimates: verify unexpected rates and use manual override if necessary.

### Queue and maintenance

All mutations require the management bearer token. Existing waiting requests can be cancelled via `POST /gateway/manage/queue/{id}/cancel`, reprioritized via `POST /gateway/manage/queue/{id}/priority/{background|normal|interactive}`, or cleared via `POST /gateway/manage/queue/clear`. Cancelled requests return 409 to their original client, never cloud fallback. Reprioritization changes the waiting request's base priority; aging still applies to elapsed waiting time. Active local/cloud work is never interrupted by these actions. Unknown/finished/nonwaiting IDs return conflict. HA Configure → Cancel or reprioritize a waiting request / Clear waiting requests provides confirmation forms.

`POST /gateway/manage/maintenance/start` stops admitting new inference requests (503, no cloud dispatch) while existing work finishes; `POST /gateway/manage/maintenance/stop` resumes. Metadata and health stay available. Manual maintenance expires automatically after `maintenanceLeaseSeconds` (30–3600, default 300), is in-memory, and is distinct from disabling inference permanently. `GET /gateway/manage/deployment` returns operation and deployment status, also included in read-only gateway status. Deployment reservations cannot be released by ending manual maintenance.

### Deployment

The new updater checks `POST /gateway/manage/deployment/poll` at the systemd timer cadence; `automaticUpdatesEnabled` (default true), `updateCheckIntervalSeconds` (60–86400, default 60) control checks. `POST /gateway/manage/deployment/check` asks for a manual check and installation of an eligible newer stable release, even if automatic checks are disabled. Once downloaded and staged, `POST /gateway/manage/deployment/prepare` atomically reserves admission only when no inference, warmup or power transition is active; a busy gateway defers the update. The reservation expires after the maintenance lease and can be released with `POST /gateway/manage/deployment/release/{leaseId}`. The updater continues running as a root-owned, narrowly scoped systemd oneshot; no HA root shell access or arbitrary commands. The installed version comes from `.release-version`; root-owned public status reports available/failed versions, last check, and state. No private config is exposed. Automatic rollback remains application-only, not a rollback of saved settings/usage/pricing. Existing older settings load with defaults; after saving new fields, older binaries can reject the state document. Back up state before upgrade.

CI adds mocked pricing/operations tests and real HTTP admission/cancellation tests. See [HA installation](docs/home-assistant.md), [entity inventory](docs/home-assistant-entities.md), and [delivery checklist](docs/home-assistant-delivery-checklist.md). Next milestone: verify official HA Ollama integration discovery, AI Task and conversation requests, privacy and cold/warm routing on the real deployment before continuing deferred jobs. Durable batching, exact energy accounting, native vendor adapters, Windows auto-update and the final merged HA dashboard/YAML package are not part of v0.8.

## v0.9 — durable deferred local work

Deferred jobs are an explicit asynchronous API, independent of synchronous Ollama requests. They are **disabled by default** because accepting a job persists its prompt/system text and eventual response in the service state directory. Enable `deferredEnabled` only if you accept this local at-rest storage. The file is `Management:DeferredFile` (default `<Gateway:CacheDirectory>.deferred.json`), mode 0600 on Linux, written atomically. Protect Proxmox backups and the management token; this is not encrypted storage. Normal inference requests are not persisted by this feature.

Jobs are always local-only, use the configured local model at submission, and fail without replay if that model changes. Use an actual locally installed Ollama model and keep Ollama cloud disabled. The gateway never calls a cloud provider for a deferred job. The worker considers eligible jobs by earliest deadline, then FIFO, only when no synchronous inference/warmup/cloud work is active. It reserves the same local scheduler and power lease; existing foreground work always takes precedence at admission. Active inference is not preempted. Consecutive jobs reuse the loaded model and configured keep-alive. The worker only dispatches against a model observed ready; it never loads a cold model early. Optional deadline wake invokes the existing shared warm-up mechanism and allows a bounded grace period. A deadline is a latest-start target, not a completion guarantee; jobs may expire if busy, disabled, in maintenance or unable to warm. No automatic replay after failed dispatch, timeout or restart during execution.

### Authenticated job API

Use `Authorization: Bearer <management-token>` with these routes (all under `/gateway/manage/deferred`). Never expose the management API publicly.

| Method | Route suffix | Contract |
|---|---|---|
| POST | (none) | `{"prompt":"Summarize ...","system":"Optional instruction","waitSeconds":3600,"delaySeconds":0,"id":"optional UUID"}`; returns metadata and ID immediately. `system`, `waitSeconds`, `delaySeconds`, `id` may be omitted. Default wait comes from settings. |
| GET | (none) | Metadata-only list and counts. |
| GET | `/{id}` | `{"job":{...},"result":null or "response text"}`; poll job state, retrieve completed text. |
| POST | `/{id}/cancel` | Cancel waiting job only; never falls back to cloud. |
| DELETE | `/{id}` | Delete terminal job/result only. |

Every job has a unique ID; supply a stable UUID when the caller must recover after a submission network failure. Duplicate IDs are rejected; query the existing ID. UUIDs can be reused after deletion/retention, so do not reuse them intentionally. Waiting and running jobs plus retained results count toward capacity. Terminal states: completed, failed, cancelled, expired, interrupted. Prompt/system text is removed on terminal transition, and retained results/metadata are removed at retention or explicit deletion. An unclean shutdown leaves a running job marked interrupted on startup (no automatic replay). Filesystem snapshots/backups may retain deleted data. A corrupt or unwritable store disables deferred execution without disabling ordinary inference. Inspect the file securely before manual recovery.

Limits: 32 KiB UTF-8 prompt, 8 KiB system instruction, 64 KiB HTTP submission, 256 KiB upstream response envelope, 64 KiB retained response text. The execution timeout and output token limit are configurable. Only non-streaming `/api/generate` text jobs are supported here (no conversation history, tools, images, embeddings, structured-output guarantees or asynchronous cloud jobs). Normal official Ollama integration/AI Task calls stay synchronous; use the new explicit job actions for deferred execution.

Nine new runtime settings are exposed in HA: `deferredEnabled` (false), `deferredWakeAtDeadline` (false), `deferredCapacity` (32 total records), `deferredDefaultWaitSeconds` (3600), `deferredDeadlineGraceSeconds` (300), `deferredPollSeconds` (2), `deferredExecutionTimeoutSeconds` (300), `deferredRetentionHours` (24), and `deferredMaxOutputTokens` (2048). Wake permission/grace is captured on submission and can be tightened by current global controls. Changes to the default wait/grace do not extend existing jobs. Status includes `deferred` with metadata only; HA services and configuration are documented in [the HA guide](docs/home-assistant.md). No Windows agent or root updater change is necessary for v0.9. Existing persisted v0.8 settings acquire the new defaults on load; reverting after a new-settings write requires the previous settings document.

## v1.0 — Home Assistant delivery and acceptance candidate

This release integrates the cumulative management, routing, power, pricing, deployment and deferred job controls. It normalizes equivalent modern Ollama `/api/show` requests so metadata seeded under one profile can be reused by another profile when the desktop is unavailable, including `name` versus `model` and omitted versus explicit `verbose:false`. Requests for verbose metadata remain distinct. Older noncanonical cache entries may need to be seeded once again while the desktop is reachable. No discovery request wakes the desktop, and `/api/pull` remains deliberately unsupported.

- [Installation and live acceptance guide](docs/home-assistant-acceptance.md): official Ollama integration, AI Task/agent setup, metadata priming, route tests, Windows restoration safety, deferred jobs, deployment and remaining limitations.
- `home_assistant/packages/local_first_ai_gateway.yaml`: complete YAML-owned package, two on-demand synthetic smoke tests, no duplicate native settings or scheduled inference.
- `home_assistant/dashboard-view.yaml` and `tools/merge_dashboard.py`: append a full gateway view while preserving unrelated dashboard data. Personalized dashboard files are private and are not in the repository.
- `tools/gateway_preflight.py`: read-only metadata/readiness checks by default; optional explicit synthetic inference and explicit cloud opt-in.

This is a release candidate until real HA inference, Windows headless inference and power-state behavior are validated. Existing users should deploy gateway first, then update through HACS and restart HA. No new runtime settings or Windows agent changes. See [checklist](docs/home-assistant-delivery-checklist.md) for outstanding acceptance and scope decisions.

### Using the AI Gateway dashboard

- **Overview** offers administrators a read-only health check of the status and queue endpoints, Windows agent, model readiness and cloud configuration. It does not wake the desktop or test provider credentials with an inference request. Results are a timestamped snapshot. A manual wake requires confirmation.
- **Usage alerts** appear when known cloud costs reach 90% of a daily or monthly budget. The dashboard also compares today's cloud share of successful requests with earlier days this month. It flags an increase of at least 20 percentage points after 10 successes today and 20 earlier this month. Neither alert changes routing.
- **Recent requests and History** show the recorded routing decision and measured timings when you expand a request. Timing intervals may overlap. Open the technical details for raw fields. Links to related settings show current values, which may have changed since that request.
- **Configuration** starts in Basic mode. Advanced reveals expert controls. Search includes both modes. By default, switches and selections apply immediately, while text and number edits require Save. Choose **Review all edits before saving** to stage related changes. Open the pending list to apply them together or discard them. Drafts are local to the card and do not survive a page reload.
- **Reset** stages the gateway's built-in defaults for available fields, not your original installation values. A profile reset covers its dashboard settings and leaves provider credentials alone. Turning off a profile's cloud access clears its cloud model order. Review the list before applying. If another administrator changes a setting, review its current value before retrying.

**Configuration → Snapshots** lets administrators name the live configuration, compare two saved revisions, or select Live as the baseline and confirm a restore. Home Assistant keeps the latest 20 automatic snapshots and up to 10 named snapshots per integration entry in private local storage. Removing the entry removes its snapshots. Automatic backups run before Home Assistant writes changed pipeline settings or profile model orders, including restores. A rejected write may still leave a backup. Direct edits outside Home Assistant bypass this feature. Snapshots exclude provider definitions, credentials, history controls and integration options. Restores check the reviewed revision and require referenced cloud models to still exist. Save or discard drafts before restoring.

**History → Performance insights** analyzes the latest 100 request records on demand, independently of page filters. Select a profile to inspect completion times, cloud share and failures. Expand the evidence for repeated model loads, queue delays, desktop restrictions or discarded local responses. Each pattern requires 10 comparable records in one profile, at least 3 matches and a match rate of at least 20%. Confidence labels describe sample size, not guaranteed improvements. Cancelled candidates do not count as usable answers. The analysis never requests retained message content or modifies settings.

**Models → Compare installed models** lets administrators compare up to four local models. Select a workload and target profile. Benchmark results come from the latest recorded run for that workload. Live averages use retained successes and may include earlier versions of the same tag. VRAM estimates use the last library refresh, configured headroom and a calibrated plan matching the installed digest. Refresh before deciding whether a model fits. Other GPU activity can change available memory. “Unassigned” means the model is absent from the default, profile overrides and pools. Other clients may still use it. Review compatibility warnings and any pool removal before confirming a profile change. A pipeline snapshot is saved first.

**Overview and History → Request timeline** show active work at each Home Assistant poll and recorded timings in the expanded history entry. Local and cloud attempts share a time axis. Expand event times to see when a usable response arrived, which route was selected and whether work continued after delivery. Phase durations can overlap, so avoid adding them together. Update both the gateway and integration to capture precise offsets for new requests. Older entries show the measurements available when they were recorded.

The dashboard actions require the updated Home Assistant integration and frontend together. After a manual upgrade, restart Home Assistant and refresh the browser. When changing built-in defaults in `Management/RuntimeSettings.cs`, regenerate the dashboard values with `python tools/pipeline_defaults.py`.

## Signed releases (v1.3.0 and later)

GitHub builds a draft; the maintainer signs and publishes it locally. Both binary auto-updaters require an independently provisioned public certificate. See [signed release migration and publishing](docs/v1.3-signed-releases.md) before enabling updates. Normal HACS release installation remains supported, but does not enforce these binary signatures.

## v1.3.1 update coordination and repairs

See [v1.3.1 upgrade and signing guide](docs/v1.3.1-upgrade.md). The independently trusted local signing tools now support `prepare-release.ps1` and `publish-release.ps1`, with an explicitly pinned certificate and approved commit record. Windows agent heartbeats carry version/protocol negotiation and rate-limited update requests. The verified Windows runtime can update its mutable worker/helpers without replacing the pinned certificate or verifier. Home Assistant provides native repair issues, metadata-only diagnostics, health and a bounded observed update event history. Wake ownership remains conservatively revoked across agent restarts. HACS installation remains normal and does not independently enforce the binary signature policy.

## v1.3.2 intelligent handover

See [v1.3.2 upgrade and acceptance guide](docs/v1.3.2-upgrade.md). Cloud-enabled instant/balanced chat uses real speculative local/cloud inference, percentage-weighted local preference, accepted-transcript affinity and bounded, preemptible discarded-local warm-up. Ordinary text streams can be selected before completion; tool and JSON responses are buffered and validated. Private and other noneligible requests retain original routing. All cloud usage is accounted for, including discarded candidates; losing responses never become conversation history. The HA configuration exposes eight new handover settings and request history shows candidate latency, affinity and outcomes. Disable speculative handover to revert to the prior routing policy.

### Model Library (v1.4.1)

The combined catalog and benchmark release adds an administrator-only Home Assistant Models view, cloud discovery, local selection/download jobs, protected settings, hardware metrics and comparison. See [Model Library, deployment and recovery](docs/v1.4.1-model-library.md). Multiple local models and capability-aware routing are intentionally deferred; see [v1.5.0 planned scope](docs/v1.5-planned.md).

### Progress-aware handover (v1.4.2)
Native Ollama chat may stream internally and aggregate back to JSON. Pinned requests use a first-content deadline followed by a generation stall deadline; healthy cloud losses retain affinity. Transient readiness probes are tolerated. See [v1.4.2 upgrade notes](docs/v1.4.2-upgrade.md).
