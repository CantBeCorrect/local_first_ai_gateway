"""Real browser test with a mock Home Assistant websocket; no gateway secrets."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
CARD = ROOT / 'custom_components/local_first_ai_gateway/frontend/history-card.js'


def main():
    with sync_playwright() as pw:
        args = {'headless': True}
        if os.environ.get('GATEWAY_CHROMIUM_PATH'):
            args['executable_path'] = os.environ['GATEWAY_CHROMIUM_PATH']
        browser = pw.chromium.launch(**args)
        page = browser.new_page(accept_downloads=True)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.set_content('<main></main>')
        page.add_script_tag(path=str(CARD))
        page.evaluate('''() => {
          window.calls=[];
          window.records=[
            {id:'1',conversationId:'conv1',conversationAttribution:'inferred',actualModel:'<img src=x onerror=alert(1)>',route:'cloud',outcome:'completed',totalSeconds:2.1,estimatedApiCostUsd:0.001,sharedWarmup:{id:'w',stage:'loading_model',finished:false}},
            {id:'2',conversationId:'conv1',conversationAttribution:'inferred',actualModel:'qwen4',route:'local',outcome:'completed',totalSeconds:0.5,estimatedApiCostUsd:0},
            {id:'3',route:'local',outcome:'failed'}, {id:'4',route:'local',outcome:'completed'}];
          window.hassMock={user:{id:'admin',is_admin:true},callWS:async req=>{
            window.calls.push(req); const data=req.service_data;
            if(req.service==='list_history')return {response:{requests:window.records.filter(r=>(!data.conversation || r.conversationId===data.conversation)&&(!data.route || r.route===data.route)),nextOffset:null}};
            if(req.service==='delete_history'){window.records=data.request_id?window.records.filter(r=>r.id!==data.request_id):[];return {response:{deleted:1}};}
            throw Error('Unexpected request');
          }};
          window.card=document.createElement('local-first-ai-gateway-history');
          card.setConfig({title:'History test',page_size:30});card.hass=hassMock;document.querySelector('main').append(card);
        }''')
        page.get_by_text('4 requests on this page').wait_for()
        assert page.locator('.group').count() == 3, 'Unassigned rows were incorrectly grouped'
        assert page.locator('img').count() == 0, 'Untrusted model text inserted as HTML'
        assert page.evaluate('window.calls[0].return_response') is True
        assert page.evaluate('window.calls[0].domain') == 'local_first_ai_gateway'
        page.get_by_text('Filter this conversation').click()
        page.get_by_text('2 requests on this page').wait_for()
        assert page.locator('.group').count() == 1
        page.locator('summary').first.click()
        page.get_by_text('Shared warm-up ID', exact=True).wait_for()
        with page.expect_download() as downloaded:
            page.get_by_role('button', name='Export displayed JSON').click()
        assert downloaded.value.suggested_filename == 'gateway-request-history-page.json'
        page.once('dialog', lambda d: d.accept())
        page.get_by_role('button', name='Delete request', exact=True).first.click()
        page.get_by_text('1 requests on this page').wait_for()
        assert page.evaluate('window.calls.find(c=>c.service==="delete_history").service_data.confirm') is True
        count = page.evaluate('window.calls.length')
        page.evaluate('card.hass={...hassMock,user:{id:"admin",is_admin:false}}')
        page.get_by_text('Request history is available only to Home Assistant administrators.').wait_for()
        assert page.locator('.group').count() == 0
        assert page.evaluate('window.calls.length') == count
        assert not errors, errors
        browser.close()
    print('Browser history card grouping, filtering, export, deletion, XSS safety and admin-only display passed.')


if __name__ == '__main__':
    main()
