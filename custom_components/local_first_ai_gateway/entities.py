"""One declarative list for all editable fields supported by broker v1.1."""
from dataclasses import dataclass
from typing import Any
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .settings_ops import REGISTERED_AUDIO_KEYS
from .const import (
    DOMAIN,
    PROFILE_NAMES,
    PRIORITIES,
    CONF_QUEUE_INTERVAL,
    CONF_SETTINGS_INTERVAL,
    CONF_STATUS_INTERVAL,
    DEFAULT_QUEUE_INTERVAL,
    DEFAULT_SETTINGS_INTERVAL,
    DEFAULT_STATUS_INTERVAL,
    CONF_ARBITRATION_DRY_RUN,
    CONF_ARBITRATION_PREFERRED_SATELLITES,
    CONF_DYNAMIC_PRIVATE_ENTITIES,
    CONF_DYNAMIC_PINNED_ENTITIES,
    CONF_LEARNED_SENTENCES_ENABLED,
    CONF_LEARNED_SENTENCES_MIN_OBSERVATIONS,
    CONF_LEARNED_SENTENCES_ALLOW_SCENES_SCRIPTS,
    CONF_LEARNED_SENTENCES_ALLOW_PARAMETERIZED,
    CONF_LEARNED_SENTENCES_ALLOW_ALIASES,
    CONF_LEARNED_SENTENCES_MAX_ALIAS_LENGTH,
    CONF_LEARNED_SENTENCES_DISMISS_SNOOZE_DAYS,
    CONF_LEARNED_SENTENCES_OBSERVATION_RETENTION_DAYS,
    CONF_LEARNED_SENTENCES_MAX_OBSERVATIONS,
    CONF_LEARNED_SENTENCES_MAX_APPROVED_RULES,
    CONF_LEARNED_SENTENCES_MAX_STEPS_PER_RULE,
    CONF_LEARNED_SENTENCES_MIN_CONTENT_WORDS,
    CONF_LEARNED_SENTENCES_MIN_UTTERANCE_CHARS,
    CONF_LEARNED_SENTENCES_MAX_UTTERANCE_CHARS,
    CONF_LEARNED_SENTENCES_TURN_COMMIT_DELAY_MS,
    CONF_LEARNED_SENTENCES_TEMP_MIN,
    CONF_LEARNED_SENTENCES_TEMP_MAX,
    CONF_LEARNED_SENTENCES_ADVISOR_ENABLED,
    CONF_LEARNED_SENTENCES_ADVISOR_HOUR,
    CONF_LEARNED_SENTENCES_ADVISOR_LOOKBACK_DAYS,
    CONF_LEARNED_SENTENCES_ADVISOR_MAX_PHRASES,
    CONF_LEARNED_SENTENCES_ADVISOR_MAX_TIPS,
    CONF_LEARNED_SENTENCES_ADVISOR_WAIT_SECONDS,
    CONF_LEARNED_SENTENCES_ADVISOR_WAKE_AT_DEADLINE,
    DEFAULT_LEARNED_SENTENCES_ENABLED,
    DEFAULT_LEARNED_SENTENCES_MIN_OBSERVATIONS,
    DEFAULT_LEARNED_SENTENCES_ALLOW_SCENES_SCRIPTS,
    DEFAULT_LEARNED_SENTENCES_ALLOW_PARAMETERIZED,
    DEFAULT_LEARNED_SENTENCES_ALLOW_ALIASES,
    DEFAULT_LEARNED_SENTENCES_MAX_ALIAS_LENGTH,
    DEFAULT_LEARNED_SENTENCES_DISMISS_SNOOZE_DAYS,
    DEFAULT_LEARNED_SENTENCES_OBSERVATION_RETENTION_DAYS,
    DEFAULT_LEARNED_SENTENCES_MAX_OBSERVATIONS,
    DEFAULT_LEARNED_SENTENCES_MAX_APPROVED_RULES,
    DEFAULT_LEARNED_SENTENCES_MAX_STEPS_PER_RULE,
    DEFAULT_LEARNED_SENTENCES_MIN_CONTENT_WORDS,
    DEFAULT_LEARNED_SENTENCES_MIN_UTTERANCE_CHARS,
    DEFAULT_LEARNED_SENTENCES_MAX_UTTERANCE_CHARS,
    DEFAULT_LEARNED_SENTENCES_TURN_COMMIT_DELAY_MS,
    DEFAULT_LEARNED_SENTENCES_TEMP_MIN,
    DEFAULT_LEARNED_SENTENCES_TEMP_MAX,
    DEFAULT_LEARNED_SENTENCES_ADVISOR_ENABLED,
    DEFAULT_LEARNED_SENTENCES_ADVISOR_HOUR,
    DEFAULT_LEARNED_SENTENCES_ADVISOR_LOOKBACK_DAYS,
    DEFAULT_LEARNED_SENTENCES_ADVISOR_MAX_PHRASES,
    DEFAULT_LEARNED_SENTENCES_ADVISOR_MAX_TIPS,
    DEFAULT_LEARNED_SENTENCES_ADVISOR_WAIT_SECONDS,
    DEFAULT_LEARNED_SENTENCES_ADVISOR_WAKE_AT_DEADLINE,
    CONF_ARBITRATION_MODE,
    CONF_ARBITRATION_TIMING,
    ARBITRATION_TIMING_MODES,
    CONF_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS,
    CONF_ARBITRATION_ENDPOINT_WAIT_MS,
    CONF_ARBITRATION_ENDPOINT_PRUNE_LOSERS,
    CONF_ARBITRATION_PRESENCE_MAX_AGE,
    DEFAULT_ARBITRATION_PRESENCE_MAX_AGE,
    CONF_ARBITRATION_PRESENCE_ENTITY,
    CONF_DYNAMIC_PRESENCE_ENTITY,
    CONF_ELECTRICITY_PRICE_ENTITY,
    CONF_ELECTRICITY_BASE_PRICE_ENTITY,
    CONF_ELECTRICITY_DESKTOP_POWER_ENTITY,
    CONF_ELECTRICITY_DESKTOP_ENERGY_ENTITY,
    CONF_ELECTRICITY_HOUSE_DAILY_ENERGY_ENTITY,
    CONF_ARBITRATION_WINDOW_MS,
    CONF_ARBITRATION_PRESENCE_MODE,
    CONF_AUDIO_CLOUD_STT_WHEN_ASLEEP,
    CONF_ARBITRATION_AUDIO_ENABLED,
    CONF_ARBITRATION_AUDIO_WAIT_MS,
    CONF_ARBITRATION_AUDIO_TIE_EPSILON_DB,
    CONF_ARBITRATION_AUDIO_SNR_WEIGHT_PERCENT,
    CONF_ARBITRATION_AUDIO_SNR_CAP_DB,
    CONF_ARBITRATION_AUDIO_LEVEL_WEIGHT_PERCENT,
    CONF_ARBITRATION_AUDIO_MIN_SPEECH_MS,
    CONF_ARBITRATION_AUDIO_MIN_QUIET_MS,
    CONF_ARBITRATION_AUDIO_MONITOR_MAX_MS,
    CONF_ARBITRATION_AUDIO_NOISE_FLOOR_DBFS,
    DEFAULT_ARBITRATION_MODE,
    DEFAULT_ARBITRATION_TIMING,
    DEFAULT_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS,
    DEFAULT_ARBITRATION_ENDPOINT_WAIT_MS,
    DEFAULT_ARBITRATION_ENDPOINT_PRUNE_LOSERS,
    DEFAULT_ARBITRATION_WINDOW_MS,
    DEFAULT_ARBITRATION_PRESENCE_MODE,
    DEFAULT_AUDIO_CLOUD_STT_WHEN_ASLEEP,
    DEFAULT_ARBITRATION_AUDIO_ENABLED,
    DEFAULT_ARBITRATION_AUDIO_WAIT_MS,
    DEFAULT_ARBITRATION_AUDIO_TIE_EPSILON_DB,
    DEFAULT_ARBITRATION_AUDIO_SNR_WEIGHT_PERCENT,
    DEFAULT_ARBITRATION_AUDIO_SNR_CAP_DB,
    DEFAULT_ARBITRATION_AUDIO_LEVEL_WEIGHT_PERCENT,
    DEFAULT_ARBITRATION_AUDIO_MIN_SPEECH_MS,
    DEFAULT_ARBITRATION_AUDIO_MIN_QUIET_MS,
    DEFAULT_ARBITRATION_AUDIO_MONITOR_MAX_MS,
    DEFAULT_ARBITRATION_AUDIO_NOISE_FLOOR_DBFS,
    CONF_DYNAMIC_ENTITY_API_ENABLED,
    CONF_DYNAMIC_TOOL_SCHEMA,
    DEFAULT_DYNAMIC_TOOL_SCHEMA,
    DYNAMIC_TOOL_SCHEMAS,
    PROFILE_DYNAMIC_TOOL_SCHEMAS,
    CONF_DYNAMIC_CONTEXT_MODE,
    CONF_DYNAMIC_SEARCH_LIMIT,
    CONF_DYNAMIC_INITIAL_CONTEXT_BYTES,
    CONF_DYNAMIC_RESULT_BYTES,
    CONF_DYNAMIC_ACTION_TARGET_LIMIT,
    CONF_DYNAMIC_PARALLEL_LIGHT_ACTIONS,
    DEFAULT_DYNAMIC_PARALLEL_LIGHT_ACTIONS,
    CONF_DYNAMIC_AREA_HINTS,
    CONF_DYNAMIC_HISTORY_ENABLED,
    CONF_DYNAMIC_HISTORY_MAX_HOURS,
    CONF_DYNAMIC_HISTORY_MAX_ENTITIES,
    DEFAULT_DYNAMIC_HISTORY_MAX_ENTITIES,
    CONF_VOICE_PROGRESS_CUE_THRESHOLD_MS,
    DEFAULT_VOICE_PROGRESS_CUE_THRESHOLD_MS,
    CONF_VOICE_PROGRESS_CUE_SOUND,
    DEFAULT_VOICE_PROGRESS_CUE_SOUND,
    VOICE_PROGRESS_CUE_SOUNDS,
    CONF_DYNAMIC_PRESENCE_MAX_AGE,
    CONF_DYNAMIC_CONVERSATION_IDLE_RESET_SECONDS,
    DEFAULT_DYNAMIC_CONVERSATION_IDLE_RESET_SECONDS,
)
from .dynamic_entities.scope import BROAD_OFF_DOMAINS, PROTECTION_LABELS, effective_dynamic_tool_schema, is_v2_tool_schema


@dataclass(frozen=True)
class Setting:
    key: str
    name: str
    path: tuple[str, ...]
    kind: str
    minimum: int = 0
    maximum: int = 0
    unit: str | None = None
    choices: tuple[str, ...] = ()
    step: int = 1


def number(key, name, field, minimum, maximum, unit="s"):
    return Setting(key, name, (field,), "number", minimum, maximum, unit)


SETTINGS = [
    Setting("desktop_protection_enabled", "Desktop protection enabled", ("desktopProtectionEnabled",), "switch"),
    number("external_gpu_threshold_percent", "External GPU threshold percent", "externalGpuThresholdPercent", 1, 100, "%"),
    number("gpu_attribution_max_age_seconds", "GPU attribution max age seconds", "gpuAttributionMaxAgeSeconds", 3, 60),
    number("desktop_recovery_seconds", "Desktop recovery seconds", "desktopRecoverySeconds", 0, 120),
    number("local_pool_headroom_mib", "Local pool headroom MiB", "localPoolHeadroomMiB", 0, 131072, "MiB"),
    Setting("local_pool_cold_load_plans", "Local pool cold load plans", ("localPoolColdLoadPlans",), "text"),
    Setting("use_native_llama_cpp", "Use native llama.cpp", ("nativeLlamaEnabled",), "switch"),
    number("native_llama_gpu_layers", "Native llama GPU layers", "nativeLlamaGpuLayers", -1, 1024, None),
    number("native_llama_cpu_threads", "Native llama CPU threads", "nativeLlamaThreads", 0, 256, None),
    number("native_llama_context_tokens", "Native llama context tokens", "nativeLlamaContextTokens", 128, 2097152, None),
    Setting("native_llama_moe_cache_mode", "Native llama MoE cache mode", ("nativeLlamaMoeCacheMode",), "select", choices=("auto", "cuda_only", "manual", "off")),
    number("native_llama_moe_cache_mib", "Native llama MoE cache MiB", "nativeLlamaMoeCacheMiB", 0, 131072, "MiB"),
    number("native_llama_moe_cpu_layers", "Native llama MoE CPU layers", "nativeLlamaMoeCpuLayers", -1, 1024, None),
    number("native_llama_moe_cpu_share_percent", "Native llama MoE CPU share percent", "nativeLlamaMoeCacheCpuSharePercent", 0, 100, "%"),
    number("native_llama_moe_vram_reserve_mib", "Native llama MoE VRAM reserve MiB", "nativeLlamaMoeVramReserveMiB", 0, 131072, "MiB"),
    Setting("native_llama_moe_cache_warmup", "Native llama MoE cache warmup", ("nativeLlamaMoeCacheWarmup",), "switch"),
    Setting("native_llama_moe_direct_io", "Native llama MoE direct IO", ("nativeLlamaMoeDirectIo",), "select", choices=("auto", "on", "off")),
    Setting("exclusive_ollama_model_management", "Exclusive Ollama model management", ("exclusiveOllamaModelManagement",), "switch"),
    Setting("local_pool_idle_eviction_enabled", "Local pool idle eviction enabled", ("localPoolIdleEvictionEnabled",), "switch"),
    Setting("gaming_model_eviction_enabled", "Gaming model eviction enabled", ("gamingModelEvictionEnabled",), "switch"),
    number("voice_conversation_hold_seconds", "Voice conversation hold seconds", "voiceConversationHoldSeconds", 0, 120),
    number("voice_session_max_seconds", "Voice session max seconds", "voiceSessionMaxSeconds", 30, 900),
    Setting("voice_gpu_mode", "Voice GPU mode", ("voiceGpuMode",), "select", choices=("auto", "exclusive", "legacy")),
    number("voice_llm_reserve_mib", "Voice LLM reserve MiB", "voiceLlmReserveMiB", 0, 131072, "MiB"),
    Setting("voice_gpu_concurrent_whisper", "Voice GPU concurrent Whisper", ("voiceGpuConcurrentWhisper",), "switch"),
    Setting("voice_prefill_enabled", "Voice prefill enabled", ("voicePrefillEnabled",), "switch"),
    Setting("voice_prefill_cold_only", "Voice prefill cold only", ("voicePrefillColdOnly",), "switch"),
    number("voice_prefill_max_tokens", "Voice prefill max tokens", "voicePrefillMaxTokens", 64, 65536, None),
    number("voice_prefill_batch_tokens", "Voice prefill batch tokens", "voicePrefillBatchTokens", 32, 2048, None),
    number("voice_prefill_yield_ms", "Voice prefill yield ms", "voicePrefillYieldMs", 10, 2000, "ms"),
    number("voice_prefill_timeout_ms", "Voice prefill timeout ms", "voicePrefillTimeoutMs", 100, 30000, "ms"),
    Setting("voice_preparation_mode", "Voice preparation mode", ("voicePreparationMode",), "select", choices=("off", "awake_only", "wake_and_prepare")),
    Setting("voice_preparation_profile", "Voice preparation profile", ("voicePreparationProfile",), "select", choices=("voice", "voice-private", "instant", "interactive", "background", "private", "private-interactive")),
    number("voice_preparation_context_tokens", "Voice preparation context tokens", "voicePreparationContextTokens", 0, 2097152, None),
    number("voice_preparation_ttl_seconds", "Voice preparation TTL seconds", "voicePreparationTtlSeconds", 5, 300),
    number("voice_preparation_cooldown_seconds", "Voice preparation cooldown seconds", "voicePreparationCooldownSeconds", 0, 600),
    number("performance_retention_days", "Performance retention days", "performanceRetentionDays", 0, 730, "d"),
    number("voice_telemetry_retention_days", "Voice telemetry retention days", "voiceTelemetryRetentionDays", 1, 365, "d"),
    number("voice_telemetry_max_rows", "Voice telemetry max rows", "voiceTelemetryMaxRows", 100, 100000, None),
    Setting("audio_pipeline_enabled", "Audio pipeline enabled", ("audioPipelineEnabled",), "switch"),
    Setting("audio_silero_vad_enabled", "Audio Silero VAD enabled", ("audioSileroVadEnabled",), "switch"),
    Setting("audio_smart_turn_enabled", "Audio Smart Turn enabled", ("audioSmartTurnEnabled",), "switch"),
    Setting("audio_smart_turn_desktop_enabled", "Audio Smart Turn desktop enabled", ("audioSmartTurnDesktopEnabled",), "switch"),
    Setting("audio_speaker_gate_enabled", "Audio speaker gate enabled", ("audioSpeakerGateEnabled",), "switch"),
    Setting("audio_voxlock_enabled", "Audio VoxLock enabled", ("audioGpuTseEnabled",), "switch"),
    Setting("audio_desktop_stt_enabled", "Audio desktop STT enabled", ("audioDesktopSttEnabled",), "switch"),
    Setting("audio_desktop_stt_gpu_enabled", "Audio desktop STT GPU enabled", ("audioDesktopSttGpuEnabled",), "switch"),
    Setting("audio_desktop_stt_model", "Audio desktop STT model", ("audioDesktopSttModel",), "select", choices=("large-v3-turbo-q5_0", "medium-q5_0", "small-q5_1", "parakeet-tdt-0.6b-v3", "canary-1b-v2")),
    Setting("audio_local_stt_engine", "Audio local STT engine", ("audioLocalSttEngine",), "select", choices=("wyoming", "parakeet_tdt_v3", "canary_1b_v2")),
    number("audio_local_parakeet_threads", "Audio local Parakeet threads", "audioLocalParakeetThreads", 0, 64, None),
    Setting("audio_desktop_stt_grace_ms", "Audio desktop STT grace ms", ("audioDesktopSttGraceMs",), "number", 0, 5000, "ms", step=100),
    Setting("audio_desktop_stt_timeout_ms", "Audio desktop STT timeout ms", ("audioDesktopSttTimeoutMs",), "number", 500, 10000, "ms", step=100),
    Setting("audio_desktop_stt_min_free_vram_mib", "Audio desktop STT min free VRAM MiB", ("audioDesktopSttMinFreeVramMiB",), "number", 512, 16384, "MiB", step=256),
    number("audio_max_listen_seconds", "Audio max listen seconds", "audioMaxListenSeconds", 3, 60, "s"),
    number("audio_silero_threshold_percent", "Audio Silero threshold percent", "audioSileroThresholdPercent", 10, 95, "%"),
    number("audio_silero_min_silence_ms", "Audio Silero min silence ms", "audioSileroMinSilenceMs", 100, 2000, "ms"),
    number("audio_silero_min_speech_ms", "Audio Silero min speech ms", "audioSileroMinSpeechMs", 0, 1000, "ms"),
    number("audio_silero_min_speech_rms_dbfs", "Audio Silero min speech RMS dBFS", "audioSileroMinSpeechRmsDbfs", -70, -20, "dBFS"),
    number("audio_smart_turn_threshold_percent", "Audio Smart Turn threshold percent", "audioSmartTurnThresholdPercent", 20, 95, "%"),
    number("audio_smart_turn_max_wait_ms", "Audio Smart Turn max wait ms", "audioSmartTurnMaxWaitMs", 200, 5000, "ms"),
    number("audio_smart_turn_trailing_silence_ms", "Audio Smart Turn trailing silence ms", "audioSmartTurnTrailingSilenceMs", 0, 1000, "ms"),
    number("audio_smart_turn_recheck_interval_ms", "Audio Smart Turn recheck interval ms", "audioSmartTurnRecheckIntervalMs", 0, 2000, "ms"),
    number("audio_smart_turn_timeout_ms", "Audio Smart Turn timeout ms", "audioSmartTurnTimeoutMs", 30, 1000, "ms"),
    number("audio_smart_turn_cold_boost_ms", "Audio Smart Turn cold boost ms", "audioSmartTurnColdBoostMs", 0, 1000, "ms"),
    number("audio_smart_turn_cold_boost_turns", "Audio Smart Turn cold boost turns", "audioSmartTurnColdBoostTurns", 0, 20, None),
    number("audio_speaker_gate_threshold_percent", "Audio speaker gate threshold percent", "audioSpeakerGateThresholdPercent", 20, 90, "%"),
    number("audio_speaker_gate_anchor_ms", "Audio speaker gate anchor ms", "audioSpeakerGateAnchorMs", 400, 2000, "ms"),
    number("audio_speaker_gate_mismatch_ms", "Audio speaker gate mismatch ms", "audioSpeakerGateMismatchMs", 200, 2000, "ms"),
    number("audio_speaker_gate_timeout_ms", "Audio speaker gate timeout ms", "audioSpeakerGateTimeoutMs", 30, 1000, "ms"),
    Setting("audio_voxlock_chunk_ms", "Audio VoxLock chunk ms", ("audioVoxLockChunkMs",), "number", 50, 250, "ms", step=10),
    Setting("audio_early_stt_enabled", "Audio early STT enabled", ("audioEarlySttEnabled",), "switch"),
    Setting("audio_early_stt_reuse", "Audio early STT reuse", ("audioEarlySttReuse",), "switch"),
    Setting("voice_local_acknowledgements", "Voice local acknowledgements", ("voiceLocalAcknowledgements",), "switch"),
    number("audio_voxlock_timeout_ms", "Audio VoxLock timeout ms", "audioGpuTseTimeoutMs", 30, 1000, "ms"),
    number("audio_legacy_sidecar_min_free_vram_mib", "Audio legacy sidecar min free VRAM MiB", "audioGpuTseMinFreeVramMiB", 512, 16384, "MiB"),
    number("audio_upstream_stt_timeout_seconds", "Audio upstream STT timeout seconds", "audioUpstreamSttTimeoutSeconds", 2, 30, "s"),
    Setting("audio_speaker_anchor_mode", "Audio speaker anchor mode", ("audioSpeakerAnchorMode",), "select", choices=("onset_only", "enrolled_preferred", "enrolled_only")),
    Setting("audio_upstream_stt_endpoint", "Audio upstream STT endpoint", ("audioUpstreamSttEndpoint",), "text"),
    Setting("audio_clip_retention_enabled", "Audio clip retention enabled", ("audioClipRetentionEnabled",), "switch"),
    number("audio_clip_queue_capacity", "Audio clip queue capacity", "audioClipQueueCapacity", 1, 64, None),
    number("audio_clip_queue_mib", "Audio clip queue MiB", "audioClipQueueMiB", 1, 128, "MiB"),
    number("audio_clip_retention_days", "Audio clip retention days", "audioClipRetentionDays", 1, 365, "d"),
    number("audio_clip_max_count", "Audio clip max count", "audioClipMaxCount", 10, 5000, None),
    number("audio_clip_max_seconds", "Audio clip max seconds", "audioClipMaxSeconds", 5, 120, "s"),
    Setting("voice_routing_mode", "Voice routing mode", ("voiceRoutingMode",), "select", choices=("speculative", "local_when_ready")),
    number("voice_first_content_milliseconds", "Voice first content milliseconds", "voiceFirstContentMilliseconds", 0, 10000, "ms"),
    Setting("voice_adaptive_first_content_enabled", "Voice adaptive first content enabled", ("voiceAdaptiveFirstContentEnabled",), "switch"),
    number("voice_adaptive_first_content_max_milliseconds", "Voice adaptive first content max milliseconds", "voiceAdaptiveFirstContentMaxMilliseconds", 0, 10000, "ms"),
    Setting("voice_progress_extension_scope", "Voice progress extension scope", ("voiceProgressExtensionScope",), "select", choices=("off", "local_affinity_tools", "local_affinity", "all_warm")),
    number("voice_active_progress_max_milliseconds", "Voice active progress max milliseconds", "voiceActiveProgressMaxMilliseconds", 0, 15000, "ms"),
    Setting("voice_delivery_mode", "Voice delivery mode", ("voiceDeliveryMode",), "select", choices=("adaptive", "early_text_with_tools", "legacy_complete")),
    number("voice_duplicate_utterance_window_milliseconds", "Voice duplicate utterance window milliseconds", "voiceDuplicateUtteranceWindowMilliseconds", 0, 10000, "ms"),
    number("instant_model_residency_seconds", "Instant model residency seconds", "instantModelResidencySeconds", 0, 3600),
    Setting("preempt_buffered_for_instant", "Preempt buffered for instant", ("preemptBufferedForInstant",), "switch"),
    number("instant_queue_reserve", "Instant queue reserve", "instantQueueReserve", 0, 32, None),
    number("buffered_preemption_retry_limit", "Buffered preemption retry limit", "bufferedPreemptionRetryLimit", 0, 20, None),
    Setting("preempt_deferred_for_instant", "Preempt deferred for instant", ("preemptDeferredForInstant",), "switch"),
    Setting("speculative_handover_enabled", "Speculative handover enabled", ("speculativeHandoverEnabled",), "switch"),
    Setting("conversation_affinity_enabled", "Conversation affinity enabled", ("conversationAffinityEnabled",), "switch"),
    number("cloud_penalty_percent", "Cloud penalty percent", "cloudPenaltyPercent", 0, 100, "%"),
    number("max_cloud_grace_milliseconds", "Max cloud grace milliseconds", "maxCloudGraceMilliseconds", 0, 10000, "ms"),
    number("local_fallback_milliseconds", "Local fallback milliseconds", "localFallbackMilliseconds", 0, 60000, "ms"),
    Setting("adaptive_first_content_enabled", "Adaptive first content enabled", ("adaptiveFirstContentEnabled",), "switch"),
    number("adaptive_first_content_max_milliseconds", "Adaptive first content max milliseconds", "adaptiveFirstContentMaxMilliseconds", 0, 60000, "ms"),
    number("voice_response_target_words", "Voice response target words", "voiceResponseTargetWords", 0, 120, None),
    number('local_generation_stall_seconds', 'Local generation stall seconds', 'localGenerationStallSeconds', 1, 120, 's'),
    number('local_maximum_execution_seconds', 'Local maximum execution seconds', 'localMaximumExecutionSeconds', 1, 3600, 's'),
    number('local_affinity_failure_tolerance', 'Local affinity failure tolerance', 'localAffinityFailureTolerance', 1, 10, None),
    number('readiness_failure_tolerance', 'Readiness failure tolerance', 'readinessFailureTolerance', 1, 10, None),
    Setting("retain_affinity_on_cloud_win", "Retain affinity on cloud win", ("retainAffinityOnCloudWin",), "switch"),
    number("handover_queue_wait_milliseconds", "Handover queue wait milliseconds", "handoverQueueWaitMilliseconds", 0, 60000, "ms"),
    number("handover_loser_warmup_milliseconds", "Handover loser warmup milliseconds", "handoverLoserWarmupMilliseconds", 0, 60000, "ms"),
    number("conversation_affinity_minutes", "Conversation affinity minutes", "conversationAffinityMinutes", 1, 240, "min"),
    Setting("history_enabled", "History enabled", ("historyEnabled",), "switch"),
    Setting("history_content_enabled", "History content enabled", ("historyContentEnabled",), "switch"),
    Setting("history_infer_conversations", "History infer conversations", ("historyInferConversations",), "switch"),
    number("history_retention_days", "History retention days", "historyRetentionDays", 1, 365, "d"),
    number("history_max_rows", "History max rows", "historyMaxRows", 100, 100000, None),
    Setting("deferred_enabled", "Deferred enabled", ("deferredEnabled",), "switch"),
    Setting("deferred_wake_at_deadline", "Deferred wake at deadline", ("deferredWakeAtDeadline",), "switch"),
    number("deferred_capacity", "Deferred capacity", "deferredCapacity", 1, 128, None),
    number("deferred_default_wait_seconds", "Deferred default wait seconds", "deferredDefaultWaitSeconds", 1, 604800),
    number("deferred_deadline_grace_seconds", "Deferred deadline grace seconds", "deferredDeadlineGraceSeconds", 1, 3600),
    number("deferred_poll_seconds", "Deferred poll seconds", "deferredPollSeconds", 1, 60),
    number("deferred_execution_timeout_seconds", "Deferred execution timeout seconds", "deferredExecutionTimeoutSeconds", 1, 1800),
    number("deferred_retention_hours", "Deferred retention hours", "deferredRetentionHours", 1, 720, "h"),
    number("deferred_max_output_tokens", "Deferred max output tokens", "deferredMaxOutputTokens", 1, 32768, None),
    number("queue_limit", "Queue limit", "queueLimit", 0, 1024, None),
    number("priority_aging_seconds", "Priority aging seconds", "priorityAgingSeconds", 1, 3600),
    Setting("default_priority", "Default priority", ("defaultPriority",), "select", choices=PRIORITIES),
    Setting("inference_enabled", "Inference enabled", ("inferenceEnabled",), "switch"),
    number("metadata_cache_seconds", "Metadata cache seconds", "metadataCacheSeconds", 0, 86400),
    number("probe_timeout_seconds", "Probe timeout seconds", "probeTimeoutSeconds", 1, 60),
    number("metadata_timeout_seconds", "Metadata timeout seconds", "metadataTimeoutSeconds", 1, 60),
    Setting("wake_enabled", "Wake enabled", ("wakeEnabled",), "switch"),
    number("wake_timeout_seconds", "Wake timeout seconds", "wakeTimeoutSeconds", 1, 1800),
    number("wake_retry_seconds", "Wake retry seconds", "wakeRetrySeconds", 1, 120),
    number("wake_poll_seconds", "Wake poll seconds", "wakePollSeconds", 1, 60),
    Setting("local_model", "Local model", ("localModel",), "text"),
    Setting("cloud_enabled", "Cloud enabled", ("cloudEnabled",), "switch"),
    Setting("cloud_native_streaming_enabled", "Cloud native streaming enabled", ("cloudNativeStreamingEnabled",), "switch"),
    number("keep_alive_seconds", "Keep alive seconds", "keepAliveSeconds", 1, 3600),
    number("warmup_context_tokens", "Warmup context tokens", "warmupContextTokens", 0, 2097152, None),
    number("warmup_timeout_seconds", "Warmup timeout seconds", "warmupTimeoutSeconds", 1, 1800),
    number("warmup_cooldown_seconds", "Warmup cooldown seconds", "warmupCooldownSeconds", 0, 3600),
    number("readiness_poll_seconds", "Readiness poll seconds", "readinessPollSeconds", 1, 60),
    number("cloud_timeout_seconds", "Cloud timeout seconds", "cloudTimeoutSeconds", 1, 3600),
    Setting("currency", "Currency", ("currency",), "select", choices=("USD", "EUR")),
    number("electricity_psu_efficiency_percent", "Electricity PSU efficiency percent", "electricityPsuEfficiencyPercent", 50, 100, "%"),
    number("usd_to_eur_rate_micros", "USD to EUR rate micros", "usdToEurRateMicros", 0, 10000000, None),
    number("cloud_daily_budget_cents", "Cloud daily budget cents", "cloudDailyBudgetCents", 0, 10000000, None),
    number("cloud_monthly_budget_cents", "Cloud monthly budget cents", "cloudMonthlyBudgetCents", 0, 10000000, None),
    number("usage_retention_days", "Usage retention days", "usageRetentionDays", 32, 366, "d"),
    number("cost_input_weight", "Cost input weight", "costInputWeight", 1, 100, None),
    Setting("automatic_pricing_enabled", "Automatic pricing enabled", ("automaticPricingEnabled",), "switch"),
    number("pricing_refresh_hours", "Pricing refresh hours", "pricingRefreshHours", 1, 168, "h"),
    number("pricing_max_age_hours", "Pricing max age hours", "pricingMaxAgeHours", 1, 720, "h"),
    number("maintenance_lease_seconds", "Maintenance lease seconds", "maintenanceLeaseSeconds", 30, 3600),
    number("windows_update_check_interval_seconds", "Windows update check interval seconds", "windowsUpdateCheckIntervalSeconds", 60, 900),
    Setting("windows_update_before_restore", "Windows update before restore", ("windowsUpdateBeforeRestore",), "switch"),
    Setting("windows_automatic_updates_enabled", "Windows automatic updates enabled", ("windowsAutomaticUpdatesEnabled",), "switch"),
    Setting("automatic_updates_enabled", "Automatic updates enabled", ("automaticUpdatesEnabled",), "switch"),
    number("update_check_interval_seconds", "Update check interval seconds", "updateCheckIntervalSeconds", 60, 86400),
    number("cloud_concurrency", "Cloud concurrency", "cloudConcurrency", 1, 64, None),
    Setting("power_management_enabled", "Power management enabled", ("powerManagementEnabled",), "switch"),
    Setting("power_restore_policy", "Power restore policy", ("powerRestorePolicy",), "select", choices=("never", "restore_sleep_only", "restore_previous")),
    number("power_idle_seconds", "Power idle seconds", "powerIdleSeconds", 10, 7200),
    number("power_minimum_awake_seconds", "Power minimum awake seconds", "powerMinimumAwakeSeconds", 0, 7200),
    number("power_agent_poll_seconds", "Power agent poll seconds", "powerAgentPollSeconds", 1, 10),
    number("power_lease_seconds", "Power lease seconds", "powerLeaseSeconds", 15, 300),
    number("power_wake_claim_seconds", "Power wake claim seconds", "powerWakeClaimSeconds", 30, 1800),
    number("power_transition_seconds", "Power transition seconds", "powerTransitionSeconds", 10, 120),
]
for profile in PROFILE_NAMES:
    # Preserve registered Balanced entity IDs/unique IDs across migration.
    legacy_name = "balanced" if profile == "interactive" else profile
    key = legacy_name.replace("-", "_")
    name = legacy_name.replace("-", " ").capitalize()
    if profile == "eventually":
        SETTINGS.extend([
            Setting("eventually_passive_seconds", "Eventually passive seconds", ("profiles", profile, "eventuallyPassiveSeconds"), "number", 0, 604800, "s"),
            Setting("eventually_grace_seconds", "Eventually grace seconds", ("profiles", profile, "eventuallyGraceSeconds"), "number", 0, 3600, "s"),
            Setting("eventually_completion_seconds", "Eventually completion seconds", ("profiles", profile, "eventuallyCompletionSeconds"), "number", 0, 3600, "s"),
            Setting("eventually_wake", "Eventually wake", ("profiles", profile, "eventuallyWake"), "select", choices=("inherit", "enabled", "disabled")),
        ])
    is_private = profile.startswith("private") or profile == "voice-private"
    if profile != "eventually":
        SETTINGS.extend([
            Setting(f"{key}_local_model_override", f"{name} local model override", ("profiles", profile, "localModelOverride"), "text"),
            Setting(f"{key}_local_pool", f"{name} local pool", ("profiles", profile, "localPool"), "text"),
            Setting(f"{key}_priority", f"{name} priority", ("profiles", profile, "priority"), "select", choices=("instant",) if profile in ("instant", "voice", "voice-private") else PRIORITIES),
            Setting(f"{key}_local_wait_seconds", f"{name} local wait seconds", ("profiles", profile, "localWaitSeconds"), "number", 1 if is_private else 0, 1800, "s"),
            Setting(f"{key}_local_maximum_execution_seconds", f"{name} local maximum execution seconds", ("profiles", profile, "localMaximumExecutionSeconds"), "number", 0, 3600, "s"),
        ])
    if profile in ("instant", "interactive", "voice", "voice-private"):
        SETTINGS.extend([
            Setting(f"{key}_cloud_penalty_percent", f"{name} cloud penalty percent", ("profiles", profile, "cloudPenaltyPercent"), "number", -1, 100, "%"),
            Setting(f"{key}_max_cloud_grace_milliseconds", f"{name} max cloud grace milliseconds", ("profiles", profile, "maxCloudGraceMilliseconds"), "number", -1, 10000, "ms"),
            Setting(f"{key}_handover_queue_wait_milliseconds", f"{name} handover queue wait milliseconds", ("profiles", profile, "handoverQueueWaitMilliseconds"), "number", -1, 60000, "ms"),
            Setting(f"{key}_local_fallback_milliseconds", f"{name} local fallback milliseconds", ("profiles", profile, "localFallbackMilliseconds"), "number", -1, 60000, "ms"),
            Setting(f"{key}_queue_first", f"{name} queue first", ("profiles", profile, "queueFirst"), "switch"),
        ])
    if not is_private:
        SETTINGS.append(Setting(f"{key}_allow_cloud", f"{name} allow cloud", ("profiles", profile, "allowCloud"), "switch"))
        SETTINGS.append(Setting(f"{key}_selection_strategy", f"{name} selection strategy", ("profiles", profile, "selectionStrategy"), "select", choices=("ordered", "cheapest", "fastest")))
        SETTINGS.append(Setting(f"{key}_cloud_timeout_seconds", f"{name} cloud timeout seconds", ("profiles", profile, "cloudTimeoutSeconds"), "number", 0, 3600, "s"))


class GatewayEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, key, name):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{REGISTERED_AUDIO_KEYS.get(key, key)}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Local First AI Gateway", manufacturer="Local First AI Gateway")


class SettingEntity(GatewayEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry, spec):
        super().__init__(entry.runtime_data.settings, entry, spec.key, spec.name)
        self.spec = spec

    @property
    def setting_path(self):
        profiles = (self.coordinator.data or {}).get("settings", {}).get("profiles", {})
        if self.spec.path[:2] == ("profiles", "interactive") and "interactive" not in profiles and "balanced" in profiles:
            return ("profiles", "balanced", *self.spec.path[2:])
        return self.spec.path

    @property
    def value(self):
        value = (self.coordinator.data or {}).get("settings", {})
        for part in self.setting_path:
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value

    @property
    def available(self):
        # Allow HA and broker releases to be installed in either order.
        return super().available and self.value is not None

    async def set_value(self, value):
        await self.coordinator.set_field(self.setting_path, value)


@dataclass(frozen=True)
class OptionSetting:
    key: str
    name: str
    option_key: str
    kind: str
    default: Any
    minimum: int = 0
    maximum: int = 0
    unit: str | None = None
    choices: tuple[str, ...] = ()
    step: int = 1
    member: str | None = None


def effective_arbitration_mode(options):
    mode = options.get(CONF_ARBITRATION_MODE)
    if mode in ("off", "dry_run", "active"):
        return mode
    return "dry_run" if options.get(CONF_ARBITRATION_DRY_RUN) else DEFAULT_ARBITRATION_MODE


OPTION_SETTINGS = [
    OptionSetting("dynamic_pinned_entities", "Pinned entities", CONF_DYNAMIC_PINNED_ENTITIES, "text", (), 1, 255),
    OptionSetting("dynamic_private_entities", "Private entities", CONF_DYNAMIC_PRIVATE_ENTITIES, "text", (), 1, 255),
    OptionSetting("voice_satellites", "Voice satellites", "voice_satellites", "text", (), 1, 255),
    OptionSetting("voice_estimate_only", "Estimated playback satellites", "voice_estimate_only", "text", (), 1, 255),
    OptionSetting("arbitration_preferred_satellites", "Preferred satellites", CONF_ARBITRATION_PREFERRED_SATELLITES, "text", (), 1, 255),
    OptionSetting("dynamic_entity_api_enabled", "Dynamic entity discovery enabled", CONF_DYNAMIC_ENTITY_API_ENABLED, "switch", False),
    OptionSetting("dynamic_tool_schema", "Dynamic tool schema", CONF_DYNAMIC_TOOL_SCHEMA, "select", DEFAULT_DYNAMIC_TOOL_SCHEMA, choices=DYNAMIC_TOOL_SCHEMAS),
    *[
        OptionSetting(
            f"{('balanced' if profile == 'interactive' else profile).replace('-', '_')}_dynamic_tool_schema",
            f"{('balanced' if profile == 'interactive' else profile).replace('-', ' ').capitalize()} dynamic tool schema",
            f"dynamic_tool_schema_{profile.replace('-', '_')}",
            "select",
            "inherit",
            choices=PROFILE_DYNAMIC_TOOL_SCHEMAS,
        )
        for profile in PROFILE_NAMES
    ],
    OptionSetting("dynamic_reference_minutes", "Dynamic reference minutes", "dynamic_reference_minutes", "number", 20, 15, 30, "min"),
    OptionSetting("dynamic_presence_entity", "Dynamic presence entity", CONF_DYNAMIC_PRESENCE_ENTITY, "text", "", 0, 255),
    OptionSetting("electricity_price_entity", "Electricity price entity", CONF_ELECTRICITY_PRICE_ENTITY, "text", "", 0, 255),
    OptionSetting("electricity_base_price_entity", "Electricity base price entity", CONF_ELECTRICITY_BASE_PRICE_ENTITY, "text", "", 0, 255),
    OptionSetting("electricity_desktop_power_entity", "Electricity desktop power entity", CONF_ELECTRICITY_DESKTOP_POWER_ENTITY, "text", "", 0, 255),
    OptionSetting("electricity_desktop_energy_entity", "Electricity desktop energy entity", CONF_ELECTRICITY_DESKTOP_ENERGY_ENTITY, "text", "", 0, 255),
    OptionSetting("electricity_house_daily_energy_entity", "Electricity house daily energy entity", CONF_ELECTRICITY_HOUSE_DAILY_ENERGY_ENTITY, "text", "", 0, 255),
    *[
        OptionSetting(f"dynamic_label_{label}", "Dynamic label " + label.replace("_", " "),
                      f"dynamic_label_{label}", "text", "ai_gateway_" + label, 1, 255)
        for label in PROTECTION_LABELS
    ],
    *[
        OptionSetting(f"dynamic_broad_off_{domain}", "Dynamic broad off " + domain.replace("_", " "),
                      "dynamic_broad_off", "switch", domain in BROAD_OFF_DOMAINS[:3], member=domain)
        for domain in BROAD_OFF_DOMAINS
    ],
    OptionSetting("dynamic_context_mode", "Dynamic context mode", CONF_DYNAMIC_CONTEXT_MODE, "select", "hybrid", choices=("hybrid", "lookup_only")),
    OptionSetting("dynamic_conversation_idle_reset_seconds", "Dynamic conversation idle reset seconds", CONF_DYNAMIC_CONVERSATION_IDLE_RESET_SECONDS, "number", DEFAULT_DYNAMIC_CONVERSATION_IDLE_RESET_SECONDS, 0, 300, "s"),
    OptionSetting("dynamic_search_limit", "Dynamic search limit", CONF_DYNAMIC_SEARCH_LIMIT, "number", 8, 1, 20, None),
    OptionSetting("dynamic_initial_context_bytes", "Dynamic initial context bytes", CONF_DYNAMIC_INITIAL_CONTEXT_BYTES, "number", 4096, 256, 8192, "B"),
    OptionSetting("dynamic_result_bytes", "Dynamic result bytes", CONF_DYNAMIC_RESULT_BYTES, "number", 8192, 1024, 32768, "B"),
    OptionSetting("dynamic_action_target_limit", "Dynamic action target limit", CONF_DYNAMIC_ACTION_TARGET_LIMIT, "number", 100, 1, 100, None),
    OptionSetting("dynamic_parallel_light_actions", "Dynamic parallel light actions", CONF_DYNAMIC_PARALLEL_LIGHT_ACTIONS, "switch", DEFAULT_DYNAMIC_PARALLEL_LIGHT_ACTIONS),
    OptionSetting("dynamic_area_hints", "Dynamic area hints", CONF_DYNAMIC_AREA_HINTS, "switch", True),
    OptionSetting("dynamic_presence_max_age_seconds", "Dynamic presence max age seconds", CONF_DYNAMIC_PRESENCE_MAX_AGE, "number", 60, 5, 600, "s"),
    OptionSetting("dynamic_history_enabled", "Dynamic entity history enabled", CONF_DYNAMIC_HISTORY_ENABLED, "switch", False),
    OptionSetting("dynamic_history_max_hours", "Dynamic history max hours", CONF_DYNAMIC_HISTORY_MAX_HOURS, "number", 24, 1, 8784, "h"),
    OptionSetting("dynamic_history_max_entities", "Dynamic history max entities", CONF_DYNAMIC_HISTORY_MAX_ENTITIES, "number", DEFAULT_DYNAMIC_HISTORY_MAX_ENTITIES, 1, 20, None),
    OptionSetting("learned_sentences_enabled", "Learned sentences enabled", CONF_LEARNED_SENTENCES_ENABLED, "switch", DEFAULT_LEARNED_SENTENCES_ENABLED),
    OptionSetting("learned_sentences_min_observations", "Learned sentences min observations", CONF_LEARNED_SENTENCES_MIN_OBSERVATIONS, "number", DEFAULT_LEARNED_SENTENCES_MIN_OBSERVATIONS, 1, 10, None),
    OptionSetting("learned_sentences_allow_scenes_scripts", "Learned sentences allow scenes scripts", CONF_LEARNED_SENTENCES_ALLOW_SCENES_SCRIPTS, "switch", DEFAULT_LEARNED_SENTENCES_ALLOW_SCENES_SCRIPTS),
    OptionSetting("learned_sentences_allow_parameterized", "Learned sentences allow parameterized", CONF_LEARNED_SENTENCES_ALLOW_PARAMETERIZED, "switch", DEFAULT_LEARNED_SENTENCES_ALLOW_PARAMETERIZED),
    OptionSetting("learned_sentences_allow_aliases", "Learned sentences allow aliases", CONF_LEARNED_SENTENCES_ALLOW_ALIASES, "switch", DEFAULT_LEARNED_SENTENCES_ALLOW_ALIASES),
    OptionSetting("learned_sentences_max_alias_length", "Learned sentences max alias length", CONF_LEARNED_SENTENCES_MAX_ALIAS_LENGTH, "number", DEFAULT_LEARNED_SENTENCES_MAX_ALIAS_LENGTH, 10, 80, None),
    OptionSetting("learned_sentences_dismiss_snooze_days", "Learned sentences dismiss snooze days", CONF_LEARNED_SENTENCES_DISMISS_SNOOZE_DAYS, "number", DEFAULT_LEARNED_SENTENCES_DISMISS_SNOOZE_DAYS, 1, 365, "d"),
    OptionSetting("learned_sentences_observation_retention_days", "Learned sentences observation retention days", CONF_LEARNED_SENTENCES_OBSERVATION_RETENTION_DAYS, "number", DEFAULT_LEARNED_SENTENCES_OBSERVATION_RETENTION_DAYS, 1, 365, "d"),
    OptionSetting("learned_sentences_max_observations", "Learned sentences max observations", CONF_LEARNED_SENTENCES_MAX_OBSERVATIONS, "number", DEFAULT_LEARNED_SENTENCES_MAX_OBSERVATIONS, 50, 2000, None, step=50),
    OptionSetting("learned_sentences_max_approved_rules", "Learned sentences max approved rules", CONF_LEARNED_SENTENCES_MAX_APPROVED_RULES, "number", DEFAULT_LEARNED_SENTENCES_MAX_APPROVED_RULES, 10, 500, None, step=10),
    OptionSetting("learned_sentences_max_steps_per_rule", "Learned sentences max steps per rule", CONF_LEARNED_SENTENCES_MAX_STEPS_PER_RULE, "number", DEFAULT_LEARNED_SENTENCES_MAX_STEPS_PER_RULE, 1, 20, None),
    OptionSetting("learned_sentences_min_content_words", "Learned sentences min content words", CONF_LEARNED_SENTENCES_MIN_CONTENT_WORDS, "number", DEFAULT_LEARNED_SENTENCES_MIN_CONTENT_WORDS, 1, 6, None),
    OptionSetting("learned_sentences_min_utterance_chars", "Learned sentences min utterance chars", CONF_LEARNED_SENTENCES_MIN_UTTERANCE_CHARS, "number", DEFAULT_LEARNED_SENTENCES_MIN_UTTERANCE_CHARS, 3, 40, None),
    OptionSetting("learned_sentences_max_utterance_chars", "Learned sentences max utterance chars", CONF_LEARNED_SENTENCES_MAX_UTTERANCE_CHARS, "number", DEFAULT_LEARNED_SENTENCES_MAX_UTTERANCE_CHARS, 40, 300, None, step=10),
    OptionSetting("learned_sentences_turn_commit_delay_ms", "Learned sentences turn commit delay ms", CONF_LEARNED_SENTENCES_TURN_COMMIT_DELAY_MS, "number", DEFAULT_LEARNED_SENTENCES_TURN_COMMIT_DELAY_MS, 250, 10000, "ms", step=250),
    OptionSetting("learned_sentences_temp_min", "Learned sentences temp min", CONF_LEARNED_SENTENCES_TEMP_MIN, "number", DEFAULT_LEARNED_SENTENCES_TEMP_MIN, 0, 25, "°C"),
    OptionSetting("learned_sentences_temp_max", "Learned sentences temp max", CONF_LEARNED_SENTENCES_TEMP_MAX, "number", DEFAULT_LEARNED_SENTENCES_TEMP_MAX, 20, 45, "°C"),
    OptionSetting("learned_sentences_advisor_enabled", "Learned sentences advisor enabled", CONF_LEARNED_SENTENCES_ADVISOR_ENABLED, "switch", DEFAULT_LEARNED_SENTENCES_ADVISOR_ENABLED),
    OptionSetting("learned_sentences_advisor_hour", "Learned sentences advisor hour", CONF_LEARNED_SENTENCES_ADVISOR_HOUR, "number", DEFAULT_LEARNED_SENTENCES_ADVISOR_HOUR, -1, 23, "h"),
    OptionSetting("learned_sentences_advisor_lookback_days", "Learned sentences advisor lookback days", CONF_LEARNED_SENTENCES_ADVISOR_LOOKBACK_DAYS, "number", DEFAULT_LEARNED_SENTENCES_ADVISOR_LOOKBACK_DAYS, 1, 90, "d"),
    OptionSetting("learned_sentences_advisor_max_phrases", "Learned sentences advisor max phrases", CONF_LEARNED_SENTENCES_ADVISOR_MAX_PHRASES, "number", DEFAULT_LEARNED_SENTENCES_ADVISOR_MAX_PHRASES, 5, 100, None, step=5),
    OptionSetting("learned_sentences_advisor_max_tips", "Learned sentences advisor max tips", CONF_LEARNED_SENTENCES_ADVISOR_MAX_TIPS, "number", DEFAULT_LEARNED_SENTENCES_ADVISOR_MAX_TIPS, 0, 10, None),
    OptionSetting("learned_sentences_advisor_wait_seconds", "Learned sentences advisor wait seconds", CONF_LEARNED_SENTENCES_ADVISOR_WAIT_SECONDS, "number", DEFAULT_LEARNED_SENTENCES_ADVISOR_WAIT_SECONDS, 300, 86400, "s", step=300),
    OptionSetting("learned_sentences_advisor_wake_at_deadline", "Learned sentences advisor wake at deadline", CONF_LEARNED_SENTENCES_ADVISOR_WAKE_AT_DEADLINE, "switch", DEFAULT_LEARNED_SENTENCES_ADVISOR_WAKE_AT_DEADLINE),
    OptionSetting("voice_progress_cue_threshold_ms", "Voice progress cue threshold", CONF_VOICE_PROGRESS_CUE_THRESHOLD_MS, "number", DEFAULT_VOICE_PROGRESS_CUE_THRESHOLD_MS, 0, 15000, "ms", step=100),
    OptionSetting("voice_progress_cue_sound", "Voice progress cue sound", CONF_VOICE_PROGRESS_CUE_SOUND, "select", DEFAULT_VOICE_PROGRESS_CUE_SOUND, choices=VOICE_PROGRESS_CUE_SOUNDS),
    OptionSetting("voice_extended_events", "Voice extended run events", "voice_extended_events", "switch", False),
    OptionSetting("audio_cloud_stt_when_asleep", "Audio Home Assistant Link STT when PC asleep", CONF_AUDIO_CLOUD_STT_WHEN_ASLEEP, "switch", DEFAULT_AUDIO_CLOUD_STT_WHEN_ASLEEP),
    OptionSetting("arbitration_mode", "Satellite arbitration mode", CONF_ARBITRATION_MODE, "select", DEFAULT_ARBITRATION_MODE, choices=("off", "dry_run", "active")),
    OptionSetting("arbitration_timing", "Satellite arbitration timing", CONF_ARBITRATION_TIMING, "select", DEFAULT_ARBITRATION_TIMING, choices=ARBITRATION_TIMING_MODES),
    OptionSetting("arbitration_endpoint_sibling_grace_ms", "Satellite arbitration endpoint sibling grace ms", CONF_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS, "number", DEFAULT_ARBITRATION_ENDPOINT_SIBLING_GRACE_MS, 0, 3000, "ms", step=50),
    OptionSetting("arbitration_endpoint_wait_ms", "Satellite arbitration endpoint wait ms", CONF_ARBITRATION_ENDPOINT_WAIT_MS, "number", DEFAULT_ARBITRATION_ENDPOINT_WAIT_MS, 0, 5000, "ms", step=50),
    OptionSetting("arbitration_endpoint_prune_losers", "Satellite arbitration endpoint prune losers", CONF_ARBITRATION_ENDPOINT_PRUNE_LOSERS, "switch", DEFAULT_ARBITRATION_ENDPOINT_PRUNE_LOSERS),
    OptionSetting("arbitration_window_ms", "Satellite arbitration window ms", CONF_ARBITRATION_WINDOW_MS, "number", DEFAULT_ARBITRATION_WINDOW_MS, 0, 500, "ms"),
    OptionSetting("arbitration_presence_mode", "Satellite arbitration presence mode", CONF_ARBITRATION_PRESENCE_MODE, "select", DEFAULT_ARBITRATION_PRESENCE_MODE, choices=("off", "occupancy_then_presence", "presence_only")),
    OptionSetting("arbitration_presence_entity", "Satellite arbitration presence entity", CONF_ARBITRATION_PRESENCE_ENTITY, "text", "", 0, 255),
    OptionSetting("arbitration_presence_max_age_seconds", "Satellite arbitration presence max age seconds", CONF_ARBITRATION_PRESENCE_MAX_AGE, "number", DEFAULT_ARBITRATION_PRESENCE_MAX_AGE, 5, 600, "s"),
    OptionSetting("arbitration_audio_enabled", "Satellite arbitration audio enabled", CONF_ARBITRATION_AUDIO_ENABLED, "switch", DEFAULT_ARBITRATION_AUDIO_ENABLED),
    OptionSetting("arbitration_audio_wait_ms", "Satellite arbitration audio wait ms", CONF_ARBITRATION_AUDIO_WAIT_MS, "number", DEFAULT_ARBITRATION_AUDIO_WAIT_MS, 0, 5000, "ms", step=50),
    OptionSetting("arbitration_audio_tie_epsilon_db", "Satellite arbitration audio tie epsilon dB", CONF_ARBITRATION_AUDIO_TIE_EPSILON_DB, "number", DEFAULT_ARBITRATION_AUDIO_TIE_EPSILON_DB, 0, 20, "dB", step=1),
    OptionSetting("arbitration_audio_snr_weight_percent", "Satellite arbitration audio SNR weight percent", CONF_ARBITRATION_AUDIO_SNR_WEIGHT_PERCENT, "number", DEFAULT_ARBITRATION_AUDIO_SNR_WEIGHT_PERCENT, 50, 200, "%", step=5),
    OptionSetting("arbitration_audio_snr_cap_db", "Satellite arbitration audio SNR cap dB", CONF_ARBITRATION_AUDIO_SNR_CAP_DB, "number", DEFAULT_ARBITRATION_AUDIO_SNR_CAP_DB, 12, 48, "dB", step=2),
    OptionSetting("arbitration_audio_level_weight_percent", "Satellite arbitration audio level weight percent", CONF_ARBITRATION_AUDIO_LEVEL_WEIGHT_PERCENT, "number", DEFAULT_ARBITRATION_AUDIO_LEVEL_WEIGHT_PERCENT, 0, 100, "%", step=5),
    OptionSetting("arbitration_audio_min_speech_ms", "Satellite arbitration audio min speech ms", CONF_ARBITRATION_AUDIO_MIN_SPEECH_MS, "number", DEFAULT_ARBITRATION_AUDIO_MIN_SPEECH_MS, 240, 1000, "ms", step=20),
    OptionSetting("arbitration_audio_min_quiet_ms", "Satellite arbitration audio min quiet ms", CONF_ARBITRATION_AUDIO_MIN_QUIET_MS, "number", DEFAULT_ARBITRATION_AUDIO_MIN_QUIET_MS, 240, 4000, "ms", step=20),
    OptionSetting("arbitration_audio_monitor_max_ms", "Satellite arbitration audio monitor max ms", CONF_ARBITRATION_AUDIO_MONITOR_MAX_MS, "number", DEFAULT_ARBITRATION_AUDIO_MONITOR_MAX_MS, 400, 3000, "ms", step=100),
    OptionSetting("arbitration_audio_noise_floor_dbfs", "Satellite arbitration audio noise floor dBFS", CONF_ARBITRATION_AUDIO_NOISE_FLOOR_DBFS, "number", DEFAULT_ARBITRATION_AUDIO_NOISE_FLOOR_DBFS, -80, -30, "dBFS", step=1),
    OptionSetting("performance_report_days", "Performance report days", "performance_report_days", "number", 90, 1, 730, "d"),
    OptionSetting("performance_comparison_min_samples", "Performance comparison min samples", "performance_comparison_min_samples", "number", 30, 1, 10000, None),
    OptionSetting("performance_advice_enabled", "Performance advice enabled", "performance_advice_enabled", "switch", True),
    OptionSetting("performance_advice_min_samples", "Performance advice min samples", "performance_advice_min_samples", "number", 10, 1, 10000, None),
    OptionSetting("performance_advice_min_matches", "Performance advice min matches", "performance_advice_min_matches", "number", 3, 1, 10000, None),
    OptionSetting("performance_advice_min_percent", "Performance advice min percent", "performance_advice_min_percent", "number", 20, 1, 100, "%"),
    OptionSetting("performance_moderate_min_samples", "Performance moderate min samples", "performance_moderate_min_samples", "number", 30, 1, 10000, None),
    OptionSetting("performance_moderate_min_matches", "Performance moderate min matches", "performance_moderate_min_matches", "number", 8, 1, 10000, None),
    OptionSetting("queue_polling_interval", "Queue polling interval", CONF_QUEUE_INTERVAL, "number", DEFAULT_QUEUE_INTERVAL, 2, 300, "s"),
    OptionSetting("settings_polling_interval", "Settings polling interval", CONF_SETTINGS_INTERVAL, "number", DEFAULT_SETTINGS_INTERVAL, 5, 300, "s"),
    OptionSetting("status_polling_interval", "Status polling interval", CONF_STATUS_INTERVAL, "number", DEFAULT_STATUS_INTERVAL, 5, 300, "s"),
]


class OptionSettingEntity(Entity):
    """HA-local config entity backed by config_entry.options for dashboard control."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, entry, spec: OptionSetting):
        self._entry = entry
        self.spec = spec
        self._attr_unique_id = f"{entry.entry_id}_opt_{spec.key}"
        self._attr_name = spec.name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Local First AI Gateway",
            manufacturer="Local First AI Gateway",
        )

    @property
    def available(self):
        if (
            self.spec.option_key == CONF_DYNAMIC_PARALLEL_LIGHT_ACTIONS
            and is_v2_tool_schema(effective_dynamic_tool_schema(self._entry.options))
        ):
            return False
        return super().available

    @property
    def extra_state_attributes(self):
        if self.spec.option_key == CONF_DYNAMIC_PARALLEL_LIGHT_ACTIONS:
            schema = effective_dynamic_tool_schema(self._entry.options)
            disabled = is_v2_tool_schema(schema)
            return {
                "applies_to_schemas": ["simple", "standard"],
                "active_tool_schema": schema,
                "disabled_by_tool_schema": disabled,
                "reason": (
                    "Applies only to Simple and Standard (v1) tool schemas; Extended (v2) already dispatches control actions in parallel."
                    if disabled
                    else "Runs immediate turn_on/turn_off across distinct lights concurrently (max 4 total, 1 per bridge) on Simple/Standard (v1) schemas."
                ),
            }
        return super().extra_state_attributes

    @property
    def value(self):
        options = self._entry.options
        key = self.spec.option_key
        if key == CONF_ARBITRATION_MODE:
            return effective_arbitration_mode(options)
        if key == CONF_DYNAMIC_TOOL_SCHEMA:
            return effective_dynamic_tool_schema(options)
        if key == CONF_DYNAMIC_PARALLEL_LIGHT_ACTIONS and is_v2_tool_schema(effective_dynamic_tool_schema(options)):
            return False
        if self.spec.member is not None:
            return self.spec.member in options.get(key, BROAD_OFF_DOMAINS[:3])
        if key == CONF_DYNAMIC_HISTORY_ENABLED and key not in options:
            return options.get("dynamic_history_enabled_public", self.spec.default)
        return options.get(key, self.spec.default)

    async def async_added_to_hass(self):
        self.async_on_remove(self._entry.add_update_listener(self._options_updated))

    async def _options_updated(self, _hass, _entry):
        self.async_write_ha_state()

    async def _require_admin(self):
        if self._context and self._context.user_id:
            user = await self.hass.auth.async_get_user(self._context.user_id)
            if user is None or not user.is_admin:
                raise HomeAssistantError("Changing this setting requires an administrator.")

    async def set_value(self, value):
        key = self.spec.option_key
        # These controls can weaken Assist protections. Keep the former
        # administrator check for edits made by signed-in users.
        if (
            key in (CONF_DYNAMIC_TOOL_SCHEMA, "dynamic_api_v2", "dynamic_broad_off")
            or key.startswith("dynamic_tool_schema_")
            or key.startswith("dynamic_label_")
            or key.startswith("learned_sentences_")
        ):
            await self._require_admin()
        if key == CONF_DYNAMIC_PARALLEL_LIGHT_ACTIONS and value and is_v2_tool_schema(effective_dynamic_tool_schema(self._entry.options)):
            raise HomeAssistantError(
                "Parallel light actions only applies to Simple and Standard (v1) tool schemas. "
                "Extended (v2) already dispatches control actions in parallel."
            )
        updated = dict(self._entry.options)
        if self.spec.member is not None:
            # Merge into the latest selection, including an explicitly empty list.
            members = set(updated.get(key, BROAD_OFF_DOMAINS[:3]))
            if value:
                members.add(self.spec.member)
            else:
                members.discard(self.spec.member)
            value = [domain for domain in BROAD_OFF_DOMAINS if domain in members]
        if key == CONF_ARBITRATION_MODE:
            updated[CONF_ARBITRATION_DRY_RUN] = value == "dry_run"
        if key == CONF_DYNAMIC_TOOL_SCHEMA:
            updated["dynamic_api_v2"] = is_v2_tool_schema(value)
            if is_v2_tool_schema(value):
                updated[CONF_DYNAMIC_PARALLEL_LIGHT_ACTIONS] = False
        updated[key] = value
        self.hass.config_entries.async_update_entry(self._entry, options=updated)
        self.async_write_ha_state()
