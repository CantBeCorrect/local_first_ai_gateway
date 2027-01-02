/* Interactive tabbed Pipeline & Profile Configurator for Local First AI Gateway.
 * Pure DOM rendering (no innerHTML). Calls native HA entity services (switch/select/number/text/button). */
const DOMAIN = 'local_first_ai_gateway';
const PFX = 'local_first_ai_gateway_';
const HIGHLIGHT_HOLD_MS = 5000;
const HIGHLIGHT_FADE_MS = 10000;

const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = String(text);
  if (cls) n.className = cls;
  return n;
};

// Existing HA installations retain their registered IDs when the friendly name changes.
const previousAudioIds = new Map([
  [`switch.${PFX}audio_voxlock_enabled`, `switch.${PFX}audio_gpu_tse_enabled`],
  [`number.${PFX}audio_voxlock_timeout_ms`, `number.${PFX}audio_gpu_tse_timeout_ms`],
  [`binary_sensor.${PFX}audio_voxlock_active`, `binary_sensor.${PFX}audio_gpu_tse_active`],
  [`number.${PFX}audio_legacy_sidecar_min_free_vram_mib`, `number.${PFX}audio_gpu_tse_min_free_vram_mib`],
  [`text.${PFX}electricity_price_entity`, `text.${PFX}electricity_price_per_kwh_entity`],
  [`text.${PFX}electricity_base_price_entity`, `text.${PFX}electricity_monthly_base_price_entity`],
  [`text.${PFX}electricity_desktop_power_entity`, `text.${PFX}desktop_power_sensor_entity`],
  [`text.${PFX}electricity_desktop_energy_entity`, `text.${PFX}desktop_cumulative_energy_sensor_entity`],
  [`text.${PFX}electricity_house_daily_energy_entity`, `text.${PFX}house_daily_energy_sensor_entity`],
  [`sensor.${PFX}electricity_status`, `sensor.${PFX}local_electricity_tracking`],
]);
function registeredId(hass, eid) {
  const prior = previousAudioIds.get(eid);
  return prior && !hass?.states?.[eid] && hass?.states?.[prior] ? prior : eid;
}
const stObj = (hass, eid) => hass?.states?.[registeredId(hass, eid)] || null;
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
  node.dispatchEvent(new CustomEvent('hass-more-info', { bubbles: true, composed: true, detail: { entityId: registeredId(node._hass, entityId) } }));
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
      [`number.${PFX}voice_local_maximum_execution_seconds`, 'Local max execution (0 inherits)'],
      [`switch.${PFX}voice_allow_cloud`, 'Allow cloud fallback'],
      [`select.${PFX}voice_selection_strategy`, 'Cloud selection strategy'],
      [`number.${PFX}voice_cloud_timeout_seconds`, 'Cloud timeout (0 inherits)'],
      [`select.${PFX}voice_dynamic_tool_schema`, 'Tool schema (inherit uses global)'],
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
      [`number.${PFX}voice_private_local_maximum_execution_seconds`, 'Local max execution (0 inherits)'],
      [`select.${PFX}voice_private_dynamic_tool_schema`, 'Tool schema (inherit uses global)'],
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
      [`number.${PFX}instant_local_maximum_execution_seconds`, 'Local max execution (0 inherits)'],
      [`switch.${PFX}instant_allow_cloud`, 'Allow cloud fallback'],
      [`select.${PFX}instant_selection_strategy`, 'Cloud selection strategy'],
      [`number.${PFX}instant_cloud_timeout_seconds`, 'Cloud timeout (0 inherits)'],
      [`select.${PFX}instant_dynamic_tool_schema`, 'Tool schema (inherit uses global)'],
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
      [`number.${PFX}balanced_local_maximum_execution_seconds`, 'Local max execution (0 inherits)'],
      [`switch.${PFX}balanced_allow_cloud`, 'Allow cloud fallback'],
      [`select.${PFX}balanced_selection_strategy`, 'Cloud selection strategy'],
      [`number.${PFX}balanced_cloud_timeout_seconds`, 'Cloud timeout (0 inherits)'],
      [`select.${PFX}balanced_dynamic_tool_schema`, 'Tool schema (inherit uses global)'],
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
      [`number.${PFX}background_local_maximum_execution_seconds`, 'Local max execution (0 inherits)'],
      [`switch.${PFX}background_allow_cloud`, 'Allow cloud fallback'],
      [`select.${PFX}background_selection_strategy`, 'Cloud selection strategy'],
      [`number.${PFX}background_cloud_timeout_seconds`, 'Cloud timeout (0 inherits)'],
      [`select.${PFX}background_dynamic_tool_schema`, 'Tool schema (inherit uses global)'],
    ],
    advanced: [],
  },
  {
    id: 'eventually', label: 'Eventually', group: 'Async', privateOnly: false,
    desc: 'Durable deferred jobs with passive wait windows, optional deadline wake, and opt-in cloud fallback.',
    fields: [
      [`switch.${PFX}eventually_allow_cloud`, 'Allow cloud (with job consent)'],
      [`select.${PFX}eventually_selection_strategy`, 'Cloud selection strategy'],
      [`number.${PFX}eventually_cloud_timeout_seconds`, 'Cloud timeout (0 inherits)'],
      [`select.${PFX}eventually_wake`, 'Wake at passive deadline'],
      [`number.${PFX}eventually_passive_seconds`, 'Passive wait (0 inherits)'],
      [`number.${PFX}eventually_grace_seconds`, 'Local grace (0 inherits)'],
      [`number.${PFX}eventually_completion_seconds`, 'Completion budget (0 inherits)'],
      [`select.${PFX}eventually_dynamic_tool_schema`, 'Tool schema (inherit uses global)'],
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
      [`number.${PFX}private_local_maximum_execution_seconds`, 'Local max execution (0 inherits)'],
      [`select.${PFX}private_dynamic_tool_schema`, 'Tool schema (inherit uses global)'],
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
      [`number.${PFX}private_interactive_local_maximum_execution_seconds`, 'Local max execution (0 inherits)'],
      [`select.${PFX}private_interactive_dynamic_tool_schema`, 'Tool schema (inherit uses global)'],
    ],
    advanced: [],
  },
];

const VOICE_GPU_FIELDS = [
  [`select.${PFX}voice_gpu_mode`, 'Voice GPU mode'],
  [`number.${PFX}voice_llm_reserve_mib`, 'Voice LLM reserve MiB'],
  [`switch.${PFX}voice_gpu_concurrent_whisper`, 'Voice GPU concurrent Whisper'],
  [`switch.${PFX}voice_prefill_enabled`, 'Voice speculative prefill'],
  [`switch.${PFX}voice_prefill_cold_only`, 'Voice prefill cold only'],
  [`number.${PFX}voice_prefill_max_tokens`, 'Voice prefill max tokens'],
  [`number.${PFX}voice_prefill_batch_tokens`, 'Voice prefill batch tokens'],
  [`number.${PFX}voice_prefill_yield_ms`, 'Voice prefill yield time'],
  [`number.${PFX}voice_prefill_timeout_ms`, 'Voice prefill timeout'],
];

const PERFORMANCE_FIELDS = [
  [`number.${PFX}history_retention_days`, 'Request history retention'],
  [`number.${PFX}history_max_rows`, 'Request history max rows'],
  [`number.${PFX}performance_retention_days`, 'Performance summary retention'],
  [`number.${PFX}performance_report_days`, 'Default report window'],
  [`number.${PFX}performance_comparison_min_samples`, 'Samples for colored comparisons'],
  [`switch.${PFX}performance_advice_enabled`, 'Show suggested trials'],
  [`number.${PFX}performance_advice_min_samples`, 'Minimum observations'],
  [`number.${PFX}performance_advice_min_matches`, 'Minimum matching cases'],
  [`number.${PFX}performance_advice_min_percent`, 'Minimum matching share'],
  [`number.${PFX}performance_moderate_min_samples`, 'Moderate confidence · observations'],
  [`number.${PFX}performance_moderate_min_matches`, 'Moderate confidence · matching cases'],
];
const CLIP_QUEUE_FIELDS = [
  [`number.${PFX}audio_clip_queue_capacity`, 'Recording queue capacity'],
  [`number.${PFX}audio_clip_queue_mib`, 'Recording queue memory'],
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
      [`switch.${PFX}voice_local_acknowledgements`, 'Local voice acknowledgements'],
      [`number.${PFX}voice_response_target_words`, 'Voice target words (0 off)'],
      [`number.${PFX}voice_conversation_hold_seconds`, 'Voice conversation hold'],
      [`number.${PFX}voice_duplicate_utterance_window_milliseconds`, 'Duplicate utterance window'],
      [`select.${PFX}voice_routing_mode`, 'Voice routing mode'],
      [`number.${PFX}voice_first_content_milliseconds`, 'Voice first-content floor'],
      [`switch.${PFX}voice_adaptive_first_content_enabled`, 'Voice adaptive first-content'],
      [`number.${PFX}voice_adaptive_first_content_max_milliseconds`, 'Voice adaptive first-content max'],
      [`select.${PFX}voice_progress_extension_scope`, 'Voice progress extension scope'],
      [`number.${PFX}voice_active_progress_max_milliseconds`, 'Voice active-progress ceiling'],
      [`select.${PFX}voice_preparation_mode`, 'Proactive preparation mode'],
      [`select.${PFX}voice_preparation_profile`, 'Preparation target profile'],
      [`number.${PFX}voice_preparation_context_tokens`, 'Preparation context tokens'],
      [`number.${PFX}voice_preparation_ttl_seconds`, 'Preparation TTL'],
      [`number.${PFX}voice_preparation_cooldown_seconds`, 'Preparation cooldown'],
      [`number.${PFX}voice_session_max_seconds`, 'Voice session max duration'],
      [`number.${PFX}voice_telemetry_retention_days`, 'Voice telemetry retention'],
      [`number.${PFX}voice_telemetry_max_rows`, 'Voice telemetry max rows'],
      ...VOICE_GPU_FIELDS,
      ...PERFORMANCE_FIELDS,
      [`select.${PFX}voice_progress_cue_sound`, 'Progress cue sound'],
      [`number.${PFX}voice_progress_cue_threshold`, 'Progress cue delay'],
      [`select.${PFX}satellite_arbitration_mode`, 'Satellite arbitration mode'],
      [`select.${PFX}satellite_arbitration_timing`, 'Arbitration decision timing'],
      [`number.${PFX}satellite_arbitration_endpoint_sibling_grace_ms`, 'Endpoint fresh-sibling grace window'],
      [`number.${PFX}satellite_arbitration_endpoint_wait_ms`, 'Endpoint sibling audio wait'],
      [`switch.${PFX}satellite_arbitration_endpoint_prune_losers`, 'Prune clear losers on early endpoint'],
      [`number.${PFX}satellite_arbitration_window_ms`, 'Arbitration collection window'],
      [`select.${PFX}satellite_arbitration_presence_mode`, 'Room presence ranking'],
      [`text.${PFX}satellite_arbitration_presence_entity`, 'Arbitration room sensor ID'],
      [`number.${PFX}satellite_arbitration_presence_max_age_seconds`, 'Arbitration presence max age'],
      [`switch.${PFX}satellite_arbitration_audio_enabled`, 'Acoustic SNR arbitration (Tier 1)'],
      [`number.${PFX}satellite_arbitration_audio_wait_ms`, 'Overlap acoustic SNR wait'],
      [`number.${PFX}satellite_arbitration_audio_tie_epsilon_db`, 'Acoustic SNR tie margin'],
      [`number.${PFX}satellite_arbitration_audio_snr_weight_percent`, 'Broadband SNR weight'],
      [`number.${PFX}satellite_arbitration_audio_snr_cap_db`, 'Broadband SNR cap'],
      [`number.${PFX}satellite_arbitration_audio_level_weight_percent`, 'Acoustic loudness tiebreaker weight'],
      [`number.${PFX}satellite_arbitration_audio_min_speech_ms`, 'Acoustic SNR min speech window'],
      [`number.${PFX}satellite_arbitration_audio_min_quiet_ms`, 'Acoustic SNR min quiet window'],
      [`number.${PFX}satellite_arbitration_audio_monitor_max_ms`, 'Acoustic SNR max monitor duration'],
      [`number.${PFX}satellite_arbitration_audio_noise_floor_dbfs`, 'Acoustic SNR noise floor clamp'],
      [`switch.${PFX}voice_extended_run_events`, 'Extended voice run events'],
      [`switch.${PFX}audio_pipeline_enabled`, 'Smart audio endpointing pipeline'],
      [`switch.${PFX}audio_silero_vad_enabled`, 'Stage 1 · Silero VAD'],
      [`switch.${PFX}audio_smart_turn_enabled`, 'Stage 2 · Smart Turn EOU'],
      [`switch.${PFX}audio_smart_turn_desktop_enabled`, 'Stage 2 · Desktop Smart Turn offload'],
      [`switch.${PFX}audio_speaker_gate_enabled`, 'Stage 3 · Speaker-gated VAD'],
      [`switch.${PFX}audio_voxlock_enabled`, 'Stage 4 · VoxLock TSE (Windows CPU)'],
      [`switch.${PFX}audio_desktop_stt_enabled`, 'Desktop Whisper STT (desktop preferred)'],
      [`switch.${PFX}audio_desktop_stt_gpu_enabled`, 'Desktop Whisper GPU acceleration'],
      [`select.${PFX}audio_desktop_stt_model`, 'Desktop STT model (Whisper / Parakeet / Canary)'],
      [`select.${PFX}audio_local_stt_engine`, 'Gateway local STT engine (N100)'],
      [`number.${PFX}audio_local_parakeet_threads`, 'Gateway Parakeet CPU cores (0 = all)'],
      [`switch.${PFX}audio_cloud_stt_when_asleep`, 'Home Assistant Link STT when PC asleep'],
      [`select.${PFX}audio_speaker_anchor_mode`, 'Speaker voiceprint anchor mode'],
      [`text.${PFX}audio_upstream_stt_endpoint`, 'Upstream faster-whisper endpoint'],
      [`number.${PFX}audio_max_listen_seconds`, 'Max listen duration'],
      [`number.${PFX}audio_silero_threshold_percent`, 'Silero speech threshold'],
      [`number.${PFX}audio_silero_min_silence_ms`, 'Silero min silence pause'],
      [`number.${PFX}audio_silero_min_speech_ms`, 'Silero min speech duration'],
      [`number.${PFX}audio_silero_min_speech_rms_dbfs`, 'Silero min speech loudness'],
      [`number.${PFX}audio_smart_turn_threshold_percent`, 'Smart Turn completion threshold'],
      [`number.${PFX}audio_smart_turn_max_wait_ms`, 'Smart Turn max continuation wait'],
      [`number.${PFX}audio_smart_turn_trailing_silence_ms`, 'Smart Turn initial trailing silence'],
      [`number.${PFX}audio_smart_turn_recheck_interval_ms`, 'Smart Turn hold re-check interval'],
      [`number.${PFX}audio_smart_turn_timeout_ms`, 'Smart Turn inference timeout'],
      [`number.${PFX}audio_smart_turn_cold_boost_ms`, 'Smart Turn cold-start timeout boost'],
      [`number.${PFX}audio_smart_turn_cold_boost_turns`, 'Smart Turn cold-start boost turns'],
      [`number.${PFX}audio_speaker_gate_threshold_percent`, 'Speaker similarity floor'],
      [`number.${PFX}audio_speaker_gate_anchor_ms`, 'Speaker onset anchor window'],
      [`number.${PFX}audio_speaker_gate_mismatch_ms`, 'Speaker mismatch cutoff & tail'],
      [`number.${PFX}audio_speaker_gate_timeout_ms`, 'Speaker gate inference timeout'],
      [`number.${PFX}audio_voxlock_chunk_ms`, 'VoxLock batch duration'],
      [`switch.${PFX}audio_early_stt_enabled`, 'Early desktop Whisper'],
      [`switch.${PFX}audio_early_stt_reuse`, 'Reuse early Whisper results'],
      [`number.${PFX}audio_voxlock_timeout_ms`, 'VoxLock per-chunk timeout'],
      [`number.${PFX}audio_legacy_sidecar_min_free_vram_mib`, 'Legacy sidecar minimum free VRAM'],
      [`number.${PFX}audio_desktop_stt_grace_ms`, 'Desktop Whisper grace period'],
      [`number.${PFX}audio_desktop_stt_timeout_ms`, 'Desktop Whisper timeout'],
      [`number.${PFX}audio_desktop_stt_min_free_vram_mib`, 'Desktop Whisper min free VRAM'],
      [`number.${PFX}audio_upstream_stt_timeout_seconds`, 'Upstream STT timeout'],
      [`switch.${PFX}audio_clip_retention_enabled`, 'Retain voice audio clips (FLAC)'],
      [`number.${PFX}audio_clip_retention_days`, 'Audio clip retention period'],
      [`number.${PFX}audio_clip_max_count`, 'Max retained audio clips'],
      [`number.${PFX}audio_clip_max_seconds`, 'Max audio clip duration'],
      ...CLIP_QUEUE_FIELDS,
    ],
  },
  {
    section: 'Home Control & Dynamic Entities',
    items: [
      [`switch.${PFX}dynamic_entity_discovery_enabled`, 'Enable dynamic discovery'],
      [`select.${PFX}dynamic_context_mode`, 'Context mode'],
      [`number.${PFX}dynamic_conversation_idle_reset_seconds`, 'Conversation idle reset'],
      [`switch.${PFX}dynamic_area_hints`, 'Include area hints'],
      [`text.${PFX}dynamic_presence_entity`, 'Dynamic presence sensor ID'],
      [`number.${PFX}dynamic_presence_max_age_seconds`, 'Presence max reading age'],
      [`number.${PFX}dynamic_search_limit`, 'Search result limit'],
      [`number.${PFX}dynamic_initial_context_bytes`, 'Initial context budget'],
      [`number.${PFX}dynamic_result_bytes`, 'Tool result budget'],
      [`number.${PFX}dynamic_action_target_limit`, 'Targets per group command'],
      [`switch.${PFX}dynamic_parallel_light_actions`, 'Parallel room light actions (v1)'],
      [`switch.${PFX}dynamic_entity_history_enabled`, 'Allow entity history queries'],
      [`number.${PFX}dynamic_history_max_hours`, 'History max time range'],
      [`number.${PFX}dynamic_history_max_entities`, 'History max entities'],
      [`select.${PFX}dynamic_tool_schema`, 'Tool schema'],
      [`number.${PFX}dynamic_reference_minutes`, 'Remember entity references'],
      [`text.${PFX}dynamic_label_explicit_only`, 'Explicit targets only label'],
      [`text.${PFX}dynamic_label_protected`, 'Require confirmation label'],
      [`text.${PFX}dynamic_label_read_only`, 'Read-only label'],
      [`text.${PFX}dynamic_label_hidden`, 'Hidden label'],
      [`switch.${PFX}dynamic_broad_off_light`, 'Broad off · Lights'],
      [`switch.${PFX}dynamic_broad_off_fan`, 'Broad off · Fans'],
      [`switch.${PFX}dynamic_broad_off_media_player`, 'Broad off · Media players'],
      [`switch.${PFX}dynamic_broad_off_switch`, 'Broad off · Switches'],
      [`switch.${PFX}dynamic_broad_off_input_boolean`, 'Broad off · Toggle helpers'],
      [`switch.${PFX}dynamic_broad_off_climate`, 'Broad off · Climate devices'],
      [`switch.${PFX}dynamic_broad_off_remote`, 'Broad off · Remotes'],
      [`switch.${PFX}learned_sentences_enabled`, 'Learn repeatable Assist sentences'],
      [`number.${PFX}learned_sentences_min_observations`, 'Minimum repeats before recommending'],
      [`switch.${PFX}learned_sentences_allow_scenes_scripts`, 'Allow scene & script recommendations'],
      [`switch.${PFX}learned_sentences_allow_parameterized`, 'Generalize parameterized templates'],
      [`switch.${PFX}learned_sentences_allow_aliases`, 'Recommend native HA entity aliases'],
      [`number.${PFX}learned_sentences_max_alias_length`, 'Maximum alias length'],
      [`number.${PFX}learned_sentences_dismiss_snooze_days`, 'Dismiss snooze days'],
      [`number.${PFX}learned_sentences_observation_retention_days`, 'Observation retention days'],
      [`number.${PFX}learned_sentences_max_observations`, 'Maximum stored observations'],
      [`number.${PFX}learned_sentences_max_approved_rules`, 'Maximum approved shortcuts'],
      [`number.${PFX}learned_sentences_max_steps_per_rule`, 'Maximum actions per shortcut'],
      [`number.${PFX}learned_sentences_min_content_words`, 'Minimum phrase words'],
      [`number.${PFX}learned_sentences_min_utterance_chars`, 'Minimum phrase length'],
      [`number.${PFX}learned_sentences_max_utterance_chars`, 'Maximum phrase length'],
      [`number.${PFX}learned_sentences_turn_commit_delay_ms`, 'Multi-call turn debounce'],
      [`number.${PFX}learned_sentences_temp_min`, 'Template temperature minimum'],
      [`number.${PFX}learned_sentences_temp_max`, 'Template temperature maximum'],
      [`switch.${PFX}learned_sentences_advisor_enabled`, 'Enable local deferred Advisor'],
      [`number.${PFX}learned_sentences_advisor_hour`, 'Local Advisor daily run hour'],
      [`number.${PFX}learned_sentences_advisor_lookback_days`, 'Local Advisor lookback days'],
      [`number.${PFX}learned_sentences_advisor_max_phrases`, 'Local Advisor max phrases'],
      [`number.${PFX}learned_sentences_advisor_max_tips`, 'Local Advisor max tips'],
      [`number.${PFX}learned_sentences_advisor_wait_seconds`, 'Local Advisor deferred wait budget'],
      [`switch.${PFX}learned_sentences_advisor_wake_at_deadline`, 'Local Advisor wake at deadline'],
    ],
  },
  {
    section: 'Desktop & GPU Protection',
    items: [
      [`switch.${PFX}desktop_protection_enabled`, 'Desktop protection enabled'],
      [`number.${PFX}external_gpu_threshold_percent`, 'External GPU threshold'],
      [`number.${PFX}desktop_recovery_seconds`, 'Desktop recovery delay'],
      [`switch.${PFX}use_native_llama_cpp`, 'Use native llama.cpp'],
      [`number.${PFX}native_llama_gpu_layers`, 'Native llama GPU layers'],
      [`number.${PFX}native_llama_cpu_threads`, 'Native llama CPU threads'],
      [`number.${PFX}native_llama_context_tokens`, 'Native llama context tokens'],
      [`select.${PFX}native_llama_moe_cache_mode`, 'MoE expert cache mode'],
      [`number.${PFX}native_llama_moe_cache_mib`, 'MoE expert cache size'],
      [`number.${PFX}native_llama_moe_vram_reserve_mib`, 'MoE VRAM safety reserve'],
      [`number.${PFX}native_llama_moe_cpu_layers`, 'MoE CPU-offloaded layers'],
      [`number.${PFX}native_llama_moe_cpu_share_percent`, 'MoE CPU miss share'],
      [`switch.${PFX}native_llama_moe_cache_warmup`, 'MoE cache load warmup'],
      [`select.${PFX}native_llama_moe_direct_io`, 'MoE Direct I/O streaming'],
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
      [`text.${PFX}electricity_price_entity`, 'Electricity price per kWh entity (optional)'],
      [`text.${PFX}electricity_base_price_entity`, 'Monthly electricity base price entity (optional)'],
      [`text.${PFX}electricity_desktop_power_entity`, 'Desktop wall power sensor (optional)'],
      [`text.${PFX}electricity_desktop_energy_entity`, 'Desktop cumulative energy sensor (optional)'],
      [`text.${PFX}electricity_house_daily_energy_entity`, 'House daily energy sensor (optional)'],
      [`number.${PFX}electricity_psu_efficiency_percent`, 'Desktop PSU efficiency (%)'],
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
      [`number.${PFX}queue_polling_interval`, 'Queue polling interval'],
      [`number.${PFX}settings_polling_interval`, 'Settings polling interval'],
      [`number.${PFX}status_polling_interval`, 'Status polling interval'],
    ],
  },
];

// Generated by tools/pipeline_defaults.py from RuntimeSettings.cs.
const DEFAULTS = {
  "adaptive_first_content_enabled": false,
  "adaptive_first_content_max_milliseconds": 10000,
  "audio_clip_max_count": 100,
  "audio_clip_max_seconds": 32,
  "audio_clip_queue_capacity": 8,
  "audio_clip_queue_mib": 16,
  "audio_clip_retention_days": 14,
  "audio_clip_retention_enabled": false,
  "audio_desktop_stt_enabled": true,
  "audio_desktop_stt_gpu_enabled": true,
  "audio_desktop_stt_grace_ms": 500,
  "audio_desktop_stt_min_free_vram_mib": 1536,
  "audio_desktop_stt_model": "large-v3-turbo-q5_0",
  "audio_desktop_stt_timeout_ms": 2000,
  "audio_early_stt_enabled": false,
  "audio_early_stt_reuse": false,
  "audio_legacy_sidecar_min_free_vram_mib": 1536,
  "audio_local_parakeet_threads": 0,
  "audio_local_stt_engine": "wyoming",
  "audio_local_parakeet_threads": 0,
  "audio_cloud_stt_when_asleep": false,
  "audio_max_listen_seconds": 15,
  "audio_pipeline_enabled": true,
  "audio_silero_min_silence_ms": 350,
  "audio_silero_min_speech_ms": 160,
  "audio_silero_min_speech_rms_dbfs": -42,
  "audio_silero_threshold_percent": 50,
  "audio_silero_vad_enabled": true,
  "audio_smart_turn_cold_boost_ms": 60,
  "audio_smart_turn_cold_boost_turns": 2,
  "audio_smart_turn_desktop_enabled": true,
  "audio_smart_turn_enabled": true,
  "audio_smart_turn_max_wait_ms": 3000,
  "audio_smart_turn_recheck_interval_ms": 300,
  "audio_smart_turn_threshold_percent": 65,
  "audio_smart_turn_timeout_ms": 150,
  "audio_smart_turn_trailing_silence_ms": 200,
  "audio_speaker_anchor_mode": "onset_only",
  "audio_speaker_gate_anchor_ms": 800,
  "audio_speaker_gate_enabled": true,
  "audio_speaker_gate_mismatch_ms": 600,
  "audio_speaker_gate_threshold_percent": 55,
  "audio_speaker_gate_timeout_ms": 150,
  "audio_upstream_stt_endpoint": "",
  "audio_upstream_stt_timeout_seconds": 10,
  "audio_voxlock_chunk_ms": 100,
  "audio_voxlock_enabled": true,
  "audio_voxlock_timeout_ms": 150,
  "automatic_pricing_enabled": true,
  "automatic_updates_enabled": true,
  "background_allow_cloud": true,
  "background_cloud_timeout_seconds": 600,
  "background_local_maximum_execution_seconds": 600,
  "background_local_model_override": "",
  "background_local_pool": "",
  "background_local_wait_seconds": 120,
  "background_priority": "background",
  "background_selection_strategy": "ordered",
  "balanced_allow_cloud": true,
  "balanced_cloud_penalty_percent": -1,
  "balanced_cloud_timeout_seconds": 0,
  "balanced_handover_queue_wait_milliseconds": -1,
  "balanced_local_fallback_milliseconds": -1,
  "balanced_local_maximum_execution_seconds": 0,
  "balanced_local_model_override": "",
  "balanced_local_pool": "",
  "balanced_local_wait_seconds": 5,
  "balanced_max_cloud_grace_milliseconds": -1,
  "balanced_priority": "interactive",
  "balanced_queue_first": true,
  "balanced_selection_strategy": "ordered",
  "buffered_preemption_retry_limit": 3,
  "cloud_concurrency": 4,
  "cloud_daily_budget_cents": 0,
  "cloud_enabled": false,
  "cloud_monthly_budget_cents": 0,
  "cloud_native_streaming_enabled": true,
  "cloud_penalty_percent": 10,
  "cloud_timeout_seconds": 90,
  "conversation_affinity_enabled": true,
  "conversation_affinity_minutes": 30,
  "cost_input_weight": 4,
  "currency": "USD",
  "default_priority": "normal",
  "deferred_capacity": 32,
  "deferred_deadline_grace_seconds": 300,
  "deferred_default_wait_seconds": 3600,
  "deferred_enabled": false,
  "deferred_execution_timeout_seconds": 300,
  "deferred_max_output_tokens": 2048,
  "deferred_poll_seconds": 2,
  "deferred_retention_hours": 24,
  "deferred_wake_at_deadline": false,
  "desktop_protection_enabled": false,
  "desktop_recovery_seconds": 15,
  "electricity_psu_efficiency_percent": 88,
  "eventually_allow_cloud": true,
  "eventually_cloud_timeout_seconds": 0,
  "eventually_completion_seconds": 0,
  "eventually_grace_seconds": 0,
  "eventually_passive_seconds": 0,
  "eventually_selection_strategy": "ordered",
  "eventually_wake": "inherit",
  "exclusive_ollama_model_management": false,
  "external_gpu_threshold_percent": 70,
  "gaming_model_eviction_enabled": false,
  "gpu_attribution_max_age_seconds": 8,
  "handover_loser_warmup_milliseconds": 20000,
  "handover_queue_wait_milliseconds": 2000,
  "history_max_rows": 20000,
  "history_retention_days": 30,
  "inference_enabled": true,
  "instant_allow_cloud": true,
  "instant_cloud_penalty_percent": -1,
  "instant_cloud_timeout_seconds": 0,
  "instant_handover_queue_wait_milliseconds": -1,
  "instant_local_fallback_milliseconds": -1,
  "instant_local_maximum_execution_seconds": 0,
  "instant_local_model_override": "",
  "instant_local_pool": "",
  "instant_local_wait_seconds": 0,
  "instant_max_cloud_grace_milliseconds": -1,
  "instant_model_residency_seconds": 60,
  "instant_priority": "instant",
  "instant_queue_first": true,
  "instant_queue_reserve": 3,
  "instant_selection_strategy": "ordered",
  "keep_alive_seconds": 60,
  "local_affinity_failure_tolerance": 2,
  "local_fallback_milliseconds": 3000,
  "local_generation_stall_seconds": 10,
  "local_maximum_execution_seconds": 180,
  "local_model": "",
  "local_pool_cold_load_plans": "",
  "local_pool_headroom_mib": 2048,
  "local_pool_idle_eviction_enabled": false,
  "maintenance_lease_seconds": 300,
  "max_cloud_grace_milliseconds": 500,
  "metadata_cache_seconds": 60,
  "metadata_timeout_seconds": 3,
  "native_llama_context_tokens": 8192,
  "native_llama_cpu_threads": 0,
  "native_llama_gpu_layers": -1,
  "native_llama_moe_cache_mib": 0,
  "native_llama_moe_cache_mode": "auto",
  "native_llama_moe_cache_warmup": true,
  "native_llama_moe_cpu_layers": -1,
  "native_llama_moe_cpu_share_percent": 0,
  "native_llama_moe_direct_io": "auto",
  "native_llama_moe_vram_reserve_mib": 0,
  "performance_retention_days": 90,
  "power_agent_poll_seconds": 2,
  "power_idle_seconds": 300,
  "power_lease_seconds": 30,
  "power_management_enabled": true,
  "power_minimum_awake_seconds": 60,
  "power_restore_policy": "never",
  "power_transition_seconds": 30,
  "power_wake_claim_seconds": 300,
  "preempt_buffered_for_instant": false,
  "preempt_deferred_for_instant": false,
  "pricing_max_age_hours": 168,
  "pricing_refresh_hours": 24,
  "priority_aging_seconds": 30,
  "private_interactive_local_maximum_execution_seconds": 0,
  "private_interactive_local_model_override": "",
  "private_interactive_local_pool": "",
  "private_interactive_local_wait_seconds": 180,
  "private_interactive_priority": "interactive",
  "private_local_maximum_execution_seconds": 600,
  "private_local_model_override": "",
  "private_local_pool": "",
  "private_local_wait_seconds": 180,
  "private_priority": "background",
  "probe_timeout_seconds": 2,
  "queue_limit": 16,
  "readiness_failure_tolerance": 3,
  "readiness_poll_seconds": 2,
  "retain_affinity_on_cloud_win": true,
  "speculative_handover_enabled": true,
  "update_check_interval_seconds": 60,
  "usage_retention_days": 90,
  "usd_to_eur_rate_micros": 0,
  "use_native_llama_cpp": false,
  "voice_active_progress_max_milliseconds": 4500,
  "voice_adaptive_first_content_enabled": true,
  "voice_adaptive_first_content_max_milliseconds": 2000,
  "voice_allow_cloud": true,
  "voice_cloud_penalty_percent": -1,
  "voice_cloud_timeout_seconds": 0,
  "voice_conversation_hold_seconds": 0,
  "voice_delivery_mode": "adaptive",
  "voice_duplicate_utterance_window_milliseconds": 4000,
  "voice_first_content_milliseconds": 750,
  "voice_gpu_concurrent_whisper": false,
  "voice_gpu_mode": "auto",
  "voice_handover_queue_wait_milliseconds": -1,
  "voice_llm_reserve_mib": 0,
  "voice_local_acknowledgements": true,
  "voice_local_fallback_milliseconds": -1,
  "voice_local_maximum_execution_seconds": 0,
  "voice_local_model_override": "",
  "voice_local_pool": "",
  "voice_local_wait_seconds": 0,
  "voice_max_cloud_grace_milliseconds": -1,
  "voice_prefill_batch_tokens": 256,
  "voice_prefill_cold_only": true,
  "voice_prefill_enabled": false,
  "voice_prefill_max_tokens": 8192,
  "voice_prefill_timeout_ms": 3000,
  "voice_prefill_yield_ms": 150,
  "voice_preparation_context_tokens": 0,
  "voice_preparation_cooldown_seconds": 15,
  "voice_preparation_mode": "off",
  "voice_preparation_profile": "voice",
  "voice_preparation_ttl_seconds": 30,
  "voice_priority": "instant",
  "voice_private_cloud_penalty_percent": -1,
  "voice_private_handover_queue_wait_milliseconds": -1,
  "voice_private_local_fallback_milliseconds": -1,
  "voice_private_local_maximum_execution_seconds": 0,
  "voice_private_local_model_override": "",
  "voice_private_local_pool": "",
  "voice_private_local_wait_seconds": 180,
  "voice_private_max_cloud_grace_milliseconds": -1,
  "voice_private_priority": "instant",
  "voice_private_queue_first": true,
  "voice_progress_extension_scope": "local_affinity",
  "voice_queue_first": true,
  "voice_response_target_words": 0,
  "voice_routing_mode": "speculative",
  "voice_selection_strategy": "ordered",
  "voice_session_max_seconds": 180,
  "voice_telemetry_max_rows": 5000,
  "voice_telemetry_retention_days": 14,
  "wake_enabled": true,
  "wake_poll_seconds": 1,
  "wake_retry_seconds": 5,
  "wake_timeout_seconds": 120,
  "warmup_context_tokens": 0,
  "warmup_cooldown_seconds": 10,
  "warmup_timeout_seconds": 180,
  "windows_automatic_updates_enabled": true,
  "windows_update_before_restore": false,
  "windows_update_check_interval_seconds": 900
};

const OPTION_DEFAULTS = {
  "performance_report_days": 90,
  "performance_comparison_min_samples": 30,
  "performance_advice_enabled": true,
  "performance_advice_min_samples": 10,
  "performance_advice_min_matches": 3,
  "performance_advice_min_percent": 20,
  "performance_moderate_min_samples": 30,
  "performance_moderate_min_matches": 8,
  "dynamic_entity_discovery_enabled": false,
  "dynamic_tool_schema": "standard",
  "voice_dynamic_tool_schema": "inherit",
  "voice_private_dynamic_tool_schema": "inherit",
  "instant_dynamic_tool_schema": "inherit",
  "balanced_dynamic_tool_schema": "inherit",
  "background_dynamic_tool_schema": "inherit",
  "eventually_dynamic_tool_schema": "inherit",
  "private_dynamic_tool_schema": "inherit",
  "private_interactive_dynamic_tool_schema": "inherit",
  "dynamic_reference_minutes": 20,
  "dynamic_presence_entity": "",
  "dynamic_label_explicit_only": "ai_gateway_explicit_only",
  "dynamic_label_protected": "ai_gateway_protected",
  "dynamic_label_read_only": "ai_gateway_read_only",
  "dynamic_label_hidden": "ai_gateway_hidden",
  "dynamic_broad_off_light": true,
  "dynamic_broad_off_fan": true,
  "dynamic_broad_off_media_player": true,
  "dynamic_broad_off_switch": false,
  "dynamic_broad_off_input_boolean": false,
  "dynamic_broad_off_climate": false,
  "dynamic_broad_off_remote": false,
  "dynamic_context_mode": "hybrid",
  "dynamic_conversation_idle_reset_seconds": 60,
  "dynamic_search_limit": 8,
  "dynamic_initial_context_bytes": 4096,
  "dynamic_result_bytes": 8192,
  "dynamic_action_target_limit": 100,
  "dynamic_parallel_light_actions": false,
  "dynamic_area_hints": true,
  "dynamic_presence_max_age_seconds": 60,
  "dynamic_entity_history_enabled": false,
  "dynamic_history_max_hours": 24,
  "dynamic_history_max_entities": 6,
  "learned_sentences_enabled": true,
  "learned_sentences_min_observations": 2,
  "learned_sentences_allow_scenes_scripts": true,
  "learned_sentences_allow_parameterized": true,
  "learned_sentences_allow_aliases": true,
  "learned_sentences_max_alias_length": 40,
  "learned_sentences_dismiss_snooze_days": 14,
  "learned_sentences_observation_retention_days": 60,
  "learned_sentences_max_observations": 500,
  "learned_sentences_max_approved_rules": 100,
  "learned_sentences_max_steps_per_rule": 5,
  "learned_sentences_min_content_words": 2,
  "learned_sentences_min_utterance_chars": 6,
  "learned_sentences_max_utterance_chars": 140,
  "learned_sentences_turn_commit_delay_ms": 1500,
  "learned_sentences_temp_min": 10,
  "learned_sentences_temp_max": 32,
  "learned_sentences_advisor_enabled": false,
  "learned_sentences_advisor_hour": 4,
  "learned_sentences_advisor_lookback_days": 14,
  "learned_sentences_advisor_max_phrases": 40,
  "learned_sentences_advisor_max_tips": 3,
  "learned_sentences_advisor_wait_seconds": 14400,
  "learned_sentences_advisor_wake_at_deadline": false,
  "voice_progress_cue_threshold": 1500,
  "voice_progress_cue_sound": "chime",
  "voice_extended_run_events": false,
  "satellite_arbitration_mode": "off",
  "satellite_arbitration_timing": "mid_speech",
  "satellite_arbitration_endpoint_sibling_grace_ms": 500,
  "satellite_arbitration_endpoint_wait_ms": 1200,
  "satellite_arbitration_endpoint_prune_losers": true,
  "satellite_arbitration_window_ms": 250,
  "satellite_arbitration_presence_mode": "off",
  "satellite_arbitration_presence_entity": "",
  "satellite_arbitration_presence_max_age_seconds": 120,
  "satellite_arbitration_audio_enabled": true,
  "satellite_arbitration_audio_wait_ms": 2000,
  "satellite_arbitration_audio_tie_epsilon_db": 3,
  "satellite_arbitration_audio_snr_weight_percent": 125,
  "satellite_arbitration_audio_snr_cap_db": 36,
  "satellite_arbitration_audio_level_weight_percent": 35,
  "satellite_arbitration_audio_min_speech_ms": 320,
  "satellite_arbitration_audio_min_quiet_ms": 1500,
  "satellite_arbitration_audio_monitor_max_ms": 1600,
  "satellite_arbitration_audio_noise_floor_dbfs": -60,
  "queue_polling_interval": 5,
  "settings_polling_interval": 15,
  "status_polling_interval": 15,
  "electricity_price_entity": "",
  "electricity_base_price_entity": "",
  "electricity_desktop_power_entity": "",
  "electricity_desktop_energy_entity": "",
  "electricity_house_daily_energy_entity": ""
};
const OPTION_KEYS = new Set(Object.keys(OPTION_DEFAULTS));
const defaultFor = key => DEFAULTS[key] ?? OPTION_DEFAULTS[key];

const REVISION = `sensor.${PFX}configuration_revision`;
const settingKey = eid => eid.split(PFX)[1];
const available = value => value != null && !['unknown', 'unavailable'].includes(value);
const displayValue = v => typeof v === 'boolean' ? (v ? 'on' : 'off') : String(v);
const ADVANCED_FIELD_RE = /_(cloud_penalty_percent|max_cloud_grace_milliseconds|adaptive_first_content_max_milliseconds|local_pool|voice_session_max_seconds|voice_preparation_context_tokens|voice_preparation_cooldown_seconds|voice_preparation_ttl_seconds|voice_duplicate_utterance_window_milliseconds|deferred_poll_seconds|deferred_retention_hours|deferred_max_output_tokens|deferred_deadline_grace_seconds|deferred_execution_timeout_seconds|instant_model_residency_seconds|local_pool_headroom_mib)$/;
const ADVANCED_PANEL_KEYS = new Set(['preempt_deferred_for_instant', 'preempt_buffered_for_instant']);
const GROUP_TABS = ['routing', 'routing', 'voice', 'dynamic', 'desktop', 'ops'];
const TAB_LABELS = {
  routing: 'Routing & Handover',
  profiles: 'Profiles',
  voice: 'Voice & Assist',
  dynamic: 'Home Control',
  desktop: 'Desktop & GPU',
  ops: 'Power, Budgets & Ops',
};
const DRAWER_BY_KEY = new Map([
  ...ALL_SEARCHABLE_GROUPS[1].items.map(([eid]) => [settingKey(eid), 'expert-routing']),
  ['voice_session_max_seconds', 'voice-limits'],
  ['voice_telemetry_retention_days', 'voice-limits'],
  ['voice_telemetry_max_rows', 'voice-limits'],
  ...VOICE_GPU_FIELDS.map(([eid]) => [settingKey(eid), 'voice-gpu']),
  ...PERFORMANCE_FIELDS.map(([eid]) => [settingKey(eid), 'performance-settings']),
  ['audio_max_listen_seconds', 'audio-tuning'],
  ['audio_silero_threshold_percent', 'audio-tuning'],
  ['audio_silero_min_silence_ms', 'audio-tuning'],
  ['audio_silero_min_speech_ms', 'audio-tuning'],
  ['audio_silero_min_speech_rms_dbfs', 'audio-tuning'],
  ['audio_smart_turn_threshold_percent', 'audio-tuning'],
  ['audio_smart_turn_max_wait_ms', 'audio-tuning'],
  ['audio_smart_turn_trailing_silence_ms', 'audio-tuning'],
  ['audio_smart_turn_recheck_interval_ms', 'audio-tuning'],
  ['audio_smart_turn_timeout_ms', 'audio-tuning'],
  ['audio_smart_turn_cold_boost_ms', 'audio-tuning'],
  ['audio_smart_turn_cold_boost_turns', 'audio-tuning'],
  ['audio_speaker_gate_threshold_percent', 'audio-tuning'],
  ['audio_speaker_gate_anchor_ms', 'audio-tuning'],
  ['audio_speaker_gate_mismatch_ms', 'audio-tuning'],
  ['audio_speaker_gate_timeout_ms', 'audio-tuning'],
  ['audio_voxlock_chunk_ms', 'audio-tuning'],
  ['audio_early_stt_enabled', 'audio-tuning'],
  ['audio_early_stt_reuse', 'audio-tuning'],
  ['audio_voxlock_timeout_ms', 'audio-tuning'],
  ['audio_legacy_sidecar_min_free_vram_mib', 'audio-tuning'],
  ['audio_desktop_stt_grace_ms', 'audio-tuning'],
  ['audio_desktop_stt_timeout_ms', 'audio-tuning'],
  ['audio_desktop_stt_min_free_vram_mib', 'audio-tuning'],
  ['audio_upstream_stt_timeout_seconds', 'audio-tuning'],
  ['satellite_arbitration_audio_snr_weight_percent', 'arb-audio-adv'],
  ['satellite_arbitration_audio_snr_cap_db', 'arb-audio-adv'],
  ['satellite_arbitration_audio_level_weight_percent', 'arb-audio-adv'],
  ['satellite_arbitration_audio_min_speech_ms', 'arb-audio-adv'],
  ['satellite_arbitration_audio_min_quiet_ms', 'arb-audio-adv'],
  ['satellite_arbitration_audio_monitor_max_ms', 'arb-audio-adv'],
  ['satellite_arbitration_audio_noise_floor_dbfs', 'arb-audio-adv'],
  ['gpu_attribution_max_age_seconds', 'gpu-adv'],
  ['local_pool_cold_load_plans', 'gpu-adv'],
  ['native_llama_moe_cpu_layers', 'moe-adv'],
  ['native_llama_moe_cpu_share_percent', 'moe-adv'],
  ['native_llama_moe_cache_warmup', 'moe-adv'],
  ['native_llama_moe_direct_io', 'moe-adv'],
  ['power_agent_poll_seconds', 'pwr-adv'],
  ['power_lease_seconds', 'pwr-adv'],
  ['power_wake_claim_seconds', 'pwr-adv'],
  ['power_transition_seconds', 'pwr-adv'],
  ['pricing_refresh_hours', 'price-adv'],
  ['pricing_max_age_hours', 'price-adv'],
  ['usd_to_eur_rate_micros', 'price-adv'],
  ['cost_input_weight', 'price-adv'],
  ['usage_retention_days', 'price-adv'],
  ['update_check_interval_seconds', 'upd-adv'],
  ['windows_update_check_interval_seconds', 'upd-adv'],
  ['maintenance_lease_seconds', 'upd-adv'],
  ['learned_sentences_dismiss_snooze_days', 'learned-adv'],
  ['learned_sentences_observation_retention_days', 'learned-adv'],
  ['learned_sentences_max_observations', 'learned-adv'],
  ['learned_sentences_max_approved_rules', 'learned-adv'],
  ['learned_sentences_max_steps_per_rule', 'learned-adv'],
  ['learned_sentences_min_content_words', 'learned-adv'],
  ['learned_sentences_min_utterance_chars', 'learned-adv'],
  ['learned_sentences_max_utterance_chars', 'learned-adv'],
  ['learned_sentences_turn_commit_delay_ms', 'learned-adv'],
  ['learned_sentences_temp_min', 'learned-adv'],
  ['learned_sentences_temp_max', 'learned-adv'],
]);
const PARENT_GATE_BY_KEY = new Map([
  ...['voice_first_content_milliseconds', 'voice_adaptive_first_content_enabled', 'voice_progress_extension_scope']
    .map(key => [key, [`select.${PFX}voice_routing_mode`]]),
  ...['satellite_arbitration_endpoint_sibling_grace_ms', 'satellite_arbitration_endpoint_wait_ms',
    'satellite_arbitration_endpoint_prune_losers', 'satellite_arbitration_window_ms']
    .map(key => [key, [`select.${PFX}satellite_arbitration_timing`]]),
  ['cloud_native_streaming_enabled', [`switch.${PFX}cloud_enabled`]],
  ['cloud_timeout_seconds', [`switch.${PFX}cloud_enabled`]],
  ['cloud_concurrency', [`switch.${PFX}cloud_enabled`]],
  ['speculative_handover_enabled', [`switch.${PFX}cloud_enabled`]],
  ['cloud_penalty_percent', [`switch.${PFX}speculative_handover_enabled`, `switch.${PFX}cloud_enabled`]],
  ['max_cloud_grace_milliseconds', [`switch.${PFX}speculative_handover_enabled`, `switch.${PFX}cloud_enabled`]],
  ['local_fallback_milliseconds', [`switch.${PFX}speculative_handover_enabled`, `switch.${PFX}cloud_enabled`]],
  ['adaptive_first_content_enabled', [`switch.${PFX}speculative_handover_enabled`, `switch.${PFX}cloud_enabled`]],
  ['adaptive_first_content_max_milliseconds', [`switch.${PFX}speculative_handover_enabled`, `switch.${PFX}cloud_enabled`]],
  ['voice_adaptive_first_content_max_milliseconds', [`switch.${PFX}voice_adaptive_first_content_enabled`, `select.${PFX}voice_routing_mode`]],
  ['voice_active_progress_max_milliseconds', [`select.${PFX}voice_progress_extension_scope`, `select.${PFX}voice_routing_mode`]],
  ['voice_preparation_profile', [`select.${PFX}voice_preparation_mode`]],
  ['voice_preparation_context_tokens', [`select.${PFX}voice_preparation_mode`]],
  ['voice_preparation_ttl_seconds', [`select.${PFX}voice_preparation_mode`]],
  ['voice_preparation_cooldown_seconds', [`select.${PFX}voice_preparation_mode`]],
  ['audio_silero_vad_enabled', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_enabled', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_desktop_enabled', [`switch.${PFX}audio_smart_turn_enabled`, `switch.${PFX}audio_pipeline_enabled`]],
  ['audio_speaker_gate_enabled', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_voxlock_enabled', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_desktop_stt_enabled', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_desktop_stt_gpu_enabled', [`switch.${PFX}audio_desktop_stt_enabled`, `switch.${PFX}audio_pipeline_enabled`]],
  ['audio_desktop_stt_model', [`switch.${PFX}audio_desktop_stt_enabled`, `switch.${PFX}audio_pipeline_enabled`]],
  ['audio_local_stt_engine', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_local_parakeet_threads', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_cloud_stt_when_asleep', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_desktop_stt_grace_ms', [`switch.${PFX}audio_desktop_stt_enabled`, `switch.${PFX}audio_pipeline_enabled`]],
  ['audio_desktop_stt_timeout_ms', [`switch.${PFX}audio_desktop_stt_enabled`, `switch.${PFX}audio_pipeline_enabled`]],
  ['audio_desktop_stt_min_free_vram_mib', [`switch.${PFX}audio_desktop_stt_gpu_enabled`, `switch.${PFX}audio_desktop_stt_enabled`, `switch.${PFX}audio_pipeline_enabled`]],
  ['audio_speaker_anchor_mode', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_upstream_stt_endpoint', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_max_listen_seconds', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_silero_threshold_percent', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_silero_min_silence_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_silero_min_speech_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_silero_min_speech_rms_dbfs', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_threshold_percent', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_max_wait_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_trailing_silence_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_recheck_interval_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_timeout_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_cold_boost_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_smart_turn_cold_boost_turns', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_speaker_gate_threshold_percent', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_speaker_gate_anchor_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_speaker_gate_mismatch_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_speaker_gate_timeout_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_voxlock_chunk_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_early_stt_enabled', [`switch.${PFX}audio_desktop_stt_gpu_enabled`, `switch.${PFX}audio_desktop_stt_enabled`, `switch.${PFX}audio_pipeline_enabled`]],
  ['audio_early_stt_reuse', [`switch.${PFX}audio_early_stt_enabled`, `switch.${PFX}audio_pipeline_enabled`]],
  ['audio_voxlock_timeout_ms', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_legacy_sidecar_min_free_vram_mib', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_upstream_stt_timeout_seconds', [`switch.${PFX}audio_pipeline_enabled`]],
  ['audio_clip_retention_days', [`switch.${PFX}audio_clip_retention_enabled`]],
  ['audio_clip_max_count', [`switch.${PFX}audio_clip_retention_enabled`]],
  ['audio_clip_max_seconds', [`switch.${PFX}audio_clip_retention_enabled`]],
  ...CLIP_QUEUE_FIELDS.map(([eid]) => [settingKey(eid), [`switch.${PFX}audio_clip_retention_enabled`]]),
  ['satellite_arbitration_audio_wait_ms', [`switch.${PFX}satellite_arbitration_audio_enabled`, `select.${PFX}satellite_arbitration_timing`]],
  ['satellite_arbitration_audio_tie_epsilon_db', [`switch.${PFX}satellite_arbitration_audio_enabled`]],
  ['satellite_arbitration_audio_snr_weight_percent', [`switch.${PFX}satellite_arbitration_audio_enabled`]],
  ['satellite_arbitration_audio_snr_cap_db', [`switch.${PFX}satellite_arbitration_audio_enabled`]],
  ['satellite_arbitration_audio_level_weight_percent', [`switch.${PFX}satellite_arbitration_audio_enabled`]],
  ['satellite_arbitration_audio_min_speech_ms', [`switch.${PFX}satellite_arbitration_audio_enabled`]],
  ['satellite_arbitration_audio_min_quiet_ms', [`switch.${PFX}satellite_arbitration_audio_enabled`]],
  ['satellite_arbitration_audio_monitor_max_ms', [`switch.${PFX}satellite_arbitration_audio_enabled`]],
  ['satellite_arbitration_audio_noise_floor_dbfs', [`switch.${PFX}satellite_arbitration_audio_enabled`]],
  ['external_gpu_threshold_percent', [`switch.${PFX}desktop_protection_enabled`]],
  ['desktop_recovery_seconds', [`switch.${PFX}desktop_protection_enabled`]],
  ['gaming_model_eviction_enabled', [`switch.${PFX}desktop_protection_enabled`]],
  ['power_restore_policy', [`switch.${PFX}power_management_enabled`]],
  ['power_idle_seconds', [`switch.${PFX}power_management_enabled`]],
  ['power_minimum_awake_seconds', [`switch.${PFX}power_management_enabled`]],
  ['deferred_wake_at_deadline', [`switch.${PFX}deferred_enabled`]],
  ['deferred_capacity', [`switch.${PFX}deferred_enabled`]],
  ['deferred_default_wait_seconds', [`switch.${PFX}deferred_enabled`]],
  ['deferred_deadline_grace_seconds', [`switch.${PFX}deferred_enabled`]],
  ['deferred_execution_timeout_seconds', [`switch.${PFX}deferred_enabled`]],
  ['deferred_retention_hours', [`switch.${PFX}deferred_enabled`]],
  ['deferred_max_output_tokens', [`switch.${PFX}deferred_enabled`]],
  ['deferred_poll_seconds', [`switch.${PFX}deferred_enabled`]],
  ...['dynamic_context_mode', 'dynamic_conversation_idle_reset_seconds', 'dynamic_area_hints',
    'dynamic_presence_entity', 'dynamic_presence_max_age_seconds', 'dynamic_search_limit',
    'dynamic_initial_context_bytes', 'dynamic_result_bytes', 'dynamic_action_target_limit',
    'dynamic_parallel_light_actions']
    .map(key => [key, [`switch.${PFX}dynamic_entity_discovery_enabled`]]),
  ['dynamic_history_max_hours', [`switch.${PFX}dynamic_entity_history_enabled`]],
  ['dynamic_history_max_entities', [`switch.${PFX}dynamic_entity_history_enabled`]],
  ...['learned_sentences_min_observations', 'learned_sentences_allow_aliases', 'learned_sentences_max_alias_length',
    'learned_sentences_allow_parameterized', 'learned_sentences_allow_scenes_scripts',
    'learned_sentences_dismiss_snooze_days', 'learned_sentences_observation_retention_days',
    'learned_sentences_max_observations', 'learned_sentences_max_approved_rules',
    'learned_sentences_max_steps_per_rule', 'learned_sentences_min_content_words',
    'learned_sentences_min_utterance_chars', 'learned_sentences_max_utterance_chars',
    'learned_sentences_turn_commit_delay_ms', 'learned_sentences_temp_min', 'learned_sentences_temp_max']
    .map(key => [key, [`switch.${PFX}learned_sentences_enabled`]]),
  ...['learned_sentences_advisor_hour', 'learned_sentences_advisor_lookback_days',
    'learned_sentences_advisor_max_phrases', 'learned_sentences_advisor_max_tips',
    'learned_sentences_advisor_wait_seconds', 'learned_sentences_advisor_wake_at_deadline']
    .map(key => [key, [`switch.${PFX}learned_sentences_advisor_enabled`]]),
]);

const SETTINGS = new Map();
for (const group of ALL_SEARCHABLE_GROUPS) {
  for (const [eid, label] of group.items) SETTINGS.set(settingKey(eid), { eid, label });
}
for (const profile of PROFILES) {
  for (const [eid, label] of [...profile.fields, ...profile.advanced]) {
    SETTINGS.set(settingKey(eid), { eid, label: profile.label + ' · ' + label });
  }
}
function actionButton(label, fn, disabled = false) {
  const button = el('button', label, 'btn');
  button.type = 'button';
  button.disabled = disabled;
  button.addEventListener('click', fn);
  return button;
}

// Keep the same guidance in tabs, advanced drawers and search results.
const HELP = {
  inference_enabled: 'Accept generation requests. Turn off to pause inference during maintenance.',
  wake_enabled: 'Send Wake-on-LAN packets when a request needs the sleeping desktop.',
  local_model: 'Ollama model tag to use when a profile has no model of its own.',
  conversation_affinity_enabled: 'Prefer local processing for follow-up turns after a local response.',
  conversation_affinity_minutes: 'How long to remember a conversation’s local preference.',
  cloud_enabled: 'Allow eligible requests to reach cloud providers. Private profiles stay local.',
  cloud_native_streaming_enabled: 'Receive partial replies from supported providers as they generate text.',
  speculative_handover_enabled: 'Race eligible local and cloud requests. A cloud attempt may cost money even if local wins.',
  cloud_timeout_seconds: 'How long a cloud request may run before timing out.',
  cloud_concurrency: 'Maximum number of cloud requests that can run at once.',
  cloud_penalty_percent: 'Give local extra time when cloud answers first, as a percentage of elapsed time.',
  max_cloud_grace_milliseconds: 'Cap the extra time local gets to beat a ready cloud response.',
  local_fallback_milliseconds: 'How long to wait for the first local content before allowing cloud fallback.',
  adaptive_first_content_enabled: 'Adjust the wait for local content using observed response times.',
  adaptive_first_content_max_milliseconds: 'Limit how far the adaptive wait for local content can grow.',
  preempt_deferred_for_instant: 'Let instant requests interrupt eligible deferred jobs to free local capacity.',
  preempt_buffered_for_instant: 'Let instant requests interrupt eligible work before its response reaches the client.',
  queue_limit: 'Maximum number of requests that can wait for local execution.',
  default_priority: 'Scheduling priority for requests without an explicit priority.',
  priority_aging_seconds: 'Shorter intervals promote waiting requests sooner.',
  instant_queue_reserve: 'Keep this many queue slots available for instant requests.',
  buffered_preemption_retry_limit: 'Limit retries for buffered requests interrupted by instant work.',
  metadata_cache_seconds: 'How long model discovery data stays fresh between checks.',
  probe_timeout_seconds: 'Time allowed for one check that Ollama is reachable.',
  metadata_timeout_seconds: 'Time allowed to fetch model details from Ollama.',
  wake_timeout_seconds: 'How long to wait for the desktop to come online after a wake request.',
  wake_retry_seconds: 'Delay between repeated Wake-on-LAN packets.',
  wake_poll_seconds: 'How often to check whether the desktop is awake.',
  keep_alive_seconds: 'How long Ollama should keep a model loaded after use.',
  warmup_context_tokens: 'Context size to allocate when warming a model. Larger windows need more memory.',
  warmup_timeout_seconds: 'How long to allow a model to load during warmup.',
  warmup_cooldown_seconds: 'Minimum delay between warmup attempts.',
  readiness_poll_seconds: 'How often to check whether local inference is ready.',
  local_generation_stall_seconds: 'Stop local generation if no progress arrives for this long.',
  local_maximum_execution_seconds: 'Total time allowed for local generation, even if it is still making progress.',
  local_affinity_failure_tolerance: 'Drop the conversation’s local preference after this many local failures.',
  readiness_failure_tolerance: 'Number of failed checks needed to mark local inference unavailable.',
  retain_affinity_on_cloud_win: 'Keep trying local first on follow-ups even when cloud won the last turn.',
  handover_queue_wait_milliseconds: 'Time allowed to get a local execution slot during handover.',
  handover_loser_warmup_milliseconds: 'How long local warmup may continue after cloud wins, to help the next turn.',
  local_model_override: 'Use a specific Ollama tag for this profile. Clear the pool first. Leave both blank for the default model.',
  local_pool: 'List eligible model tags separated by commas. Clear the model override before setting a pool.',
  priority: 'Higher priorities move this profile ahead of lower-priority work in the queue.',
  local_wait_seconds: 'Time this profile allows for local availability before falling back or failing.',
  allow_cloud: 'Permit this profile to use a cloud provider when global cloud fallback is on.',
  selection_strategy: 'Choose how to rank eligible cloud models, for example by configured order or price.',
  queue_first: 'Join the local queue when busy instead of immediately trying cloud.',
  eventually_passive_seconds: 'Wait for the desktop to become available on its own. 0 uses the deferred default wait.',
  eventually_grace_seconds: 'Extra time for local work after the passive deadline. 0 uses deferred deadline grace.',
  eventually_completion_seconds: 'Time added after the grace period to finish the job. 0 uses the deferred execution timeout.',
  eventually_wake: 'Choose whether to wake at the passive deadline. Inherit follows the deferred wake setting.',
  voice_delivery_mode: 'Choose adaptive (buffers likely pre-tool narration while streaming direct answers early), early_text_with_tools (streams immediately), or legacy_complete (waits for the complete reply).',
  voice_response_target_words: 'Ask for spoken replies around this length. 0 removes the length guidance.',
  voice_conversation_hold_seconds: 'Keep local resources available between voice turns. 0 disables the hold.',
  voice_duplicate_utterance_window_milliseconds: 'Suppress repeated detections of the same utterance within this window.',
  voice_routing_mode: 'Choose whether warm voice turns race cloud on first-content budgets (speculative) or stay local whenever ready and only fail over to cloud if local is cold, desktop-protected, or errors (local_when_ready).',
  voice_first_content_milliseconds: 'Minimum time to give local voice generation before cloud fallback.',
  voice_adaptive_first_content_enabled: 'Use recent voice performance to adjust the wait for local speech content.',
  voice_adaptive_first_content_max_milliseconds: 'Upper limit on the adaptive wait for the first local voice content.',
  voice_progress_extension_scope: 'Choose which voice turns may extend past the first-content budget once local tokens start streaming (off, local_affinity_tools, local_affinity, or all_warm).',
  voice_active_progress_max_milliseconds: 'Hard wall-clock ceiling for local voice generation after live tokens begin streaming (0 disables extension).',
  voice_gpu_mode: 'Auto keeps Whisper on the GPU when the measured free memory covers a known model load plus headroom. Exclusive always releases Whisper for loads. Legacy uses the previous behavior.',
  voice_llm_reserve_mib: 'Minimum VRAM budget for loading the model in auto mode. Zero uses a matching calibration and releases Whisper if no estimate exists. Pool headroom is added separately.',
  voice_gpu_concurrent_whisper: 'When on, keep using GPU Whisper during an LLM cold load if Whisper is already resident and free VRAM covers the LLM reserve plus headroom. When off, downgrade Whisper to CPU during LLM loads.',
  voice_prefill_enabled: 'Prepare the authorized system prompt and tools while listening. Requires native llama.cpp, proactive preparation and a matching Assist agent and context size.',
  voice_prefill_cold_only: 'Skip prefill after the resident model has answered a request to protect its existing prompt cache.',
  voice_prefill_max_tokens: 'Maximum number of shared prompt tokens to evaluate while listening.',
  voice_prefill_batch_tokens: 'Check for cancellation after this many tokens. Smaller batches let Whisper take over sooner.',
  voice_prefill_yield_ms: 'Maximum time desktop Whisper waits for prefill to stop. If exceeded, the desktop uses CPU for this transcription.',
  voice_prefill_timeout_ms: 'Total listening preparation budget, including prompt rendering and waiting for the model.',
  voice_preparation_mode: 'Prepare the voice model ahead of a turn, only while awake or with permission to wake the desktop.',
  voice_preparation_profile: 'Choose which profile supplies the model to prepare for voice requests.',
  voice_preparation_context_tokens: 'Size of the context window to prepare. Larger windows use more memory.',
  voice_preparation_ttl_seconds: 'How long a preparation remains valid for an incoming voice request.',
  voice_preparation_cooldown_seconds: 'Minimum delay before preparing again after a voice trigger.',
  voice_session_max_seconds: 'Limit the lifetime of a single voice session.',
  history_retention_days: 'Keep individual gateway requests and their ratings for up to this many days. The row limit may expire them sooner.',
  history_max_rows: 'Keep at most this many individual gateway requests. Older requests can still contribute to daily summaries.',
  performance_retention_days: 'Count days from the original measurement, including days in raw history. Zero disables archiving and removes existing summaries at the next cleanup. Raw history and recordings have separate limits.',
  performance_report_days: 'How many days to show when opening Performance. This does not change retention.',
  performance_comparison_min_samples: 'Each side needs this many measurements before a change is colored.',
  performance_advice_enabled: 'Show read-only recommendations. Changing this never applies a trial or changes measurement collection.',
  performance_advice_min_samples: 'Require at least this many comparable observations before suggesting a trial.',
  performance_advice_min_matches: 'Require this many observations of the specific issue.',
  performance_advice_min_percent: 'Require the issue to affect at least this percentage of comparable observations.',
  performance_moderate_min_samples: 'Minimum comparable observations for the moderate confidence label.',
  performance_moderate_min_matches: 'Minimum matching cases for the moderate confidence label. Both confidence thresholds must be met.',
  audio_clip_queue_capacity: 'Maximum pending recordings, including the one being encoded. The next recording is dropped when either queue limit is reached.',
  audio_clip_queue_mib: 'Maximum memory for pending input audio. Lowering a limit lets existing work finish and does not change the on-disk clip limits.',
  voice_telemetry_retention_days: 'Keep individual voice runs for this many days. Older runs can still contribute to daily summaries.',
  voice_telemetry_max_rows: 'Limit the number of voice performance records kept, even within the retention period.',
  audio_pipeline_enabled: 'Enable the 4-stage Smart STT endpointing and speaker-isolation pipeline on the Linux gateway.',
  audio_silero_vad_enabled: 'Stage 1 (Proxmox CPU): sub-millisecond Silero VAD speech/silence gate.',
  audio_smart_turn_enabled: 'Stage 2: Smart Turn v3.2 ONNX prosodic/semantic end-of-turn detector on pauses.',
  audio_smart_turn_desktop_enabled: 'Offload Stage 2 Smart Turn v3.2 to the Windows Desktop CPU sidecar (~30 ms) when awake, with implicit fallback to Proxmox N100.',
  audio_speaker_gate_enabled: 'Stage 3 (Proxmox CPU): WeSpeaker ECAPA-TDNN speaker-gated VAD to cut off background TV or other speakers when Stage 4 is inactive.',
  audio_voxlock_enabled: 'VoxLock isolates the target speaker on the Windows CPU using a 16 kHz INT8 model. It runs only when the desktop is awake.',
  audio_desktop_stt_enabled: 'Run Whisper STT on the Windows Desktop sidecar in parallel with Proxmox N100 when awake (prefer desktop within the grace period, use N100 alone when asleep).',
  audio_desktop_stt_gpu_enabled: 'Allow Desktop Whisper to use the discrete GPU via Vulkan (tries Desktop GPU then Desktop CPU); turn off for Desktop CPU only (0 MiB VRAM).',
  audio_desktop_stt_model: 'Pinned STT model on Windows Desktop (Whisper GGML on GPU/CPU, or Parakeet-TDT-0.6B-v3 / Canary-1B-v2 INT8 on CPU with 0 MiB VRAM).',
  audio_local_stt_engine: 'STT engine used on the Linux Gateway (N100) when desktop STT is unavailable: Wyoming faster-whisper or in-process Parakeet-TDT-0.6B-v3 / Canary-1B-v2 INT8 ONNX.',
  audio_local_parakeet_threads: 'CPU threads used by Parakeet-TDT-0.6B-v3 on the Linux Gateway. 0 (default) uses all available CPU cores.',
  audio_cloud_stt_when_asleep: 'When enabled and the desktop PC is asleep, route Smart STT directly to Home Assistant Link (stt.home_assistant_cloud) for faster first-utterance transcription.',
  audio_desktop_stt_grace_ms: 'After the N100 returns text, wait up to this many milliseconds for a preferred desktop transcript. Zero accepts the first usable result.',
  audio_desktop_stt_timeout_ms: 'Upper bound on the desktop transcription request, including GPU and CPU attempts.',
  audio_desktop_stt_min_free_vram_mib: 'Minimum free GPU VRAM required to run Desktop Whisper on GPU; below this threshold it automatically downgrades to Desktop CPU.',
  audio_speaker_anchor_mode: 'How Stage 3/4 obtains the target speaker voiceprint: onset_only (zero setup, works for guests), enrolled_preferred, or enrolled_only.',
  audio_upstream_stt_endpoint: 'Optional tcp://host:port override for upstream Wyoming faster-whisper. Leave blank to auto-use tcp://<ha-host>:10300.',
  audio_max_listen_seconds: 'Hard cap on capture duration so a noisy room never hangs listening indefinitely.',
  audio_silero_threshold_percent: 'Speech probability threshold required for Silero VAD to mark a 32 ms frame as speech.',
  audio_silero_min_silence_ms: 'Minimum silence pause after speech before running Smart Turn or ending capture.',
  audio_silero_min_speech_ms: 'Minimum consecutive speech duration (ms) required before latching speech onset, preventing brief background clicks from causing Whisper hallucinations.',
  audio_silero_min_speech_rms_dbfs: 'Minimum frame loudness (dBFS) required for a Silero VAD frame to count as speech, blocking quiet room-hum hallucinations.',
  audio_smart_turn_threshold_percent: 'Confidence required for Smart Turn to declare the utterance complete.',
  audio_smart_turn_max_wait_ms: 'Maximum extra wait if Smart Turn expects the speaker to continue after a mid-sentence pause.',
  audio_smart_turn_trailing_silence_ms: 'Maximum trailing silence (ms) kept after detected speech end on the initial Smart Turn check (Pipecat v3.2 default is 200 ms; 0 aligns directly to speech end).',
  audio_smart_turn_recheck_interval_ms: 'Re-evaluate Smart Turn every N ms during the continuation hold window so a single-point probability dip recovers quickly (0 disables re-checking).',
  audio_smart_turn_timeout_ms: 'Inference timeout for Smart Turn; fails open to Silero VAD if exceeded.',
  audio_smart_turn_cold_boost_ms: 'Extra Smart Turn timeout (ms) added for the first N turns after startup or desktop wake while models warm up (0 disables).',
  audio_smart_turn_cold_boost_turns: 'Number of initial Smart Turn turns after startup or desktop wake that receive the cold-start timeout boost.',
  audio_speaker_gate_threshold_percent: 'Cosine similarity floor to remain locked on the active speaker.',
  audio_speaker_gate_anchor_ms: 'Initial speech duration used to build the onset speaker embedding.',
  audio_speaker_gate_mismatch_ms: 'Continuous non-matching speech duration before speaker_change cutoff (also sizes the live Wyoming rolling tail buffer).',
  audio_speaker_gate_timeout_ms: 'Inference timeout for speaker embedding checks; fails open if exceeded.',
  audio_voxlock_chunk_ms: 'Duration of audio per Windows request. Smaller batches reduce buffering but increase CPU and network load.',
  audio_early_stt_enabled: 'Try partial recognition while listening on a ready desktop. Additional GPU work.',
  audio_early_stt_reuse: 'When early recognition is on, accept a complete preview only after end detection and audio validation.',
  voice_local_acknowledgements: 'Reply directly after one verified simple control without another model generation.',
  audio_voxlock_timeout_ms: 'Time allowed per VoxLock chunk on the Windows CPU. A timeout uses the original audio on the same Wyoming stream.',
  audio_legacy_sidecar_min_free_vram_mib: 'Applies only to legacy or explicitly overridden sidecars. The current Windows agent runs VoxLock on CPU and ignores this reserve. Whisper has a separate GPU reserve.',
  audio_upstream_stt_timeout_seconds: 'Timeout for upstream Wyoming faster-whisper transcription.',
  audio_clip_retention_enabled: 'Retain voice turn audio as lossless 16 kHz mono FLAC for History card playback and offline tuning datasets (both Stages 1–3 original and Stage 4 processed when active).',
  audio_clip_retention_days: 'Discard retained voice audio clips older than this many days.',
  audio_clip_max_count: 'Maximum number of voice turns with retained audio clips kept on disk.',
  audio_clip_max_seconds: 'Maximum audio duration per clip before truncating (defaults to 32 seconds).',
  desktop_protection_enabled: 'Restrict local inference when other applications need the GPU.',
  external_gpu_threshold_percent: 'GPU usage by other applications that triggers desktop protection.',
  desktop_recovery_seconds: 'Wait this long after GPU load subsides before resuming local work.',
  use_native_llama_cpp: 'Switch inference, embeddings, downloads and health checks to llama.cpp. Keep this on for standalone desktops. On dual desktops, switch while online and idle. This unloads the previous models and restores the selected backend’s model choices. Unload unrelated Ollama models first unless exclusive management is enabled.',
  native_llama_gpu_layers: 'Layers to offload to GPU (CUDA or Vulkan). Use -1 for automatic placement or 0 for CPU only.',
  native_llama_cpu_threads: 'CPU threads for llama.cpp. Zero selects automatically.',
  native_llama_context_tokens: 'Default native context when the request and warmup settings specify no size. Larger windows require more memory.',
  native_llama_moe_cache_mode: 'Dynamic VRAM LRU cache for Mixture-of-Experts models that exceed free VRAM. Auto enables llama.cpp auto-fit with automatic fallback and does nothing for dense or VRAM-fitting models. Use cuda_only to restrict caching to NVIDIA CUDA, manual for explicit sizing, or off for static offload.',
  native_llama_moe_cache_mib: 'GPU VRAM budget in MiB for hot MoE experts kept in host RAM. Use 0 to auto-size from free VRAM minus the reserve margin.',
  native_llama_moe_vram_reserve_mib: 'VRAM safety margin in MiB left free for Windows WDDM, desktop apps and concurrent Whisper. Use 0 to inherit VRAM headroom (minimum 1536 MiB).',
  native_llama_moe_cpu_layers: 'Number of MoE layers whose routed experts stay in host RAM. Use -1 for automatic placement (all overflowing MoE experts), 0 to keep experts on GPU, or a positive count.',
  native_llama_moe_cpu_share_percent: 'Percentage of MoE cache misses computed concurrently on the CPU instead of waiting for PCIe upload. Leave at 0 on fast PCIe links; try 20–50% if PCIe bandwidth bottlenecks.',
  native_llama_moe_cache_warmup: 'Pre-populate the VRAM MoE expert cache during model load for smoother first-turn latency. Turn off for faster cold model loads on Wake-on-LAN.',
  native_llama_moe_direct_io: 'Windows unbuffered overlapped Direct I/O for MoE experts larger than available RAM. Auto enables Direct I/O automatically when host experts exceed 1.2x free RAM.',
  exclusive_ollama_model_management: 'Allow the gateway to manage model loading and unloading. Use only with a dedicated Ollama instance.',
  gaming_model_eviction_enabled: 'Free GPU memory by unloading eligible models when gaming is detected.',
  local_pool_idle_eviction_enabled: 'Allow idle pool models to be unloaded to make room. Requires exclusive management.',
  instant_model_residency_seconds: 'Protect recently used instant models from eviction for this long.',
  local_pool_headroom_mib: 'GPU memory to leave free when deciding whether a model fits.',
  gpu_attribution_max_age_seconds: 'Ignore older GPU readings when deciding which applications are using the GPU.',
  local_pool_cold_load_plans: 'Enter calibrated memory budgets as tag@context@peakMiB@digest, separated by commas. Use full SHA-256 digests.',
  power_management_enabled: 'Let the gateway coordinate sleep and wake state with the Windows agent.',
  power_restore_policy: 'After a gateway wake, leave the desktop on, restore sleep only, or restore its previous state.',
  power_idle_seconds: 'Require this much idle time before restoring the desktop’s power state.',
  power_minimum_awake_seconds: 'Keep the desktop awake at least this long after waking it.',
  power_agent_poll_seconds: 'How often to check in with the power agent.',
  power_lease_seconds: 'How long a keep-awake request remains valid without renewal.',
  power_wake_claim_seconds: 'Time window for associating a desktop wake with a gateway request.',
  power_transition_seconds: 'Allow this long for a requested power state change to take effect.',
  currency: 'Currency used for costs and budget amounts. Check your limits after changing it.',
  cloud_daily_budget_cents: 'Daily cloud spending limit in cents. 0 disables the daily limit.',
  electricity_price_entity: 'Optional Home Assistant entity (input_number or sensor) with your electricity price per kWh. Leave blank to disable local electricity cost tracking.',
  electricity_base_price_entity: 'Optional monthly fixed electricity base fee entity. Daily stats allocate a proportional share based on daily house energy.',
  electricity_desktop_power_entity: 'Optional instantaneous desktop wall power sensor (W or kW). Used for gateway-owned wakes and as fallback if no cumulative energy sensor is set.',
  electricity_desktop_energy_entity: 'Optional cumulative desktop wall energy sensor (kWh or Wh). Preferred for exact wake + inference + cooldown energy accounting.',
  electricity_house_daily_energy_entity: 'Optional daily total household energy sensor (kWh or Wh) used to calculate the local AI share of the daily base fee.',
  electricity_psu_efficiency_percent: 'Estimated desktop power supply efficiency (%) used to convert marginal NVML GPU watts to wall watts when the desktop is already running.',
  cloud_monthly_budget_cents: 'Monthly cloud spending limit in cents. 0 disables the monthly limit.',
  automatic_pricing_enabled: 'Fetch updated model prices from public pricing sources.',
  pricing_refresh_hours: 'How often to download prices. Keep this at or below the maximum price age.',
  pricing_max_age_hours: 'Stop relying on downloaded prices older than this. Must cover at least one refresh interval.',
  usd_to_eur_rate_micros: 'Euros per US dollar multiplied by one million. Enter 920000 for €0.92 or 0 for automatic rates.',
  cost_input_weight: 'Cheapest mode ranks models by input price times this weight plus output price.',
  usage_retention_days: 'How long to keep historical usage records for reporting.',
  automatic_updates_enabled: 'Allow the Linux gateway to install available updates automatically.',
  windows_automatic_updates_enabled: 'Allow the Windows agent to install available agent updates automatically.',
  windows_update_before_restore: 'Check for an agent update before restoring the desktop’s power state.',
  update_check_interval_seconds: 'Time between Linux gateway update checks.',
  windows_update_check_interval_seconds: 'Time between Windows agent update checks.',
  maintenance_lease_seconds: 'How long a maintenance reservation remains valid without renewal.',
  deferred_enabled: 'Accept jobs that can wait for local capacity instead of requiring an immediate reply.',
  deferred_wake_at_deadline: 'Wake the desktop if a waiting job reaches its passive deadline.',
  deferred_capacity: 'Maximum stored job records, including completed results awaiting cleanup.',
  deferred_default_wait_seconds: 'Default time to wait for local availability before the passive deadline.',
  deferred_deadline_grace_seconds: 'Extra time after the passive deadline for local execution to start.',
  deferred_execution_timeout_seconds: 'Maximum runtime for a deferred job once execution begins.',
  deferred_retention_hours: 'How long completed job results remain available for retrieval.',
  deferred_max_output_tokens: 'Cap generated tokens per deferred reply. Lower limits may cut answers short.',
  deferred_poll_seconds: 'Time between checks for deferred jobs ready to run.',
  voice_progress_cue_sound: 'Spoken or chime cue played when a voice turn waits past the threshold.',
  voice_progress_cue_threshold: 'Delay before playing the voice progress cue. 0 disables the cue.',
  satellite_arbitration_mode: 'Set to active to cancel overlapping loser pipelines on compatible satellites; dry_run records decisions only.',
  satellite_arbitration_timing: 'When to pick the winning satellite: mid_speech cancels losers while you speak (lowest load & fastest LED shutoff); first_to_endpoint lets all woken satellites listen and decides using full-utterance SNR as soon as the first satellite finishes speaking.',
  satellite_arbitration_endpoint_sibling_grace_ms: 'In first_to_endpoint mode, refuse to let a finishing satellite win immediately if a sibling woke up within this window and has not yet reported an acoustic score.',
  satellite_arbitration_endpoint_wait_ms: 'In first_to_endpoint mode, maximum time a finishing satellite waits for a newly woken sibling to report an acoustic score before ranking with available scores (0 disables waiting).',
  satellite_arbitration_endpoint_prune_losers: 'In first_to_endpoint mode, when a farther satellite endpoints early and loses to a still-listening leader, immediately cancel other clearly losing satellites (margin > tie epsilon) while keeping the leader and brand-new siblings alive.',
  satellite_arbitration_window_ms: 'Overlap collection window for grouping simultaneous satellite triggers.',
  satellite_arbitration_presence_mode: 'Prefer occupied rooms or explicit presence sensors when choosing a winning satellite.',
  satellite_arbitration_presence_entity: 'Optional room presence sensor entity ID. Leave blank to reuse the Dynamic Home Control presence sensor.',
  satellite_arbitration_presence_max_age_seconds: 'Ignore room presence readings older than this many seconds.',
  satellite_arbitration_audio_enabled: 'Rank overlapping satellites first by live gain-invariant acoustic SNR measured from Smart STT audio before falling back to presence or preferred satellites.',
  satellite_arbitration_audio_wait_ms: 'Maximum wait during multi-satellite overlaps for real speech SNR before falling back to Bermuda/priority (0 disables waiting; single-satellite turns never wait; ends immediately as soon as speech is detected or processing starts).',
  satellite_arbitration_audio_tie_epsilon_db: 'Minimum acoustic SNR score margin (dB) required to override room presence and preferred satellites; closer scores tie and fall through.',
  satellite_arbitration_audio_snr_weight_percent: 'Weight applied to broadband speech-to-floor SNR (90th minus 10th percentile RMS, EQ- and gain-invariant).',
  satellite_arbitration_audio_snr_cap_db: 'Maximum broadband speech-to-floor SNR (dB) credited per turn before loudness tiebreaking.',
  satellite_arbitration_audio_level_weight_percent: 'Weight of absolute broadband speech loudness above floor (dBFS) added to speech-to-floor SNR. 0% is purely gain- and EQ-invariant SNR.',
  satellite_arbitration_audio_min_speech_ms: 'Minimum PCM audio buffered before reporting live acoustic SNR when active speech is present.',
  satellite_arbitration_audio_min_quiet_ms: 'How long to hold pure room silence before reporting a floor score, waiting for actual speech after wake word (keep below Overlap acoustic SNR wait).',
  satellite_arbitration_audio_monitor_max_ms: 'Maximum initial PCM duration monitored per turn to refine acoustic SNR for lagging second satellites.',
  satellite_arbitration_audio_noise_floor_dbfs: 'Noise-floor clamp (dBFS) preventing tiny digital clicks in silence from producing bogus high SNR.',
  voice_extended_run_events: 'Collect timing for selected satellites, including Assist speech detection and transcription when available. No audio or transcripts are sent by this option.',
  dynamic_entity_discovery_enabled: 'Register the unified compact Dynamic Home Control LLM API for Ollama.',
  dynamic_context_mode: 'Hybrid pins priority entities in context alongside search; lookup_only relies on search tools.',
  dynamic_conversation_idle_reset_seconds: 'Clear dynamic conversation state after this much idle time. 0 uses HA’s 5-minute default.',
  dynamic_area_hints: 'Include the satellite’s Home Assistant area in dynamic discovery context.',
  dynamic_presence_entity: 'Optional presence sensor entity ID used to resolve current area.',
  dynamic_presence_max_age_seconds: 'Ignore presence readings older than this many seconds.',
  dynamic_search_limit: 'Default maximum matches returned by dynamic entity search.',
  dynamic_initial_context_bytes: 'UTF-8 byte budget for initial dynamic entity context.',
  dynamic_result_bytes: 'UTF-8 byte budget for dynamic tool responses.',
  dynamic_action_target_limit: 'Maximum devices controlled by a single group action.',
  dynamic_parallel_light_actions: 'Run immediate on/off commands across multiple distinct room lights concurrently (up to 4 total, 1 per bridge) on Simple and Standard (v1) schemas. Automatically turned off and disabled on Extended (v2), whose control tool already dispatches its actions array in parallel. Single lights, groups, scenes, scripts, toggles, schedules, and fades always stay serial.',
  dynamic_entity_history_enabled: 'Allow bounded read-only history queries for eligible entities.',
  dynamic_history_max_hours: 'Maximum lookback window for dynamic entity history queries.',
  dynamic_history_max_entities: 'Maximum entities included in a single history query.',
  dynamic_tool_schema: 'Choose tool schema complexity: simple (compact v1 for smaller/faster models), standard (expanded v1 state/history filters), extended (full v2 with protection labels, durable schedules, undo, and built-in parallel control actions), or extended_compact (slim v2 schemas with on-demand get_tool_help for faster initial prompt eval).',
  dynamic_reference_minutes: 'Remember conversational entity references across turns for this many minutes (v2).',
  dynamic_label_explicit_only: 'Home Assistant label ID requiring explicit entity targeting (v2).',
  dynamic_label_protected: 'Home Assistant label ID requiring conversational confirmation before acting (v2).',
  dynamic_label_read_only: 'Home Assistant label ID blocking state changes while allowing reads (v2).',
  dynamic_label_hidden: 'Home Assistant label ID hiding entities from dynamic discovery (v2).',
  dynamic_broad_off_light: 'Include lights when asked to turn everything off (v2).',
  dynamic_broad_off_fan: 'Include fans when asked to turn everything off (v2).',
  dynamic_broad_off_media_player: 'Include media players when asked to turn everything off (v2).',
  dynamic_broad_off_switch: 'Include switches when asked to turn everything off (v2).',
  dynamic_broad_off_input_boolean: 'Include input_boolean toggle helpers when asked to turn everything off (v2).',
  dynamic_broad_off_climate: 'Include climate devices when asked to turn everything off (v2).',
  dynamic_broad_off_remote: 'Include remotes when asked to turn everything off (v2).',
  learned_sentences_enabled: 'Passively observe repeated verified voice actions and recommend Home Assistant custom sentences for one-click approval.',
  learned_sentences_min_observations: 'Minimum consistent verified observations before suggesting a one-click Home Assistant sentence shortcut.',
  learned_sentences_allow_scenes_scripts: 'Allow recommending scene and script shortcuts (displayed with a caution badge before approval).',
  learned_sentences_allow_parameterized: 'Generalize repeated commands that vary only in numbers, temperatures, colors, or durations into parameterized HA sentences.',
  learned_sentences_allow_aliases: 'Recommend native Home Assistant entity aliases when you consistently call an entity by another name.',
  learned_sentences_max_alias_length: 'Maximum character length for recommended entity aliases.',
  learned_sentences_dismiss_snooze_days: 'Number of days a snoozed (dismissed) recommendation stays hidden before reappearing.',
  learned_sentences_observation_retention_days: 'Days to retain passive utterance observations and daily fallback counts.',
  learned_sentences_max_observations: 'Maximum stored unique utterance observations (LRU-evicted above cap).',
  learned_sentences_max_approved_rules: 'Maximum approved learned sentence shortcuts.',
  learned_sentences_max_steps_per_rule: 'Maximum verified device actions permitted in a single-turn shortcut.',
  learned_sentences_min_content_words: 'Minimum non-politeness content words required for a phrase or template skeleton.',
  learned_sentences_min_utterance_chars: 'Minimum normalized characters required for a learned phrase.',
  learned_sentences_max_utterance_chars: 'Maximum characters allowed for a learned phrase.',
  learned_sentences_turn_commit_delay_ms: 'Debounce delay in milliseconds before committing a multi-tool turn observation.',
  learned_sentences_temp_min: 'Lower bound (°C) accepted by parameterized temperature templates.',
  learned_sentences_temp_max: 'Upper bound (°C) accepted by parameterized temperature templates.',
  learned_sentences_advisor_enabled: 'Opt-in local deferred LLM Advisor (LAN-only) to propose aliases, phrasing variants, and tips.',
  learned_sentences_advisor_hour: 'Local hour (0–23) for the daily local Advisor pass. Set to -1 for manual runs only.',
  learned_sentences_advisor_lookback_days: 'Days of recent fallback phrases included in each local Advisor run.',
  learned_sentences_advisor_max_phrases: 'Maximum fallback phrases sent to the local Advisor per run.',
  learned_sentences_advisor_max_tips: 'Maximum read-only naming or STT tips kept per Advisor run.',
  learned_sentences_advisor_wait_seconds: 'Deferred local wait budget for Advisor jobs (runs when the desktop GPU is free).',
  learned_sentences_advisor_wake_at_deadline: 'Allow waking the desktop via Wake-on-LAN if an Advisor deferred job reaches its deadline.',
  queue_polling_interval: 'How often Home Assistant polls the gateway queue endpoint.',
  settings_polling_interval: 'How often Home Assistant polls gateway settings.',
  status_polling_interval: 'How often Home Assistant polls gateway and Ollama reachability status.',
};

function fieldHelp(eid) {
  const key = eid.split(PFX)[1];
  if (HELP[key]) return HELP[key];
  const suffix = key.replace(/^(voice_private|voice|private_interactive|private|instant|balanced|background|eventually)_/, '');
  const inheritsNeg = ['cloud_penalty_percent', 'max_cloud_grace_milliseconds', 'handover_queue_wait_milliseconds', 'local_fallback_milliseconds'].includes(suffix);
  const inheritsZero = ['local_maximum_execution_seconds', 'cloud_timeout_seconds'].includes(suffix);
  const inheritsChoice = suffix === 'dynamic_tool_schema';
  return HELP[suffix] ? HELP[suffix] + (inheritsNeg ? ' Use -1 for the global value.' : inheritsZero ? ' Use 0 for the global value.' : inheritsChoice ? ' Use inherit for the global tool schema.' : '') : '';
}

const SEARCH_CATALOG = (() => {
  const items = [];
  let index = 0;
  for (let gi = 0; gi < ALL_SEARCHABLE_GROUPS.length; gi++) {
    const group = ALL_SEARCHABLE_GROUPS[gi];
    const tab = GROUP_TABS[gi];
    for (const [eid, label] of group.items) {
      const key = settingKey(eid);
      const drawerId = DRAWER_BY_KEY.get(key) || null;
      const advanced = Boolean(drawerId || ADVANCED_PANEL_KEYS.has(key) || ADVANCED_FIELD_RE.test(eid));
      const help = fieldHelp(eid);
      items.push({
        index: index++,
        eid,
        key,
        label,
        displayLabel: label,
        tab,
        section: group.section === TAB_LABELS[tab] ? TAB_LABELS[tab] : `${TAB_LABELS[tab]} · ${group.section}`,
        profileId: null,
        drawerId,
        parentGates: PARENT_GATE_BY_KEY.get(key) || [],
        advanced,
        help,
        _labelLower: label.toLowerCase(),
        _keyLower: key.toLowerCase(),
        _eidLower: eid.toLowerCase(),
        _sectionLower: `${TAB_LABELS[tab]} ${group.section}`.toLowerCase(),
        _helpLower: help.toLowerCase(),
      });
    }
  }
  for (const profile of PROFILES) {
    for (const [isAdvGroup, list] of [[false, profile.fields], [true, profile.advanced]]) {
      for (const [eid, label] of list) {
        const key = settingKey(eid);
        const drawerId = isAdvGroup ? `prof-adv-${profile.id}` : null;
        const advanced = Boolean(isAdvGroup || ADVANCED_FIELD_RE.test(eid));
        const displayLabel = `${profile.label} · ${label}`;
        const section = `Profiles · ${profile.label}`;
        const help = fieldHelp(eid);
        items.push({
          index: index++,
          eid,
          key,
          label,
          displayLabel,
          tab: 'profiles',
          section,
          profileId: profile.id,
          drawerId,
          parentGates: [],
          advanced,
          help,
          _labelLower: displayLabel.toLowerCase(),
          _keyLower: key.toLowerCase(),
          _eidLower: eid.toLowerCase(),
          _sectionLower: section.toLowerCase(),
          _helpLower: help.toLowerCase(),
        });
      }
    }
  }
  return items;
})();

function scoreSearchItem(item, queryLower, tokens) {
  const fields = [item._labelLower, item._keyLower, item._eidLower, item._sectionLower, item._helpLower];
  for (const tok of tokens) {
    if (!fields.some((f) => f.includes(tok))) return 0;
  }
  let score = 0;
  const wordBoundary = (text, q) => {
    const idx = text.indexOf(q);
    if (idx === -1) return -1;
    if (idx === 0 || /[\s·_\-/()]/.test(text[idx - 1])) return 2;
    return 1;
  };
  if (item._labelLower === queryLower || item.label.toLowerCase() === queryLower || item._keyLower === queryLower || item._eidLower === queryLower) {
    score += 1000;
  }
  if (item._labelLower.startsWith(queryLower) || item.label.toLowerCase().startsWith(queryLower)) {
    score += 500;
  } else {
    const lb = wordBoundary(item._labelLower, queryLower);
    if (lb === 2) score += 350;
    else if (lb === 1) score += 250;
  }
  if (item._keyLower.startsWith(queryLower)) score += 220;
  else if (item._keyLower.includes(queryLower)) score += 180;
  if (item._sectionLower.includes(queryLower)) score += 90;
  const hb = wordBoundary(item._helpLower, queryLower);
  if (hb === 2) score += 70;
  else if (hb === 1) score += 50;
  if (item._eidLower.includes(queryLower)) score += 20;

  for (const tok of tokens) {
    const lb = wordBoundary(item._labelLower, tok);
    if (lb === 2) score += 140;
    else if (lb === 1) score += 100;
    else if (item._keyLower.includes(tok)) score += 60;
    else if (item._sectionLower.includes(tok)) score += 35;
    else if (item._helpLower.includes(tok)) score += 15;
    else if (item._eidLower.includes(tok)) score += 10;
  }
  return score;
}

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
    display: block;
    padding: 18px 20px;
    border-radius: var(--ha-card-border-radius, 14px);
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
    box-sizing: border-box;
  }
  .toolbar, .pending { display:flex; align-items:center; flex-wrap:wrap; gap:8px; margin:8px 0; }
  .toolbar label { font-size:.84rem; display:inline-flex; align-items:center; gap:6px; cursor:pointer; }
  .toolbar input[type="checkbox"] { width:16px; height:16px; accent-color:var(--primary-color); }
  .mode-seg {
    display:inline-flex; gap:3px; padding:3px; border-radius:9px;
    background:var(--secondary-background-color);
    border:1px solid color-mix(in srgb, var(--divider-color) 75%, transparent);
  }
  .mode-seg .btn {
    border:none; background:transparent; color:var(--secondary-text-color);
    padding:5px 12px; min-height:30px; border-radius:6px;
  }
  .mode-seg .btn.primary {
    background:var(--primary-color); color:var(--text-primary-color,#fff); font-weight:600;
  }
  .review-pill {
    padding:5px 10px; border-radius:8px; min-height:32px; box-sizing:border-box;
    border:1px solid color-mix(in srgb, var(--divider-color) 80%, transparent);
    background:color-mix(in srgb, var(--secondary-background-color) 45%, transparent);
  }
  .pending { justify-content:space-between; overflow-wrap:anywhere; font-size:.85rem; }
  .snapshots { margin-bottom:14px; font-size:.86rem; overflow-wrap:anywhere; }
  .snapshots .compare { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr)); gap:10px; }
  .snapshots select { display:block; width:100%; margin-top:5px; }
  .table-wrap { overflow-x:auto; -webkit-overflow-scrolling:touch; margin:6px 0; }
  .snapshots table { width:100%; min-width:320px; border-collapse:collapse; }
  .snapshots th, .snapshots td { text-align:start; padding:8px 6px; border-bottom:1px solid var(--divider-color); }
  .snapshots td:last-child { background:var(--secondary-background-color); }
  .review { margin-bottom:12px; }
  .review .btn { margin:4px; }
  .warning { color:var(--error-color,#b43a23); font-size:.85rem; margin-top:6px; }
  .guidance { font-size:.8rem; color:var(--primary-color); }
  .field-info .reset { margin:4px 0 0; padding:2px 0; background:none; border:none; color:var(--primary-color);
    font-size:.78rem; cursor:pointer; text-align:start; }
  .basic .drawer, .basic .advanced { display:none; }
  .top-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px 16px; margin-bottom: 10px; }
  .top-bar h2 { margin: 0; font-size: 1.12rem; font-weight: 600; letter-spacing: -0.01em; }
  .search-wrap { position: relative; flex: 1 1 240px; max-width: 380px; }
  .search-dropdown {
    position: absolute; top: calc(100% + 4px); left: 0; right: 0; z-index: 30;
    max-height: 380px; overflow-y: auto;
    background: var(--ha-card-background, var(--card-background-color, #fff));
    border: 1px solid var(--divider-color); border-radius: 10px;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.22);
    padding: 4px;
  }
  .search-dropdown[hidden] { display: none; }
  .search-divider {
    font-size: 0.72rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--secondary-text-color); padding: 8px 10px 4px;
    border-top: 1px solid var(--divider-color); margin-top: 4px;
  }
  .search-divider:first-child { border-top: none; margin-top: 0; }
  .search-option {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    width: 100%; text-align: start; border: none; background: transparent;
    color: var(--primary-text-color); font: inherit; padding: 8px 10px; border-radius: 8px;
    cursor: pointer; transition: background 0.12s, opacity 0.12s;
  }
  .search-option:hover, .search-option.is-active { background: var(--secondary-background-color); }
  .search-option.is-advanced-locked { opacity: 0.52; color: var(--secondary-text-color); }
  .search-option.is-advanced-locked:hover, .search-option.is-advanced-locked.is-active {
    opacity: 0.85; background: var(--secondary-background-color);
  }
  .search-opt-main { min-width: 0; flex: 1 1 auto; display: flex; flex-direction: column; gap: 2px; }
  .search-opt-label { font-size: 0.85rem; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .search-opt-meta { font-size: 0.74rem; color: var(--secondary-text-color); display: flex; align-items: center; gap: 6px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .search-opt-tag {
    font-size: 0.68rem; font-weight: 600; padding: 1px 6px; border-radius: 999px;
    border: 1px solid var(--divider-color); background: var(--secondary-background-color);
    color: var(--secondary-text-color); flex: 0 0 auto;
  }
  .search-opt-state {
    flex: 0 0 auto; max-width: 120px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    font-size: 0.74rem; font-weight: 600; padding: 2px 8px; border-radius: 999px;
    border: 1px solid var(--divider-color); background: var(--secondary-background-color);
    color: var(--primary-text-color); font-variant-numeric: tabular-nums;
  }
  .search-opt-state.is-on {
    border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 45%, transparent);
    color: var(--primary-color, #29b6f6);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 12%, transparent);
  }
  .search-opt-state.is-muted { color: var(--secondary-text-color); font-weight: 500; }
  .search-empty { padding: 10px 12px; font-size: 0.82rem; color: var(--secondary-text-color); }
  .field.search-highlight {
    position: relative;
    scroll-margin-block: 72px;
  }
  .field.search-highlight::after {
    content: "";
    position: absolute;
    inset: 0;
    outline-offset: 3px;
    pointer-events: none;
    border-radius: 8px;
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 14%, transparent);
    outline: 2px solid var(--primary-color, #03a9f4);
  }
  .field.search-highlight.arrived::after {
    animation: search-fade ${HIGHLIGHT_FADE_MS}ms linear var(--highlight-delay) both;
  }
  @keyframes search-fade { from { opacity: 1; } to { opacity: 0; } }
  input[type="search"], input[type="text"], input[type="number"], select {
    font: inherit; font-size: 0.85rem; color: var(--primary-text-color);
    background: var(--card-background-color, var(--ha-card-background));
    border: 1px solid var(--divider-color); border-radius: 8px; padding: 6px 10px; min-height: 34px;
    box-sizing: border-box; max-width: 100%;
    transition: border-color 0.15s ease;
  }
  input[type="search"] { width: 100%; }
  :focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .tabs {
    display: flex; flex-wrap: nowrap; gap: 4px; padding: 4px;
    background: var(--secondary-background-color); border-radius: 11px; margin-bottom: 14px;
    border: 1px solid color-mix(in srgb, var(--divider-color) 70%, transparent);
    overflow-x: auto; scrollbar-width: none; -webkit-overflow-scrolling: touch;
    scroll-snap-type: x proximity;
  }
  .tabs::-webkit-scrollbar { display: none; }
  .tab {
    flex: 1 0 auto; border: none; background: transparent; color: var(--secondary-text-color);
    font: inherit; font-size: 0.84rem; font-weight: 500; padding: 8px 14px; min-height: 36px; border-radius: 8px;
    cursor: pointer; transition: background 0.15s, color 0.15s; text-align: center; white-space: nowrap;
    scroll-snap-align: center;
  }
  .tab:hover { color: var(--primary-text-color); }
  .tab.active {
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-color); font-weight: 600;
    box-shadow: 0 1px 3px rgba(0,0,0,0.16);
  }
  .grid2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; align-items: start; }
  @media (max-width: 820px) { .grid2 { grid-template-columns: 1fr; } }
  .stack { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
  .fields-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 2px 24px; }
  @media (max-width: 860px) { .fields-grid { grid-template-columns: 1fr; } }
  .compact-switches { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 20px; }
  @media (max-width: 600px) { .compact-switches { grid-template-columns: 1fr; } }
  .panel {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 12px; padding: 15px 16px;
    background: color-mix(in srgb, var(--secondary-background-color) 32%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 6px; min-width: 0;
  }
  .voice-timing { margin-bottom: 14px; overflow-x: auto; -webkit-overflow-scrolling: touch; }
  .voice-timing table { width: 100%; border-collapse: collapse; font-size: 0.84rem; font-variant-numeric: tabular-nums; }
  .voice-timing th, .voice-timing td { padding: 7px 6px; text-align: right; border-bottom: 1px solid color-mix(in srgb, var(--divider-color) 70%, transparent); }
  .voice-timing tr > :first-child { text-align: left; }
  .voice-timing td:not(:first-child) { white-space: nowrap; }
  .panel.dim { opacity: 0.72; }
  .panel-hdr { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 4px; }
  .panel-title { font-size: 0.94rem; font-weight: 600; }
  .muted { color: var(--secondary-text-color); font-size: 0.82rem; margin: 0; line-height: 1.45; }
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
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px 12px;
    padding: 10px 0; border-bottom: 1px solid color-mix(in srgb, var(--divider-color) 55%, transparent);
    min-width: 0; overflow-wrap: anywhere;
  }
  .field:last-child { border-bottom: none; }
  .field-info { flex: 1 1 185px; min-width: 0; }
  .field-lbl { font: inherit; font-size: 0.87rem; font-weight: 500; cursor: pointer; color: inherit;
    border: none; background: none; text-align: start; padding: 0; }
  .field-lbl:hover { color: var(--primary-color); }
  .field-help, .feedback { font-size: 0.78rem; line-height: 1.4; color: var(--secondary-text-color); }
  .field-help { margin-top: 3px; }
  .feedback { flex: 1 1 65%; text-align: end; overflow-wrap: anywhere; }
  .field-footer { display: flex; flex-basis: 100%; align-items: center; gap: 8px; }
  .field-footer:has(.feedback:empty) { position: absolute; }
  .discard { font: inherit; font-size: 0.8rem; color: var(--primary-color); cursor: pointer;
    background: transparent; padding: 4px; border: 0; text-decoration: underline; }
  .feedback[data-phase="saved"] { color: var(--success-color, #248045); }
  .feedback[data-phase="error"], .feedback[data-phase="invalid"] { color: var(--error-color, #c33); }
  .field-ctrl { display: flex; align-items: center; gap: 6px; margin-inline-start: auto; max-width: 100%; min-width: 0; }
  .field-ctrl input { min-width: 0; width: 175px; }
  .field-ctrl input[type="number"] { width: 100px; }
  .unit { font-size: 0.78rem; color: var(--secondary-text-color); min-width: 18px; flex: none; }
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
    font: inherit; font-size: 0.81rem; font-weight: 500; padding: 6px 11px; min-height: 34px; border-radius: 8px;
    border: 1px solid var(--divider-color); background: var(--secondary-background-color);
    color: var(--primary-text-color); cursor: pointer; white-space: nowrap;
    transition: border-color 0.15s ease, background 0.15s ease;
  }
  .btn:hover:not(:disabled) { border-color: var(--primary-color); }
  .btn:disabled { opacity: 0.45; cursor: default; }
  .btn.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  .prof-strip {
    display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px;
  }
  .prof-pill {
    display: inline-flex; align-items: center; gap: 7px; padding: 7px 14px; min-height: 34px; border-radius: 999px;
    border: 1px solid var(--divider-color); background: var(--secondary-background-color);
    color: var(--primary-text-color); font: inherit; font-size: 0.83rem; cursor: pointer; white-space: nowrap; flex: 0 0 auto;
    transition: border-color 0.15s, background 0.15s;
  }
  .prof-pill:hover { border-color: var(--primary-color); }
  .prof-pill.active { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); font-weight: 600; }
  .prof-pill.active .pdot { background: #fff; }
  .kpi-strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 130px), 1fr)); gap: 8px; margin-bottom: 14px; }
  .kpi {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 10px; padding: 8px 11px;
    background: color-mix(in srgb, var(--secondary-background-color) 32%, var(--ha-card-background, var(--card-background-color, #fff)));
    min-width: 0;
  }
  .kpi-k { font-size: 0.7rem; color: var(--secondary-text-color); text-transform: uppercase; letter-spacing: 0.04em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .kpi-v { font-size: 0.96rem; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
  details.drawer {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 12px; padding: 11px 16px; margin-top: 12px;
    background: color-mix(in srgb, var(--secondary-background-color) 28%, transparent);
  }
  details.drawer summary { cursor: pointer; font-size: 0.86rem; font-weight: 600; user-select: none; }
  details.drawer .drawer-body { margin-top: 10px; }
  @media (max-width: 560px) {
    ha-card { padding: 14px; }
    .panel { padding: 12px; }
    .search-wrap { max-width: none; }
    .prof-strip { flex-wrap: nowrap; overflow-x: auto; scrollbar-width: none; -webkit-overflow-scrolling: touch; padding-bottom: 2px; }
    .prof-strip::-webkit-scrollbar { display: none; }
    .kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .field:not(:has(.toggle)) .field-ctrl { width: 100%; }
    .field-ctrl input, .field-ctrl select { flex: 1 1 0; width: auto; min-height: 38px; }
    .btn { min-height: 38px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .search-option, .tab, .toggle, .toggle::after, .btn, .prof-pill, input, select { transition: none; }
  }
`;

class GatewayPipelineCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.config = {};
    this.activeTab = 'routing';
    this.activeProfile = 'voice';
    this.searchQuery = '';
    this.searchOpen = false;
    this.searchActiveIndex = -1;
    this._selection = null;
    this.advanced = false;
    this.review = false;
    this.openDrawers = new Set();
    this.changes = new Map();
    this.lastFingerprint = '';
    this._styleEl = el('style', PIPELINE_STYLE);
    this._cardEl = el('ha-card');
    this._onDocPointerDown = (ev) => {
      if (!this.searchOpen) return;
      const wrap = this.shadowRoot?.querySelector('.search-wrap');
      if (wrap && !ev.composedPath().includes(wrap)) {
        this.searchOpen = false;
        this.searchActiveIndex = -1;
        this._renderSearchDropdown();
      }
    };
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
    const userChanged = prevUser?.id !== value?.user?.id || prevUser?.is_admin !== value?.user?.is_admin;
    if (userChanged) {
      this.changes.clear();
      this.snapshotTask = this.snapshotData = null;
      this.snapshotName = this.snapshotMessage = this.selectedSnapshot = this.compareSnapshot = '';
      this.snapshotsOpen = false;
      this.applying = null;
      this.batchMessage = '';
      this.review = false;
    }
    // A service response may arrive before the corresponding HA state event.
    for (const [key, change] of this.changes) {
      if (change.phase === 'saved' && change.previous !== stVal(value, key)) {
        const current = stVal(value, key);
        const matches = typeof change.value === 'number'
          ? Number(current) === change.value : current === change.value;
        if (!matches) this.changes.delete(key);
        else change.previous = current;
      }
    }
    if (!this.isConnected) return;
    // Never interrupt typing inside a text/number/search input unless the signed-in user changed.
    const activeEl = this.shadowRoot?.activeElement;
    if (!userChanged && activeEl?.tagName === 'INPUT') {
      if (activeEl.type === 'search') {
        if (this.searchOpen) this._renderSearchDropdown();
      } else {
        const row = activeEl.closest('.field');
        if (row) this._syncRow(row, row.dataset.setting);
      }
      this._refreshReview();
      return;
    }
    this.render(userChanged);
  }

  connectedCallback() {
    document.addEventListener('pointerdown', this._onDocPointerDown);
    const target = new URLSearchParams(location.search).get('setting');
    if (target && /^[a-z_]{1,80}$/.test(target)) {
      const exact = SEARCH_CATALOG.find((item) => item.key === target);
      if (exact) {
        this._navigateToSetting(exact, false);
      } else {
        this.searchQuery = target;
        this.searchOpen = true;
      }
    }
    if (this._hass) this.render(true);
  }

  disconnectedCallback() {
    document.removeEventListener('pointerdown', this._onDocPointerDown);
    this._clearSelection();
    this.lastFingerprint = '';
    this._cardEl.replaceChildren();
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
    const ids = new Set([REVISION,
      `binary_sensor.${PFX}inference_auth_required`,
      `sensor.${PFX}loaded_local_models`,
      `sensor.${PFX}desktop_protection_state`,
      `sensor.${PFX}external_gpu_utilization_percent`,
      `sensor.${PFX}managed_ollama_gpu_utilization_percent`,
      `sensor.${PFX}unidentified_gpu_utilization_percent`,
      `sensor.${PFX}protected_gpu_utilization_percent`,
      `sensor.${PFX}gpu_attribution_age_seconds`,
      `sensor.${PFX}pool_vram_free_mib`,
      `sensor.${PFX}pool_ram_free_mib`,
      `sensor.${PFX}gaming_eviction_state`,
      `sensor.${PFX}voice_session_count`,
      `sensor.${PFX}voice_hold_remaining_seconds`,
      `sensor.${PFX}voice_preparation_state`,
      `sensor.${PFX}voice_runs_total`,
      `sensor.${PFX}voice_p50_gateway_ms`,
      `sensor.${PFX}voice_p95_gateway_ms`,
      `binary_sensor.${PFX}audio_voxlock_active`,
      `binary_sensor.${PFX}audio_desktop_stt_ready`,
      `sensor.${PFX}audio_last_endpoint_reason`,
      `sensor.${PFX}audio_last_endpoint_latency_ms`,
      `sensor.${PFX}audio_last_stt_backend`,
      `sensor.${PFX}audio_last_smart_turn_backend`,
      `button.${PFX}audio_download_models`,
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
    const parts = [h.user?.id || '', h.user?.is_admin ? '1' : '0', this.activeTab, this.activeProfile, this.advanced ? '1' : '0'];
    for (const eid of this._allEntityIds()) {
      const o = stObj(h, eid);
      parts.push(o ? `${o.state}|${o.last_updated || ''}` : '-');
    }
    return parts.join(';');
  }

  _enabled(eid) { return this._value(eid) === 'on'; }

  _value(eid) {
    return this.changes.get(eid)?.value ?? stVal(this._hass, eid);
  }

  async _snapshots(operation, params = {}) {
    if (!this._hass.user?.is_admin || this.snapshotTask) return;
    if (operation === 'restore' && (this._pending().length || this.applying ||
        [...this.changes.values()].some(c => c.phase === 'saving'))) return;
    const task = { operation };
    this.snapshotTask = task;
    this.snapshotMessage = { list: 'Loading snapshots…', save: 'Saving snapshot…',
      delete: 'Deleting snapshot…', restore: 'Restoring settings…' }[operation];
    this.render(true);
    try {
      const result = await this._hass.callWS({
        type: 'call_service', domain: DOMAIN, service: 'pipeline_snapshots', return_response: true,
        service_data: { operation, ...params, ...(this.config.config_entry_id ? { config_entry_id: this.config.config_entry_id } : {}) },
      });
      if (this.snapshotTask !== task) return;
      if (!Array.isArray(result?.response?.records)) throw Error('Unexpected snapshot response.');
      this.snapshotData = result.response;
      this.snapshotMessage = { list: '', save: 'Named snapshot saved.', delete: 'Snapshot deleted.',
        restore: 'Settings restored. The previous revision is saved as an automatic snapshot.' }[operation];
      if (operation === 'save') {
        this.snapshotName = '';
        this.selectedSnapshot = this.snapshotData.records[0].id;
        this.compareSnapshot = '';
      }
      if (operation === 'restore') {
        this.changes.clear();
        this.batchMessage = '';
      }
    } catch (error) {
      if (this.snapshotTask !== task) return;
      this.snapshotMessage = error?.message || 'Snapshot request failed. Refresh and try again.';
    }
    this.snapshotTask = null;
    this.render(true);
  }

  _snapshotPanel() {
    const panel = el('section', null, 'panel snapshots');
    const busy = !!this.snapshotTask;
    const header = el('div', null, 'panel-hdr');
    header.append(el('strong', 'Pipeline snapshots'), actionButton('Refresh snapshots', () => this._snapshots('list'), busy));
    panel.append(header, el('p', 'Includes saved pipeline settings and profile model order. Excludes drafts, provider definitions, credentials and history settings. Keeps 20 automatic and 10 named snapshots.', 'muted'));
    const message = el('div', this.snapshotMessage || '');
    message.setAttribute('role', 'status');
    panel.append(message);
    const data = this.snapshotData;
    if (!data) return panel;
    const save = el('div', null, 'toolbar');
    const input = document.createElement('input');
    input.type = 'text';
    input.setAttribute('aria-label', 'Snapshot name');
    input.placeholder = 'Name this configuration';
    input.maxLength = 60;
    input.disabled = busy;
    input.value = this.snapshotName || '';
    const button = actionButton('Save named snapshot', () => this._snapshots('save', { name: input.value.trim() }), busy || !input.value.trim());
    input.addEventListener('input', () => {
      this.snapshotName = input.value;
      button.disabled = !input.value.trim();
    });
    save.append(input, button);
    panel.append(save);
    if (!data.records.length) {
      panel.append(el('p', 'No snapshots yet. Save a name now or edit a pipeline setting to create the first backup.', 'muted'));
      return panel;
    }
    const selected = data.records.find(r => r.id === this.selectedSnapshot) || data.records[0];
    const other = data.records.find(r => r.id === this.compareSnapshot);
    const title = r => r ? `${r.name || 'Automatic'} · r${r.revision}` : `Live · r${data.revision}`;
    const selectors = el('div', null, 'compare');
    const picker = (label, record, field, live) => {
      const wrap = el('label', label);
      const select = document.createElement('select');
      select.disabled = busy;
      if (live) select.append(new Option(title(null), ''));
      for (const r of data.records) {
        select.append(new Option(title(r) + ' · ' + new Date(r.created).toLocaleString(), r.id));
      }
      select.value = record?.id || '';
      select.addEventListener('change', () => {
        this[field] = select.value;
        this.snapshotMessage = '';
        this.render(true);
      });
      wrap.append(select);
      selectors.append(wrap);
    };
    picker('Compare from', other, 'compareSnapshot', true);
    picker('To snapshot', selected, 'selectedSnapshot', false);
    panel.append(selectors);
    const from = other?.data || data.current;
    const to = selected.data;
    const table = el('table');
    const heading = el('tr');
    for (const text of ['Setting', title(other), title(selected)]) heading.append(el('th', text));
    table.append(heading);
    let count = 0;
    for (const section of ['values', 'orders']) {
      const before = from[section], after = to[section];
      for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) {
        const budget = section === 'values' && key.endsWith('_budget_cents');
        const currencyChanged = budget && from.values.currency !== to.values.currency && (before[key] || after[key]);
        if (!currencyChanged && JSON.stringify(before[key]) === JSON.stringify(after[key])) continue;
        count++;
        const row = el('tr');
        const meta = SETTINGS.get(key);
        const fieldUnit = meta && stObj(this._hass, meta.eid)?.attributes?.unit_of_measurement;
        const label = section === 'orders' ? key + ' · Cloud model order' : meta?.label || key;
        row.append(el('th', label));
        for (const doc of [from, to]) {
          const v = doc[section][key];
          const unit = budget ? [doc.values.currency, 'cents'].filter(Boolean).join(' ') : fieldUnit;
          const value = Array.isArray(v) ? v.join(' → ') : displayValue(v);
          row.append(el('td', v === undefined ? (doc === to && !other ? 'Keep live value' : 'Absent') : value ? value + (unit ? ' ' + unit : '') : 'Empty'));
        }
        table.append(row);
      }
    }
    panel.append(el('strong', count ? `${count} difference${count === 1 ? '' : 's'}` : 'No differences'));
    if (count) {
      const tw = el('div', null, 'table-wrap');
      tw.append(table);
      panel.append(tw);
    }
    const actions = el('div', null, 'toolbar');
    const stale = available(stVal(this._hass, REVISION)) && Number(stVal(this._hass, REVISION)) !== data.revision;
    const editing = this._pending().length || this.applying || [...this.changes.values()].some(c => c.phase === 'saving');
    if (other) panel.append(el('p', 'Select Live under Compare from to review a restore.', 'muted'));
    else if (stale) panel.append(el('p', 'Live settings changed. Refresh snapshots to review the latest revision.', 'warning'));
    else if (editing) panel.append(el('p', 'Save or discard pending edits before restoring.', 'muted'));
    if (!other && count) actions.append(actionButton('Restore snapshot', () => {
      if (window.confirm(`Restore ${title(selected)} over live revision ${data.revision}? A backup will be saved first.`)) {
        this._snapshots('restore', { snapshot_id: selected.id, revision: data.revision, confirm: true });
      }
    }, !!(busy || stale || editing)));
    actions.append(actionButton('Delete snapshot', () => {
      if (window.confirm(`Permanently delete ${title(selected)}?`)) this._snapshots('delete', { snapshot_id: selected.id, confirm: true });
    }, busy));
    panel.append(actions);
    return panel;
  }

  _pending() {
    return [...this.changes].filter(([, c]) => c.phase === 'invalid' || c.phase === 'draft'
      || (c.phase === 'error' && c.value !== undefined));
  }

  _isParallelLightsSchemaDisabled() {
    const schema = this._value(`select.${PFX}dynamic_tool_schema`);
    return schema === 'extended' || schema === 'extended_compact';
  }

  _stage(eid, value) {
    if (eid === `switch.${PFX}dynamic_parallel_light_actions` && this._isParallelLightsSchemaDisabled()) return;
    const current = stVal(this._hass, eid);
    const same = eid.startsWith('number.') ? Number(current) === Number(value) : current === value;
    this._setChange(eid, same ? null : { phase: 'draft', value, message: 'Unsaved changes' });
    if (eid === `select.${PFX}dynamic_tool_schema`) {
      const parallelEid = `switch.${PFX}dynamic_parallel_light_actions`;
      if ((value === 'extended' || value === 'extended_compact') && this.changes.has(parallelEid)) {
        this._setChange(parallelEid, null);
      } else {
        const parallelRow = this.shadowRoot?.querySelector(`[data-setting="${parallelEid}"]`);
        if (parallelRow) this._syncRow(parallelRow, parallelEid);
      }
    }
  }

  _reset(items) {
    this.review = true;
    const isSchemaDisabled = (eid) => eid === `switch.${PFX}dynamic_parallel_light_actions` && this._isParallelLightsSchemaDisabled();
    const skipped = items.filter(([eid]) => !isSchemaDisabled(eid) && (!available(stVal(this._hass, eid)) || this.changes.get(eid)?.phase === 'saving'));
    for (const [eid] of items) {
      if (isSchemaDisabled(eid) || !available(stVal(this._hass, eid)) || this.changes.get(eid)?.phase === 'saving') continue;
      const value = defaultFor(settingKey(eid));
      if (value !== undefined) this._stage(eid, displayValue(value));
    }
    this.batchMessage = skipped.length ? `Skipped ${skipped.length} unavailable or busy settings.`
      : this._pending().length ? 'Defaults staged for review.' : 'Already at defaults.';
    this.reviewOpen = true;
    this.render(true);
    this.shadowRoot.querySelector('.review')?.scrollIntoView({ block: 'nearest' });
  }

  _warnings(pending) {
    const errors = [];
    const notes = [];
    const value = key => this._value(SETTINGS.get(key)?.eid);
    const changed = new Set(pending.map(([eid]) => settingKey(eid)));
    const affected = (...keys) => keys.some(key => changed.has(key));
    if (pending.some(([, c]) => c.phase === 'invalid')) errors.push('Correct the highlighted values before applying.');
    if (pending.some(([eid]) => !available(stVal(this._hass, eid)))) errors.push('Some edited settings are unavailable.');
    if (pending.some(([eid, c]) => c.original !== stVal(this._hass, eid))) {
      errors.push('A setting changed in Home Assistant. Discard its draft and review the new value.');
    }
    if (affected('pricing_max_age_hours', 'pricing_refresh_hours') &&
        Number(value('pricing_max_age_hours')) < Number(value('pricing_refresh_hours'))) {
      errors.push('Maximum price age must cover at least one refresh interval.');
    }
    if (affected('voice_adaptive_first_content_enabled', 'voice_first_content_milliseconds', 'voice_adaptive_first_content_max_milliseconds')
        && value('voice_adaptive_first_content_enabled') === 'on'
        && Number(value('voice_first_content_milliseconds')) > Number(value('voice_adaptive_first_content_max_milliseconds'))) {
      errors.push('Voice adaptive maximum must be at least the first-content floor.');
    }
    if (affected('power_lease_seconds', 'power_agent_poll_seconds')
        && Number(value('power_lease_seconds')) < 3 * Number(value('power_agent_poll_seconds')) + 5) {
      errors.push('The power lease needs three agent polling intervals plus five seconds.');
    }
    if (affected('gaming_model_eviction_enabled', 'desktop_protection_enabled', 'exclusive_ollama_model_management')
        && value('gaming_model_eviction_enabled') === 'on'
        && (value('desktop_protection_enabled') === 'off' || value('exclusive_ollama_model_management') === 'off')) {
      errors.push('Gaming eviction needs desktop protection and exclusive Ollama management.');
    }
    if (affected('local_pool_idle_eviction_enabled', 'exclusive_ollama_model_management')
        && value('local_pool_idle_eviction_enabled') === 'on' && value('exclusive_ollama_model_management') === 'off') {
      errors.push('Idle eviction needs exclusive Ollama management.');
    }
    if (affected('local_model', 'cloud_enabled') && value('cloud_enabled') === 'on' && value('local_model') === '') {
      errors.push('Cloud fallback requires a default local model.');
    }
    if (affected('audio_upstream_stt_endpoint')) {
      const ep = value('audio_upstream_stt_endpoint');
      if (ep && !/^tcp:\/\/[^\s/:@]+:\d{1,5}$/.test(ep)) {
        errors.push('Upstream faster-whisper endpoint must be blank or tcp://host:port.');
      }
    }
    for (const { id, label } of PROFILES) {
      const pool = id + '_local_pool', model = id + '_local_model_override', cloud = id + '_allow_cloud';
      if (affected(pool, model) && available(value(pool)) && value(pool) && available(value(model)) && value(model)) {
        errors.push(label + ' can use a model override or a pool. Clear one of them.');
      }
      if (changed.has(cloud) && value(cloud) === 'off') notes.push(label + ' will also lose its cloud model order.');
      if (changed.has(cloud) && value(cloud) === 'on' && value('cloud_enabled') === 'off') notes.push(label + ' stays local while global cloud fallback is off.');
    }
    if (changed.has('dynamic_tool_schema') && (value('dynamic_tool_schema') === 'extended' || value('dynamic_tool_schema') === 'extended_compact') &&
        stVal(this._hass, `switch.${PFX}dynamic_parallel_light_actions`) === 'on') {
      notes.push('Parallel room light actions (v1) will be turned off and disabled on Extended (v2) because Extended already dispatches control actions in parallel.');
    }
    return { errors, notes };
  }

  _refreshReview(refreshSnapshots = false) {
    const host = this.shadowRoot.querySelector('.review');
    if (!host) return;
    const panel = this.shadowRoot.querySelector('.snapshots');
    if (refreshSnapshots && panel && !panel.contains(this.shadowRoot.activeElement)) panel.replaceWith(this._snapshotPanel());
    const pending = this._pending();
    host.replaceChildren();
    const status = el('div', this.batchMessage || '', 'muted');
    status.setAttribute('role', 'status');
    host.append(status);
    if (!pending.length) return;
    const { errors, notes } = this._warnings(pending);
    const details = el('details', null, 'drawer');
    details.open = !!this.reviewOpen;
    details.addEventListener('toggle', () => { if (details.isConnected) this.reviewOpen = details.open; });
    details.append(el('summary', `Review ${pending.length} pending change${pending.length === 1 ? '' : 's'}`));
    for (const [eid, c] of pending) {
      const item = el('div', null, 'pending');
      const name = SETTINGS.get(settingKey(eid)).label;
      const unit = stObj(this._hass, eid)?.attributes?.unit_of_measurement || '';
      const from = stVal(this._hass, eid);
      item.append(el('span', `${name} · ${from || 'empty'} → ${c.value === '' ? 'empty' : c.value} ${unit}${c.phase === 'invalid' ? ' (invalid)' : ''}`));
      item.append(actionButton('Remove', () => { this._setChange(eid, null); this.render(true); }, !!this.applying));
      details.append(item);
    }
    const blocked = this.applying || [...this.changes.values()].some(c => c.phase === 'saving');
    const needsRevision = pending.some(([eid]) => !OPTION_KEYS.has(settingKey(eid)));
    const revision = stVal(this._hass, REVISION);
    if (needsRevision && !/^\d+$/.test(revision)) notes.push('Waiting for the configuration revision. Individual saves remain available.');
    details.append(actionButton(this.applying ? 'Applying…' : 'Apply all', () => this._applyAll(), !!blocked || !!errors.length || (needsRevision && !/^\d+$/.test(revision))),
      actionButton('Discard all', () => {
        for (const [eid] of pending) this.changes.delete(eid);
        this.batchMessage = '';
        this.render(true);
      }, !!blocked));
    host.append(details);
    for (const message of [...errors, ...notes]) host.append(el('div', message, 'warning'));
  }

  async _applyAll() {
    const pending = this._pending();
    if (this.applying || !this._hass.user?.is_admin || this._warnings(pending).errors.length) return;
    const gatewayPending = pending.filter(([eid]) => !OPTION_KEYS.has(settingKey(eid)));
    const optionPending = pending.filter(([eid]) => OPTION_KEYS.has(settingKey(eid)));
    const changes = {};
    for (const [eid, c] of gatewayPending) {
      const domain = eid.split('.')[0];
      changes[settingKey(eid)] = domain === 'number' ? Number(c.value) : domain === 'switch' ? c.value === 'on' : c.value;
    }
    const token = {};
    this.applying = token;
    this.batchMessage = 'Applying changes…';
    this.render(true);
    try {
      if (gatewayPending.length) {
        await this._hass.callWS({
          type: 'call_service', domain: DOMAIN, service: 'apply_pipeline_changes', return_response: true,
          service_data: { changes, revision: Number(stVal(this._hass, REVISION)), confirm: true,
            ...(this.config.config_entry_id ? { config_entry_id: this.config.config_entry_id } : {}) },
        });
        if (this.applying !== token) return;
        for (const [eid, c] of gatewayPending) this._saved(eid, c.value);
      }
      for (const [eid, c] of optionPending) {
        const domain = eid.split('.')[0];
        const service = domain === 'switch' ? (c.value === 'on' ? 'turn_on' : 'turn_off')
          : domain === 'select' ? 'select_option' : 'set_value';
        const data = domain === 'switch' ? { entity_id: eid }
          : domain === 'select' ? { entity_id: eid, option: c.value }
          : { entity_id: eid, value: domain === 'number' ? Number(c.value) : c.value };
        await this._hass.callService(domain, service, data.entity_id ? { ...data, entity_id: registeredId(this._hass, data.entity_id) } : data);
        if (this.applying !== token) return;
        this._saved(eid, c.value);
      }
      this.batchMessage = 'All changes saved.';
      this.reviewOpen = false;
    } catch (e) {
      if (this.applying !== token) return;
      this.batchMessage = 'Could not apply changes. ' + (e?.message || 'Check the settings and retry.');
    }
    this.applying = null;
    this.render(true);
  }

  _guidance(eid) {
    const key = settingKey(eid);
    const value = this._value(eid);
    const suffix = key.match(/^(voice_private|voice|instant|balanced)_(cloud_penalty_percent|max_cloud_grace_milliseconds|handover_queue_wait_milliseconds|local_fallback_milliseconds)$/);
    let source;
    if (suffix && Number(value) === -1) {
      source = suffix[1].startsWith('voice') && suffix[2] === 'local_fallback_milliseconds'
        ? 'voice_first_content_milliseconds' : suffix[2];
    }
    const zeroSuffix = key.match(/^(voice_private|voice|private_interactive|private|instant|balanced|background|eventually)_(local_maximum_execution_seconds|cloud_timeout_seconds)$/);
    if (zeroSuffix && Number(value) === 0) {
      source = zeroSuffix[2];
    }
    if (key.startsWith('eventually_') && !zeroSuffix && (Number(value) === 0 || value === 'inherit')) {
      source = { eventually_passive_seconds: 'deferred_default_wait_seconds', eventually_grace_seconds: 'deferred_deadline_grace_seconds',
        eventually_completion_seconds: 'deferred_execution_timeout_seconds', eventually_wake: 'deferred_wake_at_deadline' }[key];
    }
    if (source) {
      const parent = SETTINGS.get(source);
      const inherited = this._value(parent.eid);
      const unit = stObj(this._hass, parent.eid)?.attributes?.unit_of_measurement || '';
      return `Inherits ${parent.label} · ${available(inherited) ? inherited + ' ' + unit : 'unavailable'}`;
    }
    if (key.endsWith('_local_model_override') && value === '') {
      const pool = this._value(SETTINGS.get(key.replace('_local_model_override', '_local_pool')).eid);
      if (available(pool) && pool) return 'Using the profile pool · ' + pool;
      const model = this._value(SETTINGS.get('local_model').eid);
      if (available(pool) && available(model) && model) return 'Using the default model · ' + model;
    }
    if (key.endsWith('_allow_cloud') && value === 'on' && this._value(SETTINGS.get('cloud_enabled').eid) === 'off') {
      return 'Global cloud fallback is off. This profile stays local.';
    }
    if (key === 'dynamic_parallel_light_actions') {
      if (this._isParallelLightsSchemaDisabled()) {
        return 'Disabled on Extended (v2) schema — Extended control already dispatches its actions array in parallel (up to 4). Switch to Simple or Standard (v1) to use this per-bridge light pilot.';
      }
      if (value === 'on') {
        return 'Active on Simple/Standard (v1) · up to 4 concurrent writes, 1 per bridge, immediate on/off lights only.';
      }
      return 'Applies only to Simple and Standard (v1) schemas (off = serial room light execution).';
    }
    if (key === 'satellite_arbitration_presence_entity' && value === '') {
      const dynPres = this._value(`text.${PFX}dynamic_presence_entity`);
      if (available(dynPres) && dynPres) return 'Using Dynamic Home Control presence sensor · ' + dynPres;
    }
    return '';
  }

  _setChange(key, change) {
    if (change) {
      const previous = this.changes.get(key);
      change.original = previous && previous.phase !== 'saved' ? previous.original : stVal(this._hass, key);
      if (['draft', 'invalid', 'saving'].includes(change.phase)) this.batchMessage = '';
    }
    if (change) this.changes.set(key, change);
    else this.changes.delete(key);
    const row = this.shadowRoot.querySelector(`[data-setting="${key}"]`);
    if (row) this._syncRow(row, key);
    this._refreshReview(true);
    for (const note of this.shadowRoot.querySelectorAll('.guidance')) {
      note.textContent = this._guidance(note.closest('.field').dataset.setting);
    }
  }

  _syncRow(row, key) {
    const change = this.changes.get(key);
    const busy = change?.phase === 'saving';
    const action = key === 'revalidate_metadata';
    const state = stVal(this._hass, key);
    const schemaDisabled = key === `switch.${PFX}dynamic_parallel_light_actions` && this._isParallelLightsSchemaDisabled();
    const unavailable = !action && !schemaDisabled && !available(state);
    const disabled = this.snapshotTask?.operation === 'restore' || !!this.applying || busy || unavailable || schemaDisabled || !this._hass.user?.is_admin;
    const status = row.querySelector('.feedback');
    status.dataset.phase = change?.phase || '';
    status.textContent = schemaDisabled ? 'Disabled on Extended (v2)' : unavailable ? 'Unavailable' : change?.message || '';
    const input = row.querySelector('input');
    const save = row.querySelector('.btn');
    const reset = row.querySelector('.reset');
    if (reset) {
      const current = this._value(key);
      const standard = displayValue(defaultFor(settingKey(key)));
      reset.hidden = disabled || !available(state) || current === standard;
    }
    for (const control of row.querySelectorAll('.field-ctrl > button, input, select')) {
      control.disabled = disabled;
    }
    if (input) {
      if (!change && input !== this.shadowRoot.activeElement) {
        input.value = unavailable || state === 'unknown' ? '' : state;
      }
      row.querySelector('.discard').hidden = disabled || !['draft', 'invalid', 'error'].includes(change?.phase);
      input.setAttribute('aria-invalid', String(change?.phase === 'invalid'));
      save.disabled = disabled || !['draft', 'error'].includes(change?.phase);
      save.textContent = busy ? 'Saving…' : this.review ? 'Review' : 'Save';
    }
    if (action) save.disabled = disabled;
    const select = row.querySelector('select');
    if (select) select.value = change?.value ?? state;
    const toggle = row.querySelector('.toggle');
    if (toggle) toggle.setAttribute('aria-checked', schemaDisabled ? 'false' : String((change?.value ?? state) === 'on'));
  }

  async _call(domain, service, data) {
    const key = data.entity_id || service;
    if (this.applying || !this._hass.user?.is_admin || this.changes.get(key)?.phase === 'saving') return;
    if (key === `switch.${PFX}dynamic_parallel_light_actions` && this._isParallelLightsSchemaDisabled()) return;
    if (data.entity_id && !available(stVal(this._hass, key))) return;
    const action = !data.entity_id;
    const value = domain === 'switch' ? (service === 'turn_on' ? 'on' : 'off') : data.value ?? data.option;
    if (!action && this.review) {
      this._stage(key, value);
      this.render(true);
      return;
    }
    if (key.endsWith('_allow_cloud') && value === 'off' &&
        !window.confirm('Disabling cloud also clears this profile’s cloud model order. Continue?')) return;
    const pending = { phase: 'saving', value, message: action ? 'Revalidating…' : 'Saving…' };
    this._setChange(key, pending);
    try {
      await this._hass.callService(domain, service, data.entity_id ? { ...data, entity_id: registeredId(this._hass, data.entity_id) } : data);
    } catch (e) {
      if (this.changes.get(key) !== pending) return;
      this._setChange(key, {
        phase: 'error', value: data.value,
        message: `${action ? 'Revalidation' : 'Save'} failed. ${e?.message || 'Try again when the gateway is idle.'}`,
      });
      return;
    }
    if (this.changes.get(key) !== pending) return;
    this._saved(key, value);
  }

  _saved(key, value) {
    const action = key === 'revalidate_metadata';
    const saved = {
      phase: 'saved', previous: stVal(this._hass, key), value,
      message: action ? 'Metadata revalidated.' : 'Saved',
    };
    this._setChange(key, saved);
    setTimeout(() => {
      if (this.changes.get(key) === saved) this._setChange(key, null);
    }, 4000);
  }

  _edit(input, eid) {
    const number = input.type === 'number';
    const value = number ? input.value : input.value.trim();
    if (!input.validity.valid) {
      this._setChange(eid, { phase: 'invalid', value, message: input.validationMessage });
      return;
    }
    const key = settingKey(eid);
    if (key.startsWith('dynamic_label_') && !/^[a-z0-9]+(?:_[a-z0-9]+)*$/.test(value)) {
      this._setChange(eid, { phase: 'invalid', value, message: 'Use lowercase letters, numbers, and underscores.' });
      return;
    }
    if ((key === 'dynamic_presence_entity' || key === 'satellite_arbitration_presence_entity' ||
         (key.startsWith('electricity_') && key.endsWith('_entity'))) &&
        value && !/^[a-z0-9_]+\.[a-z0-9_]+$/.test(value)) {
      this._setChange(eid, { phase: 'invalid', value, message: 'Enter an entity ID (domain.name) or leave blank.' });
      return;
    }
    this._stage(eid, value);
  }

  _installedModels() {
    const o = stObj(this._hass, `sensor.${PFX}loaded_local_models`);
    const loaded = (o?.attributes?.loaded_models || []).map((m) => m.id).filter(Boolean);
    const unloaded = (o?.attributes?.unloaded_models || []).filter(Boolean);
    return [...new Set([...loaded, ...unloaded])];
  }

  _electricityEntities() {
    const states = this._hass?.states || {};
    const out = [];
    for (const [eid, st] of Object.entries(states)) {
      if (!eid.startsWith('input_number.') && !eid.startsWith('sensor.') && !eid.startsWith('number.')) continue;
      if (eid.includes(PFX)) continue;
      const dc = String(st?.attributes?.device_class || '').toLowerCase();
      const unit = String(st?.attributes?.unit_of_measurement || '').toLowerCase();
      const val = Number(st?.state);
      if (dc === 'power' || dc === 'energy' || dc === 'monetary' ||
          unit.includes('wh') || unit === 'w' || unit === 'kw' ||
          unit.includes('eur') || unit.includes('usd') || unit.includes('€') || unit.includes('$') ||
          eid.startsWith('input_number.') || Number.isFinite(val)) {
        out.push(eid);
      }
    }
    return out.sort();
  }

  _renderField(eid, customLabel, kindHint = null) {
    const hass = this._hass;
    const obj = stObj(hass, eid);
    const domain = eid.split('.')[0];
    const label = niceLabel(hass, eid, customLabel);
    const row = el('div', null, 'field');

    row.dataset.setting = eid;
    const info = el('div', null, 'field-info');
    const lbl = el('button', label, 'field-lbl');
    lbl.type = 'button';
    lbl.title = eid;
    lbl.addEventListener('click', () => fireMoreInfo(this, eid));
    const help = el('div', fieldHelp(eid), 'field-help');
    help.id = `help-${eid}`;
    info.append(lbl, help, el('div', this._guidance(eid), 'guidance'));
    const standard = defaultFor(settingKey(eid));
    if (obj && hass.user?.is_admin && standard !== undefined) {
      const reset = actionButton('Reset to ' + (displayValue(standard) || 'empty'), () => this._reset([[eid]]));
      reset.className = 'reset';
      reset.setAttribute('aria-label', 'Reset ' + label + ' to default');
      info.append(reset);
    }
    if (ADVANCED_FIELD_RE.test(eid)) {
      row.classList.add('advanced');
    }
    const ctrl = el('div', null, 'field-ctrl');
    const footer = el('div', null, 'field-footer');
    const status = el('div', '', 'feedback');
    status.setAttribute('role', 'status');
    footer.append(status);
    row.append(info, ctrl, footer);
    if (!obj) {
      status.textContent = 'Unavailable';
      return row;
    }

    if (domain === 'switch') {
      const btn = el('button', null, 'toggle');
      btn.type = 'button';
      btn.setAttribute('role', 'switch');
      btn.setAttribute('aria-label', label);
      btn.addEventListener('click', () => this._call('switch', btn.getAttribute('aria-checked') === 'true' ? 'turn_off' : 'turn_on', { entity_id: eid }));
      ctrl.append(btn);
    } else if (domain === 'select') {
      const sel = document.createElement('select');
      sel.setAttribute('aria-label', label);
      const options = Array.isArray(obj.attributes?.options) ? obj.attributes.options : [];
      for (const opt of options) {
        const o = el('option', opt);
        o.value = opt;
        sel.append(o);
      }
      sel.addEventListener('change', () => this._call('select', 'select_option', { entity_id: eid, option: sel.value }));
      ctrl.append(sel);
    } else if (domain === 'number' || domain === 'text') {
      const inp = document.createElement('input');
      inp.type = domain;
      inp.setAttribute('aria-label', label);
      const attrs = obj.attributes || {};
      if (domain === 'number') {
        inp.required = true;
        for (const attr of ['min', 'max', 'step']) {
          if (attrs[attr] != null) inp[attr] = attrs[attr];
        }
        if (attrs.min != null && attrs.max != null) {
          help.append(` Range: ${attrs.min}–${attrs.max}${attrs.unit_of_measurement ? ' ' + attrs.unit_of_measurement : ''}.`);
        }
      } else {
        inp.maxLength = attrs.max ?? 255;
        if (attrs.min > 0) {
          inp.minLength = attrs.min;
          inp.required = true;
        }
        if (kindHint === 'model') inp.setAttribute('list', 'lfag-installed-models');
        if (kindHint === 'electricity-entity') {
          inp.setAttribute('list', 'lfag-electricity-entities');
          inp.placeholder = 'Optional entity ID (blank = off)';
        }
      }
      inp.value = this.changes.get(eid)?.value ?? (['unknown', 'unavailable'].includes(obj.state) ? '' : obj.state);
      inp.addEventListener('input', () => this._edit(inp, eid));
      const commit = () => {
        if (inp.disabled) return;
        if (this.review) {
          const details = this.shadowRoot.querySelector('.review details');
          if (details) {
            this.reviewOpen = details.open = true;
            details.querySelector('summary').focus();
            details.scrollIntoView({ block: 'nearest' });
          }
          return;
        }
        this._edit(inp, eid);
        const change = this.changes.get(eid);
        if (change?.phase !== 'draft') return;
        const value = domain === 'number' ? Number(change.value) : change.value;
        inp.value = value;
        this._call(domain, 'set_value', { entity_id: eid, value });
      };
      const discard = el('button', 'Discard', 'discard');
      discard.type = 'button';
      discard.setAttribute('aria-label', `Discard changes to ${label}`);
      discard.addEventListener('click', () => {
        const state = stVal(this._hass, eid);
        inp.value = state === 'unknown' ? '' : state;
        this._setChange(eid, null);
        inp.focus();
      });
      footer.append(discard);
      inp.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape' && !discard.hidden && !ev.isComposing) {
          ev.preventDefault();
          discard.click();
        }
        if (ev.key === 'Enter' && !ev.isComposing) {
          ev.preventDefault();
          commit();
        }
      });
      const saveBtn = el('button', 'Save', 'btn');
      saveBtn.type = 'button';
      saveBtn.setAttribute('aria-label', `${this.review ? 'Review' : 'Save'} ${label}`);
      saveBtn.addEventListener('click', commit);
      ctrl.append(inp);
      if (attrs.unit_of_measurement) ctrl.append(el('span', attrs.unit_of_measurement, 'unit'));
      ctrl.append(saveBtn);
    } else {
      ctrl.append(el('span', obj.state, 'pill'));
    }

    ctrl.firstElementChild.setAttribute('aria-describedby', help.id);
    this._syncRow(row, eid);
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

  _renderRoutingTab(hass) {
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
    const action = el('div');
    action.dataset.setting = 'revalidate_metadata';
    const status = el('div', '', 'feedback');
    status.setAttribute('role', 'status');
    revBtn.addEventListener('click', () => this._call(DOMAIN, 'revalidate_metadata', {}));
    action.append(revBtn, status);
    this._syncRow(action, action.dataset.setting);
    core.append(action);
    const local = el('div');
    local.style.minWidth = '0';
    local.append(core);
    grid.append(local);

    const cloudOn = this._enabled(`switch.${PFX}cloud_enabled`);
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
      if (this._enabled(`switch.${PFX}speculative_handover_enabled`)) {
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
    grid.style.alignItems = 'start';
    grid.append(cloud);
    wrap.append(grid);

    const prePanel = el('div', null, 'panel advanced');
    prePanel.style.marginTop = '14px';
    prePanel.append(
      el('div', 'Queue Preemption for Instant / Voice', 'panel-title'),
      this._renderField(`switch.${PFX}preempt_deferred_for_instant`, 'Preempt deferred jobs for instant'),
      this._renderField(`switch.${PFX}preempt_buffered_for_instant`, 'Preempt buffered requests for instant'),
    );
    local.append(prePanel);

    wrap.append(this._renderDrawer('expert-routing', 'Expert scheduler, wake, warmup & handover timings', ALL_SEARCHABLE_GROUPS[1].items, true));
    return wrap;
  }

  _renderProfilesTab(hass) {
    const wrap = el('div');
    const strip = el('div', null, 'prof-strip');
    for (const p of PROFILES) {
      const btn = el('button', null, `prof-pill${this.activeProfile === p.id ? ' active' : ''}`);
      btn.type = 'button';
      const cloudOk = !p.privateOnly && this._enabled(`switch.${PFX}${p.id}_allow_cloud`);
      btn.append(el('span', null, `pdot ${cloudOk ? 'cloud' : 'priv'}`), el('span', p.label));
      btn.addEventListener('click', () => {
        this._clearSelection();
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
      : el('span', this._enabled(`switch.${PFX}${prof.id}_allow_cloud`) ? 'Cloud Eligible' : 'Local Only', `pill ${this._enabled(`switch.${PFX}${prof.id}_allow_cloud`) ? 'cloud' : 'priv'}`);
    ph.append(el('span', `${prof.label} profile`, 'panel-title'), badge);
    panel.append(ph, el('p', prof.desc, 'muted'));

    const fg = el('div', null, 'fields-grid');
    for (const f of prof.fields) fg.append(this._renderField(f[0], f[1], f[2]));
    panel.append(fg);
    if (prof.advanced.length) {
      panel.append(this._renderDrawer(`prof-adv-${prof.id}`, 'Per-profile handover overrides (-1 inherits global)', prof.advanced, true));
    }
    if (hass.user?.is_admin) {
      const items = [...prof.fields, ...prof.advanced];
      panel.append(actionButton('Reset ' + prof.label + ' profile to defaults', () => this._reset(items),
        this.snapshotTask?.operation === 'restore' || !!this.applying || !items.some(([eid]) => available(stVal(hass, eid)))));
    }
    wrap.append(panel);
    return wrap;
  }

  _voiceTiming(hass) {
    const panel = el('div', null, 'panel voice-timing');
    panel.append(el('div', 'Voice timing', 'panel-title'),
      this._renderField(`switch.${PFX}voice_extended_run_events`, 'Extended run events'));
    const stats = stObj(hass, `sensor.${PFX}voice_runs_total`)?.attributes?.percentiles;
    const intervals = [
      ['Listening to processing', 'listeningToProcessingMs'],
      ['Listening to detected end', 'listeningToSpeechEndMs'],
      ['Last voiced frame to detected end', 'endOfUtteranceDetectionMs'],
      ['Detected end to final transcript', 'speechEndToSttFinalMs'],
      ['Processing to responding', 'processingToRespondingMs'],
      ['Detected end to responding', 'speechEndToRespondingMs'],
      ['Last voiced frame to verified device change', 'lastSpeechToDeviceActionMs'],
      ['Last voiced frame to first audio', 'lastSpeechToFirstAudioMs'],
      ['Last voiced frame to playback start', 'lastSpeechToPlaybackStartMs'],
      ['Detected end to first audio', 'endToEndSpeechEndToAudioMs'],
      ['Listening to responding', 'listeningToRespondingMs'],
    ];
    if (!intervals.some(([, key]) => stats?.[key]?.count > 0)) {
      panel.append(el('p', 'Select your voice satellites and enable extended run events to measure new turns. Both the gateway and the integration need to support voice timing.', 'muted'));
      return panel;
    }
    const table = el('table');
    const header = el('tr');
    for (const label of ['Interval', 'Median', 'p95', 'Runs']) header.append(el('th', label));
    table.append(header);
    const ms = v => Number.isFinite(v) ? Math.round(v) + ' ms' : '—';
    for (const [label, key] of intervals) {
      const sample = stats[key];
      const row = el('tr');
      row.append(el('td', label), el('td', ms(sample?.p50)), el('td', ms(sample?.p95)), el('td', sample?.count ?? 0));
      table.append(row);
    }
    panel.append(table, el('p', 'Each interval uses only runs with both timestamps. Listening includes your speech. Assist can report speech end and the transcript together even when transcription takes time. Responding can precede playback. Intervals overlap. See Technical history for individual turns.', 'muted'));
    return panel;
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
      ['VoxLock on Windows CPU', `binary_sensor.${PFX}audio_voxlock_active`],
      ['Desktop Whisper', `binary_sensor.${PFX}audio_desktop_stt_ready`],
      ['Last STT backend', `sensor.${PFX}audio_last_stt_backend`],
      ['Last Smart Turn', `sensor.${PFX}audio_last_smart_turn_backend`],
      ['Last endpoint', `sensor.${PFX}audio_last_endpoint_reason`],
      ['Endpoint latency', `sensor.${PFX}audio_last_endpoint_latency_ms`],
    ]) {
      const box = el('div', null, 'kpi');
      box.append(el('div', k, 'kpi-k'), el('div', fmtKpi(stObj(hass, eid)), 'kpi-v'));
      kpis.append(box);
    }
    wrap.append(kpis, this._voiceTiming(hass));

    const grid = el('div', null, 'grid2');
    const p1 = el('div', null, 'panel');
    const routingMode = this._value(`select.${PFX}voice_routing_mode`) || 'speculative';
    p1.append(
      el('div', 'Voice Streaming & Turn Behavior', 'panel-title'),
      this._renderField(`select.${PFX}voice_routing_mode`, 'Voice routing mode'),
      this._renderField(`select.${PFX}voice_delivery_mode`, 'Voice delivery mode'),
      this._renderField(`switch.${PFX}voice_local_acknowledgements`, 'Local voice acknowledgements'),
      this._renderField(`number.${PFX}voice_response_target_words`, 'Target words (0 off)'),
      this._renderField(`number.${PFX}voice_conversation_hold_seconds`, 'Conversation hold'),
      this._renderField(`number.${PFX}voice_duplicate_utterance_window_milliseconds`, 'Duplicate utterance suppression'),
    );
    if (routingMode !== 'local_when_ready') {
      p1.append(
        this._renderField(`number.${PFX}voice_first_content_milliseconds`, 'First-content floor'),
        this._renderField(`switch.${PFX}voice_adaptive_first_content_enabled`, 'Adaptive first-content budget'),
      );
      if (this._enabled(`switch.${PFX}voice_adaptive_first_content_enabled`)) {
        p1.append(this._renderField(`number.${PFX}voice_adaptive_first_content_max_milliseconds`, 'Adaptive first-content max'));
      }
      const extScope = this._value(`select.${PFX}voice_progress_extension_scope`) || 'local_affinity';
      p1.append(this._renderField(`select.${PFX}voice_progress_extension_scope`, 'Active-progress extension scope'));
      if (extScope !== 'off') {
        p1.append(this._renderField(`number.${PFX}voice_active_progress_max_milliseconds`, 'Active-progress ceiling'));
      }
    } else {
      p1.append(el('p', 'Local-when-ready mode keeps warm voice turns on local Ollama without racing cloud; cloud runs only if local is cold, desktop-protected, or errors.', 'muted'));
    }
    grid.append(p1);

    const rightCol = el('div', null, 'stack');
    const prepMode = this._value(`select.${PFX}voice_preparation_mode`) || 'off';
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
    const cuePanel = el('div', null, 'panel');
    cuePanel.append(
      el('div', 'Voice Progress Cue', 'panel-title'),
      this._renderField(`select.${PFX}voice_progress_cue_sound`, 'Sound'),
      this._renderField(`number.${PFX}voice_progress_cue_threshold`, 'Delay'),
    );
    rightCol.append(p2, cuePanel);
    grid.append(rightCol);
    wrap.append(grid);

    wrap.append(this._renderDrawer('voice-gpu', 'Whisper GPU arbitration & speculative prefill', VOICE_GPU_FIELDS, true));

    wrap.append(this._renderDrawer('voice-limits', 'Voice session caps & telemetry retention', [
      [`number.${PFX}voice_session_max_seconds`, 'Voice session max duration'],
      [`number.${PFX}voice_telemetry_retention_days`, 'Voice telemetry retention'],
      [`number.${PFX}voice_telemetry_max_rows`, 'Voice telemetry max rows'],
    ]));

    wrap.append(this._renderDrawer('performance-settings', 'Performance history & recommendations', PERFORMANCE_FIELDS, true));

    const audioOn = this._enabled(`switch.${PFX}audio_pipeline_enabled`);
    const audioPanel = el('div', null, `panel${audioOn ? '' : ' dim'}`);
    audioPanel.style.marginTop = '14px';
    const ah = el('div', null, 'panel-hdr');
    const tseWarm = isOn(hass, `binary_sensor.${PFX}audio_voxlock_active`);
    const desktopSttReady = isOn(hass, `binary_sensor.${PFX}audio_desktop_stt_ready`);
    const pillRow = el('div', null, 'toolbar');
    pillRow.append(
      el('span', !audioOn ? 'Bypassed' : tseWarm ? 'VoxLock CPU ready' : 'Proxmox CPU active', `pill ${!audioOn ? '' : tseWarm ? 'cloud' : 'priv'}`),
      el('span', desktopSttReady ? 'Desktop Whisper ready' : 'Whisper N100 only', `pill ${desktopSttReady ? 'cloud' : ''}`),
    );
    ah.append(
      el('span', 'Smart Audio Endpointing & Speaker Isolation (4-Stage STT)', 'panel-title'),
      pillRow,
    );
    audioPanel.append(
      ah,
      el('p', 'Select stt.local_first_ai_gateway_smart_stt in your Assist Pipeline and set Voice PE Finished speaking detection to relaxed. While the desktop is awake, VoxLock and Smart Turn can run on the Windows CPU. Desktop Whisper can use the GPU or CPU in parallel with upstream transcription. The gateway skips desktop audio processing when the PC is asleep.', 'muted'),
      this._renderField(`switch.${PFX}audio_pipeline_enabled`, 'Smart audio endpointing pipeline'),
    );
    if (audioOn) {
      const audioGrid = el('div', null, 'fields-grid');
      audioGrid.append(
        this._renderField(`switch.${PFX}audio_silero_vad_enabled`, 'Stage 1 · Silero VAD'),
        this._renderField(`switch.${PFX}audio_smart_turn_enabled`, 'Stage 2 · Smart Turn EOU'),
        this._renderField(`switch.${PFX}audio_smart_turn_desktop_enabled`, 'Stage 2 · Desktop Smart Turn offload'),
        this._renderField(`switch.${PFX}audio_speaker_gate_enabled`, 'Stage 3 · Speaker-gated VAD'),
        this._renderField(`switch.${PFX}audio_voxlock_enabled`, 'Stage 4 · VoxLock TSE (Windows CPU)'),
        this._renderField(`switch.${PFX}audio_desktop_stt_enabled`, 'Desktop Whisper STT (desktop preferred)'),
        this._renderField(`switch.${PFX}audio_desktop_stt_gpu_enabled`, 'Desktop Whisper GPU acceleration'),
        this._renderField(`select.${PFX}audio_desktop_stt_model`, 'Desktop STT model (Whisper / Parakeet / Canary)'),
        this._renderField(`select.${PFX}audio_local_stt_engine`, 'Gateway local STT engine (N100)'),
        this._renderField(`number.${PFX}audio_local_parakeet_threads`, 'Gateway Parakeet CPU cores (0 = all)'),
        this._renderField(`switch.${PFX}audio_cloud_stt_when_asleep`, 'Home Assistant Link STT when PC asleep'),
        this._renderField(`select.${PFX}audio_speaker_anchor_mode`, 'Speaker voiceprint anchor mode'),
        this._renderField(`text.${PFX}audio_upstream_stt_endpoint`, 'Upstream faster-whisper endpoint'),
      );
      audioPanel.append(audioGrid);
      audioPanel.append(this._renderDrawer('audio-tuning', 'Audio thresholds, timeouts, rolling tail & VRAM reserve', [
        [`number.${PFX}audio_max_listen_seconds`, 'Max listen duration'],
        [`number.${PFX}audio_silero_threshold_percent`, 'Silero speech threshold'],
        [`number.${PFX}audio_silero_min_silence_ms`, 'Silero min silence pause'],
      [`number.${PFX}audio_silero_min_speech_ms`, 'Silero min speech duration'],
      [`number.${PFX}audio_silero_min_speech_rms_dbfs`, 'Silero min speech loudness'],
        [`number.${PFX}audio_smart_turn_threshold_percent`, 'Smart Turn completion threshold'],
        [`number.${PFX}audio_smart_turn_max_wait_ms`, 'Smart Turn max continuation wait'],
      [`number.${PFX}audio_smart_turn_trailing_silence_ms`, 'Smart Turn initial trailing silence'],
      [`number.${PFX}audio_smart_turn_recheck_interval_ms`, 'Smart Turn hold re-check interval'],
        [`number.${PFX}audio_smart_turn_timeout_ms`, 'Smart Turn inference timeout'],
        [`number.${PFX}audio_smart_turn_cold_boost_ms`, 'Smart Turn cold-start timeout boost'],
        [`number.${PFX}audio_smart_turn_cold_boost_turns`, 'Smart Turn cold-start boost turns'],
        [`number.${PFX}audio_speaker_gate_threshold_percent`, 'Speaker similarity floor'],
        [`number.${PFX}audio_speaker_gate_anchor_ms`, 'Speaker onset anchor window'],
        [`number.${PFX}audio_speaker_gate_mismatch_ms`, 'Speaker mismatch cutoff & tail'],
        [`number.${PFX}audio_speaker_gate_timeout_ms`, 'Speaker gate inference timeout'],
        [`number.${PFX}audio_voxlock_chunk_ms`, 'VoxLock batch duration'],
        [`switch.${PFX}audio_early_stt_enabled`, 'Early desktop Whisper'],
        [`switch.${PFX}audio_early_stt_reuse`, 'Reuse early Whisper results'],
        [`number.${PFX}audio_voxlock_timeout_ms`, 'VoxLock per-chunk timeout'],
        [`number.${PFX}audio_legacy_sidecar_min_free_vram_mib`, 'Legacy sidecar minimum free VRAM'],
        [`number.${PFX}audio_desktop_stt_grace_ms`, 'Desktop Whisper grace period'],
        [`number.${PFX}audio_desktop_stt_timeout_ms`, 'Desktop Whisper timeout'],
        [`number.${PFX}audio_desktop_stt_min_free_vram_mib`, 'Desktop Whisper min free VRAM'],
        [`number.${PFX}audio_upstream_stt_timeout_seconds`, 'Upstream STT timeout'],
      ], true));
    }
    const clipOn = this._enabled(`switch.${PFX}audio_clip_retention_enabled`);
    const clipWrap = el('div', null, 'fields-grid');
    clipWrap.style.marginTop = '10px';
    clipWrap.append(this._renderField(`switch.${PFX}audio_clip_retention_enabled`, 'Retain voice audio clips (FLAC)'));
    if (clipOn) {
      clipWrap.append(
        this._renderField(`number.${PFX}audio_clip_retention_days`, 'Audio clip retention period'),
        this._renderField(`number.${PFX}audio_clip_max_count`, 'Max retained audio clips'),
        this._renderField(`number.${PFX}audio_clip_max_seconds`, 'Max audio clip duration'),
        ...CLIP_QUEUE_FIELDS.map(([eid, label]) => this._renderField(eid, label)),
      );
    }
    audioPanel.append(clipWrap);
    if (hass.user?.is_admin && stObj(hass, `button.${PFX}audio_download_models`)) {
      const dlRow = el('div', null, 'toolbar');
      dlRow.style.marginTop = '10px';
      dlRow.append(actionButton('Download / verify ONNX audio models', () => {
        this._hass.callService('button', 'press', { entity_id: `button.${PFX}audio_download_models` });
      }, !!this.applying));
      audioPanel.append(dlRow);
    }
    wrap.append(audioPanel);

    const arbMode = this._value(`select.${PFX}satellite_arbitration_mode`) || 'off';
    const arbTiming = this._value(`select.${PFX}satellite_arbitration_timing`) || 'mid_speech';
    const arbPanel = el('div', null, `panel${arbMode === 'off' ? ' dim' : ''}`);
    arbPanel.style.marginTop = '14px';
    const arbh = el('div', null, 'panel-hdr');
    arbh.append(el('span', 'Satellite Arbitration', 'panel-title'), el('span', arbMode, `pill ${arbMode === 'off' ? '' : 'cloud'}`));
    const arbAudioOn = this._enabled(`switch.${PFX}satellite_arbitration_audio_enabled`);
    arbPanel.append(
      arbh,
      el('p', 'Select satellites in Private, Pinned & Voice Lists below and set mode to active to stop duplicate replies on compatible devices. With acoustic SNR enabled, whichever satellite hears you most clearly wins at Tier 1; scores within the tie margin fall through to room presence and preferred satellites.', 'muted'),
    );
    const arbFields = el('div', null, 'fields-grid');
    arbFields.append(
      this._renderField(`select.${PFX}satellite_arbitration_mode`, 'Arbitration mode'),
      this._renderField(`select.${PFX}satellite_arbitration_timing`, 'Arbitration timing'),
    );
    if (arbTiming === 'first_to_endpoint') {
      arbFields.append(
        this._renderField(`number.${PFX}satellite_arbitration_endpoint_sibling_grace_ms`, 'Fresh sibling grace window'),
        this._renderField(`number.${PFX}satellite_arbitration_endpoint_wait_ms`, 'Endpoint sibling audio wait'),
        this._renderField(`switch.${PFX}satellite_arbitration_endpoint_prune_losers`, 'Prune clear losers on early endpoint'),
      );
    } else {
      arbFields.append(
        this._renderField(`number.${PFX}satellite_arbitration_window_ms`, 'Collection window'),
      );
    }
    arbFields.append(
      this._renderField(`switch.${PFX}satellite_arbitration_audio_enabled`, 'Acoustic SNR arbitration (Tier 1)'),
    );
    if (arbAudioOn) {
      if (arbTiming !== 'first_to_endpoint') {
        arbFields.append(
          this._renderField(`number.${PFX}satellite_arbitration_audio_wait_ms`, 'Overlap acoustic SNR wait'),
        );
      }
      arbFields.append(
        this._renderField(`number.${PFX}satellite_arbitration_audio_tie_epsilon_db`, 'Acoustic SNR tie margin'),
      );
    }
    arbFields.append(
      this._renderField(`select.${PFX}satellite_arbitration_presence_mode`, 'Room presence ranking'),
      this._renderField(`text.${PFX}satellite_arbitration_presence_entity`, 'Room sensor ID (optional)'),
      this._renderField(`number.${PFX}satellite_arbitration_presence_max_age_seconds`, 'Maximum reading age'),
    );
    arbPanel.append(arbFields);
    if (arbAudioOn) {
      arbPanel.append(this._renderDrawer('arb-audio-adv', 'Acoustic SNR estimator tuning', [
        [`number.${PFX}satellite_arbitration_audio_snr_weight_percent`, 'Broadband SNR weight'],
        [`number.${PFX}satellite_arbitration_audio_snr_cap_db`, 'Broadband SNR cap'],
        [`number.${PFX}satellite_arbitration_audio_level_weight_percent`, 'Loudness tiebreaker weight'],
        [`number.${PFX}satellite_arbitration_audio_min_speech_ms`, 'Min speech sample window'],
        [`number.${PFX}satellite_arbitration_audio_min_quiet_ms`, 'Min quiet sample window'],
        [`number.${PFX}satellite_arbitration_audio_monitor_max_ms`, 'Max monitor duration'],
        [`number.${PFX}satellite_arbitration_audio_noise_floor_dbfs`, 'Noise floor clamp'],
      ], true));
    }
    wrap.append(arbPanel);
    return wrap;
  }

  _renderDynamicTab(hass) {
    const wrap = el('div');
    const grid = el('div', null, 'grid2');

    const dynOn = this._enabled(`switch.${PFX}dynamic_entity_discovery_enabled`);
    const p1 = el('div', null, `panel${dynOn ? '' : ' dim'}`);
    const p1h = el('div', null, 'panel-hdr');
    p1h.append(el('span', 'Dynamic Home Control', 'panel-title'), el('span', dynOn ? 'Enabled' : 'Disabled', `pill ${dynOn ? 'cloud' : ''}`));
    p1.append(p1h, this._renderField(`switch.${PFX}dynamic_entity_discovery_enabled`, 'Enable discovery'));
    if (dynOn) {
      p1.append(
        this._renderField(`select.${PFX}dynamic_context_mode`, 'Context mode'),
        this._renderField(`number.${PFX}dynamic_conversation_idle_reset_seconds`, 'Reset conversation after idle'),
        this._renderField(`switch.${PFX}dynamic_area_hints`, 'Include area hints'),
        this._renderField(`text.${PFX}dynamic_presence_entity`, 'Presence sensor ID'),
        this._renderField(`number.${PFX}dynamic_presence_max_age_seconds`, 'Maximum reading age'),
        this._renderField(`number.${PFX}dynamic_search_limit`, 'Search result limit'),
        this._renderField(`number.${PFX}dynamic_initial_context_bytes`, 'Initial context budget'),
        this._renderField(`number.${PFX}dynamic_result_bytes`, 'Tool result budget'),
        this._renderField(`number.${PFX}dynamic_action_target_limit`, 'Targets per group command'),
        this._renderField(`switch.${PFX}dynamic_parallel_light_actions`, 'Parallel room light actions (v1)'),
      );
    } else {
      p1.append(el('p', 'Enable dynamic discovery to configure context budgets, presence hints, and search limits.', 'muted'));
    }
    grid.append(p1);

    const schemaMode = this._value(`select.${PFX}dynamic_tool_schema`) || 'standard';
    const isV2Schema = schemaMode === 'extended' || schemaMode === 'extended_compact';
    const schemaLabel = schemaMode === 'extended_compact' ? 'Extended Compact (v2)' : schemaMode === 'extended' ? 'Extended (v2)' : schemaMode === 'simple' ? 'Simple (v1)' : 'Standard (v1)';
    const p2 = el('div', null, 'panel');
    const p2h = el('div', null, 'panel-hdr');
    p2h.append(el('span', 'Dynamic Tool Schema & Protections', 'panel-title'), el('span', schemaLabel, `pill ${isV2Schema ? 'warn' : ''}`));
    p2.append(
      p2h,
      el('p', 'Changes the tools available to Assist. Simple uses compact v1 schemas for smaller models; Standard adds v1 state/history filters; Extended enables API v2 with durable schedules, undo, and label protections; Extended Compact uses slim v2 schemas plus on-demand get_tool_help for faster initial prompt eval. Let v1 timers finish before switching to/from Extended.', 'muted'),
      this._renderField(`select.${PFX}dynamic_tool_schema`, 'Tool schema'),
      this._renderField(`number.${PFX}dynamic_reference_minutes`, 'Remember references'),
      this._renderField(`text.${PFX}dynamic_label_explicit_only`, 'Explicit targets only'),
      this._renderField(`text.${PFX}dynamic_label_protected`, 'Require confirmation'),
      this._renderField(`text.${PFX}dynamic_label_read_only`, 'Read only'),
      this._renderField(`text.${PFX}dynamic_label_hidden`, 'Hidden'),
    );
    grid.append(p2);

    const histOn = this._enabled(`switch.${PFX}dynamic_entity_history_enabled`);
    const p3 = el('div', null, `panel${histOn ? '' : ' dim'}`);
    const p3h = el('div', null, 'panel-hdr');
    p3h.append(el('span', 'Entity History', 'panel-title'), el('span', histOn ? 'Enabled' : 'Disabled', `pill ${histOn ? 'cloud' : ''}`));
    p3.append(p3h, this._renderField(`switch.${PFX}dynamic_entity_history_enabled`, 'Allow history queries'));
    if (histOn) {
      p3.append(
        this._renderField(`number.${PFX}dynamic_history_max_hours`, 'Maximum time range'),
        this._renderField(`number.${PFX}dynamic_history_max_entities`, 'Maximum entities'),
      );
    } else {
      p3.append(el('p', 'Enable to allow bounded read-only history lookups for eligible entities.', 'muted'));
    }
    grid.append(p3);

    const p4 = el('div', null, 'panel');
    p4.append(el('div', 'Include in “Turn Everything Off” (v2)', 'panel-title'));
    const broadGrid = el('div', null, 'compact-switches');
    broadGrid.append(
      this._renderField(`switch.${PFX}dynamic_broad_off_light`, 'Lights'),
      this._renderField(`switch.${PFX}dynamic_broad_off_fan`, 'Fans'),
      this._renderField(`switch.${PFX}dynamic_broad_off_media_player`, 'Media players'),
      this._renderField(`switch.${PFX}dynamic_broad_off_switch`, 'Switches'),
      this._renderField(`switch.${PFX}dynamic_broad_off_input_boolean`, 'Toggle helpers'),
      this._renderField(`switch.${PFX}dynamic_broad_off_climate`, 'Climate devices'),
      this._renderField(`switch.${PFX}dynamic_broad_off_remote`, 'Remotes'),
    );
    p4.append(broadGrid);
    grid.append(p4);

    const learnedOn = this._enabled(`switch.${PFX}learned_sentences_enabled`);
    const p5 = el('div', null, `panel${learnedOn ? '' : ' dim'}`);
    const p5h = el('div', null, 'panel-hdr');
    p5h.append(el('span', 'Learned Assist Sentences & Aliases', 'panel-title'), el('span', learnedOn ? 'Active' : 'Paused', `pill ${learnedOn ? 'cloud' : ''}`));
    p5.append(
      p5h,
      el('p', 'Passively learns repeatable safe commands and entity aliases from verified LLM tool executions. Nothing is activated automatically.', 'muted'),
      this._renderField(`switch.${PFX}learned_sentences_enabled`, 'Learn repeatable Assist sentences'),
    );
    if (learnedOn) {
      p5.append(
        this._renderField(`number.${PFX}learned_sentences_min_observations`, 'Minimum repeats before recommending'),
        this._renderField(`switch.${PFX}learned_sentences_allow_aliases`, 'Recommend native HA entity aliases'),
        this._renderField(`number.${PFX}learned_sentences_max_alias_length`, 'Maximum alias length'),
        this._renderField(`switch.${PFX}learned_sentences_allow_parameterized`, 'Generalize parameterized templates'),
        this._renderField(`switch.${PFX}learned_sentences_allow_scenes_scripts`, 'Allow scene & script recommendations'),
        this._renderDrawer('learned-adv', 'Retention, bounds & template limits', [
          [`number.${PFX}learned_sentences_dismiss_snooze_days`, 'Dismiss snooze days'],
          [`number.${PFX}learned_sentences_observation_retention_days`, 'Observation retention days'],
          [`number.${PFX}learned_sentences_max_observations`, 'Maximum stored observations'],
          [`number.${PFX}learned_sentences_max_approved_rules`, 'Maximum approved shortcuts'],
          [`number.${PFX}learned_sentences_max_steps_per_rule`, 'Maximum actions per shortcut'],
          [`number.${PFX}learned_sentences_min_content_words`, 'Minimum phrase words'],
          [`number.${PFX}learned_sentences_min_utterance_chars`, 'Minimum phrase length'],
          [`number.${PFX}learned_sentences_max_utterance_chars`, 'Maximum phrase length'],
          [`number.${PFX}learned_sentences_turn_commit_delay_ms`, 'Multi-call turn debounce'],
          [`number.${PFX}learned_sentences_temp_min`, 'Template temperature minimum'],
          [`number.${PFX}learned_sentences_temp_max`, 'Template temperature maximum'],
        ], true),
      );
    }
    grid.append(p5);

    const advOn = this._enabled(`switch.${PFX}learned_sentences_advisor_enabled`);
    const p6 = el('div', null, `panel${advOn ? '' : ' dim'}`);
    const p6h = el('div', null, 'panel-hdr');
    p6h.append(el('span', 'Local Deferred LLM Advisor (Opt-in)', 'panel-title'), el('span', advOn ? 'Enabled' : 'Off', `pill ${advOn ? 'cloud' : ''}`));
    p6.append(
      p6h,
      el('p', 'Uses your local gateway deferred queue (LAN-only, never cloud) to propose entity aliases, merged phrasing variants, and naming/STT tips. Deterministic validators check every proposal before review.', 'muted'),
      this._renderField(`switch.${PFX}learned_sentences_advisor_enabled`, 'Enable local deferred Advisor'),
    );
    if (advOn) {
      p6.append(
        this._renderField(`number.${PFX}learned_sentences_advisor_hour`, 'Daily local run hour (-1 = manual)'),
        this._renderField(`number.${PFX}learned_sentences_advisor_lookback_days`, 'Fallback lookback days'),
        this._renderField(`number.${PFX}learned_sentences_advisor_max_phrases`, 'Max phrases per run'),
        this._renderField(`number.${PFX}learned_sentences_advisor_max_tips`, 'Max tips per run'),
        this._renderField(`number.${PFX}learned_sentences_advisor_wait_seconds`, 'Deferred wait budget'),
        this._renderField(`switch.${PFX}learned_sentences_advisor_wake_at_deadline`, 'Wake desktop at deadline'),
      );
    }
    grid.append(p6);

    wrap.append(grid);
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
      ['Free RAM', `sensor.${PFX}pool_ram_free_mib`],
    ]) {
      const box = el('div', null, 'kpi');
      box.append(el('div', k, 'kpi-k'), el('div', fmtKpi(stObj(hass, eid)), 'kpi-v'));
      kpis.append(box);
    }
    wrap.append(kpis);

    const dpAttrs = stObj(hass, `sensor.${PFX}desktop_protection_state`)?.attributes || {};
    const mb = dpAttrs.memoryBreakdown;
    if (mb && typeof mb === 'object') {
      const fmtMem = (b) => b >= 1073741824 ? `${(b / 1073741824).toFixed(2)} GiB` : `${Math.round(b / 1048576)} MiB`;
      const fmtLine = (label, used, llm, audio, agent) => {
        const parts = [];
        if (llm >= 1048576) parts.push(`LLM ${fmtMem(llm)}`);
        if (audio >= 1048576) parts.push(`Audio ${fmtMem(audio)}`);
        if (agent >= 1048576) parts.push(`Agent ${fmtMem(agent)}`);
        if (typeof used === 'number') {
          const other = Math.max(0, used - (llm + audio + agent));
          if (other >= 1048576) parts.push(`Other ${fmtMem(other)}`);
        }
        return parts.length ? `${label}: ${parts.join(' · ')}` : null;
      };
      const lines = [
        fmtLine('VRAM', dpAttrs.vramUsedBytes, mb.llmVramBytes || 0, mb.audioVramBytes || 0, mb.agentVramBytes || 0),
        fmtLine('RAM', dpAttrs.ramUsedBytes, mb.llmRamBytes || 0, mb.audioRamBytes || 0, mb.agentRamBytes || 0),
      ].filter(Boolean);
      if (lines.length) {
        const strip = el('div', lines.join('   |   '), 'muted');
        strip.style.margin = '-4px 0 12px 2px';
        wrap.append(strip);
      }
    }

    const grid = el('div', null, 'grid2');
    const protOn = this._enabled(`switch.${PFX}desktop_protection_enabled`);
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
      this._renderField(`switch.${PFX}use_native_llama_cpp`, 'Use native llama.cpp'),
      this._renderField(`number.${PFX}native_llama_gpu_layers`, 'Native llama GPU layers'),
      this._renderField(`number.${PFX}native_llama_cpu_threads`, 'Native llama CPU threads'),
      this._renderField(`number.${PFX}native_llama_context_tokens`, 'Native llama context tokens'),
      this._renderField(`switch.${PFX}exclusive_ollama_model_management`, 'Exclusive Ollama model management'),
      this._renderField(`switch.${PFX}local_pool_idle_eviction_enabled`, 'Idle pool eviction'),
      this._renderField(`number.${PFX}instant_model_residency_seconds`, 'Instant model residency'),
      this._renderField(`number.${PFX}local_pool_headroom_mib`, 'VRAM headroom'),
    );
    grid.append(p2);
    wrap.append(grid);

    const nativeOn = this._enabled(`switch.${PFX}use_native_llama_cpp`);
    const moePanel = el('div', null, `panel${nativeOn ? '' : ' dim'}`);
    moePanel.style.marginTop = '14px';
    moePanel.append(
      el('div', 'Native llama.cpp · MoE Expert Offloading', 'panel-title'),
      el('p', nativeOn
        ? 'Keeps attention, KV cache and hot MoE experts in VRAM while streaming cold routed experts from system RAM or Direct I/O. Dense and VRAM-fitting models stay untouched.'
        : 'Enable Use native llama.cpp to activate dynamic MoE VRAM expert caching on overflowing Mixture-of-Experts GGUFs.', 'muted'),
    );
    const moeGrid = el('div', null, 'fields-grid');
    moeGrid.append(
      this._renderField(`select.${PFX}native_llama_moe_cache_mode`, 'MoE expert cache mode'),
      this._renderField(`number.${PFX}native_llama_moe_cache_mib`, 'MoE expert cache size (0 auto)'),
      this._renderField(`number.${PFX}native_llama_moe_vram_reserve_mib`, 'MoE VRAM safety reserve (0 inherits)'),
    );
    moePanel.append(
      moeGrid,
      this._renderDrawer('moe-adv', 'MoE expert placement, CPU miss share & Direct I/O', [
        [`number.${PFX}native_llama_moe_cpu_layers`, 'MoE CPU-offloaded layers (-1 auto)'],
        [`number.${PFX}native_llama_moe_cpu_share_percent`, 'MoE CPU miss share'],
        [`switch.${PFX}native_llama_moe_cache_warmup`, 'MoE cache load warmup'],
        [`select.${PFX}native_llama_moe_direct_io`, 'MoE Direct I/O streaming'],
      ]),
    );
    wrap.append(moePanel);

    wrap.append(this._renderDrawer('gpu-adv', 'Cold-load VRAM plans & attribution staleness', [
      [`number.${PFX}gpu_attribution_max_age_seconds`, 'GPU attribution max age'],
      [`text.${PFX}local_pool_cold_load_plans`, 'Cold-load VRAM plans'],
    ]));
    return wrap;
  }

  _renderOpsTab(hass) {
    const wrap = el('div');
    const grid = el('div', null, 'grid2');

    const pwrOn = this._enabled(`switch.${PFX}power_management_enabled`);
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
      [`text.${PFX}electricity_price_entity`, 'Electricity price per kWh entity (optional)'],
      [`text.${PFX}electricity_base_price_entity`, 'Monthly electricity base price entity (optional)'],
      [`text.${PFX}electricity_desktop_power_entity`, 'Desktop wall power sensor (optional)'],
      [`text.${PFX}electricity_desktop_energy_entity`, 'Desktop cumulative energy sensor (optional)'],
      [`text.${PFX}electricity_house_daily_energy_entity`, 'House daily energy sensor (optional)'],
      [`number.${PFX}electricity_psu_efficiency_percent`, 'Desktop PSU efficiency (%)'],
    ]));
    grid.append(p2);

    const elecStatus = stObj(hass, `sensor.${PFX}electricity_status`);
    const elecAttrs = elecStatus?.attributes || {};
    const elecConfigured = elecStatus?.state === 'configured';
    const pElec = el('div', null, 'panel');
    const elecTitle = el('div', null, 'panel-title');
    elecTitle.append(
      el('span', 'Local Electricity Cost (Optional) '),
      el('span', elecConfigured ? 'Configured' : 'Optional · Off', `pill ${elecConfigured ? 'ok' : ''}`),
    );
    const elecHint = elecConfigured && typeof elecAttrs.pricePerKwh === 'number'
      ? `Active: ${elecAttrs.pricePerKwh} ${elecAttrs.currency || ''}/kWh${typeof elecAttrs.gpuPowerWatts === 'number' ? ` · GPU ${elecAttrs.gpuPowerWatts} W` : ''}. Desktop already running uses marginal NVML GPU power; gateway-owned wakes amortize full desktop wall energy.`
      : 'Optional: link your Home Assistant electricity rate and desktop power/energy sensors to estimate local inference costs alongside cloud costs. Leave blank to keep disabled.';
    pElec.append(
      elecTitle,
      el('p', elecHint, 'muted'),
      this._renderField(`text.${PFX}electricity_price_entity`, 'Price per kWh entity (required to enable)', 'electricity-entity'),
      this._renderField(`text.${PFX}electricity_desktop_energy_entity`, 'Desktop cumulative energy sensor (kWh)', 'electricity-entity'),
      this._renderField(`text.${PFX}electricity_desktop_power_entity`, 'Desktop live power sensor (W)', 'electricity-entity'),
      this._renderField(`text.${PFX}electricity_base_price_entity`, 'Monthly electricity base price entity', 'electricity-entity'),
      this._renderField(`text.${PFX}electricity_house_daily_energy_entity`, 'Daily house total energy sensor (kWh)', 'electricity-entity'),
      this._renderField(`number.${PFX}electricity_psu_efficiency_percent`, 'Desktop PSU efficiency (%)'),
    );
    grid.append(pElec);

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

    const defOn = this._enabled(`switch.${PFX}deferred_enabled`);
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

    const p5 = el('div', null, 'panel');
    p5.append(
      el('div', 'Home Assistant Polling', 'panel-title'),
      this._renderField(`number.${PFX}queue_polling_interval`, 'Queue'),
      this._renderField(`number.${PFX}settings_polling_interval`, 'Settings'),
      this._renderField(`number.${PFX}status_polling_interval`, 'Status'),
    );
    grid.append(p5);

    wrap.append(grid);
    return wrap;
  }

  _searchResults(query) {
    const q = query.trim().toLowerCase();
    if (!q) return [];
    const tokens = q.split(/\s+/).filter(Boolean);
    const matched = [];
    for (const item of SEARCH_CATALOG) {
      const score = scoreSearchItem(item, q, tokens);
      if (score > 0) matched.push({ item, score });
    }
    matched.sort((a, b) => {
      if (!this.advanced && a.item.advanced !== b.item.advanced) {
        return a.item.advanced ? 1 : -1;
      }
      if (b.score !== a.score) return b.score - a.score;
      return a.item.index - b.item.index;
    });
    return matched.map((m) => m.item);
  }

  _formatOptionState(eid) {
    const obj = stObj(this._hass, eid);
    const val = this._value(eid);
    if (!obj || !available(val)) return { text: 'Unavailable', cls: 'is-muted' };
    const domain = eid.split('.')[0];
    if (domain === 'switch') {
      return val === 'on' ? { text: 'On', cls: 'is-on' } : { text: 'Off', cls: 'is-muted' };
    }
    if (domain === 'number') {
      const unit = obj.attributes?.unit_of_measurement || '';
      return { text: unit ? `${val} ${unit}` : String(val), cls: '' };
    }
    if (domain === 'text') {
      return val === '' ? { text: 'Empty', cls: 'is-muted' } : { text: String(val), cls: '' };
    }
    return { text: String(val), cls: val === 'off' ? 'is-muted' : '' };
  }

  _renderSearchDropdown() {
    const dropdown = this.shadowRoot?.querySelector('.search-dropdown');
    const input = this.shadowRoot?.querySelector('.search-wrap input[type="search"]');
    if (!dropdown) return;
    const q = this.searchQuery.trim();
    if (!this.searchOpen || !q) {
      dropdown.hidden = true;
      dropdown.replaceChildren();
      if (input) input.setAttribute('aria-expanded', 'false');
      return;
    }
    const results = this._searchResults(q);
    dropdown.hidden = false;
    dropdown.replaceChildren();
    if (input) input.setAttribute('aria-expanded', 'true');
    if (!results.length) {
      dropdown.append(el('div', `No settings match "${q}".`, 'search-empty'));
      return;
    }
    if (this.searchActiveIndex >= results.length) this.searchActiveIndex = results.length - 1;
    let addedAdvDivider = false;
    results.forEach((item, idx) => {
      if (!this.advanced && item.advanced && !addedAdvDivider) {
        addedAdvDivider = true;
        dropdown.append(el('div', 'Advanced (click to enable)', 'search-divider'));
      }
      const locked = !this.advanced && item.advanced;
      const cls = `search-option${locked ? ' is-advanced-locked' : ''}${idx === this.searchActiveIndex ? ' is-active' : ''}`;
      const opt = el('button', null, cls);
      opt.type = 'button';
      opt.setAttribute('role', 'option');
      opt.setAttribute('aria-selected', String(idx === this.searchActiveIndex));
      opt.dataset.setting = item.eid;
      opt.dataset.advanced = String(item.advanced);
      const main = el('span', null, 'search-opt-main');
      main.append(el('span', item.displayLabel, 'search-opt-label'));
      const meta = el('span', null, 'search-opt-meta');
      meta.append(el('span', item.section));
      if (item.advanced) meta.append(el('span', 'Advanced', 'search-opt-tag'));
      main.append(meta);
      const stateInfo = this._formatOptionState(item.eid);
      const badge = el('span', stateInfo.text, `search-opt-state${stateInfo.cls ? ' ' + stateInfo.cls : ''}`);
      opt.append(main, badge);
      opt.addEventListener('click', () => this._navigateToSetting(item));
      dropdown.append(opt);
    });
  }

  _clearSelection() {
    this._stopScroll?.();
    clearTimeout(this._highlightTimer);
    this._selection = null;
  }

  _navigateToSetting(item, doRender = true) {
    this._clearSelection();
    // Close the on-screen keyboard before measuring the new layout.
    this.shadowRoot.activeElement?.blur();
    if (item.advanced) this.advanced = true;
    this.activeTab = item.tab;
    if (item.profileId) this.activeProfile = item.profileId;
    if (item.drawerId) this.openDrawers.add(item.drawerId);
    this.searchOpen = false;
    this.searchActiveIndex = -1;
    this._selection = { item, arrived: null };
    if (doRender) this.render(true);
  }

  _applyHighlight() {
    this._stopScroll?.();
    const selection = this._selection;
    if (!selection) return;
    const { item } = selection;
    const field = eid => this.shadowRoot.querySelector(`.field[data-setting="${eid}"]`);
    let target = field(item.eid);
    if (!target) {
      // Reveal a conditional setting beside its parent without switching features on.
      const parent = item.parentGates.map(field).find(Boolean);
      if (!parent) return;
      target = this._renderField(item.eid, item.label);
      target.querySelector('.field-info').append(el('div',
        'Shown by search. Check the settings above to see when this value applies.', 'field-help'));
      parent.after(target);
    }

    // HA replaces the card contents on state updates. Resume the same fade
    // without pulling the user back to the result on each update.
    const show = () => {
      const elapsed = performance.now() - selection.arrived;
      if (elapsed >= HIGHLIGHT_HOLD_MS + HIGHLIGHT_FADE_MS) return;
      target.style.setProperty('--highlight-delay', (HIGHLIGHT_HOLD_MS - elapsed) + 'ms');
      target.classList.add('search-highlight', 'arrived');
    };
    if (selection.arrived !== null) {
      show();
      return;
    }
    target.classList.add('search-highlight');
    this._scrollToResult(target, () => {
      selection.arrived = performance.now();
      show();
      this._highlightTimer = setTimeout(() => {
        field(item.eid)?.classList.remove('search-highlight', 'arrived');
      }, HIGHLIGHT_HOLD_MS + HIGHLIGHT_FADE_MS);
    });
  }

  _scrollToResult(target, onArrival) {
    // scrollIntoView walks the scrollable ancestors across HA shadow roots.
    // Wait for drawers and the review panel to lay out before starting.
    const viewport = window.visualViewport;
    let frame, retry, settle;
    const center = behavior => {
      observer.disconnect();
      target.scrollIntoView({ behavior, block: 'center', inline: 'nearest' });
      observer.observe(target);
    };
    const resize = () => {
      clearTimeout(settle);
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => center('instant'));
    };
    const observer = new IntersectionObserver(entries => {
      if (!target.isConnected) return;
      clearTimeout(settle);
      const entry = entries[entries.length - 1];
      if (!entry.isIntersecting) return;
      const visible = entry.intersectionRect.height;
      const required = Math.min(entry.boundingClientRect.height, viewport?.height || innerHeight) / 2;
      if (visible < required) return;
      // A smooth scroll may still be moving after the field first enters view.
      clearTimeout(retry);
      let top = target.getBoundingClientRect().top;
      const check = () => {
        if (!target.isConnected) return;
        const next = target.getBoundingClientRect().top;
        if (Math.abs(next - top) > 1) {
          top = next;
          settle = setTimeout(check, 100);
          return;
        }
        this._stopScroll();
        onArrival();
      };
      settle = setTimeout(check, 100);
    }, { threshold: [0, 0.25, 0.5, 0.75, 1] });
    this._stopScroll = () => {
      cancelAnimationFrame(frame);
      clearTimeout(retry);
      clearTimeout(settle);
      observer.disconnect();
      viewport?.removeEventListener('resize', resize);
      this._stopScroll = null;
    };
    frame = requestAnimationFrame(() => {
      center(matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth');
      viewport?.addEventListener('resize', resize);
      // Some mobile webviews interrupt a smooth scroll when dismissing the keyboard.
      retry = setTimeout(() => center('instant'), 1200);
    });
  }

  render(force = false) {
    const hass = this._hass;
    if (!hass) return;
    const fp = this._fingerprint();
    if (!force && fp === this.lastFingerprint) return;
    this.lastFingerprint = fp;
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);

    const isAdmin = Boolean(hass.user?.is_admin);
    const card = document.createDocumentFragment();

    // Datalist of installed local models for autocomplete on model inputs
    const dl = document.createElement('datalist');
    dl.id = 'lfag-installed-models';
    for (const m of this._installedModels()) {
      const opt = document.createElement('option');
      opt.value = m;
      dl.append(opt);
    }
    const elecDl = document.createElement('datalist');
    elecDl.id = 'lfag-electricity-entities';
    for (const e of this._electricityEntities()) {
      const opt = document.createElement('option');
      opt.value = e;
      elecDl.append(opt);
    }
    card.append(dl, elecDl);

    // Header + quick search
    const top = el('div', null, 'top-bar');
    top.append(el('h2', this.config.title || 'Pipeline & Profile Configurator'));
    const sw = el('div', null, 'search-wrap');
    const search = document.createElement('input');
    search.type = 'search';
    search.placeholder = 'Search all settings…';
    search.setAttribute('aria-label', 'Search pipeline settings');
    search.setAttribute('role', 'combobox');
    search.setAttribute('aria-autocomplete', 'list');
    search.setAttribute('aria-expanded', 'false');
    search.setAttribute('aria-controls', 'lfag-search-dropdown');
    search.value = this.searchQuery;
    const dropdown = el('div', null, 'search-dropdown');
    dropdown.id = 'lfag-search-dropdown';
    dropdown.setAttribute('role', 'listbox');
    dropdown.setAttribute('aria-label', 'Matching settings');
    dropdown.hidden = true;
    search.addEventListener('input', () => {
      this.searchQuery = search.value;
      this.searchOpen = Boolean(this.searchQuery.trim());
      this.searchActiveIndex = -1;
      this._renderSearchDropdown();
    });
    search.addEventListener('focus', () => {
      if (this.searchQuery.trim()) {
        this.searchOpen = true;
        this._renderSearchDropdown();
      }
    });
    search.addEventListener('keydown', (ev) => {
      if (ev.isComposing) return;
      if (ev.key === 'Escape') {
        if (this.searchOpen) {
          ev.preventDefault();
          this.searchOpen = false;
          this.searchActiveIndex = -1;
          this._renderSearchDropdown();
        }
        return;
      }
      if (!this.searchOpen) return;
      const results = this._searchResults(this.searchQuery);
      if (!results.length) return;
      if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        this.searchActiveIndex = (this.searchActiveIndex + 1) % results.length;
        this._renderSearchDropdown();
        dropdown.querySelector('.search-option.is-active')?.scrollIntoView({ block: 'nearest' });
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        this.searchActiveIndex = this.searchActiveIndex <= 0 ? results.length - 1 : this.searchActiveIndex - 1;
        this._renderSearchDropdown();
        dropdown.querySelector('.search-option.is-active')?.scrollIntoView({ block: 'nearest' });
      } else if (ev.key === 'Enter') {
        ev.preventDefault();
        const chosen = results[this.searchActiveIndex >= 0 ? this.searchActiveIndex : 0];
        if (chosen) this._navigateToSetting(chosen);
      }
    });
    sw.append(search, dropdown);
    top.append(sw);
    card.append(top);

    if (!isAdmin) {
      card.append(el('p', 'Read-only view: administrator access is required to modify gateway settings.', 'muted'));
    }

    const toolbar = el('div', null, 'toolbar');
    const modeSeg = el('div', null, 'mode-seg');
    for (const advanced of [false, true]) {
      const button = actionButton(advanced ? 'Advanced' : 'Basic', () => {
        this.advanced = advanced;
        this.render(true);
      });
      button.setAttribute('aria-pressed', String(this.advanced === advanced));
      if (this.advanced === advanced) button.classList.add('primary');
      modeSeg.append(button);
    }
    toolbar.append(modeSeg);
    if (isAdmin) {
      const label = el('label', null, 'review-pill');
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.checked = this.review;
      check.disabled = !!this.applying || this._pending().some(([eid]) => /^(switch|select)\./.test(eid));
      check.addEventListener('change', () => { this.review = check.checked; this.render(true); });
      label.append(check, ' Review all edits before saving');
      toolbar.append(label);
    }
    if (isAdmin) {
      const toggle = actionButton('Snapshots', () => {
        this.snapshotsOpen = !this.snapshotsOpen;
        if (this.snapshotsOpen) this._snapshots('list');
        else this.render(true);
      }, !!this.snapshotTask || !!this.applying);
      toggle.setAttribute('aria-expanded', String(!!this.snapshotsOpen));
      if (this.snapshotsOpen) toggle.classList.add('primary');
      toolbar.append(toggle);
    }
    card.append(toolbar);
    if (isAdmin && this.snapshotsOpen) card.append(this._snapshotPanel());
    if (isAdmin) card.append(el('div', null, 'review'));

    // Tabs
    const tabs = el('div', null, 'tabs');
    for (const [id, label] of [
      ['routing', 'Routing & Handover'],
      ['profiles', 'Profiles (8)'],
      ['voice', 'Voice & Assist'],
      ['dynamic', 'Home Control'],
      ['desktop', 'Desktop & GPU'],
      ['ops', 'Power, Budgets & Ops'],
    ]) {
      const tb = el('button', label, `tab${this.activeTab === id ? ' active' : ''}`);
      tb.type = 'button';
      tb.addEventListener('click', () => {
        this._clearSelection();
        this.activeTab = id;
        this.searchQuery = '';
        this.searchOpen = false;
        this.searchActiveIndex = -1;
        this.render(true);
      });
      tabs.append(tb);
    }
    card.append(tabs);

    const body = el('div', null, 'tab-body');
    body.append(this._renderBody(hass));
    card.append(body);

    this._cardEl.replaceChildren(card);
    this._renderSearchDropdown();
    this._refreshReview();
    this._applyHighlight();
  }

  _renderBody(hass) {
    const content = this._tabContent(hass);
    if (!this.advanced) content.classList.add('basic');
    return content;
  }

  _tabContent(hass) {
    switch (this.activeTab) {
      case 'profiles': return this._renderProfilesTab(hass);
      case 'voice': return this._renderVoiceTab(hass);
      case 'dynamic': return this._renderDynamicTab(hass);
      case 'desktop': return this._renderDesktopTab(hass);
      case 'ops': return this._renderOpsTab(hass);
      default: return this._renderRoutingTab(hass);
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
