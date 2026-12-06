# Local First AI Gateway v1.0 — Home Assistant delivery and acceptance

## Install in order

1. Update the Linux gateway through the existing stable release updater. Verify installed version and health; ensure the managed v0.8 updater migration has already been performed. No new runtime settings or Windows service installation are required for this release. Keep your existing private configuration and backups.
2. Update the management integration **Local First AI Gateway** through HACS; restart Home Assistant. The native integration is the only owner of the 132 configuration, telemetry and button entities. See [inventory](home-assistant-entities.md) and verify actual IDs in the device registry; manually renamed IDs and multiple gateways may differ. The management token belongs only in the management config entry, not in the official Ollama config.
3. Copy `home_assistant/packages/local_first_ai_gateway.yaml` to `/config/packages/local_first_ai_gateway.yaml`. If HA already loads packages, do not change the existing include. Otherwise, add `packages: !include_dir_named packages` under the existing `homeassistant:` key in `configuration.yaml` (do not create a second key). Check configuration before restarting. The package contains two manually invoked diagnostic scripts; no settings helpers or automatic AI calls are necessary. Both scripts return their response through the calling HA action. They do not prove which route was used: check gateway counters or direct response headers. If you have renamed scripts/entities, use their actual IDs. If you do not want diagnostics, normal inference does not depend on these scripts.
4. Back up your full existing dashboard YAML from the raw configuration editor. Add `home_assistant/dashboard-view.yaml` as a new view under `views:`, or use the merge utility with your current export. Example (requires Python and PyYAML; input and output must be distinct):

```sh
python tools/merge_dashboard.py current-dashboard.yaml merged-dashboard.yaml
```

The tool refuses a duplicate view path; replace an already-installed AI Gateway view explicitly rather than duplicating it. Validate the output and all gateway entity IDs, then paste the full merged YAML into the raw dashboard editor. Keep the original export for rollback. The generic repo release contains no household dashboard, private addresses or tokens. The separately delivered personalized snapshot merge is only safe to replace the live dashboard if its baseline is still current.

## Official Ollama integration

The management integration is not an inference provider. Install or reconfigure the **Ollama** integration separately, pointing at the gateway base URL (not the desktop, `/api`, or `/v1`). No API key is needed for the current trusted-LAN inference endpoints. Do not enter the management token there. See official [Ollama setup](https://www.home-assistant.io/integrations/ollama) and [AI Task](https://www.home-assistant.io/integrations/ai_task/). Use network isolation or authenticated TLS infrastructure appropriate to your deployment; the inference API can incur cloud charges for any authorized network client.

First wake the PC and verify the configured local model is installed and actually present in `/api/tags`. From a trusted LAN client with this repository checked out, run (substitute gateway address):

```sh
python tools/gateway_preflight.py http://192.168.1.50:11434
```

This sends no inference requests and primes `/api/tags`, `/api/version`, and `/api/show` for all virtual aliases. It prints only route/metadata diagnostics. If a model is not shown as downloaded in the official Ollama setup UI, **do not attempt to pull a virtual alias**: the gateway intentionally does not permit `/api/pull`. Select an exact `gateway-...:latest` alias after metadata succeeds. If metadata fails while the PC is awake, check upstream Ollama service, allowed networks, configured local model and logs. If it only fails while asleep, re-prime the cache while awake (the v1.0 canonical cache may need reseeding). Send the exact HA error with secrets and private prompts redacted. A successful management connection alone is not evidence that inference works.

Create separate AI Task and Conversation subentries using the official integration UI. Suggested names (not claimed actual entity IDs):

| Subentry type | Suggested name | Exact model | Notes |
|---|---|---|---|
| AI Task | Gateway Instant | gateway-instant:latest | Non-sensitive low-latency tasks; cloud may receive prompt |
| AI Task | Gateway Balanced | gateway-balanced:latest | Short local waiting budget, cloud permitted if enabled |
| AI Task | Gateway Background | gateway-background:latest | Longer wait; caller timeout must be sufficient |
| AI Task | Gateway Private | gateway-private:latest | Sensitive household, calendar or planning data; strictly local |
| AI Task | Gateway Private Interactive | gateway-private-interactive:latest | Sensitive high-priority tasks; strictly local |
| Conversation | Gateway Conversation Instant | gateway-instant:latest | Fast voice, only if cloud disclosure of all conversation context is acceptable |
| Conversation | Gateway Conversation Private | gateway-private-interactive:latest | Private voice, can wait for desktop or fail safely |

Start with tools disabled, thinking disabled if the selected local model supports that setting, a conservative context window (4096 tokens as initial test, then size for tools/history), and keep-alive aligned with gateway settings (e.g. 60 seconds). Official HA client settings may override keep-alive for actual requests. Cloud reasoning is separately configured per provider model. Do not globally select a cloud-eligible AI Task for sensitive AI suggestions. Keep existing working agents/pipelines until acceptance succeeds. To use Assist after testing, choose the intended gateway Conversation agent in Settings → Voice assistants; choose Device control only after testing tool use with safe exposed entities. Home Assistant's official AI Task and conversation entities are created in the UI, not declared by YAML. Record actual IDs in the instance registry before updating Roborock or other automations. Long caller timeouts depend on the client; a private wait budget does not force HA to wait that long.

## Acceptance matrix

Run in the following order; do not send real household data during the initial cloud tests. Cloud-enabled tests may incur a small charge. The user must confirm the actual HA snag before declaring final success.

| Test | Procedure | Expected observation |
|---|---|---|
| Health and management | Read status; edit one harmless setting while idle, refresh, restart HA and restore old value | Successful read, revision increments and persists; token/key never shown |
| Discovery | Run metadata preflight while awake, then repeat when PC is asleep | All aliases and capabilities visible; cached metadata without wake |
| Private warm | Run private AI Task test script with explicit private entity while model ready | Structured `GATEWAY_OK`; local attempt increases, no cloud attempt |
| Plain chat | Run conversation test script with private agent, tools disabled | Text marker; local route |
| Cold hybrid | With no loaded model or asleep PC, use instant profile for synthetic data | Cloud response if provider/price/budget allow; local warm-up starts in parallel |
| Handover | Wait for localModelReady and gateway idle; repeat instant synthetic request | New request uses local; existing cloud generation is not transferred mid-response |
| Private cold | Submit private request with local unavailable; allow wait to end or finish locally | Local route or error, never a cloud call |
| Tool loop | Enable Device control only for a safe test agent and ask a read-only question about a harmless exposed sensor | Successful multi-turn tool result; no physical action needed |
| Agent locked / boot | Leave restoration policy `never`; test after lock and after full WOL boot before logging in | Ollama answers and GPU usage verified; agent online/inhibition observed |
| Restore sleep | Enable `restore_sleep_only` after prior checks, let gateway wake sleeping machine, then remain idle | Sleep only if claimed and safe; user login/unlock revokes permission |
| Restore shutdown | Only after safe sleep test, enable `restore_previous` and test a gateway-initiated cold boot | Shutdown only after claimed safe idle session; uncertain state does not restore |
| Deferred | Enable intentionally, submit non-sensitive text, wait/retrieve/cancel as documented | No cloud calls, no stored prompt/result in telemetry; waiting survives update |
| Deployment | Verify managed updater status; test maintenance start/stop without active inference | New requests blocked during drain, resumed afterward; no automatic destructive test |
| Dashboard | Review all cards and registry IDs | Existing views/templates preserved; gateway entities available, controls work |

To test the direct route from a trusted LAN client, substitute the actual gateway URL. Explicit cloud opt-in is required for the synthetic instant test; private always sends a local-only header. Run the instant command first while cold and later while ready; observe `route=cloud` then `route=local` if all prerequisites are met. Metadata probes themselves never trigger inference.

```sh
python tools/gateway_preflight.py http://192.168.1.50:11434 --profile instant --allow-cloud
```

```sh
python tools/gateway_preflight.py http://192.168.1.50:11434 --profile private
```

The packaged scripts appear as `script.local_first_ai_gateway_ai_task_test` and `script.local_first_ai_gateway_conversation_test`; use Developer Tools → Actions and select your actual gateway-backed entity. Review the structured response and trace if it fails. An Ollama entity selector cannot verify your model alias or its backend URL automatically: select the intended gateway-backed subentry. Do not enable tools on the initial conversation test. If cloud fallback fails, check provider key configured, exact provider model, capabilities, effective price/budget, global and per-profile permissions, and provider error. Do not send keys or private data in support logs.

## Scope and known limitations

No live hardware or HA instance was accessed to produce this candidate. CI must still build/test v1.0, and the original HA setup error needs investigation. The mock tests exercise representative HA request shapes, not a live vendor API or HA UI. Native Ollama cloud fallback emits a single complete NDJSON message for streaming clients, not incremental tokens. Direct OpenAI-compatible provider endpoints only; native vendor adapters/model discovery not delivered. Active inference cancellation, manual power controls, measured power/energy optimization, Windows agent auto-update, wake/load duration statistics and cloud-capable deferred jobs remain separate scope decisions. Deferred jobs persist plaintext prompts/results in protected local storage; ordinary inference does not persist them through this feature. Budgets are estimated spending thresholds, not hard provider caps. Do not relax private routing or enable insecure access to make a test pass.
