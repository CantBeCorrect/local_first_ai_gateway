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
        const sample={times:{total:{n:36,p50:320,p95:910}},counts:{requests:36,completed:35,local:34},costUsd:0.03};
        return {response:{choices:['v2','v1'],options:{profile:['voice','private'],model:['<img src=x>']},
          suggestions:[{setting:'keep_alive_seconds',title:'Reduce model loads',scope:'voice',
          confidence:'Limited',evidence:'3 of 10',current:'10 s',trial:'20 s',benefit:'Fewer loads',
          tradeoff:'More VRAM',verify:'Compare after saving'}],current:'v2',previous:'v1',after:sample,before:sample}};
      }};
      panel.hass=ha; document.querySelector('main').append(panel);
    }""")
    assert page.evaluate("calls.length")==0
    page.evaluate("panel.hass={...ha,user:{id:'2',is_admin:true}}")
    page.get_by_text("Completed requests · p95").wait_for()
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
