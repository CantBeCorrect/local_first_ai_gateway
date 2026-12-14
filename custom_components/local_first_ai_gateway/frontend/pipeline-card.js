/* Interactive tabbed Pipeline & Profile Configurator for Local First AI Gateway.
 * Pure DOM rendering (no innerHTML). Calls native HA entity services (switch/select/number/text/button). */
const DOMAIN = 'local_first_ai_gateway';
const PFX = 'local_first_ai_gateway_';

const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = String(text);
  if (cls) n.className = cls;
  return n;
};

const stObj = (hass, eid) => hass?.states?.[eid] || null;
const stVal = (hass, eid) => stObj(hass, eid)?.state;
const isOn = (hass, eid) => stVal(hass, eid) === 'on';
const niceLabel = (hass, eid, fallback) => {
  if (fallback) return fallback;
  const fn = stObj(hass, eid)?.attributes?.friendly_name;
  if (fn) return fn.replace(/^Local First AI Gateway\s+/i, '');
  return eid.split('.')[1]?.replace(PFX, '').replace(/_/g, ' ') || eid;
};

const fireMoreInfo = (node, entityId) => {
  if (!entityId) return;
  node.dispatchEvent(new CustomEvent('hass-more-info', { bubbles: true, composed: true, detail: { entityId } }));
};

const PROFILES = [
  {
    id: 'voice', label: 'Voice', group: 'Voice', privateOnly: false,
    desc: 'Fast streaming voice turns with optional cloud fallback and early-text delivery.',
    fields: [
      [`text.${PFX}voice_local_model_override`, 'Local model override', 'model'],
      [`text.${PFX}voice_local_pool`, 'Local pool (comma-separated)', 'text'],
      [`select.${PFX}voice_priority`, 'Priority'],
      [`number.${PFX}voice_local_wait_seconds`, 'Local wait budget'],
      [`switch.${PFX}voice_allow_cloud`, 'Allow cloud fallback'],
      [`select.${PFX}voice_selection_strategy`, 'Cloud selection strategy'],
    ],
    advanced: [
      [`number.${PFX}voice_cloud_penalty_percent`, 'Cloud penalty (-1 inherits)'],
      [`number.${PFX}voice_max_cloud_grace_milliseconds`, 'Max cloud grace (-1 inherits)'],
      [`number.${PFX}voice_handover_queue_wait_milliseconds`, 'Handover queue wait (-1 inherits)'],
      [`number.${PFX}voice_local_fallback_milliseconds`, 'First-content wait (-1 inherits)'],
      [`switch.${PFX}voice_queue_first`, 'Queue first'],
    ],
  },
  {
    id: 'voice_private', label: 'Voice Private', group: 'Voice', privateOnly: true,
    desc: 'Strict local-only voice turns. Never sends prompts or entity data to cloud providers.',
    fields: [
      [`text.${PFX}voice_private_local_model_override`, 'Local model override', 'model'],
      [`text.${PFX}voice_private_local_pool`, 'Local pool (comma-separated)', 'text'],
      [`select.${PFX}voice_private_priority`, 'Priority'],
      [`number.${PFX}voice_private_local_wait_seconds`, 'Local wait budget'],
    ],
    advanced: [
      [`number.${PFX}voice_private_cloud_penalty_percent`, 'Cloud penalty (-1 inherits)'],
      [`number.${PFX}voice_private_max_cloud_grace_milliseconds`, 'Max cloud grace (-1 inherits)'],
      [`number.${PFX}voice_private_handover_queue_wait_milliseconds`, 'Handover queue wait (-1 inherits)'],
      [`number.${PFX}voice_private_local_fallback_milliseconds`, 'First-content wait (-1 inherits)'],
      [`switch.${PFX}voice_private_queue_first`, 'Queue first'],
    ],
  },
  {
    id: 'instant', label: 'Instant', group: 'Interactive', privateOnly: false,
    desc: 'Highest-priority general interactive requests with immediate cloud handover when local is slow.',
    fields: [
      [`text.${PFX}instant_local_model_override`, 'Local model override', 'model'],
      [`text.${PFX}instant_local_pool`, 'Local pool (comma-separated)', 'text'],
      [`select.${PFX}instant_priority`, 'Priority'],
      [`number.${PFX}instant_local_wait_seconds`, 'Local wait budget'],
      [`switch.${PFX}instant_allow_cloud`, 'Allow cloud fallback'],
      [`select.${PFX}instant_selection_strategy`, 'Cloud selection strategy'],
    ],
    advanced: [
      [`number.${PFX}instant_cloud_penalty_percent`, 'Cloud penalty (-1 inherits)'],
      [`number.${PFX}instant_max_cloud_grace_milliseconds`, 'Max cloud grace (-1 inherits)'],
      [`number.${PFX}instant_handover_queue_wait_milliseconds`, 'Handover queue wait (-1 inherits)'],
      [`number.${PFX}instant_local_fallback_milliseconds`, 'First-content wait (-1 inherits)'],
      [`switch.${PFX}instant_queue_first`, 'Queue first'],
    ],
  },
  {
    id: 'balanced', label: 'Interactive', group: 'Interactive', privateOnly: false,
    desc: 'Balanced chat & AI Task requests (Balanced alias) that prefer local inference before falling back.',
    fields: [
      [`text.${PFX}balanced_local_model_override`, 'Local model override', 'model'],
      [`text.${PFX}balanced_local_pool`, 'Local pool (comma-separated)', 'text'],
      [`select.${PFX}balanced_priority`, 'Priority'],
      [`number.${PFX}balanced_local_wait_seconds`, 'Local wait budget'],
      [`switch.${PFX}balanced_allow_cloud`, 'Allow cloud fallback'],
      [`select.${PFX}balanced_selection_strategy`, 'Cloud selection strategy'],
    ],
    advanced: [
      [`number.${PFX}balanced_cloud_penalty_percent`, 'Cloud penalty (-1 inherits)'],
      [`number.${PFX}balanced_max_cloud_grace_milliseconds`, 'Max cloud grace (-1 inherits)'],
      [`number.${PFX}balanced_handover_queue_wait_milliseconds`, 'Handover queue wait (-1 inherits)'],
      [`number.${PFX}balanced_local_fallback_milliseconds`, 'First-content wait (-1 inherits)'],
      [`switch.${PFX}balanced_queue_first`, 'Queue first'],
    ],
  },
  {
    id: 'background', label: 'Background', group: 'Async', privateOnly: false,
    desc: 'Low-priority background automations that wait patiently for local GPU availability.',
    fields: [
      [`text.${PFX}background_local_model_override`, 'Local model override', 'model'],
      [`text.${PFX}background_local_pool`, 'Local pool (comma-separated)', 'text'],
      [`select.${PFX}background_priority`, 'Priority'],
      [`number.${PFX}background_local_wait_seconds`, 'Local wait budget'],
      [`switch.${PFX}background_allow_cloud`, 'Allow cloud fallback'],
      [`select.${PFX}background_selection_strategy`, 'Cloud selection strategy'],
    ],
    advanced: [],
  },
  {
    id: 'eventually', label: 'Eventually', group: 'Async', privateOnly: false,
    desc: 'Durable deferred jobs with passive wait windows, optional deadline wake, and opt-in cloud fallback.',
    fields: [
      [`switch.${PFX}eventually_allow_cloud`, 'Allow cloud (with job consent)'],
      [`select.${PFX}eventually_selection_strategy`, 'Cloud selection strategy'],
      [`select.${PFX}eventually_wake`, 'Wake at passive deadline'],
      [`number.${PFX}eventually_passive_seconds`, 'Passive wait (0 inherits)'],
      [`number.${PFX}eventually_grace_seconds`, 'Local grace (0 inherits)'],
      [`number.${PFX}eventually_completion_seconds`, 'Completion budget (0 inherits)'],
    ],
    advanced: [],
  },
  {
    id: 'private', label: 'Private', group: 'Private', privateOnly: true,
    desc: 'Background local-only profile. Cloud routing is permanently prohibited.',
    fields: [
      [`text.${PFX}private_local_model_override`, 'Local model override', 'model'],
      [`text.${PFX}private_local_pool`, 'Local pool (comma-separated)', 'text'],
      [`select.${PFX}private_priority`, 'Priority'],
      [`number.${PFX}private_local_wait_seconds`, 'Local wait budget'],
    ],
    advanced: [],
  },
  {
    id: 'private_interactive', label: 'Private Interactive', group: 'Private', privateOnly: true,
    desc: 'Interactive local-only profile for sensitive chats and private HA entities.',
    fields: [
      [`text.${PFX}private_interactive_local_model_override`, 'Local model override', 'model'],
      [`text.${PFX}private_interactive_local_pool`, 'Local pool (comma-separated)', 'text'],
      [`select.${PFX}private_interactive_priority`, 'Priority'],
      [`number.${PFX}private_interactive_local_wait_seconds`, 'Local wait budget'],
    ],
    advanced: [],
  },
];

const ALL_SEARCHABLE_GROUPS = [
  {
    section: 'Routing & Cloud',
    items: [
      [`switch.${PFX}inference_enabled`, 'Inference enabled'],
      [`switch.${PFX}wake_enabled`, 'Wake desktop on demand'],
      [`text.${PFX}local_model`, 'Default local model', 'model'],
      [`switch.${PFX}cloud_enabled`, 'Cloud fallback enabled'],
      [`switch.${PFX}cloud_native_streaming_enabled`, 'Cloud native streaming'],
      [`number.${PFX}cloud_timeout_seconds`, 'Cloud timeout'],
      [`number.${PFX}cloud_concurrency`, 'Cloud concurrency'],
      [`switch.${PFX}speculative_handover_enabled`, 'Speculative handover'],
      [`switch.${PFX}conversation_affinity_enabled`, 'Conversation affinity'],
      [`switch.${PFX}preempt_deferred_for_instant`, 'Preempt deferred for instant'],
      [`switch.${PFX}preempt_buffered_for_instant`, 'Preempt buffered for instant'],
      [`number.${PFX}cloud_penalty_percent`, 'Global cloud penalty'],
      [`number.${PFX}max_cloud_grace_milliseconds`, 'Global max cloud grace'],
      [`number.${PFX}local_fallback_milliseconds`, 'First-content timeout'],
      [`switch.${PFX}adaptive_first_content_enabled`, 'Adaptive first-content timeout'],
      [`number.${PFX}adaptive_first_content_max_milliseconds`, 'Adaptive first-content max'],
    ],
  },
  {
    section: 'Expert Scheduler, Warmup & Handover',
    items: [
      [`number.${PFX}queue_limit`, 'Queue limit'],
      [`select.${PFX}default_priority`, 'Default priority'],
      [`number.${PFX}priority_aging_seconds`, 'Priority aging'],
      [`number.${PFX}instant_queue_reserve`, 'Instant queue reserve'],
      [`number.${PFX}buffered_preemption_retry_limit`, 'Buffered preemption retries'],
      [`number.${PFX}metadata_cache_seconds`, 'Metadata cache TTL'],
      [`number.${PFX}probe_timeout_seconds`, 'Probe timeout'],
      [`number.${PFX}metadata_timeout_seconds`, 'Metadata timeout'],
      [`number.${PFX}wake_timeout_seconds`, 'Wake timeout'],
      [`number.${PFX}wake_retry_seconds`, 'Wake retry interval'],
      [`number.${PFX}wake_poll_seconds`, 'Wake poll interval'],
      [`number.${PFX}keep_alive_seconds`, 'Ollama keep-alive'],
      [`number.${PFX}warmup_context_tokens`, 'Warmup context tokens'],
      [`number.${PFX}warmup_timeout_seconds`, 'Warmup timeout'],
      [`number.${PFX}warmup_cooldown_seconds`, 'Warmup cooldown'],
      [`number.${PFX}readiness_poll_seconds`, 'Readiness poll interval'],
      [`number.${PFX}local_generation_stall_seconds`, 'Local generation stall timeout'],
      [`number.${PFX}local_maximum_execution_seconds`, 'Local max execution'],
      [`number.${PFX}local_affinity_failure_tolerance`, 'Local affinity failure tolerance'],
      [`number.${PFX}readiness_failure_tolerance`, 'Readiness failure tolerance'],
      [`switch.${PFX}retain_affinity_on_cloud_win`, 'Retain affinity on cloud win'],
      [`number.${PFX}handover_queue_wait_milliseconds`, 'Handover queue wait'],
      [`number.${PFX}handover_loser_warmup_milliseconds`, 'Loser warmup budget'],
      [`number.${PFX}conversation_affinity_minutes`, 'Conversation affinity TTL'],
    ],
  },
  {
    section: 'Voice & Assist',
    items: [
      [`select.${PFX}voice_delivery_mode`, 'Voice delivery mode'],
      [`number.${PFX}voice_response_target_words`, 'Voice target words (0 off)'],
      [`number.${PFX}voice_conversation_hold_seconds`, 'Voice conversation hold'],
      [`number.${PFX}voice_duplicate_utterance_window_milliseconds`, 'Duplicate utterance window'],
      [`number.${PFX}voice_first_content_milliseconds`, 'Voice first-content floor'],
      [`switch.${PFX}voice_adaptive_first_content_enabled`, 'Voice adaptive first-content'],
      [`number.${PFX}voice_adaptive_first_content_max_milliseconds`, 'Voice adaptive first-content max'],
      [`select.${PFX}voice_preparation_mode`, 'Proactive preparation mode'],
      [`select.${PFX}voice_preparation_profile`, 'Preparation target profile'],
      [`number.${PFX}voice_preparation_context_tokens`, 'Preparation context tokens'],
      [`number.${PFX}voice_preparation_ttl_seconds`, 'Preparation TTL'],
      [`number.${PFX}voice_preparation_cooldown_seconds`, 'Preparation cooldown'],
      [`number.${PFX}voice_session_max_seconds`, 'Voice session max duration'],
      [`number.${PFX}voice_telemetry_retention_days`, 'Voice telemetry retention'],
      [`number.${PFX}voice_telemetry_max_rows`, 'Voice telemetry max rows'],
    ],
  },
  {
    section: 'Desktop & GPU Protection',
    items: [
      [`switch.${PFX}desktop_protection_enabled`, 'Desktop protection enabled'],
      [`number.${PFX}external_gpu_threshold_percent`, 'External GPU threshold'],
      [`number.${PFX}desktop_recovery_seconds`, 'Desktop recovery delay'],
      [`switch.${PFX}exclusive_ollama_model_management`, 'Exclusive Ollama model management'],
      [`switch.${PFX}gaming_model_eviction_enabled`, 'Gaming model eviction'],
      [`switch.${PFX}local_pool_idle_eviction_enabled`, 'Idle pool eviction'],
      [`number.${PFX}instant_model_residency_seconds`, 'Instant model residency'],
      [`number.${PFX}local_pool_headroom_mib`, 'VRAM headroom'],
      [`number.${PFX}gpu_attribution_max_age_seconds`, 'GPU attribution max age'],
      [`text.${PFX}local_pool_cold_load_plans`, 'Cold-load VRAM plans'],
    ],
  },
  {
    section: 'Power, Budgets, Updates & Deferred',
    items: [
      [`switch.${PFX}power_management_enabled`, 'Power management enabled'],
      [`select.${PFX}power_restore_policy`, 'Power restore policy'],
      [`number.${PFX}power_idle_seconds`, 'Idle time before restore'],
      [`number.${PFX}power_minimum_awake_seconds`, 'Minimum awake time'],
      [`number.${PFX}power_agent_poll_seconds`, 'Agent poll interval'],
      [`number.${PFX}power_lease_seconds`, 'Agent keep-awake lease'],
      [`number.${PFX}power_wake_claim_seconds`, 'Wake claim window'],
      [`number.${PFX}power_transition_seconds`, 'Power transition grace'],
      [`select.${PFX}currency`, 'Display currency'],
      [`number.${PFX}cloud_daily_budget_cents`, 'Cloud daily budget (cents)'],
      [`number.${PFX}cloud_monthly_budget_cents`, 'Cloud monthly budget (cents)'],
      [`switch.${PFX}automatic_pricing_enabled`, 'Automatic pricing refresh'],
      [`number.${PFX}pricing_refresh_hours`, 'Pricing refresh interval'],
      [`number.${PFX}pricing_max_age_hours`, 'Pricing max age'],
      [`number.${PFX}usd_to_eur_rate_micros`, 'USD→EUR override (micros)'],
      [`number.${PFX}cost_input_weight`, 'Cheapest-cost input weight'],
      [`number.${PFX}usage_retention_days`, 'Usage ledger retention'],
      [`switch.${PFX}automatic_updates_enabled`, 'Linux automatic updates'],
      [`switch.${PFX}windows_automatic_updates_enabled`, 'Windows automatic updates'],
      [`switch.${PFX}windows_update_before_restore`, 'Check Windows update before restore'],
      [`number.${PFX}update_check_interval_seconds`, 'Linux update check interval'],
      [`number.${PFX}windows_update_check_interval_seconds`, 'Windows update check interval'],
      [`number.${PFX}maintenance_lease_seconds`, 'Maintenance lease duration'],
      [`switch.${PFX}deferred_enabled`, 'Deferred jobs enabled'],
      [`switch.${PFX}deferred_wake_at_deadline`, 'Wake at passive deadline'],
      [`number.${PFX}deferred_capacity`, 'Deferred queue capacity'],
      [`number.${PFX}deferred_default_wait_seconds`, 'Deferred default wait'],
      [`number.${PFX}deferred_deadline_grace_seconds`, 'Deferred deadline grace'],
      [`number.${PFX}deferred_execution_timeout_seconds`, 'Deferred execution timeout'],
      [`number.${PFX}deferred_retention_hours`, 'Deferred result retention'],
      [`number.${PFX}deferred_max_output_tokens`, 'Deferred max output tokens'],
      [`number.${PFX}deferred_poll_seconds`, 'Deferred poll interval'],
    ],
  },
];

const fmtKpi = (obj) => {
  if (!obj || obj.state === 'unknown' || obj.state === 'unavailable') return '—';
  const u = obj.attributes?.unit_of_measurement || '';
  const n = Number(obj.state);
  if (Number.isFinite(n) && obj.state.trim() !== '') {
    if (u === 'MiB') return `${(n / 1024).toFixed(2)} GiB`;
    if (u === '%' || u === 'ms') return `${Math.round(n)} ${u}`;
    if (u === 's') return `${Number.isInteger(n) ? n : n.toFixed(1)} s`;
    return u ? `${n} ${u}` : String(n);
  }
  return u ? `${obj.state} ${u}` : String(obj.state);
};

const PIPELINE_STYLE = `
  :host { display: block; width: 100%; }
  ha-card {
    padding: 18px 20px;
    border-radius: var(--ha-card-border-radius, 14px);
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
  }
  .top-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px 16px; margin-bottom: 14px; }
  .top-bar h2 { margin: 0; font-size: 1.12rem; font-weight: 600; letter-spacing: -0.01em; }
  .search-wrap { flex: 1 1 260px; max-width: 380px; }
  input[type="search"], input[type="text"], input[type="number"], select {
    font: inherit; font-size: 0.85rem; color: var(--primary-text-color);
    background: var(--card-background-color, var(--ha-card-background));
    border: 1px solid var(--divider-color); border-radius: 8px; padding: 6px 10px;
    box-sizing: border-box; max-width: 100%;
  }
  input[type="search"] { width: 100%; }
  .tabs {
    display: flex; flex-wrap: nowrap; gap: 4px; padding: 4px;
    background: var(--secondary-background-color); border-radius: 11px; margin-bottom: 16px;
    border: 1px solid color-mix(in srgb, var(--divider-color) 70%, transparent);
    overflow-x: auto;
  }
  @media (max-width: 680px) { .tabs { flex-wrap: wrap; } }
  .tab {
    flex: 1 1 auto; border: none; background: transparent; color: var(--secondary-text-color);
    font: inherit; font-size: 0.84rem; font-weight: 500; padding: 8px 14px; border-radius: 8px;
    cursor: pointer; transition: background 0.15s, color 0.15s; text-align: center; white-space: nowrap;
  }
  .tab:hover { color: var(--primary-text-color); }
  .tab.active {
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-color); font-weight: 600;
    box-shadow: 0 1px 3px rgba(0,0,0,0.16);
  }
  .grid2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
  @media (max-width: 820px) { .grid2 { grid-template-columns: 1fr; } }
  .fields-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 2px 24px; }
  @media (max-width: 860px) { .fields-grid { grid-template-columns: 1fr; } }
  .panel {
    border: 1px solid var(--divider-color); border-radius: 12px; padding: 16px;
    background: color-mix(in srgb, var(--secondary-background-color) 32%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 8px; min-width: 0;
  }
  .panel.dim { opacity: 0.65; }
  .panel-hdr { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 4px; }
  .panel-title { font-size: 0.94rem; font-weight: 600; }
  .muted { color: var(--secondary-text-color); font-size: 0.82rem; margin: 0; }
  .pill {
    display: inline-flex; align-items: center; gap: 5px; padding: 2px 10px; border-radius: 999px;
    font-size: 0.74rem; font-weight: 600; border: 1px solid var(--divider-color);
    background: var(--secondary-background-color); white-space: nowrap;
  }
  .pill.priv { border-color: color-mix(in srgb, var(--success-color, #43a047) 45%, transparent); color: var(--success-color, #4caf50); background: color-mix(in srgb, var(--success-color, #43a047) 12%, transparent); }
  .pill.cloud { border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 45%, transparent); color: var(--primary-color, #29b6f6); background: color-mix(in srgb, var(--primary-color, #03a9f4) 12%, transparent); }
  .pill.warn { border-color: color-mix(in srgb, var(--warning-color, #fb8c00) 45%, transparent); color: var(--warning-color, #ffa726); background: color-mix(in srgb, var(--warning-color, #fb8c00) 12%, transparent); }
  .pdot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; }
  .pdot.priv { background: var(--success-color, #43a047); }
  .pdot.cloud { background: var(--primary-color, #03a9f4); }
  .field {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 7px 0; border-bottom: 1px solid color-mix(in srgb, var(--divider-color) 55%, transparent);
    min-width: 0;
  }
  @media (max-width: 520px) { .field { flex-wrap: wrap; } }
  .field:last-child { border-bottom: none; padding-bottom: 0; }
  .field-lbl { font-size: 0.85rem; cursor: pointer; flex: 1 1 auto; min-width: 120px; }
  .field-lbl:hover { color: var(--primary-color); }
  .field-ctrl { display: flex; align-items: center; gap: 6px; flex: 0 0 auto; justify-content: flex-end; max-width: 100%; }
  .unit { font-size: 0.78rem; color: var(--secondary-text-color); min-width: 18px; }
  .toggle {
    position: relative; width: 42px; height: 24px; border-radius: 999px; border: none; padding: 0;
    background: var(--divider-color); cursor: pointer; transition: background 0.15s; flex: 0 0 auto;
  }
  .toggle[aria-checked="true"] { background: var(--primary-color); }
  .toggle:disabled { opacity: 0.45; cursor: default; }
  .toggle::after {
    content: ""; position: absolute; top: 3px; left: 3px; width: 18px; height: 18px;
    border-radius: 50%; background: #fff; transition: transform 0.15s;
  }
  .toggle[aria-checked="true"]::after { transform: translateX(18px); }
  .btn {
    font: inherit; font-size: 0.8rem; font-weight: 500; padding: 6px 11px; border-radius: 8px;
    border: 1px solid var(--divider-color); background: var(--secondary-background-color);
    color: var(--primary-text-color); cursor: pointer; white-space: nowrap;
  }
  .btn:hover:not(:disabled) { border-color: var(--primary-color); }
  .btn:disabled { opacity: 0.45; cursor: default; }
  .btn.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  .prof-strip { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
  .prof-pill {
    display: inline-flex; align-items: center; gap: 7px; padding: 7px 14px; border-radius: 999px;
    border: 1px solid var(--divider-color); background: var(--secondary-background-color);
    color: var(--primary-text-color); font: inherit; font-size: 0.84rem; cursor: pointer;
    transition: border-color 0.15s, background 0.15s;
  }
  .prof-pill:hover { border-color: var(--primary-color); }
  .prof-pill.active { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); font-weight: 600; }
  .prof-pill.active .pdot { background: #fff; }
  .kpi-strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 10px; margin-bottom: 14px; }
  .kpi {
    border: 1px solid var(--divider-color); border-radius: 10px; padding: 10px 12px;
    background: color-mix(in srgb, var(--secondary-background-color) 35%, var(--ha-card-background, var(--card-background-color, #fff)));
  }
  .kpi-k { font-size: 0.72rem; color: var(--secondary-text-color); text-transform: uppercase; letter-spacing: 0.05em; }
  .kpi-v { font-size: 1rem; font-weight: 600; margin-top: 3px; font-variant-numeric: tabular-nums; }
  details.drawer {
    border: 1px solid var(--divider-color); border-radius: 12px; padding: 11px 16px; margin-top: 12px;
    background: color-mix(in srgb, var(--secondary-background-color) 28%, transparent);
  }
  details.drawer summary { cursor: pointer; font-size: 0.86rem; font-weight: 600; user-select: none; }
  details.drawer .drawer-body { margin-top: 10px; }
  .status-bar { font-size: 0.8rem; color: var(--secondary-text-color); margin-top: 12px; min-height: 1.1em; }
`;

class GatewayPipelineCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.config = {};
    this.activeTab = 'routing';
    this.activeProfile = 'voice';
    this.searchQuery = '';
    this.openDrawers = new Set();
    this.statusMessage = '';
    this.lastFingerprint = '';
  }

  setConfig(config) {
    this.config = { ...config };
    if (config.default_tab) this.activeTab = config.default_tab;
    this.lastFingerprint = '';
    if (this.isConnected && this._hass) this.render(true);
  }

  set hass(value) {
    const prevUser = this._hass?.user;
    this._hass = value;
    if (!this.isConnected) return;
    const userChanged = prevUser?.id !== value?.user?.id || prevUser?.is_admin !== value?.user?.is_admin;
    // Never interrupt typing inside a text/number/search input unless the signed-in user changed.
    const activeEl = this.shadowRoot?.activeElement;
    if (!userChanged && activeEl && activeEl.tagName === 'INPUT') return;
    this.render(userChanged);
  }

  connectedCallback() {
    if (this._hass) this.render(true);
  }

  disconnectedCallback() {
    this.lastFingerprint = '';
    this.shadowRoot.replaceChildren();
  }

  getCardSize() {
    return 10;
  }

  getGridOptions() {
    return { columns: 'full', rows: 'auto' };
  }

  static getStubConfig() {
    return { title: 'Pipeline & Profile Configurator' };
  }

  _allEntityIds() {
    const ids = new Set([
      `binary_sensor.${PFX}inference_auth_required`,
      `sensor.${PFX}loaded_local_models`,
      `sensor.${PFX}desktop_protection_state`,
      `sensor.${PFX}external_gpu_utilization_percent`,
      `sensor.${PFX}managed_ollama_gpu_utilization_percent`,
      `sensor.${PFX}unidentified_gpu_utilization_percent`,
      `sensor.${PFX}protected_gpu_utilization_percent`,
      `sensor.${PFX}gpu_attribution_age_seconds`,
      `sensor.${PFX}pool_vram_free_mib`,
      `sensor.${PFX}gaming_eviction_state`,
      `sensor.${PFX}voice_session_count`,
      `sensor.${PFX}voice_hold_remaining_seconds`,
      `sensor.${PFX}voice_preparation_state`,
      `sensor.${PFX}voice_p50_gateway_ms`,
      `sensor.${PFX}voice_p95_gateway_ms`,
    ]);
    for (const g of ALL_SEARCHABLE_GROUPS) for (const [eid] of g.items) ids.add(eid);
    for (const p of PROFILES) {
      for (const [eid] of p.fields) ids.add(eid);
      for (const [eid] of p.advanced) ids.add(eid);
    }
    return [...ids];
  }

  _fingerprint() {
    const h = this._hass;
    if (!h) return '';
    const parts = [h.user?.id || '', h.user?.is_admin ? '1' : '0', this.activeTab, this.activeProfile, this.searchQuery, this.statusMessage];
    for (const eid of this._allEntityIds()) {
      const o = h.states?.[eid];
      parts.push(o ? `${o.state}|${o.last_updated || ''}` : '-');
    }
    return parts.join(';');
  }

  async _call(domain, service, data, label) {
    if (!this._hass?.user?.is_admin) {
      this.statusMessage = 'Administrator access required to change gateway settings.';
      this.render(true);
      return;
    }
    this.statusMessage = `Updating ${label}…`;
    this._updateStatusEl();
    try {
      await this._hass.callService(domain, service, data);
      this.statusMessage = `Saved ${label}.`;
    } catch (e) {
      this.statusMessage = e?.message ? `Failed to update ${label}: ${e.message}` : `Failed to update ${label} (gateway may be busy; retry when idle).`;
    }
    this._updateStatusEl();
  }

  _updateStatusEl() {
    const s = this.shadowRoot?.querySelector('.status-bar');
    if (s) s.textContent = this.statusMessage;
  }

  _installedModels() {
    const o = stObj(this._hass, `sensor.${PFX}loaded_local_models`);
    const loaded = (o?.attributes?.loaded_models || []).map((m) => m.id).filter(Boolean);
    const unloaded = (o?.attributes?.unloaded_models || []).filter(Boolean);
    return [...new Set([...loaded, ...unloaded])];
  }

  _renderField(eid, customLabel, kindHint = null) {
    const hass = this._hass;
    const isAdmin = Boolean(hass?.user?.is_admin);
    const obj = stObj(hass, eid);
    const domain = eid.split('.')[0];
    const label = niceLabel(hass, eid, customLabel);
    const row = el('div', null, 'field');

    const lbl = el('span', label, 'field-lbl');
    lbl.title = eid;
    lbl.addEventListener('click', () => fireMoreInfo(this, eid));
    row.append(lbl);

    const ctrl = el('div', null, 'field-ctrl');
    if (!obj) {
      ctrl.append(el('span', 'unavailable', 'muted'));
      row.append(ctrl);
      return row;
    }

    if (domain === 'switch') {
      const checked = obj.state === 'on';
      const btn = el('button', null, 'toggle');
      btn.type = 'button';
      btn.setAttribute('role', 'switch');
      btn.setAttribute('aria-label', label);
      btn.setAttribute('aria-checked', checked ? 'true' : 'false');
      btn.disabled = !isAdmin || obj.state === 'unavailable';
      btn.addEventListener('click', () => this._call('switch', checked ? 'turn_off' : 'turn_on', { entity_id: eid }, label));
      ctrl.append(btn);
    } else if (domain === 'select') {
      const sel = document.createElement('select');
      sel.setAttribute('aria-label', label);
      sel.disabled = !isAdmin || obj.state === 'unavailable';
      const options = Array.isArray(obj.attributes?.options) ? obj.attributes.options : [];
      for (const opt of options) {
        const o = el('option', opt);
        o.value = opt;
        if (opt === obj.state) o.selected = true;
        sel.append(o);
      }
      sel.addEventListener('change', () => this._call('select', 'select_option', { entity_id: eid, option: sel.value }, label));
      ctrl.append(sel);
    } else if (domain === 'number') {
      const inp = document.createElement('input');
      inp.type = 'number';
      inp.setAttribute('aria-label', label);
      inp.style.width = '104px';
      if (obj.attributes?.min !== undefined) inp.min = obj.attributes.min;
      if (obj.attributes?.max !== undefined) inp.max = obj.attributes.max;
      if (obj.attributes?.step !== undefined) inp.step = obj.attributes.step;
      inp.value = obj.state !== 'unknown' && obj.state !== 'unavailable' ? obj.state : '';
      inp.disabled = !isAdmin || obj.state === 'unavailable';
      const commit = () => {
        const num = Number(inp.value);
        if (!Number.isFinite(num)) return;
        if (String(num) === String(obj.state)) return;
        this._call('number', 'set_value', { entity_id: eid, value: num }, label);
      };
      inp.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); commit(); } });
      const saveBtn = el('button', 'Save', 'btn');
      saveBtn.type = 'button';
      saveBtn.disabled = !isAdmin || obj.state === 'unavailable';
      saveBtn.addEventListener('click', commit);
      ctrl.append(inp);
      if (obj.attributes?.unit_of_measurement) ctrl.append(el('span', obj.attributes.unit_of_measurement, 'unit'));
      ctrl.append(saveBtn);
    } else if (domain === 'text') {
      const inp = document.createElement('input');
      inp.type = 'text';
      inp.setAttribute('aria-label', label);
      inp.style.width = '180px';
      inp.value = obj.state !== 'unknown' && obj.state !== 'unavailable' ? obj.state : '';
      inp.disabled = !isAdmin || obj.state === 'unavailable';
      if (kindHint === 'model') inp.setAttribute('list', 'lfag-installed-models');
      const commit = () => {
        const val = inp.value.trim();
        if (val === (obj.state === 'unknown' ? '' : obj.state)) return;
        this._call('text', 'set_value', { entity_id: eid, value: val }, label);
      };
      inp.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); commit(); } });
      const saveBtn = el('button', 'Save', 'btn');
      saveBtn.type = 'button';
      saveBtn.disabled = !isAdmin || obj.state === 'unavailable';
      saveBtn.addEventListener('click', commit);
      ctrl.append(inp, saveBtn);
    } else {
      ctrl.append(el('span', obj.state, 'pill'));
    }

    row.append(ctrl);
    return row;
  }

  _renderDrawer(id, title, items, twoCol = false) {
    const d = el('details', null, 'drawer');
    d.open = this.openDrawers.has(id);
    d.addEventListener('toggle', () => {
      if (d.open) this.openDrawers.add(id);
      else this.openDrawers.delete(id);
    });
    d.append(el('summary', title));
    const body = el('div', null, twoCol ? 'drawer-body fields-grid' : 'drawer-body');
    for (const item of items) body.append(this._renderField(item[0], item[1], item[2]));
    d.append(body);
    return d;
  }

  _renderRoutingTab(hass, isAdmin) {
    const wrap = el('div');
    const grid = el('div', null, 'grid2');

    const core = el('div', null, 'panel');
    const ch = el('div', null, 'panel-hdr');
    ch.append(
      el('span', 'Core Pipeline & Local Model', 'panel-title'),
      el('span', isOn(hass, `binary_sensor.${PFX}inference_auth_required`) ? 'Inference auth ON' : 'Inference auth off', 'pill'),
    );
    core.append(ch);
    core.append(
      this._renderField(`switch.${PFX}inference_enabled`, 'Inference enabled'),
      this._renderField(`switch.${PFX}wake_enabled`, 'Wake desktop automatically (WOL)'),
      this._renderField(`text.${PFX}local_model`, 'Default local model', 'model'),
      this._renderField(`switch.${PFX}conversation_affinity_enabled`, 'Conversation affinity'),
    );
    const revBtn = el('button', 'Revalidate model metadata', 'btn');
    revBtn.type = 'button';
    revBtn.disabled = !isAdmin;
    revBtn.addEventListener('click', () => this._call(DOMAIN, 'revalidate_metadata', {}, 'model metadata'));
    core.append(revBtn);
    grid.append(core);

    const cloudOn = isOn(hass, `switch.${PFX}cloud_enabled`);
    const cloud = el('div', null, `panel${cloudOn ? '' : ' dim'}`);
    const clh = el('div', null, 'panel-hdr');
    clh.append(el('span', 'Cloud Fallback & Handover', 'panel-title'), el('span', cloudOn ? 'Enabled' : 'Local only', `pill ${cloudOn ? 'cloud' : 'priv'}`));
    cloud.append(clh);
    cloud.append(this._renderField(`switch.${PFX}cloud_enabled`, 'Cloud fallback enabled'));
    if (cloudOn) {
      cloud.append(
        this._renderField(`switch.${PFX}cloud_native_streaming_enabled`, 'Cloud native streaming'),
        this._renderField(`switch.${PFX}speculative_handover_enabled`, 'Speculative local-first handover'),
        this._renderField(`number.${PFX}cloud_timeout_seconds`, 'Cloud timeout'),
        this._renderField(`number.${PFX}cloud_concurrency`, 'Cloud concurrency'),
      );
      if (isOn(hass, `switch.${PFX}speculative_handover_enabled`)) {
        cloud.append(
          this._renderField(`number.${PFX}cloud_penalty_percent`, 'Local preference penalty'),
          this._renderField(`number.${PFX}max_cloud_grace_milliseconds`, 'Max cloud grace'),
          this._renderField(`number.${PFX}local_fallback_milliseconds`, 'First-content timeout'),
          this._renderField(`switch.${PFX}adaptive_first_content_enabled`, 'Adaptive first-content timeout'),
          this._renderField(`number.${PFX}adaptive_first_content_max_milliseconds`, 'Adaptive first-content max'),
        );
      }
    } else {
      cloud.append(el('p', 'Cloud fallback is disabled. Enable it to configure streaming, handover grace, and concurrency.', 'muted'));
    }
    grid.append(cloud);
    wrap.append(grid);

    const prePanel = el('div', null, 'panel');
    prePanel.style.marginTop = '14px';
    const preFields = el('div', null, 'fields-grid');
    preFields.append(
      this._renderField(`switch.${PFX}preempt_deferred_for_instant`, 'Preempt deferred jobs for instant'),
      this._renderField(`switch.${PFX}preempt_buffered_for_instant`, 'Preempt buffered requests for instant'),
    );
    prePanel.append(
      el('div', 'Queue Preemption for Instant / Voice', 'panel-title'),
      preFields,
    );
    wrap.append(prePanel);

    wrap.append(this._renderDrawer('expert-routing', 'Expert scheduler, wake, warmup & handover timings', ALL_SEARCHABLE_GROUPS[1].items, true));
    return wrap;
  }

  _renderProfilesTab(hass) {
    const wrap = el('div');
    const strip = el('div', null, 'prof-strip');
    for (const p of PROFILES) {
      const btn = el('button', null, `prof-pill${this.activeProfile === p.id ? ' active' : ''}`);
      btn.type = 'button';
      const cloudOk = !p.privateOnly && isOn(hass, `switch.${PFX}${p.id}_allow_cloud`);
      btn.append(el('span', null, `pdot ${cloudOk ? 'cloud' : 'priv'}`), el('span', p.label));
      btn.addEventListener('click', () => {
        this.activeProfile = p.id;
        this.render(true);
      });
      strip.append(btn);
    }
    wrap.append(strip);

    const prof = PROFILES.find((p) => p.id === this.activeProfile) || PROFILES[0];
    const panel = el('div', null, 'panel');
    const ph = el('div', null, 'panel-hdr');
    const badge = prof.privateOnly
      ? el('span', 'Strict Local-Only', 'pill priv')
      : el('span', isOn(hass, `switch.${PFX}${prof.id}_allow_cloud`) ? 'Cloud Eligible' : 'Local Only', `pill ${isOn(hass, `switch.${PFX}${prof.id}_allow_cloud`) ? 'cloud' : 'priv'}`);
    ph.append(el('span', `${prof.label} profile`, 'panel-title'), badge);
    panel.append(ph, el('p', prof.desc, 'muted'));

    const fg = el('div', null, 'fields-grid');
    for (const f of prof.fields) fg.append(this._renderField(f[0], f[1], f[2]));
    panel.append(fg);
    if (prof.advanced.length) {
      panel.append(this._renderDrawer(`prof-adv-${prof.id}`, 'Per-profile handover overrides (-1 inherits global)', prof.advanced, true));
    }
    wrap.append(panel);
    return wrap;
  }

  _renderVoiceTab(hass) {
    const wrap = el('div');
    const kpis = el('div', null, 'kpi-strip');
    for (const [k, eid] of [
      ['Active sessions', `sensor.${PFX}voice_session_count`],
      ['Hold remaining', `sensor.${PFX}voice_hold_remaining_seconds`],
      ['Prep state', `sensor.${PFX}voice_preparation_state`],
      ['p50 gateway', `sensor.${PFX}voice_p50_gateway_ms`],
      ['p95 gateway', `sensor.${PFX}voice_p95_gateway_ms`],
    ]) {
      const box = el('div', null, 'kpi');
      box.append(el('div', k, 'kpi-k'), el('div', fmtKpi(stObj(hass, eid)), 'kpi-v'));
      kpis.append(box);
    }
    wrap.append(kpis);

    const grid = el('div', null, 'grid2');
    const p1 = el('div', null, 'panel');
    p1.append(
      el('div', 'Voice Streaming & Turn Behavior', 'panel-title'),
      this._renderField(`select.${PFX}voice_delivery_mode`, 'Voice delivery mode'),
      this._renderField(`number.${PFX}voice_response_target_words`, 'Target words (0 off)'),
      this._renderField(`number.${PFX}voice_conversation_hold_seconds`, 'Conversation hold'),
      this._renderField(`number.${PFX}voice_duplicate_utterance_window_milliseconds`, 'Duplicate utterance suppression'),
      this._renderField(`number.${PFX}voice_first_content_milliseconds`, 'First-content floor'),
      this._renderField(`switch.${PFX}voice_adaptive_first_content_enabled`, 'Adaptive first-content budget'),
    );
    if (isOn(hass, `switch.${PFX}voice_adaptive_first_content_enabled`)) {
      p1.append(this._renderField(`number.${PFX}voice_adaptive_first_content_max_milliseconds`, 'Adaptive first-content max'));
    }
    grid.append(p1);

    const prepMode = stVal(hass, `select.${PFX}voice_preparation_mode`) || 'off';
    const p2 = el('div', null, `panel${prepMode === 'off' ? ' dim' : ''}`);
    const p2h = el('div', null, 'panel-hdr');
    p2h.append(el('span', 'Proactive Voice Preparation', 'panel-title'), el('span', prepMode, `pill ${prepMode === 'off' ? '' : 'cloud'}`));
    p2.append(p2h, this._renderField(`select.${PFX}voice_preparation_mode`, 'Preparation mode'));
    if (prepMode !== 'off') {
      p2.append(
        this._renderField(`select.${PFX}voice_preparation_profile`, 'Target profile'),
        this._renderField(`number.${PFX}voice_preparation_context_tokens`, 'Preparation context tokens'),
        this._renderField(`number.${PFX}voice_preparation_ttl_seconds`, 'Preparation TTL'),
        this._renderField(`number.${PFX}voice_preparation_cooldown_seconds`, 'Preparation cooldown'),
      );
    } else {
      p2.append(el('p', 'Set to awake_only or wake_and_prepare to pre-warm the voice model when a satellite starts listening.', 'muted'));
    }
    grid.append(p2);
    wrap.append(grid);

    wrap.append(this._renderDrawer('voice-limits', 'Voice session caps & telemetry retention', [
      [`number.${PFX}voice_session_max_seconds`, 'Voice session max duration'],
      [`number.${PFX}voice_telemetry_retention_days`, 'Voice telemetry retention'],
      [`number.${PFX}voice_telemetry_max_rows`, 'Voice telemetry max rows'],
    ]));
    return wrap;
  }

  _renderDesktopTab(hass) {
    const wrap = el('div');
    const kpis = el('div', null, 'kpi-strip');
    for (const [k, eid] of [
      ['Protection', `sensor.${PFX}desktop_protection_state`],
      ['Gaming eviction', `sensor.${PFX}gaming_eviction_state`],
      ['Ollama GPU', `sensor.${PFX}managed_ollama_gpu_utilization_percent`],
      ['External GPU', `sensor.${PFX}external_gpu_utilization_percent`],
      ['Protected GPU', `sensor.${PFX}protected_gpu_utilization_percent`],
      ['Free VRAM', `sensor.${PFX}pool_vram_free_mib`],
    ]) {
      const box = el('div', null, 'kpi');
      box.append(el('div', k, 'kpi-k'), el('div', fmtKpi(stObj(hass, eid)), 'kpi-v'));
      kpis.append(box);
    }
    wrap.append(kpis);

    const grid = el('div', null, 'grid2');
    const protOn = isOn(hass, `switch.${PFX}desktop_protection_enabled`);
    const p1 = el('div', null, `panel${protOn ? '' : ' dim'}`);
    p1.append(
      el('div', 'Desktop & Gaming Protection', 'panel-title'),
      this._renderField(`switch.${PFX}desktop_protection_enabled`, 'Desktop protection enabled'),
    );
    if (protOn) {
      p1.append(
        this._renderField(`number.${PFX}external_gpu_threshold_percent`, 'External GPU threshold'),
        this._renderField(`number.${PFX}desktop_recovery_seconds`, 'Recovery delay after gaming'),
        this._renderField(`switch.${PFX}gaming_model_eviction_enabled`, 'Evict models during gaming'),
      );
    } else {
      p1.append(el('p', 'Enable desktop protection to pause local inference or evict VRAM when gaming or external GPU workloads run.', 'muted'));
    }
    grid.append(p1);

    const p2 = el('div', null, 'panel');
    p2.append(
      el('div', 'Resident Pools & VRAM Management', 'panel-title'),
      this._renderField(`switch.${PFX}exclusive_ollama_model_management`, 'Exclusive Ollama model management'),
      this._renderField(`switch.${PFX}local_pool_idle_eviction_enabled`, 'Idle pool eviction'),
      this._renderField(`number.${PFX}instant_model_residency_seconds`, 'Instant model residency'),
      this._renderField(`number.${PFX}local_pool_headroom_mib`, 'VRAM headroom'),
    );
    grid.append(p2);
    wrap.append(grid);

    wrap.append(this._renderDrawer('gpu-adv', 'Cold-load VRAM plans & attribution staleness', [
      [`number.${PFX}gpu_attribution_max_age_seconds`, 'GPU attribution max age'],
      [`text.${PFX}local_pool_cold_load_plans`, 'Cold-load VRAM plans'],
    ]));
    return wrap;
  }

  _renderOpsTab(hass) {
    const wrap = el('div');
    const grid = el('div', null, 'grid2');

    const pwrOn = isOn(hass, `switch.${PFX}power_management_enabled`);
    const p1 = el('div', null, `panel${pwrOn ? '' : ' dim'}`);
    p1.append(
      el('div', 'Windows Power Restoration', 'panel-title'),
      this._renderField(`switch.${PFX}power_management_enabled`, 'Power management enabled'),
    );
    if (pwrOn) {
      p1.append(
        this._renderField(`select.${PFX}power_restore_policy`, 'Restore policy'),
        this._renderField(`number.${PFX}power_idle_seconds`, 'Idle time before restore'),
        this._renderField(`number.${PFX}power_minimum_awake_seconds`, 'Minimum awake time'),
      );
    }
    p1.append(this._renderDrawer('pwr-adv', 'Agent lease & transition timings', [
      [`number.${PFX}power_agent_poll_seconds`, 'Agent poll interval'],
      [`number.${PFX}power_lease_seconds`, 'Keep-awake lease'],
      [`number.${PFX}power_wake_claim_seconds`, 'Wake claim window'],
      [`number.${PFX}power_transition_seconds`, 'Power transition grace'],
    ]));
    grid.append(p1);

    const p2 = el('div', null, 'panel');
    p2.append(
      el('div', 'Cloud Budgets & Pricing', 'panel-title'),
      this._renderField(`select.${PFX}currency`, 'Display currency'),
      this._renderField(`number.${PFX}cloud_daily_budget_cents`, 'Daily budget (cents)'),
      this._renderField(`number.${PFX}cloud_monthly_budget_cents`, 'Monthly budget (cents)'),
      this._renderField(`switch.${PFX}automatic_pricing_enabled`, 'Automatic pricing refresh'),
    );
    p2.append(this._renderDrawer('price-adv', 'Pricing cadence, FX override & retention', [
      [`number.${PFX}pricing_refresh_hours`, 'Pricing refresh interval'],
      [`number.${PFX}pricing_max_age_hours`, 'Pricing max age'],
      [`number.${PFX}usd_to_eur_rate_micros`, 'USD→EUR override (micros)'],
      [`number.${PFX}cost_input_weight`, 'Cheapest-cost input weight'],
      [`number.${PFX}usage_retention_days`, 'Usage ledger retention'],
    ]));
    grid.append(p2);

    const p3 = el('div', null, 'panel');
    p3.append(
      el('div', 'Automatic Updates', 'panel-title'),
      this._renderField(`switch.${PFX}automatic_updates_enabled`, 'Linux automatic updates'),
      this._renderField(`switch.${PFX}windows_automatic_updates_enabled`, 'Windows automatic updates'),
      this._renderField(`switch.${PFX}windows_update_before_restore`, 'Check Windows update before restore'),
    );
    p3.append(this._renderDrawer('upd-adv', 'Update check intervals & maintenance lease', [
      [`number.${PFX}update_check_interval_seconds`, 'Linux update check interval'],
      [`number.${PFX}windows_update_check_interval_seconds`, 'Windows update check interval'],
      [`number.${PFX}maintenance_lease_seconds`, 'Maintenance lease duration'],
    ]));
    grid.append(p3);

    const defOn = isOn(hass, `switch.${PFX}deferred_enabled`);
    const p4 = el('div', null, `panel${defOn ? '' : ' dim'}`);
    p4.append(
      el('div', 'Deferred / Eventually Scheduler', 'panel-title'),
      this._renderField(`switch.${PFX}deferred_enabled`, 'Deferred jobs enabled'),
    );
    if (defOn) {
      p4.append(
        this._renderField(`switch.${PFX}deferred_wake_at_deadline`, 'Wake at passive deadline'),
        this._renderField(`number.${PFX}deferred_capacity`, 'Queue capacity'),
        this._renderField(`number.${PFX}deferred_default_wait_seconds`, 'Default wait'),
        this._renderField(`number.${PFX}deferred_deadline_grace_seconds`, 'Deadline grace'),
        this._renderField(`number.${PFX}deferred_execution_timeout_seconds`, 'Execution timeout'),
        this._renderField(`number.${PFX}deferred_retention_hours`, 'Result retention'),
        this._renderField(`number.${PFX}deferred_max_output_tokens`, 'Max output tokens'),
        this._renderField(`number.${PFX}deferred_poll_seconds`, 'Poll interval'),
      );
    } else {
      p4.append(el('p', 'Enable deferred scheduling to queue durable Eventually jobs with passive deadlines.', 'muted'));
    }
    grid.append(p4);

    wrap.append(grid);
    return wrap;
  }

  _renderSearchResults(query) {
    const q = query.trim().toLowerCase();
    const wrap = el('div');
    let count = 0;
    const renderGroup = (title, items) => {
      const matched = items.filter(([eid, lbl]) => eid.toLowerCase().includes(q) || (lbl || '').toLowerCase().includes(q));
      if (!matched.length) return;
      const panel = el('div', null, 'panel');
      panel.style.marginBottom = '10px';
      panel.append(el('div', title, 'panel-title'));
      for (const item of matched) {
        panel.append(this._renderField(item[0], item[1], item[2]));
        count++;
      }
      wrap.append(panel);
    };
    for (const g of ALL_SEARCHABLE_GROUPS) renderGroup(g.section, g.items);
    for (const p of PROFILES) renderGroup(`Profile · ${p.label}`, [...p.fields, ...p.advanced]);
    if (!count) wrap.append(el('p', `No settings match "${query}".`, 'muted'));
    return wrap;
  }

  render(force = false) {
    const hass = this._hass;
    if (!hass) return;
    const fp = this._fingerprint();
    if (!force && fp === this.lastFingerprint) return;
    this.lastFingerprint = fp;

    const isAdmin = Boolean(hass.user?.is_admin);
    const style = el('style', PIPELINE_STYLE);
    const card = el('ha-card');

    // Datalist of installed local models for autocomplete on model inputs
    const dl = document.createElement('datalist');
    dl.id = 'lfag-installed-models';
    for (const m of this._installedModels()) {
      const opt = document.createElement('option');
      opt.value = m;
      dl.append(opt);
    }
    card.append(dl);

    // Header + quick search
    const top = el('div', null, 'top-bar');
    top.append(el('h2', this.config.title || 'Pipeline & Profile Configurator'));
    const sw = el('div', null, 'search-wrap');
    const search = document.createElement('input');
    search.type = 'search';
    search.placeholder = 'Search any setting (e.g. timeout, voice, vram)…';
    search.setAttribute('aria-label', 'Search pipeline settings');
    search.value = this.searchQuery;
    search.addEventListener('input', () => {
      this.searchQuery = search.value;
      const body = this.shadowRoot.querySelector('.tab-body');
      if (body) body.replaceChildren(this._renderBody(this._hass, Boolean(this._hass?.user?.is_admin)));
    });
    sw.append(search);
    top.append(sw);
    card.append(top);

    if (!isAdmin) {
      card.append(el('p', 'Read-only view: administrator access is required to modify gateway settings.', 'muted'));
    }

    // Tabs
    const tabs = el('div', null, 'tabs');
    for (const [id, label] of [
      ['routing', 'Routing & Handover'],
      ['profiles', 'Profiles (8)'],
      ['voice', 'Voice & Assist'],
      ['desktop', 'Desktop & GPU'],
      ['ops', 'Power, Budgets & Ops'],
    ]) {
      const tb = el('button', label, `tab${this.activeTab === id ? ' active' : ''}`);
      tb.type = 'button';
      tb.addEventListener('click', () => {
        this.activeTab = id;
        this.searchQuery = '';
        this.render(true);
      });
      tabs.append(tb);
    }
    card.append(tabs);

    const body = el('div', null, 'tab-body');
    body.append(this._renderBody(hass, isAdmin));
    card.append(body);

    const sb = el('div', this.statusMessage, 'status-bar');
    sb.setAttribute('role', 'status');
    card.append(sb);

    this.shadowRoot.replaceChildren(style, card);
  }

  _renderBody(hass, isAdmin) {
    if (this.searchQuery.trim()) return this._renderSearchResults(this.searchQuery);
    switch (this.activeTab) {
      case 'profiles': return this._renderProfilesTab(hass);
      case 'voice': return this._renderVoiceTab(hass);
      case 'desktop': return this._renderDesktopTab(hass);
      case 'ops': return this._renderOpsTab(hass);
      default: return this._renderRoutingTab(hass, isAdmin);
    }
  }
}

if (!customElements.get('local-first-ai-gateway-pipeline')) {
  customElements.define('local-first-ai-gateway-pipeline', GatewayPipelineCard);
}
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === 'local-first-ai-gateway-pipeline')) {
  window.customCards.push({
    type: 'local-first-ai-gateway-pipeline',
    name: 'AI Gateway Pipeline Configurator',
    description: 'Tabbed, searchable pipeline, profile, voice, GPU protection, and power configurator',
  });
}
