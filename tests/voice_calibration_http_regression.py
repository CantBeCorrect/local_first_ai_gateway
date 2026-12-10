"""Mock Ollama, agent samples and durable calibration job; no real GPU/cloud."""
import concurrent.futures
import http.server
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from http_regression import until
from allocation_http_regression import Local, TAG, loaded, changes, order, lock, G


def main():
    exe=pathlib.Path(sys.argv[1]).resolve()
    local=http.server.ThreadingHTTPServer(('127.0.0.1',0),Local)
    threading.Thread(target=local.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    admin='calibration-admin-123456789012345678901'; agent='calibration-agent-123456789012345678901'
    def call(path,body=None,method=None,token=None,priority=None):
        headers={'Content-Type':'application/json'}
        if token: headers['Authorization']='Bearer '+token
        if priority: headers['X-Gateway-Priority']=priority
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),method=method,headers=headers)
        try:
            with urllib.request.urlopen(req,timeout=20) as res: return res.status,json.loads(res.read())
        except urllib.error.HTTPError as e: return e.code,json.loads(e.read())
    def update(**values):
        doc=call('/gateway/manage/settings',token=admin)[1]; doc['settings'].update(values)
        code,body=call('/gateway/manage/settings',{'revision':doc['revision'],'settings':doc['settings']},'PUT',admin)
        assert code==200,(code,body)
    def generate(prompt,priority): return call('/api/generate',{'model':'fake:latest','prompt':prompt,'stream':False},priority=priority)
    def queue(): return call('/gateway/queue')[1]
    stop=threading.Event()
    transient_unidentified=[0]
    def telemetry():
        while not stop.is_set():
            with lock:
                used=G+sum(TAG[m]['size'] for m in loaded)
                spike=bool(loaded) and transient_unidentified[0]>0
                if spike: transient_unidentified[0]-=1
            sample={'reliable':True,'externalPercent':85 if spike else 0,'managedOllamaPercent':0 if spike else (30 if used>G else 0),'vramTotalBytes':16*G,'vramUsedBytes':used,'attributionVersion':2,'unidentifiedPercent':85 if spike else 0,'protectedPercent':85 if spike else 0,'confirmedExternalPercent':0}
            try: call('/gateway/agent/gpu-attribution',sample,token=agent)
            except OSError: pass
            stop.wait(0.25)
    def submit(**overrides):
        body={'model':'cold-text:latest','kind':'calibrate','confirm':True,'calibrationContext':4096,'calibrationBudgetMiB':7168,'applyCalibration':True}
        body.update(overrides)
        return call('/gateway/manage/models/job',body,token=admin)
    def job(job_id):
        return next((j for j in call('/gateway/manage/models',token=admin)[1]['jobs'] if j['id']==job_id),{})
    def terminal(job_id): return job(job_id).get('state') in ('completed','failed','cancelled')
    with tempfile.TemporaryDirectory() as td:
        env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(pathlib.Path(td)/'cache'),Management__Token=admin,PowerAgent__Token=agent,Routing__LocalModel='fake:latest',Routing__CloudEnabled='false',Gateway__WakeEnabled='false')
        with open(pathlib.Path(td)/'gateway.log','w+') as log:
            proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                until(lambda:call('/health')[0]==200)
                update(voiceConversationHoldSeconds=2)
                assert generate('unrelated instant','instant')[0]==200
                assert queue()['voiceHoldRemainingSeconds']==0
                def voice(satellite,session,phase,token=admin):
                    return call('/gateway/manage/voice/session',{'satellite':satellite,'session':session,'phase':phase},token=token)
                assert voice('satellite-a','turn-1','processing',token=None)[0]==401
                assert voice('satellite-a','turn-1','processing')[0]==200
                assert generate('voice first','instant')[0]==200
                assert voice('satellite-a','turn-1','responding')[0]==200
                assert voice('satellite-b','turn-2','listening')[0]==200
                time.sleep(2.2)
                assert queue()['voiceSessionCount']==2 and queue()['voiceHoldRemainingSeconds']>0
                assert voice('satellite-a','turn-1','idle')[0]==200
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    low=pool.submit(generate,'background next','background')
                    until(lambda:queue()['queue']==1)
                    assert generate('voice follow','instant')[0]==200
                    assert not low.done()
                    assert voice('satellite-b','turn-2','release')[0]==200
                    assert low.result(timeout=10)[0]==200
                with lock: assert order.index('voice follow')<order.index('background next')
                until(lambda:not queue()['active'])
                assert submit()[0]==400,'unsafe calibration configuration accepted'
                update(voiceConversationHoldSeconds=0,desktopProtectionEnabled=True,exclusiveOllamaModelManagement=True,desktopRecoverySeconds=0,gpuAttributionMaxAgeSeconds=8)
                worker=threading.Thread(target=telemetry,daemon=True); worker.start()
                until(lambda:call('/gateway/status')[1]['desktopProtection']['state']=='available')
                assert submit(calibrationContext=1)[0]==400
                code,j=submit(); assert code==200,(code,j)
                until(lambda:terminal(j['id']))
                assert job(j['id'])['state']=='failed','calibration evicted preexisting runner'
                with lock:
                    assert loaded=={'fake:latest':8192}; loaded.clear()
                until(lambda:call('/gateway/status')[1]['desktopProtection'].get('vramUsedBytes')==G)
                code,j=submit(); assert code==200,(code,j)
                until(lambda:terminal(j['id']), seconds=35)
                result=job(j['id']); assert result['state']=='completed',result
                assert result['calibrationResidentBytes']==5*G and result['calibrationSamples']>=2,result
                assert result['calibrationPlan']==f"cold-text:latest@4096@7168@{'b'*64}",result
                assert result['calibrationApplied'] is True,result
                assert call('/gateway/manage/settings',token=admin)[1]['settings']['localPoolColdLoadPlans']==result['calibrationPlan']
                with lock: assert not loaded and ('unload','cold-text:latest') in changes
                # Transient unidentified GPU spike during newly-spawned runner startup must not abort calibration.
                until(lambda:call('/gateway/status')[1]['desktopProtection'].get('managedOllamaPercent')==0)
                with lock: transient_unidentified[0]=2
                code,j=submit(applyCalibration=False); assert code==200,(code,j)
                until(lambda:terminal(j['id']), seconds=35)
                result=job(j['id']); assert result['state']=='completed',result
                # Explicit model load/unload management endpoints and status.localModels inventory.
                with lock: transient_unidentified[0]=0
                until(lambda:call('/gateway/status')[1]['desktopProtection'].get('state')=='available')
                code,res=call('/gateway/manage/models/load',{'model':'cold-text:latest','confirm':True},token=admin)
                assert code==200 and res.get('loaded') is True and res.get('model')=='cold-text:latest',(code,res)
                st=call('/gateway/status')[1]
                lm={m['id']:m for m in st.get('localModels',[])}
                assert lm['cold-text:latest']['running'] is True and lm['fake:latest']['running'] is False,lm
                code,res=call('/gateway/manage/models/load',{'model':'fake:latest','confirm':True,'unloadOthers':True},token=admin)
                assert code==200 and res.get('loaded') is True and 'cold-text:latest' in res.get('evicted',[]),(code,res)
                code,res=call('/gateway/manage/models/unload',{'model':'fake:latest','confirm':True},token=admin)
                assert code==200 and res.get('unloaded')==['fake:latest'],(code,res)
                code,res=call('/gateway/manage/models/load',{'model':'cold-text:latest','confirm':True},token=admin)
                assert code==200 and res.get('loaded') is True,(code,res)
                code,res=call('/gateway/manage/models/unload',{'confirm':True},token=admin)
                assert code==200 and res.get('unloaded')==['cold-text:latest'],(code,res)
                st=call('/gateway/status')[1]
                assert all(not m['running'] for m in st.get('localModels',[])),st.get('localModels')
                print('Voice hold, cold-load calibration, transient runner attribution, load/unload endpoints and plan application passed.')
            except BaseException:
                log.seek(0); print(log.read(),file=sys.stderr); raise
            finally:
                stop.set();proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill();proc.wait()
                local.shutdown();local.server_close()

if __name__=='__main__': main()
