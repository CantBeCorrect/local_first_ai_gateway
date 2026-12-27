"""Lovelace report flow with an admin and a non-admin, using synthetic data."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

assets = Path(__file__).resolve().parents[2] / "custom_components/local_first_ai_gateway/frontend"
with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True, executable_path=os.getenv("GATEWAY_CHROMIUM_PATH"))
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(4000)
    page.set_content("<main></main>")
    page.add_script_tag(path=str(assets/"performance-card.js"))
    page.evaluate("""() => {
      window.calls=[];
      window.panel=document.createElement('local-first-ai-gateway-performance');
      panel.setConfig({config_entry_id:'only'});
      window.ha={user:{id:'1',is_admin:false},callWS:async req=>{
        calls.push(req);
        const sample={times:{total:{n:36,p50:320,p95:910},
          lastSpeechToDeviceAction:{n:12,p50:750,p95:900},lastSpeechToPlaybackStart:{n:32,p50:1250,p95:1600}},counts:{requests:36,completed:35,local:34},costUsd:0.03};
        return {response:{retentionDays:180,controls:{performance_report_days:48,performance_comparison_min_samples:44},
          choices:['v2','v1'],options:{profile:['voice','private'],model:['<img src=x>']},
          corrections:[{actual:'Kitchen',intended:'Study',count:3}],
          pairs:[{left:'Kitchen',right:'Study',shared:3,leftWins:2,rightWins:1,comparable:2,reasons:{calibrated_audio:2,timing:1},
            latest:{winner:'Kitchen',reason:'calibrated_audio',waitMs:147,kind:'snr_db',winnerScore:20,otherScore:13}}],
          entities:{counters:{tool_invocations:2,accepted_targets:2,verified_targets:1},latency_ms:{}},
          suggestions:[{setting:'keep_alive_seconds',title:'Reduce model loads',scope:'voice',
          confidence:'Limited',evidence:'3 of 10',current:'10 s',trial:'20 s',benefit:'Fewer loads',
          tradeoff:'More VRAM',verify:'Compare after saving'}],current:'v2',previous:'v1',after:sample,before:sample}};
      }};
      panel.hass=ha; document.querySelector('main').append(panel);
    }""")
    assert page.evaluate("calls.length")==0
    page.evaluate("panel.hass={...ha,user:{id:'2',is_admin:true}}")
    page.get_by_text("Completed requests · p95").wait_for()
    page.get_by_text("Last voiced frame → verified device change · p50").wait_for()
    page.get_by_text("Last voiced frame → playback start · p95").wait_for()
    page.get_by_text("Performance summaries · 180 days", exact=False).wait_for()
    page.get_by_text("Changes with fewer than 44 samples", exact=False).wait_for()
    assert page.get_by_label("Window").locator("option:checked").inner_text() == "Default (48 days)"
    page.get_by_label("Window").select_option("7")
    assert page.evaluate("calls.at(-1).service_data.query.days") == 7
    page.get_by_label("Window").select_option("")
    assert page.evaluate("!('days' in calls.at(-1).service_data.query)")
    page.get_by_text("Satellite decisions and Assist tools").click()
    page.get_by_text("Kitchen vs Study").wait_for()
    page.get_by_text("Rated wrong satellite · Kitchen → Study · 3", exact=False).wait_for()
    page.get_by_text("2 targets accepted · 1 state changes verified", exact=False).wait_for()
    page.get_by_text("Filter comparable workloads").click()
    page.get_by_label("Profile",exact=True).select_option("voice")
    assert page.evaluate("calls.at(-1).service_data.query.filters.profile")=="voice"
    assert page.evaluate("calls.at(-1).service_data.config_entry_id")=="only"
    page.get_by_text("Dismiss", exact=True).click()
    assert not page.get_by_text("Reduce model loads").count()
    page.get_by_text("Restore dismissed suggestions").click()
    page.get_by_text("Reduce model loads").wait_for()
    assert page.evaluate("calls.every(c => c.service==='performance_report')")
    assert not page.locator("img").count()
    page.evaluate("panel.hass=ha")
    assert not page.locator("table").count()
    assert not errors, errors
    browser.close()
