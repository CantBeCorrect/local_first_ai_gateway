"""Real browser test for model onboarding, metadata, explicit consent and admin access."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[2]
CARD=ROOT/'custom_components/local_first_ai_gateway/frontend/models-card.js'

def main():
    with sync_playwright() as pw:
        args={'headless':True}
        if os.environ.get('GATEWAY_CHROMIUM_PATH'): args['executable_path']=os.environ['GATEWAY_CHROMIUM_PATH']
        browser=pw.chromium.launch(**args); page=browser.new_page(); errors=[]; page.on('pageerror',lambda e: errors.append(str(e)))
        page.set_content('<main></main>'); page.add_script_tag(path=str(CARD))
        page.evaluate('''() => {
          window.calls=[]; window.doc={online:true,activeModel:'fake:latest',providers:[{id:'openrouter',name:'OpenRouter',keyConfigured:false}],configured:[],local:[{id:'fake:latest',bytes:5368709120,vramBytes:4294967296,quantization:'Q4'}],jobs:[],performance:[],hardware:{stale:false,sample:{ramTotalBytes:17179869184,ramFreeBytes:8589934592,diskTotalBytes:107374182400,diskFreeBytes:53687091200,gpus:[]}}};
          window.hassMock={user:{id:'admin',is_admin:true},callWS:async req=>{calls.push(req);
            if(req.service==='apply_pipeline_changes'){
              if(calls.filter(c=>c.service===req.service).length===1)throw Error('Settings changed. Review again.');
              doc.routing.profiles.interactive={override:'other:8b',pool:''};
              doc.routing.revision++;
              return {response:{}};
            }
            switch(req.operation){
            case 'detail':return {capabilities:['completion','tools'],context:32768,expertCount:128,expertUsedCount:8};
            case 'list':return doc;
            case 'discover':return {models:[{id:'org/model',context:8192,inputPrice:1,outputPrice:2,capabilities:['tools'],priceSource:'provider_reported'},{id:'<img src=x onerror=alert(1)>',capabilities:[]}]};
            case 'add':doc.providers[0].keyConfigured=true;doc.configured=[{providerPreset:'openrouter',model:req.model}];return {added:true};
            case 'browse':if(doc.nativeLlamaEnabled)return {models:[{id:req.family?'example/demo:demo-Q4_K_M.gguf':'example/demo',bytes:5368709120}]};return {models:[{id:req.family?'qwen3:8b':'qwen3'}]};
            case 'remote_size':return {bytes:5368709120};
            case 'voice_reference':return {sttFinalToFirstAudioMs:{count:11,p50:640,p95:950},sttFinalToPlaybackMs:{count:10,p50:710,p95:1040}};
            case 'voice':doc.jobs=[{id:'2',model:req.model,kind:'voice',state:'waiting_for_desktop'}];return doc.jobs[0];
            case 'job':doc.jobs=[{id:'1',model:req.model,kind:req.kind,state:'waiting_for_desktop'}];return doc.jobs[0];
            default:throw Error('Unexpected request');}}};
          window.card=document.createElement('local-first-ai-gateway-models');card.setConfig({title:'Model library test'});card.hass=hassMock;document.querySelector('main').append(card);
        }''')
        page.get_by_text('Active: fake:latest',exact=False).wait_for()
        assert page.get_by_role('button',name='Delete download').count()==0
        page.get_by_label('Provider API key').fill('mock-secret-only')
        page.get_by_role('button',name='Discover models').click()
        page.get_by_text('org/model',exact=True).wait_for()
        assert page.locator('img').count()==0
        assert page.evaluate('calls.find(x=>x.operation==="discover").api_key')=='mock-secret-only'
        page.once('dialog',lambda d:d.accept()); page.get_by_role('button',name='Add model',exact=True).first.click()
        page.get_by_role('button',name='Already configured').wait_for()
        assert page.get_by_label('Provider API key').input_value()==''
        assert page.evaluate('calls.find(x=>x.operation==="add").confirm') is True
        assert page.evaluate('calls.find(x=>x.operation==="add").enable') is False
        page.get_by_placeholder('Search downloadable models').fill('qwen')
        page.get_by_role('button',name='Search Ollama').click(); page.get_by_text('qwen3',exact=True).wait_for()
        page.get_by_role('button',name='Variants').click(); page.get_by_text('qwen3:8b',exact=True).wait_for()
        page.get_by_role('button',name='Check download size').click(); page.get_by_text('Download layers: 5.00 GiB',exact=False).wait_for()
        page.once('dialog',lambda d:d.accept()); page.get_by_role('button',name='Select / install',exact=True).first.click()
        page.get_by_text('select · qwen3:8b · waiting_for_desktop',exact=True).wait_for()
        assert page.evaluate('calls.find(x=>x.operation==="job").wake') is False
        # Local comparison uses measured memory, matching plans and per-scenario results.
        page.evaluate("""() => {
          doc.routing={revision:8,headroomMiB:1024,defaultModel:'fake',plans:'other:8b@8192@4096@'+'a'.repeat(64),
            profiles:{interactive:{override:'',pool:'fake,small:1b'},voice:{override:'fake',pool:''}}};
          doc.local[0].running=true;
          doc.local.push({id:'other:8b',bytes:4400000000,digest:'sha256:'+'a'.repeat(64)});
          doc.hardware.sample.gpus=[{name:'GPU',vramTotalBytes:8589934592,vramUsedBytes:4294967296}];
          doc.jobs=[{kind:'benchmark',state:'completed',model:'other:8b',scenario:'tool',seconds:2.5,tokensPerSecond:25,checkPassed:false},
            {kind:'benchmark',state:'completed',model:'fake',scenario:'simple',seconds:2,tokensPerSecond:40}];
          doc.performance=[{model:'fake',route:'local',samples:10,meanFirstByteSeconds:0.21,meanTokensPerSecond:48}];
          return card.refresh();
        }""")
        matrix=page.locator('.matrix')
        matrix.get_by_text('Assist actions may fail',exact=True).wait_for()
        matrix.get_by_text('Unassigned',exact=True).wait_for()
        matrix.get_by_text('40.0 tok/s',exact=True).wait_for()
        matrix.get_by_text('0.21 s',exact=True).wait_for()
        matrix.get_by_text('Exceeds available VRAM',exact=False).wait_for()
        page.get_by_label('Compare workload').select_option('tool')
        assert matrix.get_by_text('25.0 tok/s',exact=True).count()==1
        assert matrix.get_by_text('40.0 tok/s',exact=True).count()==0
        page.get_by_label('Target profile').select_option('interactive')
        review=page.get_by_role('button',name='Review assignment · other:8b')
        review.click()
        page.get_by_text('This removes the profile',exact=False).wait_for()
        page.get_by_text('The last tool-calling check failed',exact=False).wait_for()
        page.get_by_role('button',name='Cancel assignment').click()
        assert page.evaluate('calls.every(c=>c.type!=="call_service")')
        review.click()
        confirm=page.get_by_role('button',name='Confirm assignment')
        confirm.click()
        page.get_by_text('Settings changed. Review again.').wait_for()
        assert page.evaluate('doc.routing.profiles.interactive.pool')=='fake,small:1b'
        confirm.click()
        page.get_by_text('other:8b assigned to interactive.').wait_for()
        assert page.evaluate('calls.find(c=>c.service==="apply_pipeline_changes").service_data')=={
            'revision':8,'confirm':True,'changes':{'balanced_local_model_override':'other:8b','balanced_local_pool':''}}
        page.evaluate('''() => {doc.hardware.stale=true;doc.online=false;return card.refresh();}''')
        page.get_by_text('Available VRAM unknown',exact=False).wait_for()
        assert page.get_by_role('button',name='Review assignment · fake:latest').is_disabled()
        page.evaluate('() => { doc.nativeLlamaEnabled=true; doc.nativeLlamaMoeCacheMode="auto"; doc.local[0].ollamaShare="shared"; doc.local[0].moeCacheMiB=4096; return card.refresh(); }')
        page.get_by_text('Shared with Ollama',exact=True).wait_for()
        page.get_by_text('MoE cache 4096 MiB',exact=True).wait_for()
        page.get_by_role('button',name='Details').first.click()
        page.get_by_text('MoE: 128 experts (8 active)',exact=False).wait_for()
        page.evaluate('() => { doc.local[0].ollamaShare="conflict"; return card.refresh(); }')
        page.get_by_text('Ollama tag already in use',exact=True).wait_for()
        page.get_by_role('button',name='Search Hugging Face').click()
        page.get_by_role('button',name='GGUF variants').click()
        page.get_by_text('example/demo:demo-Q4_K_M.gguf',exact=True).wait_for()
        page.once('dialog',lambda dialog:dialog.accept())
        page.get_by_role('button',name='Download GGUF').click()
        page.get_by_text('pull · example/demo:demo-Q4_K_M.gguf · waiting_for_desktop',exact=True).wait_for()
        assert page.evaluate('calls.filter(x=>x.operation==="job").at(-1).model')=='example/demo:demo-Q4_K_M.gguf'
        assert page.get_by_role('button',name='Compare backends').count()==0
        page.evaluate("""() => {
          doc.canCompareBackends=true; doc.online=true; doc.jobs=[];
          doc.local=[{id:'bench:latest',source:'huggingface',ollamaShare:'shared'}];
          return card.refresh();
        }""")
        page.once('dialog',lambda dialog:dialog.accept())
        page.get_by_role('button',name='Compare backends').click()
        page.get_by_text('compare · bench:latest · waiting_for_desktop',exact=True).wait_for()
        assert page.evaluate('calls.filter(x=>x.operation==="job").at(-1).kind')=='compare'
        assert page.get_by_role('button',name='Compare backends').is_disabled()
        page.evaluate("""() => {
          const metrics={warmFirstMs:132,repeatFirstMs:25,coldFirstMs:587,tokensPerSecond:44.2,toolPasses:2,toolTrials:3};
          Object.assign(doc.jobs[0],{state:'completed',comparison:{context:4096,phase:'Complete',
            ollama:metrics,native:{...metrics,toolPasses:3,residentVramDeltaBytes:4294967296,cachedPercent:95.6}}});
          return card.refresh();
        }""")
        results=page.get_by_role('table',name='Backend benchmark results')
        results.get_by_text('3 / 3',exact=True).wait_for()
        results.get_by_text('95.6%',exact=True).wait_for()
        results.get_by_text('4.00 GiB',exact=True).wait_for()
        assert results.get_by_text('—',exact=True).count()>0
        page.evaluate("""() => {
          doc.voiceChoices={agents:['conversation.local'],speech:['tts.piper']};
          return card.refresh();
        }""")
        page.get_by_text('Voice benchmark settings').click()
        page.get_by_label('Wyoming speech').select_option('tts.piper')
        page.get_by_label('Simulated transcription window (ms)').fill('850')
        page.once('dialog',lambda dialog:dialog.accept())
        page.get_by_role('button',name='Voice benchmark',exact=True).click()
        page.get_by_text('voice · bench:latest · waiting_for_desktop',exact=True).wait_for()
        req=page.evaluate('calls.find(x=>x.operation==="voice")')
        assert req['agent']=='conversation.local' and req['speech']=='tts.piper' and req['overlap_ms']==850
        assert 'systemPrompt' not in req and 'tools' not in req
        page.evaluate("""() => {
          const timing={count:10,p50:221,p95:321}, mode={replyMs:timing,audioMs:timing,toolPasses:4,toolTrials:6,speechTrials:10};
          const engine={baseline:mode,early:mode,firstAudioSavedMs:{count:2,p50:-65}};
          Object.assign(doc.jobs[0],{state:'completed',comparison:{context:2048,phase:'Complete',
            voice:{overlapMs:850,tools:4,synthesize:true,native:engine,ollama:engine}}});
          return card.refresh();
        }""")
        table=page.get_by_role('table',name='llama.cpp voice benchmark')
        assert table.get_by_text('221.0 ms / 321.0 ms (10)',exact=True).count()==4
        page.get_by_text('llama.cpp · First-turn audio arrived 65.0 ms later',exact=False).wait_for()
        page.get_by_role('button',name='Check recorded Assist timings').click()
        page.get_by_text('Playback start 710.0 ms / 1040.0 ms (10)',exact=False).wait_for()
        count=page.evaluate('calls.length'); page.evaluate('card.hass={...hassMock,user:{id:"admin",is_admin:false}}');page.get_by_text('Model management requires an administrator.').wait_for()
        assert page.get_by_label('Provider API key').count()==0
        assert page.evaluate('calls.length')==count
        assert not errors,errors
        browser.close()
    print('Model library browser discovery, credentials, remote variants, job confirmation and admin access passed.')
if __name__=='__main__':main()
