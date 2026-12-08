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
          window.hassMock={user:{id:'admin',is_admin:true},callWS:async req=>{calls.push(req);switch(req.operation){
            case 'list':return doc;
            case 'discover':return {models:[{id:'org/model',context:8192,inputPrice:1,outputPrice:2,capabilities:['tools'],priceSource:'provider_reported'},{id:'<img src=x onerror=alert(1)>',capabilities:[]}]};
            case 'add':doc.providers[0].keyConfigured=true;doc.configured=[{providerPreset:'openrouter',model:req.model}];return {added:true};
            case 'browse':return {models:[{id:req.family?'qwen3:8b':'qwen3'}]};
            case 'remote_size':return {bytes:5368709120};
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
        count=page.evaluate('calls.length'); page.evaluate('card.hass={...hassMock,user:{id:"admin",is_admin:false}}');page.get_by_text('Model management requires an administrator.').wait_for()
        assert page.get_by_label('Provider API key').count()==0
        assert page.evaluate('calls.length')==count
        assert not errors,errors
        browser.close()
    print('Model library browser discovery, credentials, remote variants, job confirmation and admin access passed.')
if __name__=='__main__':main()
