# v1.1.1 Home Assistant entity inventory (cumulative)

These are default entity IDs for one device named `Local First AI Gateway`. Home Assistant may append a suffix or honor existing renames; verify actual IDs in the device entity registry. Unique IDs are entry ID plus stable field key. Gateway settings use the management API. The integration stores Home Assistant settings in the config entry and preserves their existing unique IDs.

## Native configuration controls

| Default entity ID | Gateway setting | Range / options |
|---|---|---|
| `number.local_first_ai_gateway_queue_limit` | `queueLimit` | 0–1024 |
| `number.local_first_ai_gateway_priority_aging_seconds` | `priorityAgingSeconds` | 1–3600 s |
| `select.local_first_ai_gateway_default_priority` | `defaultPriority` | background, normal, interactive |
| `switch.local_first_ai_gateway_inference_enabled` | `inferenceEnabled` | On/off |
| `switch.local_first_ai_gateway_use_native_llama_cpp` | `nativeLlamaEnabled` | On selects native text, embeddings and GGUF management. Standalone desktops require on. Dual installations can select Ollama by switching off. |
| `number.local_first_ai_gateway_native_llama_gpu_layers` | `nativeLlamaGpuLayers` | −1 automatic, 0 CPU, 1–1024 offload layers |
| `number.local_first_ai_gateway_native_llama_cpu_threads` | `nativeLlamaThreads` | 0 automatic, 1–256 threads |
| `number.local_first_ai_gateway_native_llama_context_tokens` | `nativeLlamaContextTokens` | 128–2097152 tokens, default 8192 |
| `select.local_first_ai_gateway_native_llama_moe_cache_mode` | `nativeLlamaMoeCacheMode` | `auto`, `cuda_only`, `manual`, `off` (default `auto`) |
| `number.local_first_ai_gateway_native_llama_moe_cache_mib` | `nativeLlamaMoeCacheMiB` | 0–131072 MiB, 0 = auto |
| `number.local_first_ai_gateway_native_llama_moe_cpu_layers` | `nativeLlamaMoeCpuLayers` | −1–1024 (−1 = auto / all overflowing MoE experts, 0 = GPU) |
| `number.local_first_ai_gateway_native_llama_moe_cpu_share_percent` | `nativeLlamaMoeCacheCpuSharePercent` | 0–100%, CPU share of MoE cache misses |
| `number.local_first_ai_gateway_native_llama_moe_vram_reserve_mib` | `nativeLlamaMoeVramReserveMiB` | 0–131072 MiB, 0 = inherit VRAM headroom (min 1536 MiB) |
| `switch.local_first_ai_gateway_native_llama_moe_cache_warmup` | `nativeLlamaMoeCacheWarmup` | On/off (default on), pre-populates MoE cache on load |
| `select.local_first_ai_gateway_native_llama_moe_direct_io` | `nativeLlamaMoeDirectIo` | `auto`, `on`, `off` (Windows overlapped Direct I/O for models > RAM) |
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
| `select.local_first_ai_gateway_balanced_priority` | `profiles.interactive.priority` | background, normal, interactive |
| `number.local_first_ai_gateway_balanced_local_wait_seconds` | `profiles.interactive.localWaitSeconds` | 0–1800 s |
| `switch.local_first_ai_gateway_balanced_allow_cloud` | `profiles.interactive.allowCloud` | On/off |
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

Queue attributes: `active_request`, `waiting`, `cloud_requests`, `queue_limit`, `instant_queue_reserve`, `instant_displacements`, `instant_rejections`, `ready_queue`, `displaced_queue`, `instant_restorations`, `active`, `cloud_active`. Provider sensor attributes: `providers`, `profiles`. No keys or request bodies. Queue total includes temporarily displaced entries (`stage: displaced_waiting`); `ready_queue` counts admitted dispatch-ready entries. Displaced entries keep their original age and automatically return when a suitable ready seat opens.

## Configuration forms

Use [AI Gateway → Configuration](home-assistant.md#providers-and-models) or the integration’s **Configure** menu for providers, models, profile order and multi-entity lists. Only Configure handles credentials and endpoint changes for providers with saved keys. The five lists also have [device entities](#editable-entity-lists). Private cloud permission is not editable. No unsupported queue mutation or power/update entities are created.

## v0.6.0 additions

| Default entity ID | Gateway setting / purpose | Range / options |
|---|---|---|
| `switch.local_first_ai_gateway_power_management_enabled` | Power management enabled | On/off |
| `select.local_first_ai_gateway_power_restore_policy` | Restore policy | never / restore_sleep_only / restore_previous |
| `number.local_first_ai_gateway_power_idle_seconds` | Idle timeout | 10–7200 s |
| `number.local_first_ai_gateway_power_minimum_awake_seconds` | Minimum awake duration | 0–7200 s |
| `number.local_first_ai_gateway_power_agent_poll_seconds` | Agent poll interval | 1–10 s |
| `number.local_first_ai_gateway_power_lease_seconds` | Expiring sleep inhibition lease | 15–300 s; at least three polls + 5 s |
| `number.local_first_ai_gateway_power_wake_claim_seconds` | Wake intent validity | 30–1800 s |
| `number.local_first_ai_gateway_power_transition_seconds` | Transition guard | 10–120 s |
| `binary_sensor.local_first_ai_gateway_agent_configured` | Agent token configured | Read only |
| `binary_sensor.local_first_ai_gateway_agent_online` | Recent agent heartbeat | Read only |
| `binary_sensor.local_first_ai_gateway_wake_claimed` | Correlated wake ownership | Read only |
| `binary_sensor.local_first_ai_gateway_safe_to_restore` | Agent reports safe restoration state | Read only |
| `binary_sensor.local_first_ai_gateway_inhibition_active` | Last reported sleep inhibition | Read only |
| `binary_sensor.local_first_ai_gateway_agent_ollama_reachable` | Agent-side Ollama probe | Read only |
| `binary_sensor.local_first_ai_gateway_power_transition_pending` | Power transition guard active | Read only |
| `sensor.local_first_ai_gateway_power_previous_state` | Reported previous state (unknown/sleep/shutdown) | Read only |
| `sensor.local_first_ai_gateway_power_last_action` | Last authorized action | Read only |
| `sensor.local_first_ai_gateway_agent_last_seen_seconds` | Seconds since heartbeat | Read only |
| `sensor.local_first_ai_gateway_power_observed_idle_seconds` | Observed idle seconds | Read only |

Totals: 40 runtime setting entities and 23 telemetry entities (63 overall). Default IDs may differ due to existing registry names.

## v0.7 additions (default entity IDs)

All prefix `local_first_ai_gateway_`; existing IDs preserved. Numbers: `cloud_daily_budget_cents`, `cloud_monthly_budget_cents` (US cents; 0 = unlimited), `usage_retention_days`, `cost_input_weight`. Selects: `instant_selection_strategy`, `balanced_selection_strategy`, `background_selection_strategy`. Provider and model budgets and model prices are managed in integration options rather than scalar entities (provider/model counts are dynamic).

For both `today` and `month` (UTC), sensors `local_<period>_attempts`, `local_<period>_successes`, `local_<period>_failures`, `local_<period>_average_latency_seconds`, corresponding `cloud_<period>_*` sensors, and `cloud_<period>_known_cost_usd`, `cloud_<period>_unknown_cost`, `cloud_<period>_input_tokens`, `cloud_<period>_output_tokens`. `sensor.local_first_ai_gateway_cloud_today_known_cost_usd` has non-recorded `models` and `fallback_reasons` attributes. Binary sensors: `usage_ledger_healthy`, `cloud_daily_budget_reached`, `cloud_monthly_budget_reached` (the latter two also indicate unresolved charge/storage blocks when applicable). A known-cost value is an estimate, not the total bill. Missing usage displays unknown rather than zero.

## v0.8 additions (default entity IDs)

| Default entity ID | Purpose / range |
|---|---|
| `switch.local_first_ai_gateway_automatic_pricing_enabled` | Automatic catalogue pricing |
| `number.local_first_ai_gateway_pricing_refresh_hours` | 1–168 h |
| `number.local_first_ai_gateway_pricing_max_age_hours` | 1–720 h, at least refresh interval |
| `number.local_first_ai_gateway_maintenance_lease_seconds` | 30–3600 s |
| `switch.local_first_ai_gateway_automatic_updates_enabled` | Enable managed updater checks |
| `number.local_first_ai_gateway_update_check_interval_seconds` | 60–86400 s |
| `sensor.local_first_ai_gateway_pricing_unknown_models` | Unknown/incomplete price count; `models` and `sources` attributes include effective prices, source and timestamps |
| `sensor.local_first_ai_gateway_pricing_stale_models` | Expired cached price count |
| `sensor.local_first_ai_gateway_installed_version` | Installed gateway release |
| `sensor.local_first_ai_gateway_available_version` | Latest version observed by updater |
| `sensor.local_first_ai_gateway_failed_version` | Suppressed failed release |
| `sensor.local_first_ai_gateway_update_state` | Last updater state |
| `sensor.local_first_ai_gateway_last_update_check` | UTC timestamp of last check |
| `sensor.local_first_ai_gateway_maintenance_remaining_seconds` | Remaining manual maintenance lease |
| `binary_sensor.local_first_ai_gateway_maintenance_active` | Manual maintenance drain active |
| `binary_sensor.local_first_ai_gateway_deployment_active` | Deployment admission reservation |
| `binary_sensor.local_first_ai_gateway_update_check_requested` | Manual check queued |
| `button.local_first_ai_gateway_refresh_prices` | Refresh eligible public catalogues |
| `button.local_first_ai_gateway_maintenance_start` | Start bounded maintenance drain |
| `button.local_first_ai_gateway_maintenance_stop` | End manual drain |
| `button.local_first_ai_gateway_check_update` | Request check and eligible installation |

Totals: 53 scalar configuration entities, 61 telemetry entities, four buttons (118 total, before actual registry naming). Queue mutations use confirmed integration options forms instead of per-request entities. The native integration is HACS-updatable. Update controls require the one-time managed updater script replacement; HA cannot restart the LXC service itself.

## v0.9 deferred-job additions

Prefix all suffixes below with `local_first_ai_gateway_`; actual entity registry IDs may differ.

| Domain | Suffix | Purpose |
|---|---|---|
| switch | deferred_enabled | Enable durable local jobs (default off) |
| switch | deferred_wake_at_deadline | Permit wake/warmup at deadline (default off) |
| number | deferred_capacity | Total stored jobs, including retained results |
| number | deferred_default_wait_seconds | Default waiting budget |
| number | deferred_deadline_grace_seconds | Extra time for deadline warmup |
| number | deferred_poll_seconds | Worker polling interval |
| number | deferred_execution_timeout_seconds | Maximum inference duration |
| number | deferred_retention_hours | Terminal record/result retention |
| number | deferred_max_output_tokens | Maximum requested output tokens |
| binary_sensor | deferred_store_healthy | Durable store usable |
| sensor | deferred_waiting | Waiting count; `jobs` metadata attribute (not recorded) |
| sensor | deferred_running | Running count |
| sensor | deferred_completed | Retained completed count |
| sensor | deferred_terminal | All retained terminal count |

v0.9 totals: 62 editable scalar entities, 66 telemetry entities and four buttons (132 total). Five new integration actions (not entities): `submit_deferred`, `list_deferred`, `get_deferred_result`, `cancel_deferred`, `delete_deferred`. Prompts and result contents are not entity attributes; only explicit authenticated action responses contain result text.

## Legacy v1.0 YAML-owned scripts (not needed in v1.1)

The consolidated package `home_assistant/packages/local_first_ai_gateway.yaml` adds only these two manually invoked scripts. Native entity count remains 132 (62 settings, 66 telemetry, four buttons). No helpers duplicate broker state.

| Default entity ID | Purpose |
|---|---|
| `script.local_first_ai_gateway_ai_task_test` | Explicitly selected Ollama AI Task, structured non-sensitive sample data |
| `script.local_first_ai_gateway_conversation_test` | Explicitly selected Ollama conversation agent, non-sensitive text test |

Actual AI Task and conversation entity IDs come from official Ollama subentries created on the target HA instance. See acceptance guide; do not assume the suggested names are existing entity IDs.

## v1.1 history, power diagnostics and native actions

| Default entity ID | Purpose |
|---|---|
| `switch.local_first_ai_gateway_history_enabled` | Persist request-level metadata (default on) |
| `switch.local_first_ai_gateway_history_content_enabled` | Opt into bounded retained text (default off) |
| `switch.local_first_ai_gateway_history_infer_conversations` | Infer continuation groups (default on) |
| `number.local_first_ai_gateway_history_retention_days` | Retention 1–365 days (default 30) |
| `number.local_first_ai_gateway_history_max_rows` | 100–100,000 rows (default 20,000) |
| `binary_sensor.local_first_ai_gateway_inference_auth_required` | Optional inference bearer configured |
| `binary_sensor.local_first_ai_gateway_manual_restore_requested` | Expedited safe restoration requested |
| `sensor.local_first_ai_gateway_power_restore_block_reason` | Why broker cannot restore yet |
| `sensor.local_first_ai_gateway_power_restore_eligible_action` | Eligible restoration action, not proof of OS success |
| `sensor.local_first_ai_gateway_power_restore_countdown_seconds` | Remaining broker delay when otherwise eligible |

83 editable scalar entities, 97 telemetry entities, five buttons (185 total). No new YAML-owned entities. Existing unique IDs are preserved. History and provider cards are automatically registered by the integration. A single gateway device is assumed by the generic dashboard; if you use multiple gateways or renamed entities, adapt its IDs and card `config_entry_id` as needed.

Native actions (all in `local_first_ai_gateway`):
- `submit_deferred` — Store a text generation job and return its ID immediately. Omitted policy retains legacy local-only behavior; explicit `policy: eventually` permits configurable passive wait, wake, local grace and hard expiry. Cloud requires `allow_cloud: true` and current gateway/Background-profile permission. Prompts are persisted on the gateway; avoid sensitive data in HA automation traces.
- `list_deferred` — Return metadata only, without prompts or results.
- `get_deferred_result` — Return job metadata and its completed response text, if available. Result may be present in automation traces.
- `cancel_deferred` — Permanently cancel a waiting job. Running jobs are not interrupted.
- `delete_deferred` — Delete a completed, failed, cancelled, expired or interrupted job and its retained result.
- `list_history` — Return a page of metadata-only inference history. Filter by explicit or inferred conversation ID, source, route or outcome.
- `delete_history` — Permanently delete one request or all history if no ID is supplied. Does not alter usage accounting.
- `manage_waiting_request` — Cancel or reprioritize a waiting request. Cannot interrupt active inference or change privacy.
- `clear_waiting_queue` — Cancel all waiting requests without cloud fallback. Active inference is unaffected.
- `get_history_content` — Explicit administrator-only retrieval. May contain sensitive content; avoid traces and exports.
- `desktop_power` — Wake manually, expedite a gateway-owned restoration, or request independent manual sleep/shutdown after explicit confirmation. Independent actions can affect an unlocked PC; save work first.
- `manage_entity_list` — Add, remove or replace multiple members of one list entity. Returns the resulting count.
- `manage_cloud_target` — Add, edit or remove a provider or model with administrator confirmation and the displayed settings revision. API keys stay in Configure.
- `list_provider_configuration` — Return redacted provider/model configuration and current settings revision.
- `set_cloud_target_enabled` — Set a provider or individual model enabled flag using the displayed settings revision. Existing order and credentials are retained.
- `set_profile_model_order` — Replace a cloud-eligible profile's explicit model order using provider/model IDs and displayed revision. Empty order uses all eligible models.
- `test_ai_task` — Run a synthetic structured-output test. A cloud-enabled profile may incur cost.
- `test_conversation` — Run a synthetic text test on a gateway-backed Ollama agent with device tools disabled. A cloud-enabled profile may incur cost.
- `revalidate_metadata` — Mark cached model metadata stale; the next discovery request refreshes it if the desktop is reachable. No wake or paid inference.

## Complete default native entity ID index (v1.1)

All 342 IDs below are represented across the six gateway views. Verify the live entity registry if you renamed any entities.

### binary_sensor (22)

- `binary_sensor.local_first_ai_gateway_active`
- `binary_sensor.local_first_ai_gateway_agent_configured`
- `binary_sensor.local_first_ai_gateway_agent_ollama_reachable`
- `binary_sensor.local_first_ai_gateway_agent_online`
- `binary_sensor.local_first_ai_gateway_agent_raw_safe_to_restore`
- `binary_sensor.local_first_ai_gateway_cloud_daily_budget_reached`
- `binary_sensor.local_first_ai_gateway_cloud_monthly_budget_reached`
- `binary_sensor.local_first_ai_gateway_connected`
- `binary_sensor.local_first_ai_gateway_deferred_store_healthy`
- `binary_sensor.local_first_ai_gateway_deployment_active`
- `binary_sensor.local_first_ai_gateway_inference_auth_required`
- `binary_sensor.local_first_ai_gateway_inhibition_active`
- `binary_sensor.local_first_ai_gateway_local_model_ready`
- `binary_sensor.local_first_ai_gateway_maintenance_active`
- `binary_sensor.local_first_ai_gateway_manual_restore_requested`
- `binary_sensor.local_first_ai_gateway_ollama_reachable`
- `binary_sensor.local_first_ai_gateway_power_transition_pending`
- `binary_sensor.local_first_ai_gateway_safe_to_restore`
- `binary_sensor.local_first_ai_gateway_update_check_requested`
- `binary_sensor.local_first_ai_gateway_usage_ledger_healthy`
- `binary_sensor.local_first_ai_gateway_wake_claimed`
- `binary_sensor.local_first_ai_gateway_windows_update_active`

### button (5)

- `button.local_first_ai_gateway_check_update`
- `button.local_first_ai_gateway_check_windows_update`
- `button.local_first_ai_gateway_maintenance_start`
- `button.local_first_ai_gateway_maintenance_stop`
- `button.local_first_ai_gateway_refresh_prices`

### number (57)

- `number.local_first_ai_gateway_background_local_wait_seconds`
- `number.local_first_ai_gateway_background_local_maximum_execution_seconds`
- `number.local_first_ai_gateway_background_cloud_timeout_seconds`
- `number.local_first_ai_gateway_balanced_local_wait_seconds`
- `number.local_first_ai_gateway_balanced_local_maximum_execution_seconds`
- `number.local_first_ai_gateway_balanced_cloud_timeout_seconds`
- `number.local_first_ai_gateway_cloud_concurrency`
- `select.local_first_ai_gateway_currency`
- `number.local_first_ai_gateway_usd_to_eur_rate_micros`
- `number.local_first_ai_gateway_cloud_daily_budget_cents`
- `number.local_first_ai_gateway_cloud_monthly_budget_cents`
- `number.local_first_ai_gateway_cloud_penalty_percent`
- `number.local_first_ai_gateway_cloud_timeout_seconds`
- `number.local_first_ai_gateway_conversation_affinity_minutes`
- `number.local_first_ai_gateway_cost_input_weight`
- `number.local_first_ai_gateway_deferred_capacity`
- `number.local_first_ai_gateway_deferred_deadline_grace_seconds`
- `number.local_first_ai_gateway_eventually_passive_seconds`
- `number.local_first_ai_gateway_eventually_grace_seconds`
- `number.local_first_ai_gateway_eventually_completion_seconds`
- `number.local_first_ai_gateway_eventually_cloud_timeout_seconds`
- `number.local_first_ai_gateway_deferred_default_wait_seconds`
- `number.local_first_ai_gateway_deferred_execution_timeout_seconds`
- `number.local_first_ai_gateway_deferred_max_output_tokens`
- `number.local_first_ai_gateway_deferred_poll_seconds`
- `number.local_first_ai_gateway_deferred_retention_hours`
- `number.local_first_ai_gateway_handover_loser_warmup_milliseconds`
- `number.local_first_ai_gateway_handover_queue_wait_milliseconds`
- `number.local_first_ai_gateway_history_max_rows`
- `number.local_first_ai_gateway_history_retention_days`
- `number.local_first_ai_gateway_instant_local_wait_seconds`
- `number.local_first_ai_gateway_instant_local_maximum_execution_seconds`
- `number.local_first_ai_gateway_instant_cloud_timeout_seconds`
- `number.local_first_ai_gateway_keep_alive_seconds`
- `number.local_first_ai_gateway_warmup_context_tokens`
- `number.local_first_ai_gateway_local_fallback_milliseconds`
- `switch.local_first_ai_gateway_adaptive_first_content_enabled`
- `number.local_first_ai_gateway_adaptive_first_content_max_milliseconds`
- `number.local_first_ai_gateway_voice_response_target_words`
- `number.local_first_ai_gateway_local_generation_stall_seconds`
- `number.local_first_ai_gateway_local_maximum_execution_seconds`
- `number.local_first_ai_gateway_local_affinity_failure_tolerance`
- `number.local_first_ai_gateway_readiness_failure_tolerance`
- `switch.local_first_ai_gateway_retain_affinity_on_cloud_win`
- `number.local_first_ai_gateway_maintenance_lease_seconds`
- `number.local_first_ai_gateway_max_cloud_grace_milliseconds`
- `number.local_first_ai_gateway_metadata_cache_seconds`
- `number.local_first_ai_gateway_metadata_timeout_seconds`
- `number.local_first_ai_gateway_power_agent_poll_seconds`
- `number.local_first_ai_gateway_power_idle_seconds`
- `number.local_first_ai_gateway_power_lease_seconds`
- `number.local_first_ai_gateway_power_minimum_awake_seconds`
- `number.local_first_ai_gateway_power_transition_seconds`
- `number.local_first_ai_gateway_power_wake_claim_seconds`
- `number.local_first_ai_gateway_pricing_max_age_hours`
- `number.local_first_ai_gateway_pricing_refresh_hours`
- `number.local_first_ai_gateway_priority_aging_seconds`
- `number.local_first_ai_gateway_private_interactive_local_wait_seconds`
- `number.local_first_ai_gateway_private_interactive_local_maximum_execution_seconds`
- `number.local_first_ai_gateway_private_local_wait_seconds`
- `number.local_first_ai_gateway_private_local_maximum_execution_seconds`
- `number.local_first_ai_gateway_probe_timeout_seconds`
- `number.local_first_ai_gateway_queue_limit`
- `number.local_first_ai_gateway_readiness_poll_seconds`
- `number.local_first_ai_gateway_update_check_interval_seconds`
- `number.local_first_ai_gateway_usage_retention_days`
- `number.local_first_ai_gateway_wake_poll_seconds`
- `number.local_first_ai_gateway_wake_retry_seconds`
- `number.local_first_ai_gateway_wake_timeout_seconds`
- `number.local_first_ai_gateway_warmup_cooldown_seconds`
- `number.local_first_ai_gateway_warmup_timeout_seconds`
- `number.local_first_ai_gateway_windows_update_check_interval_seconds`

### select (11)

- `select.local_first_ai_gateway_eventually_wake`

- `select.local_first_ai_gateway_background_priority`
- `select.local_first_ai_gateway_background_selection_strategy`
- `select.local_first_ai_gateway_balanced_priority`
- `select.local_first_ai_gateway_balanced_selection_strategy`
- `select.local_first_ai_gateway_eventually_selection_strategy`
- `select.local_first_ai_gateway_default_priority`
- `select.local_first_ai_gateway_instant_priority`
- `select.local_first_ai_gateway_instant_selection_strategy`
- `select.local_first_ai_gateway_power_restore_policy`
- `select.local_first_ai_gateway_private_interactive_priority`
- `select.local_first_ai_gateway_private_priority`

### sensor (76)

- `sensor.local_first_ai_gateway_agent_last_seen_seconds`
- `sensor.local_first_ai_gateway_agent_protocol_compatibility`
- `sensor.local_first_ai_gateway_agent_protocol_version`
- `sensor.local_first_ai_gateway_agent_safety_reason`
- `sensor.local_first_ai_gateway_agent_safety_state`
- `sensor.local_first_ai_gateway_available_version`
- `sensor.local_first_ai_gateway_cloud_active`
- `sensor.local_first_ai_gateway_cloud_models`
- `sensor.local_first_ai_gateway_cloud_month_attempts`
- `sensor.local_first_ai_gateway_cloud_month_average_latency_seconds`
- `sensor.local_first_ai_gateway_cloud_month_failures`
- `sensor.local_first_ai_gateway_cloud_month_input_tokens`
- `sensor.local_first_ai_gateway_cloud_month_known_cost_usd`
- `sensor.local_first_ai_gateway_cloud_month_known_cost_eur`
- `sensor.local_first_ai_gateway_cloud_month_output_tokens`
- `sensor.local_first_ai_gateway_cloud_month_successes`
- `sensor.local_first_ai_gateway_cloud_month_unknown_cost`
- `sensor.local_first_ai_gateway_cloud_today_attempts`
- `sensor.local_first_ai_gateway_cloud_today_average_latency_seconds`
- `sensor.local_first_ai_gateway_cloud_today_failures`
- `sensor.local_first_ai_gateway_cloud_today_input_tokens`
- `sensor.local_first_ai_gateway_cloud_today_known_cost_usd`
- `sensor.local_first_ai_gateway_cloud_today_known_cost_eur`
- `sensor.local_first_ai_gateway_usd_to_eur_rate`
- `sensor.local_first_ai_gateway_cloud_today_output_tokens`
- `sensor.local_first_ai_gateway_cloud_today_successes`
- `sensor.local_first_ai_gateway_cloud_today_unknown_cost`
- `sensor.local_first_ai_gateway_configuration_revision`
- `sensor.local_first_ai_gateway_deferred_completed`
- `sensor.local_first_ai_gateway_deferred_running`
- `sensor.local_first_ai_gateway_deferred_terminal`
- `sensor.local_first_ai_gateway_deferred_waiting`
- `sensor.local_first_ai_gateway_execution_route`
- `sensor.local_first_ai_gateway_failed_version`
- `sensor.local_first_ai_gateway_ha_integration_version`
- `sensor.local_first_ai_gateway_installed_version`
- `sensor.local_first_ai_gateway_last_update_check`
- `sensor.local_first_ai_gateway_linux_certificate_expiry`
- `sensor.local_first_ai_gateway_linux_certificate_fingerprint`
- `sensor.local_first_ai_gateway_linux_last_verified_version`
- `sensor.local_first_ai_gateway_local_month_attempts`
- `sensor.local_first_ai_gateway_local_month_average_latency_seconds`
- `sensor.local_first_ai_gateway_local_month_failures`
- `sensor.local_first_ai_gateway_local_month_successes`
- `sensor.local_first_ai_gateway_local_today_attempts`
- `sensor.local_first_ai_gateway_local_today_average_latency_seconds`
- `sensor.local_first_ai_gateway_local_today_failures`
- `sensor.local_first_ai_gateway_local_today_successes`
- `sensor.local_first_ai_gateway_maintenance_remaining_seconds`
- `sensor.local_first_ai_gateway_power_last_action`
- `sensor.local_first_ai_gateway_power_manual_block_reason`
- `sensor.local_first_ai_gateway_power_observed_idle_seconds`
- `sensor.local_first_ai_gateway_power_ownership_reason`
- `sensor.local_first_ai_gateway_power_ownership_state`
- `sensor.local_first_ai_gateway_power_previous_state`
- `sensor.local_first_ai_gateway_power_restore_block_reason`
- `sensor.local_first_ai_gateway_power_restore_countdown_seconds`
- `sensor.local_first_ai_gateway_power_restore_eligible_action`
- `sensor.local_first_ai_gateway_power_transition_id`
- `sensor.local_first_ai_gateway_power_wake_id`
- `sensor.local_first_ai_gateway_pricing_stale_models`
- `sensor.local_first_ai_gateway_pricing_unknown_models`
- `sensor.local_first_ai_gateway_providers`
- `sensor.local_first_ai_gateway_queue`
- `sensor.local_first_ai_gateway_queue_capacity`
- `sensor.local_first_ai_gateway_voice_hold_remaining_seconds`
- `sensor.local_first_ai_gateway_voice_session_count`
- `sensor.local_first_ai_gateway_runner_cancellation_evidence`
- `sensor.local_first_ai_gateway_system_health`
- `sensor.local_first_ai_gateway_update_security_events`
- `sensor.local_first_ai_gateway_update_state`
- `sensor.local_first_ai_gateway_warmup_stage`
- `sensor.local_first_ai_gateway_loaded_local_models`
- `sensor.local_first_ai_gateway_runner_loaded_context`
- `sensor.local_first_ai_gateway_runner_requested_context`
- `sensor.local_first_ai_gateway_runner_preparation_loads`
- `sensor.local_first_ai_gateway_windows_certificate_expiry`
- `sensor.local_first_ai_gateway_windows_certificate_fingerprint`
- `sensor.local_first_ai_gateway_windows_failure_stage`
- `sensor.local_first_ai_gateway_windows_installed_version`
- `sensor.local_first_ai_gateway_windows_last_update_check`
- `sensor.local_first_ai_gateway_windows_last_verified_version`
- `sensor.local_first_ai_gateway_windows_target_version`
- `sensor.local_first_ai_gateway_windows_update_state`
- `sensor.local_first_ai_gateway_windows_updater_runtime_version`

### switch (19)

- `switch.local_first_ai_gateway_automatic_pricing_enabled`
- `switch.local_first_ai_gateway_automatic_updates_enabled`
- `switch.local_first_ai_gateway_background_allow_cloud`
- `switch.local_first_ai_gateway_balanced_allow_cloud`
- `switch.local_first_ai_gateway_eventually_allow_cloud`
- `switch.local_first_ai_gateway_cloud_enabled`
- `switch.local_first_ai_gateway_conversation_affinity_enabled`
- `switch.local_first_ai_gateway_deferred_enabled`
- `switch.local_first_ai_gateway_deferred_wake_at_deadline`
- `switch.local_first_ai_gateway_history_content_enabled`
- `switch.local_first_ai_gateway_history_enabled`
- `switch.local_first_ai_gateway_history_infer_conversations`
- `switch.local_first_ai_gateway_inference_enabled`
- `switch.local_first_ai_gateway_instant_allow_cloud`
- `switch.local_first_ai_gateway_power_management_enabled`
- `switch.local_first_ai_gateway_speculative_handover_enabled`
- `switch.local_first_ai_gateway_wake_enabled`
- `switch.local_first_ai_gateway_windows_automatic_updates_enabled`
- `switch.local_first_ai_gateway_windows_update_before_restore`

### text (1)

- `text.local_first_ai_gateway_local_model`

### v1.5 development checkpoint settings

Profile numeric overrides use `-1` to inherit the global default. Instant is an absolute priority tier; the legacy instant priority setting is retained for compatibility. Queue-first applies to speculative chat with existing internal contention; the deferred preemption switch is experimental and defaults off.

- `switch.local_first_ai_gateway_preempt_deferred_for_instant`
- `number.local_first_ai_gateway_instant_cloud_penalty_percent`
- `number.local_first_ai_gateway_instant_max_cloud_grace_milliseconds`
- `number.local_first_ai_gateway_instant_handover_queue_wait_milliseconds`
- `number.local_first_ai_gateway_instant_local_fallback_milliseconds`
- `switch.local_first_ai_gateway_instant_queue_first`
- `number.local_first_ai_gateway_balanced_cloud_penalty_percent`
- `number.local_first_ai_gateway_balanced_max_cloud_grace_milliseconds`
- `number.local_first_ai_gateway_balanced_handover_queue_wait_milliseconds`
- `number.local_first_ai_gateway_balanced_local_fallback_milliseconds`
- `switch.local_first_ai_gateway_balanced_queue_first`

### v1.5 resident pool and desktop protection checkpoint

Resident pools are comma-separated exact local tags. Leave empty to retain the legacy default model. Pool support is experimental and native chat only. Desktop protection is opt-in and blocks unknown or stale attribution.

- `number.local_first_ai_gateway_desktop_recovery_seconds`
- `number.local_first_ai_gateway_external_gpu_threshold_percent`
- `number.local_first_ai_gateway_gpu_attribution_max_age_seconds`
- `number.local_first_ai_gateway_local_pool_headroom_mib`
- `sensor.local_first_ai_gateway_desktop_protection_state`
- `sensor.local_first_ai_gateway_external_gpu_utilization_percent`
- `sensor.local_first_ai_gateway_gpu_attribution_age_seconds`
- `sensor.local_first_ai_gateway_managed_ollama_gpu_utilization_percent`
- `sensor.local_first_ai_gateway_unidentified_gpu_utilization_percent`
- `sensor.local_first_ai_gateway_protected_gpu_utilization_percent`
- `sensor.local_first_ai_gateway_pool_vram_free_mib`
- `sensor.local_first_ai_gateway_pool_ram_free_mib`
- `switch.local_first_ai_gateway_desktop_protection_enabled`
- `text.local_first_ai_gateway_background_local_pool`
- `text.local_first_ai_gateway_balanced_local_pool`
- `text.local_first_ai_gateway_instant_local_pool`
- `text.local_first_ai_gateway_private_interactive_local_pool`
- `text.local_first_ai_gateway_private_local_pool`

### v1.5 calibrated cold loads and buffered preemption

- `text.local_first_ai_gateway_local_pool_cold_load_plans`
- `switch.local_first_ai_gateway_use_native_llama_cpp`
- `number.local_first_ai_gateway_native_llama_gpu_layers`
- `number.local_first_ai_gateway_native_llama_cpu_threads`
- `number.local_first_ai_gateway_native_llama_context_tokens`
- `select.local_first_ai_gateway_native_llama_moe_cache_mode`
- `number.local_first_ai_gateway_native_llama_moe_cache_mib`
- `number.local_first_ai_gateway_native_llama_moe_cpu_layers`
- `number.local_first_ai_gateway_native_llama_moe_cpu_share_percent`
- `number.local_first_ai_gateway_native_llama_moe_vram_reserve_mib`
- `switch.local_first_ai_gateway_native_llama_moe_cache_warmup`
- `select.local_first_ai_gateway_native_llama_moe_direct_io`
- `switch.local_first_ai_gateway_exclusive_ollama_model_management`
- `switch.local_first_ai_gateway_local_pool_idle_eviction_enabled`
- `switch.local_first_ai_gateway_gaming_model_eviction_enabled`
- `sensor.local_first_ai_gateway_gaming_eviction_state`
- `number.local_first_ai_gateway_instant_model_residency_seconds`
- `number.local_first_ai_gateway_voice_conversation_hold_seconds`
- `number.local_first_ai_gateway_voice_session_max_seconds`
- `switch.local_first_ai_gateway_preempt_buffered_for_instant`
- `number.local_first_ai_gateway_instant_queue_reserve`
- `number.local_first_ai_gateway_buffered_preemption_retry_limit`

- `switch.local_first_ai_gateway_cloud_native_streaming_enabled` — prefer upstream SSE for supported cloud models, including internally streamed buffered responses; usage availability depends on provider.

Queue diagnostics include process-local Instant displacement and rejection counters (reset when the scheduler is recreated). Instant reserve is additional to the shared waiting limit; once all ordinary and reserved waiting seats are filled with Instant requests, further Instant requests are rejected locally.

### v1.6 voice streaming, dedicated model overrides and telemetry

- `select.local_first_ai_gateway_voice_delivery_mode`
- `number.local_first_ai_gateway_voice_duplicate_utterance_window_milliseconds`
- `select.local_first_ai_gateway_voice_routing_mode`
- `number.local_first_ai_gateway_voice_first_content_milliseconds`
- `switch.local_first_ai_gateway_voice_adaptive_first_content_enabled`
- `number.local_first_ai_gateway_voice_adaptive_first_content_max_milliseconds`
- `select.local_first_ai_gateway_voice_progress_extension_scope`
- `number.local_first_ai_gateway_voice_active_progress_max_milliseconds`
- `select.local_first_ai_gateway_voice_gpu_mode`
- `number.local_first_ai_gateway_voice_llm_reserve_mib`
- `switch.local_first_ai_gateway_voice_gpu_concurrent_whisper`
- `switch.local_first_ai_gateway_voice_prefill_enabled`
- `switch.local_first_ai_gateway_voice_prefill_cold_only`
- `number.local_first_ai_gateway_voice_prefill_max_tokens`
- `number.local_first_ai_gateway_voice_prefill_batch_tokens`
- `number.local_first_ai_gateway_voice_prefill_yield_ms`
- `number.local_first_ai_gateway_voice_prefill_timeout_ms`
- `select.local_first_ai_gateway_voice_preparation_mode`
- `select.local_first_ai_gateway_voice_preparation_profile`
- `number.local_first_ai_gateway_voice_preparation_context_tokens`
- `number.local_first_ai_gateway_voice_preparation_ttl_seconds`
- `number.local_first_ai_gateway_voice_preparation_cooldown_seconds`
- `number.local_first_ai_gateway_voice_telemetry_retention_days`
- `number.local_first_ai_gateway_voice_telemetry_max_rows`
- `number.local_first_ai_gateway_performance_retention_days`
- `number.local_first_ai_gateway_performance_report_days`
- `number.local_first_ai_gateway_performance_comparison_min_samples`
- `switch.local_first_ai_gateway_performance_advice_enabled`
- `number.local_first_ai_gateway_performance_advice_min_samples`
- `number.local_first_ai_gateway_performance_advice_min_matches`
- `number.local_first_ai_gateway_performance_advice_min_percent`
- `number.local_first_ai_gateway_performance_moderate_min_samples`
- `number.local_first_ai_gateway_performance_moderate_min_matches`
- `sensor.local_first_ai_gateway_voice_preparation_state`
- `sensor.local_first_ai_gateway_voice_runs_total`
- `sensor.local_first_ai_gateway_voice_p50_gateway_ms`
- `sensor.local_first_ai_gateway_voice_p95_gateway_ms`
- `text.local_first_ai_gateway_instant_local_model_override`
- `text.local_first_ai_gateway_balanced_local_model_override`
- `text.local_first_ai_gateway_background_local_model_override`
- `text.local_first_ai_gateway_private_local_model_override`
- `text.local_first_ai_gateway_private_interactive_local_model_override`
- `text.local_first_ai_gateway_voice_local_model_override`
- `text.local_first_ai_gateway_voice_local_pool`
- `select.local_first_ai_gateway_voice_priority`
- `number.local_first_ai_gateway_voice_local_wait_seconds`
- `number.local_first_ai_gateway_voice_local_maximum_execution_seconds`
- `switch.local_first_ai_gateway_voice_allow_cloud`
- `select.local_first_ai_gateway_voice_selection_strategy`
- `number.local_first_ai_gateway_voice_cloud_timeout_seconds`
- `number.local_first_ai_gateway_voice_cloud_penalty_percent`
- `number.local_first_ai_gateway_voice_max_cloud_grace_milliseconds`
- `number.local_first_ai_gateway_voice_handover_queue_wait_milliseconds`
- `number.local_first_ai_gateway_voice_local_fallback_milliseconds`
- `switch.local_first_ai_gateway_voice_queue_first`
- `text.local_first_ai_gateway_voice_private_local_model_override`
- `text.local_first_ai_gateway_voice_private_local_pool`
- `select.local_first_ai_gateway_voice_private_priority`
- `number.local_first_ai_gateway_voice_private_local_wait_seconds`
- `number.local_first_ai_gateway_voice_private_local_maximum_execution_seconds`
- `number.local_first_ai_gateway_voice_private_cloud_penalty_percent`
- `number.local_first_ai_gateway_voice_private_max_cloud_grace_milliseconds`
- `number.local_first_ai_gateway_voice_private_handover_queue_wait_milliseconds`
- `number.local_first_ai_gateway_voice_private_local_fallback_milliseconds`
- `switch.local_first_ai_gateway_voice_private_queue_first`

### Audio endpointing & speaker-isolation pipeline entities

- `switch.local_first_ai_gateway_audio_pipeline_enabled`
- `switch.local_first_ai_gateway_audio_silero_vad_enabled`
- `switch.local_first_ai_gateway_audio_smart_turn_enabled`
- `switch.local_first_ai_gateway_audio_smart_turn_desktop_enabled`
- `switch.local_first_ai_gateway_audio_speaker_gate_enabled`
- `switch.local_first_ai_gateway_audio_voxlock_enabled`
- `switch.local_first_ai_gateway_audio_desktop_stt_enabled`
- `switch.local_first_ai_gateway_audio_desktop_stt_gpu_enabled`
- `select.local_first_ai_gateway_audio_desktop_stt_model`
- `select.local_first_ai_gateway_audio_local_stt_engine`
- `number.local_first_ai_gateway_audio_local_parakeet_threads`
- `switch.local_first_ai_gateway_audio_home_assistant_link_stt_when_pc_asleep`
- `number.local_first_ai_gateway_audio_desktop_stt_grace_ms`
- `number.local_first_ai_gateway_audio_desktop_stt_timeout_ms`
- `number.local_first_ai_gateway_audio_desktop_stt_min_free_vram_mib`
- `number.local_first_ai_gateway_audio_max_listen_seconds`
- `number.local_first_ai_gateway_audio_silero_threshold_percent`
- `number.local_first_ai_gateway_audio_silero_min_silence_ms`
- `number.local_first_ai_gateway_audio_silero_min_speech_ms`
- `number.local_first_ai_gateway_audio_silero_min_speech_rms_dbfs`
- `number.local_first_ai_gateway_audio_smart_turn_threshold_percent`
- `number.local_first_ai_gateway_audio_smart_turn_max_wait_ms`
- `number.local_first_ai_gateway_audio_smart_turn_trailing_silence_ms`
- `number.local_first_ai_gateway_audio_smart_turn_recheck_interval_ms`
- `number.local_first_ai_gateway_audio_smart_turn_timeout_ms`
- `number.local_first_ai_gateway_audio_smart_turn_cold_boost_ms`
- `number.local_first_ai_gateway_audio_smart_turn_cold_boost_turns`
- `number.local_first_ai_gateway_audio_speaker_gate_threshold_percent`
- `number.local_first_ai_gateway_audio_speaker_gate_anchor_ms`
- `number.local_first_ai_gateway_audio_speaker_gate_mismatch_ms`
- `number.local_first_ai_gateway_audio_speaker_gate_timeout_ms`
- `number.local_first_ai_gateway_audio_voxlock_chunk_ms`
- `switch.local_first_ai_gateway_audio_early_stt_enabled`
- `switch.local_first_ai_gateway_audio_early_stt_reuse`
- `switch.local_first_ai_gateway_voice_local_acknowledgements`
- `number.local_first_ai_gateway_audio_voxlock_timeout_ms`
- `number.local_first_ai_gateway_audio_legacy_sidecar_min_free_vram_mib`
- `number.local_first_ai_gateway_audio_upstream_stt_timeout_seconds`
- `select.local_first_ai_gateway_audio_speaker_anchor_mode`
- `text.local_first_ai_gateway_audio_upstream_stt_endpoint`
- `switch.local_first_ai_gateway_audio_clip_retention_enabled`
- `number.local_first_ai_gateway_audio_clip_retention_days`
- `number.local_first_ai_gateway_audio_clip_max_count`
- `number.local_first_ai_gateway_audio_clip_max_seconds`
- `number.local_first_ai_gateway_audio_clip_queue_capacity`
- `number.local_first_ai_gateway_audio_clip_queue_mib`
- `binary_sensor.local_first_ai_gateway_audio_voxlock_active`
- `binary_sensor.local_first_ai_gateway_audio_desktop_stt_ready`
- `sensor.local_first_ai_gateway_audio_last_endpoint_reason`
- `sensor.local_first_ai_gateway_audio_last_endpoint_latency_ms`
- `sensor.local_first_ai_gateway_audio_last_stt_backend`
- `sensor.local_first_ai_gateway_audio_last_smart_turn_backend`
- `button.local_first_ai_gateway_audio_download_models`
- `stt.local_first_ai_gateway_smart_stt` (Assist Pipeline Speech-to-Text entity)


### Home Assistant configuration entities

Open the gateway device or the **AI Gateway → Configuration** dashboard. Changes apply immediately. Existing entity names and saved options are retained. The seven “turn everything off” switches edit individual members of the saved domain list.

- `switch.local_first_ai_gateway_dynamic_entity_discovery_enabled`
- `select.local_first_ai_gateway_dynamic_tool_schema`
- `number.local_first_ai_gateway_dynamic_reference_minutes`
- `text.local_first_ai_gateway_dynamic_presence_entity`
- `text.local_first_ai_gateway_dynamic_label_explicit_only`
- `text.local_first_ai_gateway_dynamic_label_protected`
- `text.local_first_ai_gateway_dynamic_label_read_only`
- `text.local_first_ai_gateway_dynamic_label_hidden`
- `switch.local_first_ai_gateway_dynamic_broad_off_light`
- `switch.local_first_ai_gateway_dynamic_broad_off_fan`
- `switch.local_first_ai_gateway_dynamic_broad_off_media_player`
- `switch.local_first_ai_gateway_dynamic_broad_off_switch`
- `switch.local_first_ai_gateway_dynamic_broad_off_input_boolean`
- `switch.local_first_ai_gateway_dynamic_broad_off_climate`
- `switch.local_first_ai_gateway_dynamic_broad_off_remote`
- `select.local_first_ai_gateway_dynamic_context_mode`
- `number.local_first_ai_gateway_dynamic_conversation_idle_reset_seconds`
- `number.local_first_ai_gateway_dynamic_search_limit`
- `number.local_first_ai_gateway_dynamic_initial_context_bytes`
- `number.local_first_ai_gateway_dynamic_result_bytes`
- `number.local_first_ai_gateway_dynamic_action_target_limit`
- `switch.local_first_ai_gateway_dynamic_parallel_light_actions`
- `switch.local_first_ai_gateway_dynamic_area_hints`
- `number.local_first_ai_gateway_dynamic_presence_max_age_seconds`
- `switch.local_first_ai_gateway_dynamic_entity_history_enabled`
- `number.local_first_ai_gateway_dynamic_history_max_hours`
- `number.local_first_ai_gateway_dynamic_history_max_entities`
- `sensor.local_first_ai_gateway_learned_sentence_recommendations`
- `switch.local_first_ai_gateway_learned_sentences_enabled`
- `number.local_first_ai_gateway_learned_sentences_min_observations`
- `switch.local_first_ai_gateway_learned_sentences_allow_scenes_scripts`
- `switch.local_first_ai_gateway_learned_sentences_allow_parameterized`
- `switch.local_first_ai_gateway_learned_sentences_allow_aliases`
- `number.local_first_ai_gateway_learned_sentences_max_alias_length`
- `number.local_first_ai_gateway_learned_sentences_dismiss_snooze_days`
- `number.local_first_ai_gateway_learned_sentences_observation_retention_days`
- `number.local_first_ai_gateway_learned_sentences_max_observations`
- `number.local_first_ai_gateway_learned_sentences_max_approved_rules`
- `number.local_first_ai_gateway_learned_sentences_max_steps_per_rule`
- `number.local_first_ai_gateway_learned_sentences_min_content_words`
- `number.local_first_ai_gateway_learned_sentences_min_utterance_chars`
- `number.local_first_ai_gateway_learned_sentences_max_utterance_chars`
- `number.local_first_ai_gateway_learned_sentences_turn_commit_delay_ms`
- `number.local_first_ai_gateway_learned_sentences_temp_min`
- `number.local_first_ai_gateway_learned_sentences_temp_max`
- `switch.local_first_ai_gateway_learned_sentences_advisor_enabled`
- `number.local_first_ai_gateway_learned_sentences_advisor_hour`
- `number.local_first_ai_gateway_learned_sentences_advisor_lookback_days`
- `number.local_first_ai_gateway_learned_sentences_advisor_max_phrases`
- `number.local_first_ai_gateway_learned_sentences_advisor_max_tips`
- `number.local_first_ai_gateway_learned_sentences_advisor_wait_seconds`
- `switch.local_first_ai_gateway_learned_sentences_advisor_wake_at_deadline`
- `number.local_first_ai_gateway_voice_progress_cue_threshold`
- `select.local_first_ai_gateway_voice_progress_cue_sound`
- `switch.local_first_ai_gateway_voice_extended_run_events`
- `select.local_first_ai_gateway_satellite_arbitration_mode`
- `select.local_first_ai_gateway_satellite_arbitration_timing`
- `number.local_first_ai_gateway_satellite_arbitration_endpoint_sibling_grace_ms`
- `number.local_first_ai_gateway_satellite_arbitration_endpoint_wait_ms`
- `switch.local_first_ai_gateway_satellite_arbitration_endpoint_prune_losers`
- `number.local_first_ai_gateway_satellite_arbitration_window_ms`
- `select.local_first_ai_gateway_satellite_arbitration_presence_mode`
- `text.local_first_ai_gateway_satellite_arbitration_presence_entity`
- `number.local_first_ai_gateway_satellite_arbitration_presence_max_age_seconds`
- `switch.local_first_ai_gateway_satellite_arbitration_audio_enabled`
- `number.local_first_ai_gateway_satellite_arbitration_audio_wait_ms`
- `number.local_first_ai_gateway_satellite_arbitration_audio_tie_epsilon_db`
- `number.local_first_ai_gateway_satellite_arbitration_audio_snr_weight_percent`
- `number.local_first_ai_gateway_satellite_arbitration_audio_snr_cap_db`
- `number.local_first_ai_gateway_satellite_arbitration_audio_level_weight_percent`
- `number.local_first_ai_gateway_satellite_arbitration_audio_min_speech_ms`
- `number.local_first_ai_gateway_satellite_arbitration_audio_min_quiet_ms`
- `number.local_first_ai_gateway_satellite_arbitration_audio_monitor_max_ms`
- `number.local_first_ai_gateway_satellite_arbitration_audio_noise_floor_dbfs`
- `number.local_first_ai_gateway_queue_polling_interval`
- `number.local_first_ai_gateway_settings_polling_interval`
- `number.local_first_ai_gateway_status_polling_interval`

### Editable entity lists

Each entity displays a count. Enter `+light.kitchen,light.hall` to add members or `-light.hall` to remove one. Use the [list pickers or the manage_entity_list action](home-assistant.md#entity-and-satellite-lists) for bulk edits.

- `text.local_first_ai_gateway_pinned_entities`
- `text.local_first_ai_gateway_private_entities`
- `text.local_first_ai_gateway_voice_satellites`
- `text.local_first_ai_gateway_estimated_playback_satellites`
- `text.local_first_ai_gateway_preferred_satellites`

### Electricity tracking (21)

- `number.local_first_ai_gateway_electricity_psu_efficiency_percent`
- `sensor.local_first_ai_gateway_electricity_status`
- `sensor.local_first_ai_gateway_local_month_active_electricity_cost`
- `sensor.local_first_ai_gateway_local_month_active_kwh`
- `sensor.local_first_ai_gateway_local_month_base_price_share`
- `sensor.local_first_ai_gateway_local_month_total_electricity_cost`
- `sensor.local_first_ai_gateway_local_month_total_kwh`
- `sensor.local_first_ai_gateway_local_month_wake_cooldown_electricity_cost`
- `sensor.local_first_ai_gateway_local_month_wake_cooldown_kwh`
- `sensor.local_first_ai_gateway_local_today_active_electricity_cost`
- `sensor.local_first_ai_gateway_local_today_active_kwh`
- `sensor.local_first_ai_gateway_local_today_base_price_share`
- `sensor.local_first_ai_gateway_local_today_total_electricity_cost`
- `sensor.local_first_ai_gateway_local_today_total_kwh`
- `sensor.local_first_ai_gateway_local_today_wake_cooldown_electricity_cost`
- `sensor.local_first_ai_gateway_local_today_wake_cooldown_kwh`
- `text.local_first_ai_gateway_electricity_desktop_energy_entity`
- `text.local_first_ai_gateway_electricity_desktop_power_entity`
- `text.local_first_ai_gateway_electricity_base_price_entity`
- `text.local_first_ai_gateway_electricity_price_entity`
- `text.local_first_ai_gateway_electricity_house_daily_energy_entity`
- `select.local_first_ai_gateway_background_dynamic_tool_schema`
- `select.local_first_ai_gateway_balanced_dynamic_tool_schema`
- `select.local_first_ai_gateway_eventually_dynamic_tool_schema`
- `select.local_first_ai_gateway_instant_dynamic_tool_schema`
- `select.local_first_ai_gateway_private_dynamic_tool_schema`
- `select.local_first_ai_gateway_private_interactive_dynamic_tool_schema`
- `select.local_first_ai_gateway_voice_dynamic_tool_schema`
- `select.local_first_ai_gateway_voice_private_dynamic_tool_schema`
