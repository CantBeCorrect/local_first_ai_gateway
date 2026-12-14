"""Real browser regression tests for overview-card.js, pipeline-card.js, and dynamic-entities-card.js."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "custom_components/local_first_ai_gateway/frontend"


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
              active_request: { id: 'req-1', profile: 'voice', priority: 'instant', effectivePriority: 'instant', stage: 'local', allowCloud: true },
              waiting: [{ id: 'req-2', profile: '<img src=x onerror=alert(1)>', priority: 'normal', effectivePriority: 'normal', allowCloud: false, waitSeconds: 4.2 }],
              cloud_requests: [{ id: 'req-3', profile: 'instant', provider: 'openai', model: 'gpt-5', reason: 'local_busy' }],
              displaced_queue: 0,
              durable_queue: 0,
            }),
            ['sensor.' + P + 'cloud_active']: mk('1'),
            ['sensor.' + P + 'execution_route']: mk('local'),
            ['sensor.' + P + 'loaded_local_models']: mk('1', {
              loaded_models: [{ id: 'qwen3:8b', vramBytes: 6442450944 }],
              unloaded_models: ['llama3:8b'],
            }),
            ['sensor.' + P + 'desktop_protection_state']: mk('available', { vramTotalBytes: 25769803776, vramUsedBytes: 6442450944 }),
            ['sensor.' + P + 'managed_ollama_gpu_utilization_percent']: mk('55', { unit_of_measurement: '%' }),
            ['sensor.' + P + 'external_gpu_utilization_percent']: mk('10', { unit_of_measurement: '%' }),
            ['sensor.' + P + 'unidentified_gpu_utilization_percent']: mk('0', { unit_of_measurement: '%' }),
            ['sensor.' + P + 'protected_gpu_utilization_percent']: mk('10', { unit_of_measurement: '%' }),
            ['sensor.' + P + 'pool_vram_free_mib']: mk('18432', { unit_of_measurement: 'MiB' }),
            ['sensor.' + P + 'local_today_successes']: mk('18'),
            ['sensor.' + P + 'cloud_today_successes']: mk('2'),
            ['sensor.' + P + 'cloud_today_known_cost_eur']: mk('0.0145660813308688', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'cloud_today_unknown_cost']: mk('0'),
            ['sensor.' + P + 'cloud_models']: mk('3'),
            ['sensor.' + P + 'voice_session_count']: mk('1'),
            ['sensor.' + P + 'voice_p50_gateway_ms']: mk('420', { unit_of_measurement: 'ms' }),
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
            ['select.' + P + 'voice_delivery_mode']: mk('early_text_with_tools', { options: ['early_text_with_tools', 'legacy_complete'] }),
            ['select.' + P + 'voice_preparation_mode']: mk('off', { options: ['off', 'awake_only', 'wake_and_prepare'] }),
            ['text.' + P + 'local_model']: mk('qwen3:8b'),
            ['text.' + P + 'voice_local_model_override']: mk(''),
            ['number.' + P + 'cloud_timeout_seconds']: mk('90', { min: 1, max: 600, step: 1, unit_of_measurement: 's' }),
            ['number.' + P + 'external_gpu_threshold_percent']: mk('70', { min: 1, max: 100, step: 1, unit_of_measurement: '%' }),
          };
          window.hassMock = {
            user: { id: 'admin', is_admin: true },
            states: mockStates,
            callService: async (domain, service, data) => {
              serviceCalls.push({ domain, service, data });
              if (domain === 'switch') {
                mockStates[data.entity_id] = { ...mockStates[data.entity_id], state: service === 'turn_on' ? 'on' : 'off', last_updated: new Date().toISOString() };
              } else if (domain === 'select') {
                mockStates[data.entity_id] = { ...mockStates[data.entity_id], state: data.option, last_updated: new Date().toISOString() };
              }
              overviewCard.hass = { ...hassMock };
              pipelineCard.hass = { ...hassMock };
            },
            callWS: async (req) => {
              if (req.service === 'get_dynamic_entity_lists') {
                return { response: { private_entities: ['sensor.secret'], pinned_entities: ['light.desk'], presence_entity: '', voice_satellites: [], private_label: 'ai_gateway_private', pinned_label: 'ai_gateway_pinned', labeled_private_entities: [], labeled_pinned_entities: [] } };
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
          dynCard.setConfig({ title: 'Dynamic Lists' });
          dynCard.hass = hassMock;
          main.append(dynCard);
        }""")

        # Verify Nav bar active tab, grid options, rounded cost formatting, and one-tap model unload
        assert page.evaluate("navCard.getGridOptions().columns === 'full' && overviewCard.getGridOptions().columns === 'full' && queueCard.getGridOptions().columns === 'full' && pipelineCard.getGridOptions().columns === 'full' && dynCard.getGridOptions().columns === 'full'")
        page.get_by_role("button", name="Overview").wait_for()
        page.get_by_text("Today cost: €0.01", exact=True).wait_for()
        page.get_by_text("Gateway update available: v1.7.11 → v1.7.12.").wait_for()
        page.get_by_text("90% local today (18 / 20)").wait_for()
        page.get_by_role("button", name="qwen3:8b (6.00 GiB) · Unload").click()
        assert page.evaluate("serviceCalls.some(c => c.domain==='local_first_ai_gateway' && c.service==='unload_model' && c.data.model==='qwen3:8b')")

        # Expand collapsible diagnostics drawer and switch to Windows Power Agent tab
        page.get_by_text("System, agent & signing diagnostics").click()
        page.get_by_role("button", name="Windows Power Agent").click()
        page.get_by_text("wake-uuid-123").wait_for()

        # Verify Queue XSS safety (no <img> tags injected) & interactive waiting button
        assert page.locator("img").count() == 0
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="Cancel", exact=True).click()
        assert page.evaluate("serviceCalls.some(c => c.service==='manage_waiting_request' && c.data.request_id==='req-2' && c.data.operation==='cancel')")

        # Verify Pipeline Configurator tabs, profile switching, progressive disclosure, and live search
        page.get_by_role("button", name="Profiles (8)").click()
        page.get_by_role("button", name="Voice Private").click()
        page.get_by_text("Strict Local-Only", exact=True).wait_for()

        page.get_by_role("button", name="Voice & Assist").click()
        page.get_by_label("Preparation mode").select_option("awake_only")
        assert page.evaluate("serviceCalls.some(c => c.domain==='select' && c.data.option==='awake_only')")

        page.get_by_label("Search pipeline settings").fill("threshold")
        page.get_by_text("External GPU threshold", exact=True).wait_for()

        # Verify Dynamic Entities card loaded
        page.get_by_text("Private-only entities", exact=True).wait_for()
        page.get_by_text("sensor.secret", exact=True).wait_for()

        # Non-admin read-only check on pipeline card
        page.evaluate("pipelineCard.hass = { ...hassMock, user: { id: 'viewer', is_admin: false } }")
        page.get_by_text("Read-only view: administrator access is required to modify gateway settings.", exact=True).wait_for()

        assert not errors, errors
        browser.close()
    print("Browser overview, queue, pipeline configurator, and dynamic entities card tests passed.")


if __name__ == "__main__":
    main()
