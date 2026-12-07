# Local First AI Gateway — Home Assistant acceptance

Follow [the v1.1 upgrade and acceptance guide](v1.1-upgrade.md) for deployment, backup and full regression order.

## Install in order

1. Update the Linux gateway through the existing managed updater after successful CI and a state backup. Verify version and health. Upgrade existing Windows agent binaries with `upgrade-agent.ps1`, not the first-install script. Keep automatic restoration disabled until verified.
2. Update **Local First AI Gateway** through HACS and restart Home Assistant. The integration owns 142 native entities and 17 actions. See the [inventory](home-assistant-entities.md); manually renamed IDs and multiple gateways may differ. The management token belongs only in the management config entry. The history and provider frontend cards register automatically.
3. No YAML package is needed. Native `test_ai_task` and `test_conversation` actions replace the legacy optional diagnostic scripts. The new dashboard does not depend on those scripts.
4. Save the current full dashboard raw YAML. Use the private merged dashboard if it is based on your current export, or merge the generic five gateway views with the utility (requires Python and PyYAML; input and output must be distinct):

```powershell
python tools/merge_dashboard.py current-dashboard.yaml merged-dashboard.yaml --replace-gateway
```

Only known AI Gateway views are replaced. Validate the output and all gateway IDs, then paste the full merged YAML into the raw dashboard editor. Keep the original export for rollback. The repository release contains no household dashboard, private addresses or tokens.

## Official Ollama integration

The management integration is not an inference provider. Install or reconfigure the **Ollama** integration separately, pointing at the gateway base URL (not the desktop, `/api`, or `/v1`). No API key is needed by default. If optional `Inference:Token` is configured, use that separate credential in the supported client API key field. Do not enter the management token there. See official [Ollama setup](https://www.home-assistant.io/integrations/ollama) and [AI Task](https://www.home-assistant.io/integrations/ai_task/). Use network isolation or authenticated TLS infrastructure appropriate to your deployment; the inference API can incur cloud charges for any authorized network client.

First wake the PC and verify the configured local model is installed and actually present in the direct desktop `/api/tags`. Virtual aliases are now advertised independently of physical model inventory, but `/api/show` still needs real local model metadata. From a trusted LAN client with this repository checked out, run (substitute gateway address):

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
| Private warm | Run native `test_ai_task` with explicit private entity and `confirm: true` while model ready | `passed: true`; local attempt increases, no cloud attempt |
| Plain chat | Run native `test_conversation` with private agent, `confirm: true`, tools disabled | `passed: true`; local route |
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

In Tools / Developer Tools → Actions, select `local_first_ai_gateway.test_ai_task` or `local_first_ai_gateway.test_conversation`, choose your actual gateway-backed entity, and confirm the synthetic test. These native actions validate that the selected Ollama entry points at this gateway; the conversation test refuses agents with device-control tools enabled. Inspect History for actual route, outcome and timing. If cloud fallback fails, check provider key configured, exact provider model, capabilities, effective price/budget, global and per-profile permissions, and provider error. Do not send keys or private data in support logs.

## Scope and known limitations

No live hardware or HA instance was accessed to produce this candidate. CI must still build and test v1.1; the mock tests exercise representative HA request shapes, not a live vendor API or HA UI. Native Ollama cloud fallback emits a single complete NDJSON message for streaming clients, not incremental tokens. Direct OpenAI-compatible provider endpoints only; native vendor adapters/model discovery not delivered. Active inference cancellation, exact OS wake timing, reliable source attribution from stock HA, full attempt history, measured energy optimization, Windows agent auto-update, verified desktop GUI compatibility and cloud-capable deferred jobs remain separate scope decisions or live checks. Deferred jobs persist plaintext prompts/results in protected local storage; ordinary history is metadata-only by default and bounded text capture is opt-in. Budgets are estimated spending thresholds, not hard provider caps. Do not relax private routing or enable insecure access to make a test pass.
