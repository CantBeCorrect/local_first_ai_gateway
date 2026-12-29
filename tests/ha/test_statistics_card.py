"""Real browser regression tests for statistics-card.js."""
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
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_content("<main></main>")
        page.add_script_tag(path=str(FRONTEND / "statistics-card.js"), type="module")
        page.wait_for_function("() => !!customElements.get('local-first-ai-gateway-statistics')")

        page.evaluate("""() => {
          window.serviceCalls = [];
          window.wsCalls = [];
          window.moreInfoIds = [];
          const P = 'local_first_ai_gateway_';
          const mk = (state, attributes = {}) => ({ state: String(state), attributes, last_updated: '2026-12-27T18:00:00Z' });
          const nowSec = Math.floor(Date.now() / 1000);

          window.mockStates = {
            ['select.' + P + 'currency']: mk('EUR', { options: ['USD', 'EUR'] }),
            ['number.' + P + 'cloud_daily_budget_cents']: mk('500'),
            ['number.' + P + 'cloud_monthly_budget_cents']: mk('2500'),
            ['binary_sensor.' + P + 'usage_ledger_healthy']: mk('on'),
            ['binary_sensor.' + P + 'cloud_daily_budget_reached']: mk('off'),
            ['binary_sensor.' + P + 'cloud_monthly_budget_reached']: mk('off'),
            ['sensor.' + P + 'electricity_status']: mk('configured', {
              configured: true,
              pricePerKwh: 0.34,
              basePriceMonthly: 15.0,
              desktopPowerWatts: 185,
              gpuPowerWatts: 112,
              idleGpuBaselineWatts: 16,
              psuEfficiencyPercent: 88,
              currency: 'EUR',
              activeWakeSession: true,
              activeWakeTurns: 3,
            }),
            ['sensor.' + P + 'usd_to_eur_rate']: mk('0.9200', { source: 'ecb', fixingDate: '2026-12-27', stale: false }),
            ['sensor.' + P + 'pricing_unknown_models']: mk('0', {
              models: [
                {
                  provider: 'openai',
                  model: 'gpt-5-mini',
                  quote: { input: 0.25, output: 2.0, source: 'litellm', stale: false },
                  displayQuote: { input: 0.23, output: 1.84, currency: 'EUR' },
                },
                {
                  provider: '<img src=x onerror=alert(1)>',
                  model: 'custom-model',
                  quote: { input: null, output: null, source: 'none', stale: false },
                  displayQuote: {},
                },
              ],
              sources: [
                { source: 'litellm', lastSuccess: '2026-12-27T12:00:00Z', error: null },
              ],
            }),
            ['sensor.' + P + 'pricing_stale_models']: mk('0'),
            ['button.' + P + 'refresh_prices']: mk('unknown'),

            // Today local
            ['sensor.' + P + 'local_today_attempts']: mk('42'),
            ['sensor.' + P + 'local_today_successes']: mk('40'),
            ['sensor.' + P + 'local_today_failures']: mk('2'),
            ['sensor.' + P + 'local_today_average_latency_seconds']: mk('1.25', { unit_of_measurement: 's' }),
            ['sensor.' + P + 'local_today_active_electricity_cost']: mk('0.0320', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'local_today_wake_cooldown_electricity_cost']: mk('0.0140', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'local_today_base_price_share']: mk('0.0040', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'local_today_total_electricity_cost']: mk('0.0500', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'local_today_active_kwh']: mk('0.0941', { unit_of_measurement: 'kWh' }),
            ['sensor.' + P + 'local_today_wake_cooldown_kwh']: mk('0.0412', { unit_of_measurement: 'kWh' }),
            ['sensor.' + P + 'local_today_total_kwh']: mk('0.1353', { unit_of_measurement: 'kWh' }),

            // Today cloud
            ['sensor.' + P + 'cloud_today_attempts']: mk('10'),
            ['sensor.' + P + 'cloud_today_successes']: mk('10'),
            ['sensor.' + P + 'cloud_today_failures']: mk('0'),
            ['sensor.' + P + 'cloud_today_average_latency_seconds']: mk('2.10', { unit_of_measurement: 's' }),
            ['sensor.' + P + 'cloud_today_known_cost_usd']: mk('0.1630', { unit_of_measurement: 'USD' }),
            ['sensor.' + P + 'cloud_today_known_cost_eur']: mk('0.1500', {
              unit_of_measurement: 'EUR',
              models: [
                {
                  provider: 'openai',
                  model: 'gpt-5-mini',
                  usage: { attempts: 10, successes: 10, failures: 0, inputTokens: 12000, outputTokens: 3500, knownCostUsd: 0.163, knownCostEur: 0.15, averageLatencySeconds: 2.1 },
                },
              ],
              fallback_reasons: { local_busy: 6, first_content_timeout: 4 },
            }),
            ['sensor.' + P + 'cloud_today_unknown_cost']: mk('0'),
            ['sensor.' + P + 'cloud_today_input_tokens']: mk('12000'),
            ['sensor.' + P + 'cloud_today_output_tokens']: mk('3500'),

            // Month local
            ['sensor.' + P + 'local_month_attempts']: mk('520'),
            ['sensor.' + P + 'local_month_successes']: mk('500'),
            ['sensor.' + P + 'local_month_failures']: mk('20'),
            ['sensor.' + P + 'local_month_average_latency_seconds']: mk('1.35', { unit_of_measurement: 's' }),
            ['sensor.' + P + 'local_month_active_electricity_cost']: mk('0.8000', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'local_month_wake_cooldown_electricity_cost']: mk('0.3500', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'local_month_base_price_share']: mk('0.1000', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'local_month_total_electricity_cost']: mk('1.2500', { unit_of_measurement: 'EUR' }),
            ['sensor.' + P + 'local_month_active_kwh']: mk('2.3529', { unit_of_measurement: 'kWh' }),
            ['sensor.' + P + 'local_month_wake_cooldown_kwh']: mk('1.0294', { unit_of_measurement: 'kWh' }),
            ['sensor.' + P + 'local_month_total_kwh']: mk('3.3823', { unit_of_measurement: 'kWh' }),

            // Month cloud
            ['sensor.' + P + 'cloud_month_attempts']: mk('110'),
            ['sensor.' + P + 'cloud_month_successes']: mk('100'),
            ['sensor.' + P + 'cloud_month_failures']: mk('10'),
            ['sensor.' + P + 'cloud_month_average_latency_seconds']: mk('2.40', { unit_of_measurement: 's' }),
            ['sensor.' + P + 'cloud_month_known_cost_usd']: mk('4.0761', { unit_of_measurement: 'USD' }),
            ['sensor.' + P + 'cloud_month_known_cost_eur']: mk('3.7500', {
              unit_of_measurement: 'EUR',
              models: [
                {
                  provider: 'openai',
                  model: 'gpt-5-mini',
                  usage: { attempts: 110, successes: 100, failures: 10, inputTokens: 180000, outputTokens: 52000, knownCostUsd: 4.0761, knownCostEur: 3.75, averageLatencySeconds: 2.4 },
                },
              ],
              fallback_reasons: { local_busy: 60, wake_timeout: 12 },
            }),
            ['sensor.' + P + 'cloud_month_unknown_cost']: mk('0'),
            ['sensor.' + P + 'cloud_month_input_tokens']: mk('180000'),
            ['sensor.' + P + 'cloud_month_output_tokens']: mk('52000'),
          };

          window.hassMock = {
            user: { id: 'admin', is_admin: true },
            states: mockStates,
            callService: async (domain, service, data) => {
              serviceCalls.push({ domain, service, data });
            },
            callWS: async (req) => {
              wsCalls.push(req);
              if (req.type === 'history/history_during_period') {
                const res = {};
                for (const eid of req.entity_ids) {
                  if (eid.includes('local_') && eid.includes('electricity_cost')) {
                    res[eid] = [{ s: '0.01', lu: nowSec - 7200 }, { s: '0.03', lu: nowSec - 3600 }, { s: '0.05', lu: nowSec - 600 }];
                  } else if (eid.includes('cloud_') && eid.includes('known_cost')) {
                    res[eid] = [{ s: '0.05', lu: nowSec - 7200 }, { s: '0.10', lu: nowSec - 3600 }, { s: '0.15', lu: nowSec - 600 }];
                  } else if (eid.includes('average_latency_seconds')) {
                    res[eid] = [{ s: '1.1', lu: nowSec - 7200 }, { s: '1.25', lu: nowSec - 600 }];
                  }
                }
                return res;
              }
              throw Error('Unexpected WS: ' + req.type);
            },
          };

          const main = document.querySelector('main');
          main.addEventListener('hass-more-info', (ev) => moreInfoIds.push(ev.detail.entityId));
          window.statsCard = document.createElement('local-first-ai-gateway-statistics');
          statsCard.setConfig({ title: 'Statistics & Costs' });
          statsCard.hass = hassMock;
          main.append(statsCard);
        }""")

        card = page.locator("local-first-ai-gateway-statistics")
        assert page.evaluate("statsCard.getGridOptions().columns === 'full'")

        # Combined Today cost = 0.0500 local + 0.1500 cloud = €0.2000; Month = 1.25 + 3.75 = €5.00
        card.get_by_text("€0.2000", exact=True).first.wait_for()
        card.get_by_text("This month: €5.00", exact=True).wait_for()
        card.get_by_text("25% local · 75% cloud", exact=True).wait_for()
        card.get_by_text("80% local · 20% cloud", exact=True).wait_for()

        # Local electricity breakdown & live telemetry
        card.get_by_text("€0.0500", exact=True).first.wait_for()
        card.get_by_text("€0.0320 (94.1 Wh)", exact=True).wait_for()
        card.get_by_text("€0.0140 (41.2 Wh)", exact=True).wait_for()
        card.get_by_text("GPU: 112 W (idle 16 W)", exact=True).wait_for()
        card.get_by_text("Wake session: 3 turns", exact=True).wait_for()

        # Trends SVG charts render both Local electricity and Cloud series
        assert card.locator("svg.chart-svg").count() == 2
        card.get_by_role("button", name="Local electricity (EUR): €0.0500").wait_for()
        card.get_by_role("button", name="Cloud (EUR): €0.1500").wait_for()
        assert page.evaluate("wsCalls.some(c => c.type === 'history/history_during_period' && c.entity_ids.includes('sensor.local_first_ai_gateway_local_today_total_electricity_cost'))")

        # Per-model usage, fallback reasons, effective pricing, and XSS safety
        card.get_by_text("local busy × 6", exact=True).wait_for()
        card.get_by_text("first content timeout × 4", exact=True).wait_for()
        card.get_by_text("€0.2300", exact=True).wait_for()
        assert page.locator("img").count() == 0

        # Click a metric to trigger hass-more-info
        card.get_by_role("button", name="Local electricity (EUR): €0.0500").click()
        assert page.evaluate("moreInfoIds.at(-1)") == "sensor.local_first_ai_gateway_local_today_total_electricity_cost"

        # Admin price refresh button
        card.get_by_role("button", name="Refresh prices", exact=True).click()
        assert page.evaluate("serviceCalls.at(-1)") == {
            "domain": "button",
            "service": "press",
            "data": {"entity_id": "button.local_first_ai_gateway_refresh_prices"},
        }

        # Switch to This Month (UTC) and 7d window
        card.get_by_role("tab", name="This Month (UTC)").click()
        card.get_by_text("€5.00", exact=True).first.wait_for()
        card.get_by_text("€1.25", exact=True).first.wait_for()
        card.get_by_text("wake timeout × 12", exact=True).wait_for()
        card.get_by_role("button", name="7d", exact=True).click()
        assert page.evaluate("wsCalls.at(-1).entity_ids.includes('sensor.local_first_ai_gateway_local_month_total_electricity_cost')")

        # Incompatible currency (GBP local + EUR cloud) displays side-by-side without false addition
        page.evaluate("""() => {
          const P = 'local_first_ai_gateway_';
          const nextStates = { ...mockStates };
          nextStates['sensor.' + P + 'electricity_status'] = { ...mockStates['sensor.' + P + 'electricity_status'], attributes: { ...mockStates['sensor.' + P + 'electricity_status'].attributes, currency: 'GBP' } };
          nextStates['sensor.' + P + 'local_month_total_electricity_cost'] = { state: '1.2500', attributes: { unit_of_measurement: 'GBP' }, last_updated: '2026-12-27T18:05:00Z' };
          statsCard.hass = { ...hassMock, states: nextStates };
        }""")
        card.get_by_text("€3.75 + £1.25", exact=True).wait_for()

        # Unconfigured electricity shows setup prompt and hides local breakdown; non-admin hides Refresh prices
        page.evaluate("""() => {
          const P = 'local_first_ai_gateway_';
          const nextStates = { ...mockStates };
          nextStates['sensor.' + P + 'electricity_status'] = { state: 'not_configured', attributes: { configured: false }, last_updated: '2026-12-27T18:10:00Z' };
          statsCard.hass = { ...hassMock, user: { id: 'viewer', is_admin: false }, states: nextStates };
        }""")
        card.get_by_text("Electricity: off", exact=True).wait_for()
        card.get_by_role("button", name="Configure electricity").wait_for()
        assert card.get_by_role("button", name="Refresh prices", exact=True).count() == 0

        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    main()
