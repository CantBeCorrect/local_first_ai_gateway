# v0.5.0 Home Assistant entity inventory

These are default entity IDs for one device named `Local First AI Gateway`. Home Assistant may append a suffix or honor existing renames; verify actual IDs in the device entity registry. Unique IDs are entry ID plus stable field key. All settings are broker-owned and persisted through the management API.

## Native configuration controls

| Default entity ID | Gateway setting | Range / options |
|---|---|---|
| `number.local_first_ai_gateway_queue_limit` | `queueLimit` | 0–1024 |
| `number.local_first_ai_gateway_priority_aging_seconds` | `priorityAgingSeconds` | 1–3600 s |
| `select.local_first_ai_gateway_default_priority` | `defaultPriority` | background, normal, interactive |
| `switch.local_first_ai_gateway_inference_enabled` | `inferenceEnabled` | On/off |
| `number.local_first_ai_gateway_metadata_cache_seconds` | `metadataCacheSeconds` | 0–86400 s |
| `number.local_first_ai_gateway_probe_timeout_seconds` | `probeTimeoutSeconds` | 1–60 s |
| `number.local_first_ai_gateway_metadata_timeout_seconds` | `metadataTimeoutSeconds` | 1–60 s |
| `switch.local_first_ai_gateway_wake_enabled` | `wakeEnabled` | On/off |
| `number.local_first_ai_gateway_wake_timeout_seconds` | `wakeTimeoutSeconds` | 1–1800 s |
| `number.local_first_ai_gateway_wake_retry_seconds` | `wakeRetrySeconds` | 1–120 s |
| `number.local_first_ai_gateway_wake_poll_seconds` | `wakePollSeconds` | 1–60 s |
| `text.local_first_ai_gateway_local_model` | `localModel` | Model name (HA state maximum 255 characters) |
| `switch.local_first_ai_gateway_cloud_enabled` | `cloudEnabled` | On/off |
| `number.local_first_ai_gateway_keep_alive_seconds` | `keepAliveSeconds` | 1–3600 s |
| `number.local_first_ai_gateway_warmup_timeout_seconds` | `warmupTimeoutSeconds` | 1–1800 s |
| `number.local_first_ai_gateway_warmup_cooldown_seconds` | `warmupCooldownSeconds` | 0–3600 s |
| `number.local_first_ai_gateway_readiness_poll_seconds` | `readinessPollSeconds` | 1–60 s |
| `number.local_first_ai_gateway_cloud_timeout_seconds` | `cloudTimeoutSeconds` | 1–600 s |
| `number.local_first_ai_gateway_cloud_concurrency` | `cloudConcurrency` | 1–64 |
| `select.local_first_ai_gateway_instant_priority` | `profiles.instant.priority` | background, normal, interactive |
| `number.local_first_ai_gateway_instant_local_wait_seconds` | `profiles.instant.localWaitSeconds` | 0–1800 s |
| `switch.local_first_ai_gateway_instant_allow_cloud` | `profiles.instant.allowCloud` | On/off |
| `select.local_first_ai_gateway_balanced_priority` | `profiles.balanced.priority` | background, normal, interactive |
| `number.local_first_ai_gateway_balanced_local_wait_seconds` | `profiles.balanced.localWaitSeconds` | 0–1800 s |
| `switch.local_first_ai_gateway_balanced_allow_cloud` | `profiles.balanced.allowCloud` | On/off |
| `select.local_first_ai_gateway_background_priority` | `profiles.background.priority` | background, normal, interactive |
| `number.local_first_ai_gateway_background_local_wait_seconds` | `profiles.background.localWaitSeconds` | 0–1800 s |
| `switch.local_first_ai_gateway_background_allow_cloud` | `profiles.background.allowCloud` | On/off |
| `select.local_first_ai_gateway_private_priority` | `profiles.private.priority` | background, normal, interactive |
| `number.local_first_ai_gateway_private_local_wait_seconds` | `profiles.private.localWaitSeconds` | 1–1800 s |
| `select.local_first_ai_gateway_private_interactive_priority` | `profiles.private-interactive.priority` | background, normal, interactive |
| `number.local_first_ai_gateway_private_interactive_local_wait_seconds` | `profiles.private-interactive.localWaitSeconds` | 1–1800 s |

## Telemetry

| Default entity ID | Purpose |
|---|---|
| `binary_sensor.local_first_ai_gateway_connected` | Gateway connected |
| `binary_sensor.local_first_ai_gateway_ollama_reachable` | Ollama reachable |
| `binary_sensor.local_first_ai_gateway_local_model_ready` | Local model ready |
| `binary_sensor.local_first_ai_gateway_active` | Active work |
| `sensor.local_first_ai_gateway_queue` | Queued local requests |
| `sensor.local_first_ai_gateway_queue_capacity` | Queue capacity |
| `sensor.local_first_ai_gateway_cloud_active` | Active cloud requests |
| `sensor.local_first_ai_gateway_warmup_stage` | Warm-up stage |
| `sensor.local_first_ai_gateway_execution_route` | Execution route |
| `sensor.local_first_ai_gateway_configuration_revision` | Configuration revision |
| `sensor.local_first_ai_gateway_providers` | Configured providers |
| `sensor.local_first_ai_gateway_cloud_models` | Configured cloud models |

Queue attributes: `active_request`, `waiting`, `cloud_requests`, `queue_limit`, `active`, `cloud_active`. Provider sensor attributes: `providers`, `profiles`. No keys or request bodies.

## Configuration forms

All provider/model fields (ID at creation, enabled, HTTPS endpoint, concurrency, credential replacement/clear, model name, capabilities, optional reasoning effort/temperature/token limit), profile ordered model selection, and HA polling intervals are editable through **Settings → Devices & services → Local First AI Gateway → Configure**. Private cloud permission is not editable. No unsupported queue mutation or power/update entities are created.
