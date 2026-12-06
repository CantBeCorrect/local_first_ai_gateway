# Local First AI Gateway

A lightweight .NET 10 gateway for a remote Ollama server on a computer that can be started using Wake-on-LAN. It forwards supported Ollama and OpenAI-compatible requests, schedules inference by priority, and caches model metadata without waking the computer for discovery. No external NuGet dependencies.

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

GET /health is gateway-only; GET /gateway/status probes Ollama without waking it. GET /api/tags, /api/version, /v1/models, /v1/models/{id}, POST /api/show cache successful metadata responses for 60 seconds; stale entries are served when the upstream is unreachable. /api/show keys include the exact request body. First metadata requests require a running desktop; unseeded requests return 503 when offline. Cached model info can be stale and should be refreshed after model changes. GET /api/ps never wakes the desktop.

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
