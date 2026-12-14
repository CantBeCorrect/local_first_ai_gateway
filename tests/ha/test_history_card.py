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
            {id:'1',hasContent:true,conversationId:'conv1',conversationAttribution:'inferred',actualModel:'<img src=x onerror=alert(1)>',route:'cloud',outcome:'completed',totalSeconds:2.1,estimatedApiCostUsd:0.001,handover:{mode:'speculative',selectedAtSeconds:1.75,
              localTimeline:{start:0.1,queueStart:0.1,queueEnd:0.2,dispatch:0.2,cancel:2.4,end:2.5},
              cloudTimeline:{start:1,dispatch:1.1,offer:1.7,downstream:1.85,end:2},
              localSeconds:1.05,cloudSeconds:1,cloudPenaltyPercent:10,localAffinityAfter:true,fallbackTrigger:"first_content_timeout",firstContentBudgetMilliseconds:750,affinityDecision:"retained_after_cloud_win",localFirstProgressSeconds:0.21,localPreparedAfter:true,localFailureDetail:"context_overflow"},sharedWarmup:{id:'w',stage:'loading_model',finished:false}},
            {id:'2',conversationId:'conv1',conversationAttribution:'inferred',actualModel:'qwen4',route:'local',outcome:'completed',totalSeconds:0.5,estimatedApiCostUsd:0},
            {id:'3',route:'local',outcome:'failed'}, {id:'4',route:'local',outcome:'completed'}];
          window.hassMock={user:{id:'admin',is_admin:true},callWS:async req=>{
            window.calls.push(req); const data=req.service_data;
            if(req.service==='list_history' && data.limit===100 && window.sample)return {response:{requests:sample}};
            if(req.service==='list_history')return {response:{requests:window.records.filter(r=>(!data.conversation || r.conversationId===data.conversation)&&(!data.route || r.route===data.route)),nextOffset:null,displayCurrency:"EUR",usdToDisplay:0.8,exchangeRateDate:"2026-12-08"}};
            if(req.service==='get_history_content')return {response:{id:data.request_id,hasContent:true,promptText:'<img src=x onerror=alert(1)>',responseText:'retained synthetic response',toolCalls:[{name:'read_test',arguments:'{"entity":"lamp"}'}],toolResults:[{name:'read_test',content:'<img src=x onerror=alert(2)> tool result'}]}};
            if(req.service==='delete_history'){window.records=data.request_id?window.records.filter(r=>r.id!==data.request_id):[];return {response:{deleted:1}};}
            throw Error('Unexpected request');
          }};
          window.card=document.createElement('local-first-ai-gateway-history');
          card.setConfig({title:'History test',page_size:30});card.hass=hassMock;document.querySelector('main').append(card);
        }''')
        page.get_by_text('4 requests on this page').wait_for()
        assert '€0.0008' in page.locator('.group').first.inner_text()
        assert page.locator('.group').count() == 3, 'Unassigned rows were incorrectly grouped'
        assert page.locator('img').count() == 0, 'Untrusted model text inserted as HTML'
        assert page.evaluate('window.calls[0].return_response') is True
        assert page.evaluate('window.calls[0].domain') == 'local_first_ai_gateway'
        insights = page.locator('.insights')
        page.get_by_text('Performance insights').click()
        insights.get_by_text('No repeated pattern', exact=False).wait_for()
        page.evaluate('''() => {
          window.sample=Array.from({length:20},(_,i)=>({id:String(i),outcome:'completed',
            totalSeconds:2,route:i<10?'cloud':'local',profile:i<10?'voice':'background',
            reportedLoadSeconds:i>=10 ? 1:0, queueWaitSeconds:i>=10 ? 0.6:0,
            handover:{fallbackTrigger:'first_content_timeout', firstContentBudgetMilliseconds:750,
              localSeconds:1.5, localOutcome:i<3?'discarded_valid':'cancelled'}}));
        }''')
        insights.get_by_text('Refresh insights').click()
        insights.get_by_text('3 of 10 cloud completions', exact=False).wait_for()
        insights.get_by_text('background · Reduce repeated model loads').wait_for()
        insights.get_by_text('background · Reduce queue delays').wait_for()
        insights.get_by_label('Insights profile').select_option('voice')
        assert insights.get_by_text('Review setting', exact=True).count() == 1
        assert 'voice_local_fallback_milliseconds' in insights.get_by_text('Review setting').get_attribute('href')
        insights.get_by_text('Review evidence').click()
        assert insights.get_by_text('Budget 750 ms', exact=False).count() == 3
        assert page.evaluate('calls.every(c=>c.service==="list_history")')
        page.get_by_text('Performance insights').click()
        page.get_by_text('Filter this conversation').click()
        page.get_by_text('2 requests on this page').wait_for()
        assert page.locator('.group').count() == 1
        page.locator('.request > summary').first.click()
        timeline=page.locator('.timeline').first
        timeline.get_by_text('Some work continued',exact=False).wait_for()
        assert timeline.locator('.interval.cloud').evaluate('e=>[e.style.left,e.style.width]')==['40%','40%']
        timeline.get_by_text('Event times from request start').click()
        events=timeline.locator('.event').all_text_contents()
        assert any('Local cancellation requested' in e and '2.4 s' in e for e in events)
        assert any('Cloud selected' in e and '1.75 s' in e for e in events)
        assert any('First text sent to client' in e and '1.85 s' in e for e in events)
        page.get_by_text("The wait budget was 750 ms.", exact=False).wait_for()
        assert "local_fallback_milliseconds" in page.get_by_text("Review related settings").first.get_attribute("href")
        page.get_by_text("All timings and technical details", exact=True).first.click()
        page.get_by_text('Shared warm-up ID', exact=True).wait_for()
        page.get_by_text('Handover mode', exact=True).wait_for()
        page.get_by_text('Local prepared after', exact=True).wait_for()
        page.get_by_text('context_overflow', exact=True).wait_for()
        page.get_by_text('speculative', exact=True).wait_for()
        page.get_by_text('Fallback trigger', exact=True).wait_for()
        page.get_by_text('retained_after_cloud_win', exact=True).wait_for()
        assert not page.evaluate('window.calls.some(c=>c.service==="get_history_content")')
        page.get_by_role('button', name='Show retained text').click()
        page.get_by_text('retained synthetic response', exact=True).wait_for()
        assert page.locator('img').count() == 0
        page.get_by_text('Tool calls returned', exact=True).click()
        page.get_by_text('{"entity":"lamp"}', exact=True).wait_for()
        page.get_by_text('Tool results received', exact=True).click()
        page.get_by_text('<img src=x onerror=alert(2)> tool result', exact=True).wait_for()
        assert page.locator('img').count() == 0
        assert page.evaluate('window.calls.find(c=>c.service==="get_history_content").service_data.confirm') is True
        with page.expect_download() as downloaded:
            page.get_by_role('button', name='Export displayed JSON').click()
        assert downloaded.value.suggested_filename == 'gateway-request-history-page.json'
        export = downloaded.value.path().read_text()
        assert 'retained synthetic response' not in export and 'read_test' not in export
        page.get_by_role('button', name='Hide retained text').click()
        assert page.get_by_text('retained synthetic response', exact=True).count() == 0
        page.get_by_role('button', name='Conversation log', exact=True).click()
        count = page.evaluate('window.calls.filter(c=>c.service==="get_history_content").length')
        page.get_by_role('button', name='Show conversations').wait_for()
        assert page.evaluate('window.calls.filter(c=>c.service==="get_history_content").length') == count
        page.get_by_role('button', name='Show conversations').click()
        page.get_by_text('retained synthetic response', exact=True).wait_for()
        assert page.locator('.message h3').all_text_contents() == ['You', 'Assistant']
        assert page.get_by_text('Tool calls returned', exact=True).count() == 0
        page.get_by_role('button', name='Hide conversations').click()
        assert page.locator('.message').count() == 0
        page.get_by_role('button', name='Technical history', exact=True).click()
        page.locator('.request > summary').first.click()
        page.once('dialog', lambda d: d.accept())
        page.get_by_role('button', name='Delete request', exact=True).first.click()
        page.get_by_text('1 requests on this page').wait_for()
        page.locator('.request > summary').first.click()
        page.get_by_text('Request timeline',exact=True).wait_for()
        assert page.locator('.interval.cloud,.interval.local').count()==0
        assert page.evaluate('window.calls.find(c=>c.service==="delete_history").service_data.confirm') is True
        count = page.evaluate('window.calls.length')
        page.evaluate('card.hass={...hassMock,user:{id:"admin",is_admin:false}}')
        page.get_by_text('Request history is available only to Home Assistant administrators.').wait_for()
        assert page.locator('.group').count() == 0
        assert page.evaluate('window.calls.length') == count
        assert not errors, errors
        page.add_script_tag(path=str(CARD.with_name('providers-card.js')), type='module')
        page.wait_for_function("() => !!customElements.get('local-first-ai-gateway-providers')")
        page.evaluate('''() => {
          window.providerCalls=[];
          window.providerMock={revision:3,providers:[{id:'p',enabled:true,key_configured:true,models:[{id:'m',model:'<img src=x onerror=alert(1)>',enabled:true}]}],profiles:{instant:{allow_cloud:true,model_order:['p/m'],selection_strategy:'ordered'},voice:{allow_cloud:true,model_order:[],selection_strategy:'ordered'}}};
          window.providerHass={user:{id:'admin',is_admin:true},callWS:async req=>{providerCalls.push(req);const d=req.service_data;if(req.service==='list_provider_configuration')return {response:providerMock};if(req.service==='set_cloud_target_enabled'){providerMock.providers[0].models[0].enabled=d.enabled;providerMock.revision++;return {response:{updated:true}};}if(req.service==='set_profile_model_order'){providerMock.profiles[d.profile].model_order=d.model_order;providerMock.revision++;return {response:{updated:true}};}throw Error('Unexpected request');}};
          window.providerCard=document.createElement('local-first-ai-gateway-providers');providerCard.setConfig({});providerCard.hass=providerHass;document.querySelector('main').append(providerCard);
        }''')
        page.get_by_text('Settings revision 3').wait_for()
        assert page.locator('img').count() == 0
        page.once('dialog', lambda d: d.accept())
        page.get_by_role('button', name='Disable model', exact=True).click()
        page.get_by_text('Settings revision 4').wait_for()
        assert page.evaluate('providerCalls.find(c=>c.service==="set_cloud_target_enabled").service_data.revision') == 3
        assert page.evaluate('providerCalls.find(c=>c.service==="set_cloud_target_enabled").service_data.confirm') is True
        page.get_by_role('textbox', name='instant model order').fill('p/m')
        page.once('dialog', lambda d: d.accept())
        page.get_by_role('button', name='Save instant order').click()
        page.get_by_text('Settings revision 5').wait_for()
        page.get_by_role('textbox', name='voice model order').fill('p/m')
        page.once('dialog', lambda d: d.accept())
        page.get_by_role('button', name='Save voice order').click()
        page.get_by_text('Settings revision 6').wait_for()
        page.evaluate('providerCard.hass={...providerHass,user:{id:"admin",is_admin:false}}')
        page.get_by_text('Provider management is available only to Home Assistant administrators.').wait_for()
        assert page.get_by_role('button', name='Enable model', exact=True).count() == 0
        assert not errors, errors
        browser.close()
    print('Browser history card grouping, filtering, export, deletion, XSS safety and admin-only display passed.')


if __name__ == '__main__':
    main()
