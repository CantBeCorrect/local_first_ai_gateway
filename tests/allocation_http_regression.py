"""Calibrated cold loads, owned eviction and buffered Instant preemption.

Uses only mock Ollama and synthetic authenticated GPU samples. No real GPU,
cloud provider, or Wake-on-LAN target. All waits are bounded.
"""
import concurrent.futures
import http.server
import json
import os
import pathlib
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from http_regression import until
from resource_http_regression import PoolLocal

G = 1024**3
TAG = {
    'fake:latest': {'name':'fake:latest','size':4*G,'digest':'a'*64},
    'cold-text:latest': {'name':'cold-text:latest','size':5*G,'digest':'b'*64},
    'cold-tools:latest': {'name':'cold-tools:latest','size':5*G,'digest':'c'*64},
}
loaded = {'fake:latest':8192}
changes = []
order = []
lock = threading.Lock()
started = threading.Event()
disconnected = threading.Event()


class Local(PoolLocal):
    def do_GET(self):
        if self.path == '/api/tags': self.reply({'models':list(TAG.values())})
        elif self.path == '/api/ps':
            with lock: running = [dict(TAG[m],size_vram=TAG[m]['size'],context_length=c) for m,c in loaded.items()]
            self.reply({'models':running})
        else: self.reply({'version':'mock'})

    def do_POST(self):
        body = self.body(); model = body['model']
        if self.path == '/api/show':
            caps = ['completion','tools'] if model in ('fake:latest','cold-tools:latest') else ['completion']
            self.reply({'capabilities':caps,'model_info':{'mock.context_length':8192}})
        elif self.path == '/api/generate' and body.get('prompt') == '':
            with lock:
                if body.get('keep_alive') in (0,'0s'):
                    loaded.pop(model,None); changes.append(('unload',model))
                else:
                    loaded[model] = body.get('options',{}).get('num_ctx',8192); changes.append(('load',model))
            self.reply({'done':True,'response':''})
        elif self.path == '/api/generate':
            prompt = body['prompt']
            with lock:
                order.append(prompt); first = order.count(prompt)==1
            if prompt == 'classify' and first:
                started.set()
                end = time.monotonic()+8
                while time.monotonic()<end:
                    if select.select([self.connection],[],[],0.1)[0]:
                        try:
                            if self.connection.recv(1,socket.MSG_PEEK)==b'': disconnected.set(); return
                        except (ConnectionResetError,OSError): disconnected.set(); return
                self.reply({'error':'fixture did not observe cancellation'},500); return
            self.reply({'done':True,'response':'classification','eval_count':3})
        elif self.path == '/api/chat':
            with lock:
                assert model in loaded, (model,loaded)
                order.append(body['messages'][-1]['content'])
            message={'role':'assistant','content':model}
            answer={'model':model,'done':True,'done_reason':'stop','message':message,'eval_count':3}
            if body.get('stream'):
                data=(json.dumps(dict(answer,done=False))+'\n'+json.dumps(dict(answer,message={'role':'assistant','content':''}))+'\n').encode()
                self.send_response(200); self.send_header('Content-Type','application/x-ndjson'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
            else: self.reply(answer)
        else: self.reply({'error':'unknown path'},404)


def main():
    exe=pathlib.Path(sys.argv[1]).resolve(); local=http.server.ThreadingHTTPServer(('127.0.0.1',0),Local)
    threading.Thread(target=local.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    admin='allocation-admin-123456789012345678901'; agent='allocation-agent-123456789012345678901'
    def call(path,body=None,method=None,token=None,priority=None):
        headers={'Content-Type':'application/json'}
        if token: headers['Authorization']='Bearer '+token
        if priority: headers['X-Gateway-Priority']=priority
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        try:
            with urllib.request.urlopen(req,timeout=22) as res: return res.status,json.loads(res.read()),res.headers
        except urllib.error.HTTPError as e: return e.code,json.loads(e.read()),e.headers
    def idle(): return not call('/gateway/queue')[1]['active']
    def update(edit):
        until(idle)
        doc=call('/gateway/manage/settings',token=admin)[1]; edit(doc['settings'])
        status,body,_=call('/gateway/manage/settings',{'revision':doc['revision'],'settings':doc['settings']},'PUT',admin)
        assert status==200,(status,body)
        until(lambda:call('/gateway/queue')[1]['localModelReady'])
    def chat(profile,prompt,tools=False):
        body={'model':f'gateway-{profile}:latest','stream':False,'messages':[{'role':'user','content':prompt}]}
        if tools: body['tools']=[{'type':'function','function':{'name':'read_test','description':'fixture','parameters':{'type':'object','properties':{}}}}]
        return call('/api/chat',body)
    def report():
        with lock: used=sum(TAG[m]['size'] for m in loaded)
        return call('/gateway/agent/gpu-attribution',{'reliable':True,'externalPercent':0,'managedOllamaPercent':80 if started.is_set() and not disconnected.is_set() else 0,'observationWindowMilliseconds':200,'vramTotalBytes':16*G,'vramUsedBytes':used},token=agent)[0]
    stop=threading.Event()
    def telemetry():
        while not stop.is_set():
            try: report()
            except OSError: pass
            stop.wait(0.25)
    with tempfile.TemporaryDirectory() as td:
        env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(pathlib.Path(td)/'cache'),Management__Token=admin,PowerAgent__Token=agent,Routing__LocalModel='fake:latest',Routing__CloudEnabled='false',Gateway__WakeEnabled='false')
        with open(pathlib.Path(td)/'gateway.log','w+') as log:
            proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            worker=None
            try:
                until(lambda:call('/health')[0]==200)
                until(lambda:call('/gateway/queue')[1]['localModelReady'])
                update(lambda s:s.update(preemptBufferedForInstant=True,bufferedPreemptionRetryLimit=2,handoverQueueWaitMilliseconds=6000))
                worker=threading.Thread(target=telemetry,daemon=True); worker.start()
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    lower=pool.submit(call,'/api/generate',{'model':'fake:latest','stream':False,'prompt':'classify'},None,None,'background')
                    assert started.wait(5),'lower priority not dispatched'
                    status,body,_=chat('instant','voice'); assert status==200,(status,body)
                    status,body,headers=lower.result(timeout=12)
                    assert status==200 and body['response']=='classification' and headers['X-Gateway-Preemptions']=='1',(status,body)
                    assert disconnected.wait(3),'mock did not observe cooperative cancellation'
                    assert call('/gateway/status')[1]['cancellationEvidence']['state']=='gpu_idle_observed'
                    with lock: assert order==['classify','voice','classify'],order
                # Exercise the ordinary hybrid alias path rather than only direct local models.
                started.clear(); disconnected.clear()
                with lock: order.clear()
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    lower=pool.submit(call,'/api/generate',{'model':'gateway-background:latest','stream':False,'prompt':'classify'},None,None,'background')
                    assert started.wait(5),'hybrid buffered request not dispatched'
                    assert call('/gateway/queue')[1]['activeRequest']['allowCloud'] is True,'preemption bypassed hybrid cloud policy'
                    status,body,_=chat('instant','voice'); assert status==200,(status,body)
                    status,body,headers=lower.result(timeout=12)
                    assert status==200 and body['response']=='classification' and headers['X-Gateway-Preemptions']=='1',(status,body)
                    with lock: assert order==['classify','voice','classify'],order
                def configure(s):
                    s.update(desktopProtectionEnabled=True,desktopRecoverySeconds=0,gpuAttributionMaxAgeSeconds=60,exclusiveOllamaModelManagement=True,localPoolIdleEvictionEnabled=True,instantModelResidencySeconds=60,localPoolHeadroomMiB=2048,localPoolColdLoadPlans=f"cold-text:latest@8192@6144@{'b'*64},cold-tools:latest@8192@6144@{'c'*64}")
                    s['profiles']['instant']['localPool']='cold-text:latest,cold-tools:latest'
                    s['profiles']['private']['localPool']='cold-tools:latest'
                update(configure)
                assert report()==200
                code,body,_=chat('instant','poem'); assert code==200 and body['message']['content']=='cold-text:latest',(code,body)
                with lock: assert changes==[('load','cold-text:latest')],changes
                code,body,_=chat('private','private tools',True); assert code==503,(code,body)
                with lock: assert changes==[('load','cold-text:latest')],changes
                code,body,_=chat('instant','voice tools',True); assert code==200 and body['message']['content']=='cold-tools:latest',(code,body)
                with lock:
                    assert changes==[('load','cold-text:latest'),('unload','cold-text:latest'),('load','cold-tools:latest')],changes
                    assert set(loaded)=={'fake:latest','cold-tools:latest'},loaded
                print('Instant preemption and retry, calibrated allocation, protected residency and owned eviction passed.')
            except BaseException: log.seek(0); print(log.read(),file=sys.stderr); raise
            finally:
                stop.set()
                if worker: worker.join(timeout=3)
                proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill();proc.wait()
                local.shutdown();local.server_close()

if __name__=='__main__': main()
