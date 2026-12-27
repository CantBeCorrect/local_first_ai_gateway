"""Real browser test with a mock Home Assistant websocket; no gateway secrets."""
import json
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
        page.add_script_tag(path=str(CARD.with_name('performance-card.js')))
        page.add_script_tag(path=str(CARD))
        page.evaluate('''() => {
          window.calls=[];
          window.records=[
            {id:'1',hasContent:true,satelliteEntityId:'assist_satellite.study',voiceCorrelationQuality:'ha_device',
              playback:{phase:'idle',playbackStartObserved:true,playbackDurationMs:1200,lastSpeechToDeviceActionMs:750,lastSpeechToFirstAudioMs:850,lastSpeechToPlaybackStartMs:950,listeningToProcessingMs:3400,speechEndToSttFinalMs:450,speechEndToRespondingMs:1300,vadSilenceTargetMs:700,vadAudioSpanMs:850,vadEventSpanMs:900,vadEventMinusAudioMs:50,audioEndpointReason:'smart_turn',audioListenMs:820,audioEndpointLatencyMs:360,audioSmartTurnMs:22,audioSmartTurnBackend:'desktop_cpu',audioSmartTurnProbability:0.94,audioSmartTurnEvaluations:2,audioSpeakerGateMs:18,audioGpuTseUsed:true,audioUpstreamSttMs:140,audioSttBackend:'desktop_gpu',audioSttSelection:{desktopReady:true,desktopAttempted:true,desktopElapsedMs:139,wyomingElapsedMs:100,backupHeldMs:39,reason:'desktop_within_grace',graceMs:500},audioHasUnprocessedClip:true,audioHasProcessedClip:true},conversationId:'conv1',conversationAttribution:'inferred',actualModel:'<img src=x onerror=alert(1)>',route:'cloud',outcome:'completed',totalSeconds:2.1,estimatedApiCostUsd:0.001,handover:{mode:'speculative',selectedAtSeconds:1.75,
              localTimeline:{start:0.1,queueStart:0.1,queueEnd:0.2,dispatch:0.2,cancel:2.4,end:2.5},
              cloudTimeline:{start:1,dispatch:1.1,offer:1.7,downstream:1.85,end:2},
              localSeconds:1.05,cloudSeconds:1,cloudPenaltyPercent:10,localAffinityAfter:true,fallbackTrigger:"first_content_timeout",firstContentBudgetMilliseconds:750,affinityDecision:"retained_after_cloud_win",localFirstProgressSeconds:0.21,localPreparedAfter:true,localFailureDetail:"context_overflow"},sharedWarmup:{id:'w',stage:'loading_model',finished:false}},
            {id:'2',satelliteEntityId:'assist_satellite.hall',reason:'duplicate_utterance_suppressed',duplicateDelayMs:64,playback:{phase:'idle',audioEndpointReason:'silero_silence',audioGpuTseUsed:false,audioGpuTseSkipReason:'vram_insufficient',audioHasUnprocessedClip:true,audioHasProcessedClip:false},conversationId:'conv1',conversationAttribution:'inferred',actualModel:'qwen4',route:'local',outcome:'completed',totalSeconds:0.5,estimatedApiCostUsd:0},
            {id:'3',route:'local',outcome:'failed'}, {id:'4',route:'local',outcome:'completed'}];
          window.hassMock={user:{id:'admin',is_admin:true},callWS:async req=>{
            window.calls.push(req); const data=req.service_data;
            if(req.service==='list_history' && data.limit===100 && window.sample)return {response:{requests:sample}};
            if(req.service==='list_history')return {response:{requests:window.records.filter(r=>(!data.conversation || r.conversationId===data.conversation)&&(!data.route || r.route===data.route)),nextOffset:null,displayCurrency:"EUR",usdToDisplay:0.8,exchangeRateDate:"2026-12-08"}};
            if(req.service==='get_history_content')return {response:{id:data.request_id,hasContent:true,promptText:'<img src=x onerror=alert(1)>',responseText:'retained synthetic response',toolCalls:[{name:'read_test',arguments:'{"entity":"lamp"}'}],toolResults:[{name:'read_test',content:'<img src=x onerror=alert(2)> tool result'}]}};
            if(req.service==='get_history_audio')return {response:{id:data.request_id,variant:data.variant,contentType:'audio/wav',bytes:48,audioBase64:'UklGRigAAABXQVZFZm10IBAAAAABAAEAgD4AAAB9AAACABAAZGF0YQQAAAABAgME'}};
            if(req.service==='export_conversation_debug')return {response:{schemaVersion:1,exportedAt:'2026-12-19T12:00:00Z',conversations:[{gatewayConversationId:data.conversation_id||null,source:data.source||null,gateway:{requests:window.records.filter(r=>data.conversation_id?r.conversationId===data.conversation_id:(data.request_ids||[]).includes(r.id)),unlinkedVoiceRuns:[]},homeAssistant:{assistPipelineDebug:{available:true,matchedRuns:[{pipelineRunId:'ap-run-1',correlation:{method:'conversation_id_hash',confidence:'exact'}}]}}}]}};
            if(req.service==='performance_report')return {response:{options:{},choices:[],after:null}};
            if(req.service==='rate_request')return {response:{saved:true}};
            if(req.service==='delete_history'){window.records=data.request_id?window.records.filter(r=>r.id!==data.request_id):[];return {response:{deleted:1}};}
            throw Error('Unexpected request');
          }};
          window.card=document.createElement('local-first-ai-gateway-history');
          card.setConfig({title:'History test',page_size:30});card.hass=hassMock;document.querySelector('main').append(card);
        }''')
        page.get_by_text('4 requests on this page').wait_for()
        first_summary = page.locator('.request > summary').first.inner_text()
        assert 'assist_satellite.study' in first_summary
        assert 'Listen 3.4 s' in first_summary
        assert 'Smart Turn (Desktop CPU · 22 ms · 94% · ×2)' in first_summary
        assert 'VoxLock TSE' in first_summary
        assert 'Whisper Desktop GPU' in first_summary
        assert 'STT tail 0.45 s' in first_summary
        assert 'End→Resp 1.3 s' in first_summary
        assert 'Playback 1.2 s' in first_summary
        assert 'Playback unconfirmed' not in first_summary
        assert 'Stage 4 GPU TSE' not in first_summary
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
        performance = page.get_by_role('button', name='Performance', exact=True)
        performance.click()
        page.get_by_text('No matching measurements.', exact=False).wait_for()
        assert page.evaluate("calls.at(-1).service === 'performance_report'")
        performance.click()
        page.get_by_text('Performance insights').click()
        page.get_by_text('Filter this conversation').click()
        page.get_by_text('2 requests on this page').wait_for()
        assert page.locator('.group').count() == 1
        page.locator('.request > summary').first.click()
        timeline=page.locator('.timeline').first
        timeline.get_by_text('End-to-end voice turn timeline', exact=True).wait_for()
        timeline.get_by_text('Stage 4 · VoxLock TSE', exact=True).wait_for()
        timeline.get_by_text('Whisper STT', exact=True).wait_for()
        timeline.get_by_text('Some work continued',exact=False).wait_for()
        assert timeline.locator('.gw-timeline .interval.cloud').evaluate('e=>[e.style.left,e.style.width]')==['40%','40%']
        timeline.get_by_text('Event times from request start').click()
        events=timeline.locator('.event').all_text_contents()
        assert any('Local cancellation requested' in e and '2.4 s' in e for e in events)
        assert any('Cloud selected' in e and '1.75 s' in e for e in events)
        assert any('First text sent to client' in e and '1.85 s' in e for e in events)
        page.get_by_text("The wait budget was 750 ms.", exact=False).wait_for()
        assert "local_fallback_milliseconds" in page.get_by_text("Review related settings").first.get_attribute("href")
        first_req = page.locator('.request').first
        first_req.get_by_text("All timings and technical details", exact=True).click()
        for label, expected in [('Last voiced frame to detected end', 'Unavailable'), ('Configured silence target', '700'),
                                ('Last voiced frame to verified device change', '750'), ('Last voiced frame to first audio', '850'),
                                ('Last voiced frame to playback start', '950'), ('Wyoming finalization', '100'), ('Usable backup held', '39'),
                                ('Audio between detected positions', '850'), ('Elapsed minus audio', '50'),
                                ('Elapsed between speech detection events', '900'), ('Detected end to final transcript', '450'), ('Detected end to first audio', 'Unavailable'),
                                ('Audio listen duration', '820'), ('Audio endpoint latency', '360'), ('Smart Turn inference', '22'), ('Speaker gate inference', '18'), ('Whisper STT', '140')]:
            assert first_req.get_by_text(label+' (ms)', exact=True).evaluate('e=>e.nextElementSibling.textContent') == expected
        assert first_req.get_by_text('Audio endpoint reason', exact=True).evaluate('e=>e.nextElementSibling.textContent') == 'smart_turn'
        assert first_req.get_by_text('desktop within grace', exact=True).count() == 1
        assert first_req.get_by_text('Smart Turn probability', exact=True).evaluate('e=>e.nextElementSibling.textContent') == '94.0% (0.9400)'
        assert first_req.get_by_text('Smart Turn evaluations', exact=True).evaluate('e=>e.nextElementSibling.textContent') == '2'
        assert first_req.get_by_text('Stage 4 VoxLock TSE used', exact=True).evaluate('e=>e.nextElementSibling.textContent') == 'Yes'
        assert not page.evaluate('window.calls.some(c=>c.service==="get_history_audio")')
        first_req.get_by_role('button', name='Play original audio (Stages 1–3)').click()
        first_req.get_by_text('Original audio (Stages 1–3)', exact=True).wait_for()
        assert first_req.locator('audio').evaluate('a=>a.src.startsWith("blob:") && !a.hidden') is True
        first_req.get_by_role('button', name='Play Stage 4 audio').click()
        first_req.get_by_text('Stage 4 processed audio', exact=True).wait_for()
        audio_calls = page.evaluate('window.calls.filter(c=>c.service==="get_history_audio").map(c=>c.service_data)')
        assert audio_calls == [{'request_id': '1', 'variant': 'unprocessed', 'confirm': True}, {'request_id': '1', 'variant': 'processed', 'confirm': True}]
        second_req = page.locator('.request').nth(1)
        second_req.locator('> summary').click()
        assert second_req.get_by_role('button', name='Play original audio (Stages 1–3)').count() == 1
        assert second_req.get_by_role('button', name='Play Stage 4 audio').count() == 0
        second_req.locator('> summary').click()
        rating = page.locator('.request[open] .feedback').first
        rating.get_by_label('Rate this request').select_option('wrong_satellite')
        rating.get_by_label('Intended entity or satellite').fill('assist_satellite.study')
        rating.get_by_text('Save feedback').click()
        rating.get_by_text('Saved with target').wait_for()
        assert page.evaluate('calls.at(-1).service_data.intended') == 'assist_satellite.study'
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
        assert 'vadEventMinusAudioMs' in export
        assert 'retained synthetic response' not in export and 'read_test' not in export
        page.get_by_role('button', name='Hide retained text').click()
        assert page.get_by_text('retained synthetic response', exact=True).count() == 0
        page.get_by_role('button', name='Conversation log', exact=True).click()
        count = page.evaluate('window.calls.filter(c=>c.service==="get_history_content").length')
        page.get_by_text('Voice requests without retained text (1)').click()
        assert 'assist_satellite.hall' in page.locator('.voice').inner_text()
        assert 'Duplicate suppressed' in page.locator('.voice').inner_text()
        page.get_by_role('button', name='Show conversations').wait_for()
        assert page.evaluate('window.calls.filter(c=>c.service==="get_history_content").length') == count
        page.get_by_role('button', name='Show conversations').click()
        page.get_by_text('retained synthetic response', exact=True).wait_for()
        assert 'assist_satellite.study' in page.locator('.transcript .voice').inner_text()
        assert page.locator('.message h3').all_text_contents() == ['You', 'Assistant']
        assert page.get_by_text('Tool calls returned', exact=True).count() == 0
        with page.expect_download() as downloaded:
            page.locator('.transcript').get_by_role('button', name='Export debug bundle').first.click()
        assert downloaded.value.suggested_filename == 'gateway-debug-conv1.json'
        debug_bundle = json.loads(downloaded.value.path().read_text())
        assert debug_bundle['conversations'][0]['homeAssistant']['assistPipelineDebug']['matchedRuns'][0]['pipelineRunId'] == 'ap-run-1'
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
        # Split turns across pages, including a private turn in an otherwise public group.
        page.evaluate("""() => {
          window.sample=null;
          card.filters={};
          window.records=Array.from({length:23},(_,i)=>({
            id:String(i),conversationId:'conv'+i,source:'office',hasContent:true,satelliteEntityId:'assist_satellite.study',playback:{phase:'idle'},
            profile:({1:'private',2:'voice-private',21:'private-interactive'})[i] || 'voice',
            totalSeconds:i
          }));
          records.push({...records[0],id:'older',profile:'private'}, {...records[3],id:'first',totalSeconds:99});
          const original=hassMock.callWS;
          card.hass={...hassMock,callWS:async req=>{
            if(window.failRead && req.service==='get_history_content') throw Error('Read failed');
            if(req.service!=='list_history') return original(req);
            const {conversation,offset}=req.service_data;
            const rows=records.filter(r=>!conversation || r.conversationId===conversation);
            return {response:{requests:rows.slice(offset,offset+20),nextOffset:offset+20<rows.length?offset+20:null}};
          }};
          window.calls=[];
        }""")
        page.get_by_role('button', name='Conversation log', exact=True).click()
        open_export = page.get_by_role('button', name='Export conversations')
        open_export.click()
        dialog = page.get_by_role('dialog')
        choices = dialog.locator('.choices input')
        dialog.get_by_text('Download JSON (17)').wait_for()
        assert choices.count() == 20
        assert all(not choices.nth(i).is_checked() for i in [0, 1, 2])
        choices.nth(4).uncheck()
        dialog.get_by_text('Select 20 more').click()
        dialog.get_by_text('Download JSON (18)').wait_for()
        assert choices.count() == 23 and not choices.nth(21).is_checked()
        assert not choices.nth(4).is_checked()
        assert not page.evaluate('calls.some(c=>c.service==="get_history_content")')
        dialog.get_by_text('Options', exact=True).click()
        dialog.get_by_text('Deselect all', exact=True).click()
        assert dialog.get_by_text('Download JSON (18)').is_disabled()
        dialog.get_by_text('Select all', exact=True).click()
        assert dialog.locator('details input:not(:checked)').count() == 0
        assert not choices.nth(0).is_checked()
        dialog.get_by_text('Restore default').click()
        dialog.get_by_label('Assistant messages').uncheck()
        with page.expect_download() as downloaded:
            dialog.get_by_text('Download JSON (18)').click()
        dialog.wait_for(state='hidden')
        assert downloaded.value.suggested_filename == 'gateway-conversations.json'
        data = json.loads(downloaded.value.path().read_text())['conversations']
        assert len(data) == 18
        turns = data[0]['requests']
        assert [r['totalSeconds'] for r in turns] == [99, 3]
        assert turns[0]['playback']['phase'] == 'idle' and 'satelliteEntityId' not in turns[0]
        assert turns[0]['toolCalls'][0]['name'] == 'read_test'
        assert 'tool result' in turns[0]['toolResults'][0]['content']
        assert 'promptText' in turns[0] and not {'responseText','id','source'}.intersection(turns[0])
        assert not set(page.evaluate('calls.map(c=>c.service_data.request_id)')).intersection({'older','0','1','2','4','21'})
        page.evaluate('window.calls=[]')
        open_export.click()
        dialog.get_by_text('Download JSON (17)').wait_for()
        choices.nth(2).check()
        dialog.get_by_text('Options', exact=True).click()
        dialog.get_by_text('Deselect all', exact=True).click()
        dialog.get_by_label('Request and conversation IDs').check()
        dialog.get_by_label('Satellite identity').check()
        with page.expect_download() as downloaded:
            dialog.get_by_text('Download JSON (18)').click()
        assert json.loads(downloaded.value.path().read_text())['conversations'][0]['requests'] == [
            {'id':'2','conversationId':'conv2','satelliteEntityId':'assist_satellite.study'}]
        assert not page.evaluate('calls.some(c=>c.service==="get_history_content")')
        # A failed read must leave the selection available for retry or cancellation.
        page.evaluate('window.failRead=true')
        open_export.click()
        dialog.get_by_text('Download JSON (17)').click()
        dialog.get_by_text('Export failed. Read failed').wait_for()
        assert dialog.get_by_text('Download JSON (17)').is_enabled()
        dialog.get_by_text('Cancel', exact=True).click()
        dialog.wait_for(state='hidden')
        # Single-conversation full debug export from dialog row and via Select none + Download full debug.
        page.evaluate('window.failRead=false; window.calls=[]')
        open_export.click()
        dialog.get_by_text('Download full debug (17)').wait_for()
        with page.expect_download() as downloaded:
            dialog.locator('.choice-debug').first.click()
        dialog.wait_for(state='hidden')
        assert downloaded.value.suggested_filename == 'gateway-debug-conv0.json'
        row_debug = json.loads(downloaded.value.path().read_text())
        assert row_debug['conversations'][0]['gatewayConversationId'] == 'conv0'
        open_export.click()
        dialog.get_by_role('button', name='Select none', exact=True).click()
        dialog.get_by_text('Download full debug (0)').wait_for()
        assert dialog.get_by_text('Download full debug (0)').is_disabled()
        choices.nth(0).check()
        choices.nth(3).check()
        with page.expect_download() as downloaded:
            dialog.get_by_text('Download full debug (2)').click()
        dialog.wait_for(state='hidden')
        assert downloaded.value.suggested_filename == 'gateway-debug-bundle.json'
        multi_debug = json.loads(downloaded.value.path().read_text())
        assert [c['gatewayConversationId'] for c in multi_debug['conversations']] == ['conv0', 'conv3']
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
        page.get_by_text('Edit instant order as text').click()
        page.get_by_role('textbox', name='instant model order').fill('p/m')
        page.once('dialog', lambda d: d.accept())
        page.get_by_role('button', name='Save instant order').click()
        page.get_by_text('Settings revision 5').wait_for()
        page.get_by_text('Edit voice order as text').click()
        page.get_by_role('textbox', name='voice model order').fill('p/m')
        page.once('dialog', lambda d: d.accept())
        page.get_by_role('button', name='Save voice order').click()
        page.get_by_text('Settings revision 6').wait_for()
        # Cloud administration, including stale revisions, keyed endpoints and profile order.
        page.evaluate("""() => {
          const prior = providerHass.callWS;
          providerHass.callWS = async req => {
            if (req.service !== 'manage_cloud_target') return prior(req);
            const d = req.service_data;
            providerCalls.push(req);
            if (window.rejectEdit) throw Error('Stale revision');
            if (!d.confirm || d.revision !== providerMock.revision) throw Error('Wrong revision');
            const ps = providerMock.providers;
            const p = ps.find(item => item.id === d.provider_id);
            const m = p?.models.find(item => item.id === d.model_id);
            switch (d.operation) {
              case 'add_provider': ps.push({id:d.provider_id,models:[],...d.fields}); break;
              case 'edit_provider': Object.assign(p,d.fields); break;
              case 'remove_provider': ps.splice(ps.indexOf(p),1); break;
              case 'add_model': p.models.push({id:d.model_id,...d.fields}); break;
              case 'edit_model': Object.assign(m,d.fields); break;
              case 'remove_model': p.models.splice(p.models.indexOf(m),1); break;
              default: throw Error('Unexpected operation');
            }
            providerMock.revision++;
            return {response:{updated:true}};
          };
        }""")
        card = page.locator("local-first-ai-gateway-providers")
        def click(label, revision=None):
            if revision:
                page.once('dialog', lambda d: d.accept())
            card.get_by_role('button', name=label, exact=True).last.click()
            if revision:
                card.get_by_text('Settings revision ' + str(revision), exact=True).wait_for(timeout=4000)

        click('Edit provider')
        assert card.get_by_label('Chat completions endpoint').is_disabled()
        assert card.locator('input[type=password]').count() == 0
        click('Cancel')
        click('Add provider')
        card.get_by_label('Provider ID').fill('provider-2')
        card.get_by_label('Chat completions endpoint').fill('https://example.invalid/chat')
        click('Save provider', 7)
        assert page.evaluate('providerMock.providers[1].enabled') is False
        click('Edit provider')
        card.get_by_label('Concurrent requests').fill('7')
        page.evaluate('window.rejectEdit = true')
        page.once('dialog', lambda d: d.accept())
        click('Save provider')
        card.get_by_text('Stale revision', exact=False).wait_for()
        assert card.get_by_label('Concurrent requests').input_value() == "7"
        page.evaluate('window.rejectEdit = false')
        click('Save provider', 8)
        click('Add model')
        card.get_by_label('Model ID').fill('fast')
        card.get_by_label('API model name').fill('cloud/v2')
        card.get_by_label('Reasoning effort').select_option('high')
        card.get_by_label('Input USD per million tokens').fill('0')
        card.get_by_label('Stream usage').uncheck()
        click('Save model', 9)
        assert page.evaluate('providerCalls.at(-2).service_data.fields.input_usd_per_million') == 0
        assert page.evaluate('providerCalls.at(-2).service_data.fields.output_usd_per_million') is None
        assert page.evaluate('providerCalls.at(-2).service_data.fields.supports_stream_usage') is False
        click('Edit model')
        card.get_by_label('Temperature').fill('0.4')
        click('Save model', 10)
        assert page.evaluate('providerMock.providers[1].models[0].temperature') == .4
        instant = card.locator('section').filter(has_text='instant model order')
        instant.get_by_label('Choose instant model').select_option('provider-2/fast')
        instant.get_by_role('button',name='Append').click()
        instant.get_by_label('Move provider-2/fast up').click()
        click('Save instant order', 11)
        assert page.evaluate('providerMock.profiles.instant.model_order') == ['provider-2/fast', 'p/m']
        instant.get_by_label('Remove provider-2/fast from instant').click()
        click('Save instant order', 12)
        page.once('dialog', lambda d: d.dismiss())
        click('Remove model')
        assert page.evaluate('providerMock.revision') == 12
        click('Remove model', 13)
        click('Remove provider', 14)
        assert page.evaluate('providerMock.providers.length') == 1
        assert not page.evaluate('providerCalls.some(req => /api_?key/i.test(JSON.stringify(req.service_data)))')
        page.evaluate('providerCard.hass={...providerHass,user:{id:"admin",is_admin:false}}')
        page.get_by_text('Provider management is available only to Home Assistant administrators.').wait_for()
        assert page.get_by_role('button', name='Enable model', exact=True).count() == 0
        assert not errors, errors
        browser.close()
    print('Browser history card grouping, filtering, export, deletion, XSS safety and admin-only display passed.')


if __name__ == '__main__':
    main()
