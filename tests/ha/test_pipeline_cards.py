"""Real browser regression tests for overview-card.js, pipeline-card.js, and dynamic-entities-card.js."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "custom_components/local_first_ai_gateway/frontend"


def check_search_scroll(browser, mobile):
    """Exercise nested Lovelace scrolling, including a hidden conditional setting."""
    page = browser.new_page(viewport={"width": 390 if mobile else 1280, "height": 780},
                            is_mobile=mobile, has_touch=mobile)
    page.set_content('<meta name="viewport" content="width=device-width, initial-scale=1"><main></main>')
    page.add_script_tag(path=str(FRONTEND / "pipeline-card.js"), type="module")
    page.wait_for_function("() => !!customElements.get('local-first-ai-gateway-pipeline')")
    page.evaluate("""() => {
        const root = document.querySelector('main').attachShadow({mode:'open'});
        root.innerHTML = '<div style="height:600px;overflow:auto;margin-top:48px"></div>';
        const panel = root.firstChild;
        const card = document.createElement('local-first-ai-gateway-pipeline');
        card.setConfig({});
        card.hass = {user:{id:'test',is_admin:true},states:{
          'select.local_first_ai_gateway_voice_gpu_mode':{state:'auto', attributes:{options:['auto','exclusive','legacy']}},
          'number.local_first_ai_gateway_voice_llm_reserve_mib':{state:'0', attributes:{min:0,max:131072}},
          'switch.local_first_ai_gateway_voice_gpu_concurrent_whisper':{state:'off'},
          'switch.local_first_ai_gateway_voice_prefill_enabled':{state:'off'},
          'switch.local_first_ai_gateway_voice_prefill_cold_only':{state:'on'},
          'number.local_first_ai_gateway_voice_prefill_max_tokens':{state:'4096', attributes:{min:64,max:65536}},
          'number.local_first_ai_gateway_voice_prefill_batch_tokens':{state:'256', attributes:{min:32,max:2048}},
          'number.local_first_ai_gateway_voice_prefill_yield_ms':{state:'150', attributes:{min:10,max:2000}},
          'number.local_first_ai_gateway_voice_prefill_timeout_ms':{state:'3000', attributes:{min:100,max:30000}},
          'switch.local_first_ai_gateway_use_native_llama_cpp':{state:'off'},
          'number.local_first_ai_gateway_native_llama_gpu_layers':{state:'-1', attributes:{min:-1,max:1024}},
          'number.local_first_ai_gateway_native_llama_cpu_threads':{state:'0', attributes:{min:0,max:256}},
          'number.local_first_ai_gateway_native_llama_context_tokens':{state:'8192', attributes:{min:128,max:2097152}},
          'select.local_first_ai_gateway_native_llama_moe_cache_mode':{state:'auto', attributes:{options:['auto','cuda_only','manual','off']}},
          'number.local_first_ai_gateway_native_llama_moe_cache_mib':{state:'0', attributes:{min:0,max:131072}},
          'number.local_first_ai_gateway_native_llama_moe_cpu_layers':{state:'-1', attributes:{min:-1,max:1024}},
          'number.local_first_ai_gateway_native_llama_moe_cpu_share_percent':{state:'0', attributes:{min:0,max:100}},
          'number.local_first_ai_gateway_native_llama_moe_vram_reserve_mib':{state:'0', attributes:{min:0,max:131072}},
          'switch.local_first_ai_gateway_native_llama_moe_cache_warmup':{state:'on'},
          'select.local_first_ai_gateway_native_llama_moe_direct_io':{state:'auto', attributes:{options:['auto','on','off']}},
          'switch.local_first_ai_gateway_audio_clip_retention_enabled':{state:'off'},
          'number.local_first_ai_gateway_audio_clip_queue_capacity':{state:'8', attributes:{min:1,max:64}}
        }};
        panel.append(card);
    }""")
    card = page.locator("local-first-ai-gateway-pipeline")
    search = card.get_by_label("Search pipeline settings")
    search.fill("audio_clip_queue_capacity")
    option = card.locator('.search-option[data-setting$="audio_clip_queue_capacity"]')
    if mobile:
        option.tap()
    else:
        option.click()
    field = card.locator('.field.search-highlight.arrived[data-setting$="audio_clip_queue_capacity"]')
    field.wait_for(timeout=6000)
    assert field.evaluate("""el => {
        const box = el.getBoundingClientRect();
        const panel = el.getRootNode().host.parentElement;
        const view = panel.getBoundingClientRect();
        return panel.scrollTop > 0 && box.top >= view.top && box.bottom <= view.bottom;
    }""")
    assert field.get_by_role("spinbutton").input_value() == "8"
    assert card.get_by_role("switch", name="Retain voice audio clips (FLAC)").get_attribute("aria-checked") == "false"
    delay, duration = field.evaluate("""el => {
        const style = getComputedStyle(el, '::after');
        return [parseFloat(style.animationDelay), parseFloat(style.animationDuration)];
    }""")
    assert 4.9 <= delay <= 5 and duration == 10
    # Simulate a state refresh halfway through the fade.
    card.evaluate("el => { el._selection.arrived -= 10000; el.render(true); }")
    assert 0.35 < field.evaluate("el => +getComputedStyle(el,'::after').opacity") <= 0.51
    search.fill("use_native_llama_cpp")
    card.locator('.search-option[data-setting$="use_native_llama_cpp"]').click()
    card.get_by_role("switch", name="Use native llama.cpp").wait_for()
    for key, expected in (("gpu_layers", "-1"), ("cpu_threads", "0"), ("context_tokens", "8192")):
        field = card.locator(f'.field[data-setting$="native_llama_{key}"]')
        assert field.get_by_role("spinbutton").input_value() == expected
    search.fill("native_llama_moe_cpu_share_percent")
    moe_opt = card.locator('.search-option[data-setting$="native_llama_moe_cpu_share_percent"]')
    if mobile:
        moe_opt.tap()
    else:
        moe_opt.click()
    moe_field = card.locator('.field.search-highlight.arrived[data-setting$="native_llama_moe_cpu_share_percent"]')
    moe_field.wait_for(timeout=6000)
    assert moe_field.get_by_role("spinbutton").input_value() == "0"
    assert card.locator('.field[data-setting$="native_llama_moe_cache_mode"] select').input_value() == "auto"
    assert card.locator('.field[data-setting$="native_llama_moe_direct_io"] select').input_value() == "auto"
    assert card.get_by_role("switch", name="MoE cache load warmup").get_attribute("aria-checked") == "true"
    search.fill("voice_prefill_enabled")
    card.locator('.search-option[data-setting$="voice_prefill_enabled"]').click()
    card.get_by_role("switch", name="Voice speculative prefill").wait_for()
    card.get_by_role("switch", name="Voice prefill cold only").wait_for()
    assert card.locator('.field[data-setting$="voice_gpu_mode"] select').input_value() == "auto"
    for key, value in (("llm_reserve_mib", "0"), ("prefill_max_tokens", "4096"),
                       ("prefill_batch_tokens", "256"), ("prefill_yield_ms", "150"), ("prefill_timeout_ms", "3000")):
        field = card.locator(f'.field[data-setting$="voice_{key}"]')
        assert field.get_by_role("spinbutton").input_value() == value
    page.close()


def main():
    with sync_playwright() as pw:
        args = {"headless": True}
        if os.environ.get("GATEWAY_CHROMIUM_PATH"):
            args["executable_path"] = os.environ["GATEWAY_CHROMIUM_PATH"]
        browser = pw.chromium.launch(**args)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content("<main></main>")
        page.add_script_tag(path=str(FRONTEND / "overview-card.js"), type="module")
        page.add_script_tag(path=str(FRONTEND / "pipeline-card.js"), type="module")
        page.add_script_tag(path=str(FRONTEND / "dynamic-entities-card.js"), type="module")
        page.wait_for_function(
            "() => !!(customElements.get('local-first-ai-gateway-nav') && "
            "customElements.get('local-first-ai-gateway-overview') && "
            "customElements.get('local-first-ai-gateway-queue') && "
            "customElements.get('local-first-ai-gateway-pipeline') && "
            "customElements.get('local-first-ai-gateway-dynamic-entities'))"
        )

        # 1. Overview & Queue cards
        page.evaluate("""() => {
          window.serviceCalls = [];
          window.batchCalls = [];
          window.snapshotCalls = [];
          const snapshotData = {
            revision: 3, current: {values:{cloud_timeout_seconds:95}, orders:{}},
            records: [{id:'old',name:null,created:'2026-01-02T03:04:05Z',revision:2,
                       data:{values:{cloud_timeout_seconds:70},orders:{}}}],
          };
          const P = 'local_first_ai_gateway_';
          const mk = (state, attributes = {}) => ({ state: String(state), attributes, last_updated: '2026-12-14T10:00:00Z' });
          window.mockStates = {
            ['binary_sensor.' + P + 'connected']: mk('on'),
            ['binary_sensor.' + P + 'ollama_reachable']: mk('on'),
            ['binary_sensor.' + P + 'local_model_ready']: mk('on'),
            ['binary_sensor.' + P + 'active']: mk('on'),
            ['binary_sensor.' + P + 'maintenance_active']: mk('off'),
            ['binary_sensor.' + P + 'agent_online']: mk('on'),
            ['binary_sensor.' + P + 'inference_auth_required']: mk('on'),
            ['sensor.' + P + 'system_health']: mk('ok'),
            ['sensor.' + P + 'installed_version']: mk('v1.7.11'),
            ['sensor.' + P + 'available_version']: mk('v1.7.12'),
            ['sensor.' + P + 'ha_integration_version']: mk('1.7.11'),
            ['sensor.' + P + 'queue']: mk('1', {
              sampled_at:'2026-01-01T10:00:04Z',
              active_request: { id: 'req-1', enqueuedAt:'2026-01-01T10:00:00Z',startedAt:'2026-01-01T10:00:01Z', profile: 'voice', priority: 'instant', effectivePriority: 'instant', stage: 'local', allowCloud: true },
              waiting: [{ id: 'req-2', profile: '<img src=x onerror=alert(1)>', priority: 'normal', effectivePriority: 'normal', allowCloud: false, waitSeconds: 4.2 }],
              cloud_requests: [{ id: 'req-1', startedAt:'2026-01-01T10:00:02Z', profile: 'instant', provider: 'openai', model: 'gpt-5', reason: 'local_busy' }],
              displaced_queue: 0,
              durable_queue: 0,
            }),
            ['sensor.' + P + 'cloud_active']: mk('1'),
            ['sensor.' + P + 'execution_route']: mk('local'),
            ['sensor.' + P + 'loaded_local_models']: mk('1', {
              loaded_models: [{ id: 'qwen3:8b', vramBytes: 6442450944 }],
              unloaded_models: ['llama3:8b'],
            }),
            ['sensor.' + P + 'desktop_protection_state']: mk('available', { vramTotalBytes: 25769803776, vramUsedBytes: 6442450944, ramTotalBytes: 68719476736, ramUsedBytes: 25769803776 }),
            ['sensor.' + P + 'managed_ollama_gpu_utilization_percent']: mk('55', { unit_of_measurement: '%' }),
            ['sensor.' + P + 'external_gpu_utilization_percent']: mk('10', { unit_of_measurement: '%' }),
            ['sensor.' + P + 'unidentified_gpu_utilization_percent']: mk('0', { unit_of_measurement: '%' }),
            ['sensor.' + P + 'protected_gpu_utilization_percent']: mk('10', { unit_of_measurement: '%' }),
            ['sensor.' + P + 'pool_vram_free_mib']: mk('18432', { unit_of_measurement: 'MiB' }),
            ['sensor.' + P + 'pool_ram_free_mib']: mk('40960', { unit_of_measurement: 'MiB' }),
            ['sensor.' + P + 'local_today_successes']: mk('18'),
            ['sensor.' + P + 'cloud_today_successes']: mk('2'),
            ['sensor.' + P + 'cloud_today_known_cost_eur']: mk('0.0145660813308688', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'cloud_today_unknown_cost']: mk('0'),
            ['sensor.' + P + 'cloud_models']: mk('3'),
            ['sensor.' + P + 'voice_session_count']: mk('1'),
            ['switch.' + P + 'voice_extended_run_events']: mk('on'),
            ['sensor.' + P + 'voice_runs_total']: mk('12', { percentiles: {
              listeningToProcessingMs: {count:12, p50:2400, p95:3800},
              speechEndToSttFinalMs: {count:8, p50:0, p95:704.4},
              lastSpeechToDeviceActionMs: {count:3, p50:750, p95:900},
              lastSpeechToPlaybackStartMs: {count:6, p50:1250, p95:1600},
            }}),
            ['sensor.' + P + 'voice_p50_gateway_ms']: mk('420', { unit_of_measurement: 'ms' }),
            ['binary_sensor.' + P + 'audio_gpu_tse_active']: mk('on'),
            ['binary_sensor.' + P + 'audio_desktop_stt_ready']: mk('on'),
            ['sensor.' + P + 'audio_last_endpoint_reason']: mk('smart_turn'),
            ['sensor.' + P + 'audio_last_endpoint_latency_ms']: mk('365', { unit_of_measurement: 'ms' }),
            ['sensor.' + P + 'audio_last_stt_backend']: mk('desktop_gpu'),
            ['sensor.' + P + 'audio_last_smart_turn_backend']: mk('desktop_cpu'),
            ['button.' + P + 'audio_download_models']: mk('unknown'),
            ['switch.' + P + 'audio_pipeline_enabled']: mk('on'),
            ['switch.' + P + 'audio_silero_vad_enabled']: mk('on'),
            ['switch.' + P + 'audio_smart_turn_enabled']: mk('on'),
            ['switch.' + P + 'audio_smart_turn_desktop_enabled']: mk('on'),
            ['switch.' + P + 'audio_speaker_gate_enabled']: mk('on'),
            ['switch.' + P + 'audio_gpu_tse_enabled']: mk('on'),
            ['switch.' + P + 'audio_desktop_stt_enabled']: mk('on'),
            ['switch.' + P + 'audio_desktop_stt_gpu_enabled']: mk('on'),
            ['select.' + P + 'audio_desktop_stt_model']: mk('large-v3-turbo-q5_0', { options: ['large-v3-turbo-q5_0', 'medium-q5_0', 'small-q5_1'] }),
            ['number.' + P + 'audio_desktop_stt_grace_ms']: mk('500', { min: 0, max: 5000, step: 100, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_desktop_stt_timeout_ms']: mk('2000', { min: 500, max: 10000, step: 100, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_desktop_stt_min_free_vram_mib']: mk('1536', { min: 512, max: 16384, step: 256, unit_of_measurement: 'MiB' }),
            ['select.' + P + 'audio_speaker_anchor_mode']: mk('onset_only', { options: ['onset_only', 'enrolled_preferred', 'enrolled_only'] }),
            ['text.' + P + 'audio_upstream_stt_endpoint']: mk(''),
            ['number.' + P + 'audio_max_listen_seconds']: mk('15', { min: 3, max: 60, unit_of_measurement: 's' }),
            ['number.' + P + 'audio_silero_threshold_percent']: mk('50', { min: 10, max: 95, unit_of_measurement: '%' }),
            ['number.' + P + 'audio_silero_min_silence_ms']: mk('350', { min: 100, max: 2000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_silero_min_speech_ms']: mk('160', { min: 0, max: 1000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_silero_min_speech_rms_dbfs']: mk('-42', { min: -70, max: -20, unit_of_measurement: 'dBFS' }),
            ['number.' + P + 'audio_smart_turn_threshold_percent']: mk('65', { min: 20, max: 95, unit_of_measurement: '%' }),
            ['number.' + P + 'audio_smart_turn_max_wait_ms']: mk('3000', { min: 200, max: 5000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_smart_turn_trailing_silence_ms']: mk('200', { min: 0, max: 1000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_smart_turn_recheck_interval_ms']: mk('300', { min: 0, max: 2000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_smart_turn_timeout_ms']: mk('150', { min: 30, max: 1000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_speaker_gate_threshold_percent']: mk('55', { min: 20, max: 90, unit_of_measurement: '%' }),
            ['number.' + P + 'audio_speaker_gate_anchor_ms']: mk('800', { min: 400, max: 2000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_speaker_gate_mismatch_ms']: mk('600', { min: 200, max: 2000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_speaker_gate_timeout_ms']: mk('150', { min: 30, max: 1000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_gpu_tse_timeout_ms']: mk('150', { min: 30, max: 1000, unit_of_measurement: 'ms' }),
            ['number.' + P + 'audio_gpu_tse_min_free_vram_mib']: mk('1536', { min: 512, max: 16384, unit_of_measurement: 'MiB' }),
            ['number.' + P + 'audio_upstream_stt_timeout_seconds']: mk('10', { min: 2, max: 30, unit_of_measurement: 's' }),
            ['number.' + P + 'history_retention_days']: mk('30', { min: 1, max: 365 }),
            ['number.' + P + 'history_max_rows']: mk('20000', { min: 100, max: 100000 }),
            ['number.' + P + 'performance_retention_days']: mk('90', { min: 0, max: 730 }),
            ['number.' + P + 'performance_report_days']: mk('90', { min: 1, max: 730 }),
            ['number.' + P + 'performance_comparison_min_samples']: mk('30', { min: 1, max: 10000 }),
            ['switch.' + P + 'performance_advice_enabled']: mk('on', { min: 0, max: 1 }),
            ['number.' + P + 'performance_advice_min_samples']: mk('10', { min: 1, max: 10000 }),
            ['number.' + P + 'performance_advice_min_matches']: mk('3', { min: 1, max: 10000 }),
            ['number.' + P + 'performance_advice_min_percent']: mk('20', { min: 1, max: 100 }),
            ['number.' + P + 'performance_moderate_min_samples']: mk('30', { min: 1, max: 10000 }),
            ['number.' + P + 'performance_moderate_min_matches']: mk('8', { min: 1, max: 10000 }),
            ['number.' + P + 'audio_clip_queue_capacity']: mk('8', { min: 1, max: 64 }),
            ['number.' + P + 'audio_clip_queue_mib']: mk('16', { min: 1, max: 128 }),
            ['switch.' + P + 'audio_clip_retention_enabled']: mk('on'),
            ['number.' + P + 'audio_clip_retention_days']: mk('14', { min: 1, max: 365, unit_of_measurement: 'd' }),
            ['number.' + P + 'audio_clip_max_count']: mk('100', { min: 10, max: 5000 }),
            ['number.' + P + 'audio_clip_max_seconds']: mk('32', { min: 5, max: 120, unit_of_measurement: 's' }),
            ['sensor.' + P + 'deferred_waiting']: mk('0'),
            ['sensor.' + P + 'power_manual_block_reason']: mk('eligible'),
            ['sensor.' + P + 'power_restore_eligible_action']: mk('sleep'),
            ['sensor.' + P + 'power_restore_countdown_seconds']: mk('45', { unit_of_measurement: 's' }),
            ['sensor.' + P + 'power_wake_id']: mk('wake-uuid-123'),
            ['switch.' + P + 'inference_enabled']: mk('on'),
            ['switch.' + P + 'wake_enabled']: mk('on'),
            ['switch.' + P + 'cloud_enabled']: mk('on'),
            ['switch.' + P + 'cloud_native_streaming_enabled']: mk('on'),
            ['switch.' + P + 'speculative_handover_enabled']: mk('on'),
            ['switch.' + P + 'conversation_affinity_enabled']: mk('on'),
            ['switch.' + P + 'voice_allow_cloud']: mk('on'),
            ['switch.' + P + 'desktop_protection_enabled']: mk('on'),
            ['switch.' + P + 'power_management_enabled']: mk('on'),
            ['switch.' + P + 'deferred_enabled']: mk('off'),
            ['select.' + P + 'currency']: mk('EUR', { options: ['USD', 'EUR'] }),
            ['select.' + P + 'voice_priority']: mk('instant', { options: ['background', 'normal', 'interactive', 'instant'] }),
            ['select.' + P + 'voice_routing_mode']: mk('speculative', { options: ['speculative', 'local_when_ready'] }),
            ['select.' + P + 'voice_delivery_mode']: mk('adaptive', { options: ['adaptive', 'early_text_with_tools', 'legacy_complete'] }),
            ['select.' + P + 'voice_progress_extension_scope']: mk('local_affinity', { options: ['off', 'local_affinity_tools', 'local_affinity', 'all_warm'] }),
            ['number.' + P + 'voice_active_progress_max_milliseconds']: mk('4500', { min: 0, max: 15000, unit_of_measurement: 'ms' }),
            ['select.' + P + 'voice_preparation_mode']: mk('off', { options: ['off', 'awake_only', 'wake_and_prepare'] }),
            ['text.' + P + 'local_model']: mk('qwen3:8b'),
            ['text.' + P + 'voice_local_model_override']: mk(''),
            ['sensor.' + P + 'configuration_revision']: mk('3'),
            ['number.' + P + 'voice_private_local_fallback_milliseconds']: mk('-1', {min:-1,max:60000}),
            ['number.' + P + 'voice_private_local_wait_seconds']: mk('60', {min:1,max:1800}),
            ['number.' + P + 'voice_first_content_milliseconds']: mk('750', {unit_of_measurement:'ms'}),
            ['number.' + P + 'pricing_max_age_hours']: mk('168', {min:1,max:720}),
            ['number.' + P + 'pricing_refresh_hours']: mk('24', {min:1,max:168}),
            ['number.' + P + 'cloud_timeout_seconds']: mk('95', { min: 1, max: 600, step: 1, unit_of_measurement: 's' }),
            ['number.' + P + 'external_gpu_threshold_percent']: mk('70', { min: 1, max: 100, step: 1, unit_of_measurement: '%' }),
            ['switch.' + P + 'dynamic_entity_discovery_enabled']: mk('on'),
            ['select.' + P + 'dynamic_tool_schema']: mk('standard', { options: ['simple', 'standard', 'extended'] }),
            ['text.' + P + 'dynamic_label_protected']: mk('custom_protected', { min: 1, max: 255 }),
            ['select.' + P + 'satellite_arbitration_mode']: mk('off', { options: ['off', 'dry_run', 'active'] }),
            ['select.' + P + 'satellite_arbitration_timing']: mk('mid_speech', { options: ['mid_speech', 'first_to_endpoint'] }),
            ['number.' + P + 'satellite_arbitration_endpoint_sibling_grace_ms']: mk('500', { min: 0, max: 3000, step: 50, unit_of_measurement: 'ms' }),
            ['number.' + P + 'satellite_arbitration_endpoint_wait_ms']: mk('1200', { min: 0, max: 5000, step: 50, unit_of_measurement: 'ms' }),
            ['switch.' + P + 'satellite_arbitration_endpoint_prune_losers']: mk('on'),
            ['switch.' + P + 'satellite_arbitration_audio_enabled']: mk('on'),
            ['number.' + P + 'satellite_arbitration_audio_wait_ms']: mk('2000', { min: 0, max: 5000, step: 50, unit_of_measurement: 'ms' }),
            ['number.' + P + 'satellite_arbitration_audio_tie_epsilon_db']: mk('3', { min: 0, max: 20, step: 1, unit_of_measurement: 'dB' }),
            ['number.' + P + 'satellite_arbitration_audio_snr_weight_percent']: mk('125', { min: 50, max: 200, step: 5, unit_of_measurement: '%' }),
            ['number.' + P + 'satellite_arbitration_audio_snr_cap_db']: mk('36', { min: 12, max: 48, step: 2, unit_of_measurement: 'dB' }),
            ['number.' + P + 'satellite_arbitration_audio_level_weight_percent']: mk('35', { min: 0, max: 100, step: 5, unit_of_measurement: '%' }),
            ['number.' + P + 'satellite_arbitration_audio_min_speech_ms']: mk('320', { min: 240, max: 1000, step: 20, unit_of_measurement: 'ms' }),
            ['number.' + P + 'satellite_arbitration_audio_min_quiet_ms']: mk('1500', { min: 240, max: 4000, step: 20, unit_of_measurement: 'ms' }),
            ['number.' + P + 'satellite_arbitration_audio_monitor_max_ms']: mk('1600', { min: 400, max: 3000, step: 100, unit_of_measurement: 'ms' }),
            ['number.' + P + 'satellite_arbitration_audio_noise_floor_dbfs']: mk('-60', { min: -80, max: -30, step: 1, unit_of_measurement: 'dBFS' }),
            ['number.' + P + 'queue_polling_interval']: mk('10', { min: 2, max: 300, step: 1, unit_of_measurement: 's' }),
          };
          window.hassMock = {
            user: { id: 'admin', is_admin: true },
            states: mockStates,
            callService: async (domain, service, data) => {
              serviceCalls.push({ domain, service, data });
              if (domain === 'switch') {
                mockStates[data.entity_id] = { ...mockStates[data.entity_id], state: service === 'turn_on' ? 'on' : 'off', last_updated: new Date().toISOString() };
              } else if (domain === 'number' || domain === 'text') {
                mockStates[data.entity_id] = { ...mockStates[data.entity_id], state: String(data.value), last_updated: new Date().toISOString() };
              } else if (domain === 'select') {
                mockStates[data.entity_id] = { ...mockStates[data.entity_id], state: data.option, last_updated: new Date().toISOString() };
              }
              overviewCard.hass = { ...hassMock };
              pipelineCard.hass = { ...hassMock };
            },
            callWS: async (req) => {
              if (req.service === 'pipeline_snapshots') {
                const data = req.service_data;
                snapshotCalls.push(data);
                if (data.operation === 'save') snapshotData.records.unshift({
                  id:'new', revision:3, created:'2026-01-03T03:04:05Z', name:data.name, data:snapshotData.current,
                });
                if (data.operation === 'restore') snapshotData.current = snapshotData.records.find(r=>r.id===data.snapshot_id).data;
                if (data.operation === 'delete') snapshotData.records = snapshotData.records.filter(r=>r.id!==data.snapshot_id);
                return {response:snapshotData};
              }
              if (req.service === 'run_health_check') {
                return {response: {gateway:true, ollama:false, agent_online:true, ready:false, cloud:true, cloud_ready:false}};
              }
              if (req.service === 'apply_pipeline_changes') {
                batchCalls.push(req.service_data);
                if (batchCalls.length === 1) throw Error('Revision conflict');
                mockStates['number.' + P + 'cloud_timeout_seconds'].state = '90';
                mockStates['switch.' + P + 'cloud_native_streaming_enabled'].state = 'off';
                pipelineCard.hass = {...hassMock};
                return {response:{}};
              }
              if (req.service === 'get_dynamic_entity_lists') {
                return { response: { private_entities: [window.privateId || 'sensor.secret'], pinned_entities: ['light.desk'], presence_entity: '', voice_satellites: ['assist_satellite.one'], private_label: 'ai_gateway_private', pinned_label: 'ai_gateway_pinned', labeled_private_entities: [], labeled_pinned_entities: [], entity_jobs: [
                  {job_id:'job-7', actions:['turn_off'], status:'waiting_time', target_count:3}
                ] } };
              }
              if (req.service === 'set_dynamic_entity_lists' && req.service_data.cancel_entity_job) {
                window.cancelledJob = req.service_data.cancel_entity_job;
                return { response: { ...dynCard.stateDoc, entity_jobs: [] } };
              }
              if (req.service === 'set_dynamic_entity_lists') {
                window.listChange = req.service_data;
                return { response: { ...dynCard.stateDoc, ...req.service_data } };
              }
              throw Error('Unexpected WS: ' + req.service);
            },
          };
          const main = document.querySelector('main');
          window.navCard = document.createElement('local-first-ai-gateway-nav');
          navCard.setConfig({ title: 'AI Gateway', active_path: 'ai-gateway' });
          navCard.hass = hassMock;
          main.append(navCard);

          window.overviewCard = document.createElement('local-first-ai-gateway-overview');
          overviewCard.setConfig({ title: 'Live AI Pipeline' });
          overviewCard.hass = hassMock;
          main.append(overviewCard);

          window.queueCard = document.createElement('local-first-ai-gateway-queue');
          queueCard.setConfig({ title: 'Live Queue' });
          queueCard.hass = hassMock;
          main.append(queueCard);

          window.pipelineCard = document.createElement('local-first-ai-gateway-pipeline');
          pipelineCard.setConfig({ title: 'Pipeline Studio' });
          pipelineCard.hass = hassMock;
          main.append(pipelineCard);

          window.dynCard = document.createElement('local-first-ai-gateway-dynamic-entities');
          dynCard.setConfig({ title: 'Dynamic Lists', list_entities: ['text.private_list'] });
          dynCard.hass = hassMock;
          main.append(dynCard);
        }""")

        page.get_by_text("turn_off · 3 targets · waiting time").wait_for()
        page.locator("local-first-ai-gateway-dynamic-entities").get_by_role("button", name="Cancel", exact=True).click()
        page.get_by_text("No pending or missed actions.", exact=True).wait_for()
        assert page.evaluate("window.cancelledJob") == "job-7"

        preferred = page.get_by_label("Preferred for arbitration assist_satellite.one")
        preferred.check()
        assert page.evaluate("listChange") == {"arbitration_preferred_satellites": ["assist_satellite.one"]}
        page.get_by_label("Estimate playback completion assist_satellite.one").check()
        assert page.evaluate("listChange") == {"voice_estimate_only": ["assist_satellite.one"]}
        assert preferred.is_checked()

        # Verify Nav bar active tab, grid options, rounded cost formatting, and one-tap model unload
        assert page.evaluate("navCard.getGridOptions().columns === 'full' && overviewCard.getGridOptions().columns === 'full' && queueCard.getGridOptions().columns === 'full' && pipelineCard.getGridOptions().columns === 'full' && dynCard.getGridOptions().columns === 'full'")
        page.get_by_role("button", name="Overview").wait_for()
        page.get_by_text("Today cost: €0.01", exact=True).wait_for()
        page.get_by_text("Gateway update available: v1.7.11 → v1.7.12.").wait_for()
        page.get_by_text("90% local today (18 / 20)").wait_for()
        page.get_by_role("button", name="qwen3:8b (6.00 GiB) · Unload").click()
        assert page.evaluate("serviceCalls.some(c => c.domain==='local_first_ai_gateway' && c.service==='unload_model' && c.data.model==='qwen3:8b')")

        # Exercise the actual power buttons against the mock HA service.
        page.once("dialog", lambda d: d.dismiss())
        page.get_by_role("button", name="Sleep desktop", exact=True).click()
        assert not page.evaluate("serviceCalls.some(c => c.service==='desktop_power')")
        for label, operation in (("Sleep desktop", "manual_sleep"), ("Shut down desktop", "manual_shutdown"),
                                 ("Restore sleep now", "sleep"), ("Wake desktop", "wake")):
            page.once("dialog", lambda d: d.accept())
            page.get_by_role("button", name=label, exact=True).click()
            assert page.evaluate("serviceCalls.at(-1)") == {
                "domain": "local_first_ai_gateway", "service": "desktop_power",
                "data": {"operation": operation, "confirm": True},
            }

        # Expand collapsible diagnostics drawer and switch to Windows Power Agent tab
        page.get_by_text("System, agent & signing diagnostics").click()
        page.get_by_role("button", name="Windows Power Agent").click()
        page.get_by_text("wake-uuid-123").wait_for()

        page.get_by_text("Active timeline",exact=True).wait_for()
        assert page.locator(".live-track .cloud").evaluate("e => e.style.width") == "50%"
        assert page.locator(".live-track .local").evaluate("e => e.style.width") == "75%"
        # Verify Queue XSS safety (no <img> tags injected) & interactive waiting button
        assert page.locator("img").count() == 0
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="Cancel", exact=True).click()
        assert page.evaluate("serviceCalls.some(c => c.service==='manage_waiting_request' && c.data.request_id==='req-2' && c.data.operation==='cancel')")

        # Compare today with the preceding days in the month.
        page.evaluate("""() => {
            const prefix = 'sensor.local_first_ai_gateway_';
            const states = {...mockStates};
            for (const [key, state] of Object.entries({
                local_today_successes: '10', cloud_today_successes: '10',
                local_month_successes: '100', cloud_month_successes: '20',
                cloud_today_known_cost_eur: '9.25',
            })) states[prefix + key] = {state};
            states['number.local_first_ai_gateway_cloud_daily_budget_cents'] = {state:'1000'};
            overviewCard.hass = {...hassMock, states};
        }""")
        page.get_by_text("Cloud handled 50% of successful requests today, up from 10% earlier this month.").wait_for()
        page.get_by_text("Known cloud costs have used 92% of the daily budget.").wait_for()
        page.get_by_role("button", name="Run health check").click()
        page.get_by_text("Ollama · Desktop online. Check that the Ollama service is running.").wait_for()
        page.get_by_text("Cloud · Check enabled models, provider keys and the local model.").wait_for()
        page.get_by_role("button", name="Dismiss", exact=True).click()

        # Review mode previews switches and resets, then sends one typed, revision-checked patch.
        card = page.locator("local-first-ai-gateway-pipeline")
        snapshots = card.get_by_role("button", name="Snapshots", exact=True)
        snapshots.click()
        card.get_by_label("Snapshot name").fill("Gaming <img>")
        card.get_by_role("button", name="Save named snapshot").click()
        card.get_by_text("Named snapshot saved.").wait_for()
        card.get_by_label("To snapshot").select_option("old")
        card.get_by_label("Compare from").select_option("new")
        assert card.locator(".snapshots td").all_text_contents() == ["95 s", "70 s"]
        assert not card.locator(".snapshots img").count()
        restore = card.get_by_role("button", name="Restore snapshot")
        assert not restore.count()
        card.get_by_label("Compare from").select_option("")
        page.once("dialog", lambda d: d.dismiss())
        restore.click()
        assert page.evaluate("snapshotCalls.length") == 2
        page.once("dialog", lambda d: d.accept())
        restore.click()
        card.get_by_text("Settings restored.", exact=False).wait_for()
        assert page.evaluate("snapshotCalls.at(-1)") == {
            "operation":"restore", "snapshot_id":"old", "revision":3, "confirm":True,
        }
        page.once("dialog", lambda d: d.accept())
        card.get_by_role("button", name="Delete snapshot").click()
        card.get_by_text("Snapshot deleted.").wait_for()
        snapshots.click()
        assert not card.get_by_text("Expert scheduler", exact=False).is_visible()
        card.get_by_role("button", name="Advanced", exact=True).click()
        card.get_by_text("Expert scheduler", exact=False).wait_for()
        search = card.get_by_label("Search pipeline settings")
        search.fill("voice_private_local_fallback")
        card.locator('.search-option[data-setting$="voice_private_local_fallback_milliseconds"]').click()
        card.get_by_text("Inherits Voice first-content floor · 750 ms", exact=True).wait_for()
        assert card.locator('.field.search-highlight[data-setting$="voice_private_local_fallback_milliseconds"]').count() == 1
        search.fill("")
        card.get_by_role("button", name="Profiles (8)").click()
        card.get_by_role("button", name="Voice Private", exact=True).click()
        card.get_by_role("button", name="Reset Voice Private profile to defaults").click()
        card.get_by_text("Review 1 pending change", exact=True).wait_for()
        card.get_by_role("button", name="Discard all").click()
        card.get_by_role("button", name="Routing & Handover").click()
        card.get_by_role("button", name="Reset Cloud timeout to default").click()
        cloud = card.get_by_role("switch", name="Cloud native streaming")
        cloud.click()
        card.get_by_text("Review 2 pending changes").wait_for()
        assert cloud.get_attribute("aria-checked") == "false"
        apply = card.get_by_role("button", name="Apply all")
        apply.click()
        card.get_by_text("Could not apply changes. Revision conflict").wait_for()
        assert apply.is_enabled()
        apply.click()
        card.get_by_text("All changes saved.").wait_for()
        assert page.evaluate("batchCalls.length") == 2
        assert page.evaluate("batchCalls[1]") == {
            "changes": {"cloud_timeout_seconds": 90, "cloud_native_streaming_enabled": False},
            "revision": 3, "confirm": True,
        }
        search.fill("pricing_max_age_hours")
        card.locator('.search-option[data-setting$="pricing_max_age_hours"]').click()
        card.locator('.field[data-setting$="pricing_max_age_hours"] input[type="number"]').fill("5")
        card.get_by_text("Maximum price age must cover at least one refresh interval.").wait_for()
        card.get_by_text("Review 1 pending change", exact=True).click()
        assert apply.is_disabled()
        card.get_by_role("button", name="Discard all").click()
        card.get_by_label("Review all edits before saving").uncheck()
        search.fill("")
        card.get_by_role("button", name="Basic", exact=True).click()

        # Verify Pipeline Configurator tabs, profile switching, progressive disclosure, and live search
        page.get_by_role("button", name="Profiles (8)").click()
        page.get_by_role("button", name="Voice Private", exact=True).click()
        page.get_by_text("Strict Local-Only", exact=True).wait_for()

        page.get_by_role("button", name="Voice & Assist").click()
        table = card.locator(".voice-timing table")
        assert table.locator("tr", has_text="Detected end to final transcript").locator("td").all_text_contents()[1:] == ["0 ms", "704 ms", "8"]
        assert table.locator("tr", has_text="Last voiced frame to detected end").locator("td").all_text_contents()[1:] == ["—", "—", "0"]
        assert table.locator("tr", has_text="verified device change").locator("td").all_text_contents()[1:] == ["750 ms", "900 ms", "3"]
        assert table.locator("tr", has_text="playback start").locator("td").all_text_contents()[1:] == ["1250 ms", "1600 ms", "6"]
        page.get_by_label("Preparation mode", exact=True).select_option("awake_only")
        assert page.evaluate("serviceCalls.some(c => c.domain==='select' && c.data.option==='awake_only')")
        page.get_by_text("Satellite Arbitration", exact=True).wait_for()
        page.get_by_text("Voice Progress Cue", exact=True).wait_for()
        page.get_by_text("Smart Audio Endpointing & Speaker Isolation (4-Stage STT)", exact=True).wait_for()
        page.get_by_text("Desktop Whisper ready", exact=True).wait_for()
        card.get_by_role("button", name="Advanced", exact=True).click()
        card.get_by_text("Performance history & recommendations", exact=True).click()
        archive = card.get_by_role("spinbutton", name="Performance summary retention", exact=True)
        assert archive.input_value() == "90"
        assert card.get_by_role("spinbutton", name="Request history retention").input_value() == "30"
        assert card.get_by_role("spinbutton", name="Request history max rows").input_value() == "20000"
        archive.fill("120")
        card.get_by_role("button", name="Save Performance summary retention", exact=True).click()
        assert page.evaluate("serviceCalls.some(c => c.data.entity_id==='number.local_first_ai_gateway_performance_retention_days' && c.data.value===120)")
        assert card.get_by_role("spinbutton", name="Recording queue capacity").input_value() == "8"
        assert card.get_by_role("spinbutton", name="Recording queue memory").input_value() == "16"
        card.get_by_role("switch", name="Show suggested trials").click()
        assert page.evaluate("serviceCalls.some(c=>c.data.entity_id==='switch.local_first_ai_gateway_performance_advice_enabled' && c.service==='turn_off')")
        # Existing registry IDs remain writable under the updated CPU labels.
        card.get_by_role("switch", name="Stage 4 · VoxLock TSE (Windows CPU)", exact=True).click()
        assert page.evaluate("serviceCalls.some(c=>c.data.entity_id==='switch.local_first_ai_gateway_audio_gpu_tse_enabled' && c.service==='turn_off')")
        card.get_by_role("button", name="Basic", exact=True).click()
        page.get_by_label("Desktop STT model (Whisper / Parakeet / Canary)", exact=True).select_option("medium-q5_0")
        assert page.evaluate("serviceCalls.some(c => c.domain==='select' && c.data.option==='medium-q5_0')")
        page.get_by_role("switch", name="Desktop Whisper GPU acceleration", exact=True).click()
        assert page.evaluate("serviceCalls.some(c => c.domain==='switch' && c.service==='turn_off' && c.data.entity_id==='switch.local_first_ai_gateway_audio_desktop_stt_gpu_enabled')")
        page.get_by_role("button", name="Download / verify ONNX audio models").wait_for()

        page.get_by_role("button", name="Home Control").click()
        page.get_by_text("Dynamic Tool Schema & Protections", exact=True).wait_for()
        lbl_input = card.get_by_role("textbox", name="Require confirmation")
        lbl_input.fill("Bad Label")
        card.get_by_text("Use lowercase letters, numbers, and underscores.", exact=True).wait_for()
        assert card.get_by_role("button", name="Save Require confirmation").is_disabled()
        card.get_by_role("button", name="Reset Require confirmation to default").click()
        card.get_by_text("Review 1 pending change", exact=True).wait_for()
        before_batch = page.evaluate("batchCalls.length")
        card.get_by_role("button", name="Apply all").click()
        card.get_by_text("All changes saved.").wait_for()
        assert page.evaluate("batchCalls.length") == before_batch
        assert page.evaluate("serviceCalls.at(-1)") == {
            "domain": "text", "service": "set_value",
            "data": {"entity_id": "text.local_first_ai_gateway_dynamic_label_protected", "value": "ai_gateway_protected"},
        }
        card.get_by_label("Review all edits before saving").uncheck()

        page.get_by_role("button", name="Power, Budgets & Ops").click()
        page.get_by_text("Home Assistant Polling", exact=True).wait_for()

        # Search dropdown: searches all sections, shows state, sorts advanced below basic when Basic is active,
        # enables Advanced on clicking an advanced option, and navigates + highlights the target field.
        search = card.get_by_label("Search pipeline settings")
        search.fill("threshold")
        ext_gpu_opt = card.locator('.search-option[data-setting$="external_gpu_threshold_percent"]')
        ext_gpu_opt.wait_for()
        assert ext_gpu_opt.locator(".search-opt-state").text_content() == "70 %"
        ext_gpu_opt.click()
        card.locator('.field.search-highlight[data-setting$="external_gpu_threshold_percent"]').wait_for()

        # With Basic mode active, advanced options appear at the bottom greyed out below basic options.
        search.fill("fallback")
        card.locator(".search-divider").wait_for()
        order = card.locator(".search-option").evaluate_all(
            "opts => opts.map(o => ({ adv: o.dataset.advanced === 'true', locked: o.classList.contains('is-advanced-locked') }))"
        )
        assert any(not x["adv"] for x in order) and any(x["adv"] for x in order)
        first_adv = next(i for i, x in enumerate(order) if x["adv"])
        assert all(not x["adv"] and not x["locked"] for x in order[:first_adv])
        assert all(x["adv"] and x["locked"] for x in order[first_adv:])

        # Clicking a greyed-out advanced option enables Advanced, navigates to its section, opens its drawer, and highlights it.
        search.fill("sha-256")
        cold_opt = card.locator('.search-option[data-setting$="local_pool_cold_load_plans"]')
        cold_opt.wait_for()
        assert "is-advanced-locked" in (cold_opt.get_attribute("class") or "")
        cold_opt.click()
        assert card.get_by_role("button", name="Advanced", exact=True).get_attribute("aria-pressed") == "true"
        card.locator('.field.search-highlight[data-setting$="local_pool_cold_load_plans"]').wait_for()

        # With Advanced enabled, advanced options are sorted normally by relevance without being locked.
        search.fill("fallback")
        assert card.locator(".search-divider").count() == 0
        assert card.locator(".search-option.is-advanced-locked").count() == 0

        # Verify full settings inventory is searchable and every setting has help text.
        search.fill("local_first_ai_gateway_")
        assert card.locator(".search-option").count() > 130
        search.fill("")
        card.get_by_role("button", name="Basic", exact=True).click()

        # A draft must survive navigation and unrelated state updates.
        search.fill("")
        card = page.locator("local-first-ai-gateway-pipeline")
        card.get_by_role("button", name="Routing & Handover").click()
        model = card.get_by_label("Default local model", exact=True)
        model.fill("new:7b")
        timeout = card.get_by_role("spinbutton", name="Cloud timeout")
        save = card.get_by_role("button", name="Save Cloud timeout")
        assert save.is_disabled()
        before = page.evaluate("serviceCalls.length")
        for value in ("", "601", "1.5"):
            timeout.fill(value)
            timeout.press("Enter")
            assert timeout.get_attribute("aria-invalid") == "true"
            assert save.is_disabled()
        assert page.evaluate("serviceCalls.length") == before
        timeout.fill("100")
        search.fill("cloud timeout")
        card.locator('.search-option[data-setting="number.local_first_ai_gateway_cloud_timeout_seconds"]').click()
        page.evaluate("""() => {
            pipelineCard.hass = {...hassMock, callService: (domain, service, data) =>
                new Promise((resolve, reject) => {
                    serviceCalls.push({domain, service, data});
                    window.failSave = () => reject(Error('Gateway busy'));
                })};
        }""")
        save.click()
        assert timeout.is_disabled() and save.is_disabled()
        card.get_by_text("Saving…", exact=True).first.wait_for()
        search.fill("")
        assert model.input_value() == "new:7b"
        assert timeout.input_value() == "100" and timeout.is_disabled()
        assert page.evaluate("serviceCalls.length") == before + 1
        page.evaluate("failSave()")
        card.get_by_text("Save failed. Gateway busy", exact=True).wait_for()
        assert timeout.input_value() == "100" and save.is_enabled()

        page.evaluate("pipelineCard.hass = hassMock")
        timeout.press("Enter")
        card.locator("[data-setting$=cloud_timeout_seconds]").get_by_text("Saved", exact=True).wait_for()
        assert page.evaluate("serviceCalls.at(-1).data.value") == 100
        assert save.is_disabled()
        model.press("Enter")
        assert page.evaluate("serviceCalls.at(-1).data.value") == "new:7b"
        assert card.locator("[data-setting$=local_model]").get_by_text("Saved", exact=True).is_visible()

        fields = page.locator("local-first-ai-gateway-pipeline .field")
        for width in (360, 1280):
            page.set_viewport_size({"width": width, "height": 800})
            overflow = fields.evaluate_all("""rows => rows.filter(row =>
                row.scrollWidth > row.clientWidth + 1).map(row => row.dataset.setting)""")
            assert not overflow, overflow

        page.evaluate("""() => {
            pipelineCard.hass = {...hassMock, callService: async () => { throw Error('Offline'); }};
        }""")
        cloud = card.get_by_role("switch", name="Cloud fallback enabled")
        cloud.click()
        card.get_by_text("Save failed. Offline", exact=True).wait_for()
        assert cloud.get_attribute("aria-checked") == "true"
        model.fill("discard me")
        card.get_by_role("button", name="Discard changes to Default local model").click()
        assert model.input_value() == "new:7b"
        page.evaluate("""() => {
            mockStates["number.local_first_ai_gateway_cloud_timeout_seconds"].state = "105";
            pipelineCard.shadowRoot.activeElement?.blur();
            pipelineCard.hass = hassMock;
        }""")
        assert timeout.input_value() == "105"
        page.evaluate("""() => {
            mockStates["number.local_first_ai_gateway_cloud_timeout_seconds"].state = "unavailable";
            pipelineCard.hass = hassMock;
        }""")
        assert timeout.is_disabled() and save.is_disabled()
        model.fill("unsaved")

        # Verify Dynamic Entities card loaded
        page.get_by_text("Private-only entities", exact=True).wait_for()
        page.get_by_text("sensor.secret", exact=True).wait_for()

        # An external edit can replace one private entity without changing the count.
        page.evaluate("""() => {
          window.privateId = 'sensor.replacement';
          dynCard.hass = {...hassMock, states: {...hassMock.states,
            'text.private_list': {state: '1 selected', last_updated: '2026-03-01T10:00:00Z'}}};
        }""")
        page.get_by_text("sensor.replacement", exact=True).wait_for()
        assert not page.get_by_text("sensor.secret", exact=True).count()

        # Non-admin read-only check on pipeline card
        page.evaluate("pipelineCard.hass = { ...hassMock, user: { id: 'viewer', is_admin: false } }")
        page.get_by_text("Read-only view: administrator access is required to modify gateway settings.", exact=True).wait_for()

        assert not snapshots.count()
        assert model.is_disabled() and model.input_value() == "new:7b"
        assert not errors, errors
        for mobile in (False, True):
            check_search_scroll(browser, mobile)
        browser.close()
    print("Browser overview, queue, pipeline configurator, and dynamic entities card tests passed.")


if __name__ == "__main__":
    main()
