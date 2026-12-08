"""Durable Eventually policy: priority isolation, privacy, winner, and passive cold start."""
import concurrent.futures
from mock_http import read_request_body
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
import uuid

TOKEN = 'eventually-test-' + 'e' * 40
online = threading.Event()
ready = threading.Event()
local_hold = threading.Event()
local_release = threading.Event()
local_race_finished = threading.Event()
cloud_hold = threading.Event()
cloud_release = threading.Event()
local_calls = []
cloud_calls = []
local_chats = []
cloud_chats = []

class Local(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *_): pass
    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError):
            self.close_connection = True
    def do_GET(self):
        if not online.is_set(): self.reply({'error':'offline'},503); return
        self.reply({'models':[{'name':'fake:latest'}] if ready.is_set() else []} if self.path=='/api/ps' else {'version':'fake'})
    def do_POST(self):
        doc=json.loads(read_request_body(self))
        if not online.is_set(): self.reply({'error':'offline'},503); return
        if self.path=='/api/show': self.reply({'capabilities':['completion'],'model_info':{}}); return
        if self.path=='/api/chat':
            local_chats.append(doc['messages']); ready.set()
            self.reply({'done':True,'done_reason':'length','message':{'role':'assistant','content':'local chat: '+doc['messages'][-1]['content']}}); return
        prompt=doc['prompt']; local_calls.append(prompt)
        try:
            if prompt in ('instant hold','local race'):
                local_hold.set()
                assert local_release.wait(35), ('mock local release timeout', prompt)
            ready.set()
            self.reply({'done':True,'response':'local: '+prompt})
        finally:
            if prompt == 'local race':
                local_race_finished.set()

class Cloud(Local):
    def do_POST(self):
        doc=json.loads(read_request_body(self))
        prompt=doc['messages'][-1]['content']; cloud_calls.append(prompt); cloud_chats.append(doc['messages'])
        if prompt in ('local winner','cloud only hold'):
            cloud_hold.set(); cloud_release.wait(30)
        self.reply({'choices':[{'index':0,'message':{'role':'assistant','content':'cloud: '+prompt},'finish_reason':'stop'}], 'usage':{'prompt_tokens':5,'completion_tokens':5}})

def until(fn,timeout=20):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        try:
            if fn(): return
        except (urllib.error.URLError,ConnectionError,OSError): pass
        time.sleep(.1)
    raise AssertionError('condition did not become true')

def main():
    exe=pathlib.Path(sys.argv[1]).resolve()
    local=http.server.ThreadingHTTPServer(('127.0.0.1',0),Local)
    cloud=http.server.ThreadingHTTPServer(('127.0.0.1',0),Cloud)
    for srv in (local,cloud): threading.Thread(target=srv.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    base='/gateway/manage/deferred'
    def call(path,body=None,method=None,priority=None,extra_headers=None):
        headers={'Content-Type':'application/json','Authorization':'Bearer '+TOKEN}
        if priority: headers['X-Gateway-Priority']=priority
        headers.update(extra_headers or {})
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        try:
            with urllib.request.urlopen(req,timeout=45) as r: return r.status,json.loads(r.read())
        except urllib.error.HTTPError as e: return e.code,json.loads(e.read())
    def get(job): return call(base+'/'+job)[1]
    def state(job): return get(job)['job']['state']
    def submit(prompt,allow=False,wait=2,grace=2,hard=30):
        status,doc=call(base,{'id':str(uuid.uuid4()),'policy':'eventually','prompt':prompt,'waitSeconds':wait,'localGraceSeconds':grace,'hardWaitSeconds':hard,'wakeAtDeadline':False,'allowCloud':allow})
        assert status==200,(status,doc)
        assert doc['privacy']==('cloud-allowed' if allow else 'local-only') and 'prompt' not in doc and 'result' not in doc
        return doc['id']
    def configure(**fields):
        status,doc=call('/gateway/manage/settings'); assert status==200
        doc['settings'].update(fields)
        status,result=call('/gateway/manage/settings',{'revision':doc['revision'],'settings':doc['settings']},'PUT')
        assert status==200,(status,result)
    def instant(prompt): return call('/api/generate',{'model':'fake:latest','prompt':prompt,'stream':False},priority='instant')
    with tempfile.TemporaryDirectory() as temp:
        path=pathlib.Path(temp)
        env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,
            Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(path/'cache'),Management__Token=TOKEN,Management__DeferredFile=str(path/'deferred.json'),Routing__LocalModel='fake:latest',Routing__CloudEnabled='true',Routing__CloudModel='mock',Routing__CloudApiKey='mock',Routing__CloudEndpoint=f'http://127.0.0.1:{cloud.server_port}/v1/chat/completions')
        with open(path/'gateway.log','w+') as log:
            proc=None
            def start():
                nonlocal proc
                proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
                until(lambda: call('/health')[0]==200)
            def stop():
                nonlocal proc
                if proc is None: return
                proc.terminate()
                try: proc.wait(timeout=10)
                except subprocess.TimeoutExpired: proc.kill();proc.wait()
                proc=None
            try:
                start();configure(deferredEnabled=True,deferredPollSeconds=1,readinessPollSeconds=1,automaticPricingEnabled=False,preemptDeferredForInstant=False,preemptBufferedForInstant=False)
                # Online, cold Ollama: natural opportunity without WOL or empty warmup.
                configure(deferredPollSeconds=60)
                # A new default submission must signal the worker without waiting for the 60s fallback.
                online.set()
                code,default_job=call(base,{'prompt':'new default cold','waitSeconds':20})
                assert code==200 and default_job['policy']=='eventually' and default_job['privacy']=='local-only'
                until(lambda: state(default_job['id'])=='completed',timeout=10)
                until(lambda: not call('/gateway/queue')[1]['active'])
                configure(deferredPollSeconds=1)
                ready.clear()
                online.set();cold=submit('cold opportunity',wait=20,grace=2,hard=30)
                until(lambda: state(cold)=='completed');assert get(cold)['job']['winner']=='local'
                assert '' not in local_calls and not cloud_calls
                until(lambda: not call('/gateway/queue')[1]['active'])
                # Hold one Instant and enqueue two more. Overdue Eventually uses cloud independently.
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    local_hold.clear();local_release.clear()
                    tasks=[pool.submit(instant,'instant hold')]
                    try:
                        assert local_hold.wait(5)
                        tasks.extend(pool.submit(instant,'instant '+str(i)) for i in range(2))
                        until(lambda: call('/gateway/queue')[1]['queue']>=2)
                        overdue=submit('overdue cloud',allow=True,wait=2,grace=2,hard=30)
                        private=submit('private waiting',wait=2,grace=2,hard=30)
                        until(lambda: any(r['id']==overdue for r in call('/gateway/queue')[1]['waiting']),timeout=2)
                        assert state(overdue)=='waiting' and not cloud_calls
                        until(lambda: state(overdue)=='completed',timeout=15)
                        assert get(overdue)['result']=='cloud: overdue cloud' and get(overdue)['job']['winner']=='cloud'
                        assert state(private)=='waiting' and not tasks[0].done()
                        assert 'overdue cloud' not in local_calls and 'private waiting' not in cloud_calls
                    finally: local_release.set()
                    assert all(t.result(timeout=15)[0]==200 for t in tasks)
                until(lambda: state(private)=='completed');assert get(private)['job']['winner']=='local'
                until(lambda: not call('/gateway/queue')[1]['active'])
                # Cloud beats an active deferred local attempt; late local output is discarded.
                local_hold.clear();local_release.clear();local_race_finished.clear()
                try:
                    race=submit('local race',allow=True,wait=2,grace=2,hard=30)
                    assert local_hold.wait(5)
                    until(lambda: state(race)=='completed',timeout=15)
                    assert get(race)['job']['winner']=='cloud'
                finally: local_release.set()
                assert local_race_finished.wait(5), 'Previous local mock handler did not finish'
                until(lambda: not call('/gateway/queue')[1]['active'])
                assert get(race)['result']=='cloud: local race'
                # Cloud is in flight, then the local slot opens and local commits first.
                local_hold.clear();local_release.clear();cloud_hold.clear();cloud_release.clear()
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    task=pool.submit(instant,'instant hold')
                    try:
                        assert local_hold.wait(5)
                        localwinner=submit('local winner',allow=True,wait=2,grace=2,hard=30)
                        assert cloud_hold.wait(15)
                        local_release.set();assert task.result(timeout=15)[0]==200
                        def local_won():
                            doc=get(localwinner)['job']
                            if doc['state']=='completed':
                                assert doc['winner']=='local', doc
                                return True
                            assert doc['state'] in ('waiting','running') and not doc['localDone'], (doc, list(local_calls), list(cloud_calls))
                            return False
                        try:
                            until(local_won,timeout=15)
                        except AssertionError as exc:
                            raise AssertionError(('local winner failed',get(localwinner),list(local_calls),list(cloud_calls))) from exc
                    finally: local_release.set();cloud_release.set()
                until(lambda: not call('/gateway/queue')[1]['active'])
                assert get(localwinner)['result']=='local: local winner'
                # Private passive waiting survives a restart and does not request wake or cloud.
                online.clear();ready.clear();until(lambda: not call('/gateway/queue')[1]['localModelReady'])
                persisted=submit('persisted private',wait=15,grace=2,hard=40)
                stop();start();assert state(persisted)=='waiting'
                online.set();until(lambda: state(persisted)=='completed')
                assert get(persisted)['job']['winner']=='local'
                online.clear();ready.clear();until(lambda: not call('/gateway/queue')[1]['localModelReady'])
                expired=submit('expired private',wait=1,grace=1,hard=4)
                until(lambda: state(expired)=='expired')
                assert 'expired private' not in local_calls and 'expired private' not in cloud_calls
                assert set(cloud_calls)=={'overdue cloud','local race','local winner'}
                # Cloud-only deferred inference is still deployment-busy, but desktop-idle.
                cloud_hold.clear();cloud_release.clear()
                cloud_only=submit('cloud only hold',allow=True,wait=1,grace=1,hard=30)
                try:
                    assert cloud_hold.wait(10)
                    q=call('/gateway/queue')[1]
                    assert q['active'] and not q['desktopWorkActive'] and q['cloudActive']>=1
                    assert call('/gateway/manage/deployment/prepare',method='POST')[0]==409
                finally: cloud_release.set()
                until(lambda: state(cloud_only)=='completed');assert get(cloud_only)['job']['winner']=='cloud'
                until(lambda: not call('/gateway/queue')[1]['active'])
                assert '' not in local_calls
                # Synchronous Eventually must use the same persistent workers, release foreground admission,
                # and preserve full text chat history. Configure shorter durable defaults for the test.
                until(lambda: not call('/gateway/queue')[1]['active'])
                configure(deferredDefaultWaitSeconds=2,deferredDeadlineGraceSeconds=2,deferredExecutionTimeoutSeconds=8)
                transcript=[{'role':'system','content':'context'},{'role':'user','content':'first'},{'role':'assistant','content':'previous'},{'role':'user','content':'sync chat'}]
                native={'model':'gateway-eventually:latest','messages':transcript,'stream':False}
                before=len(cloud_calls)
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    job_id=str(uuid.uuid4())
                    waiting=pool.submit(call,'/api/chat',native,extra_headers={'X-Gateway-Deferred-Id':job_id})
                    until(lambda: get(job_id).get('job',{}).get('state')=='waiting')
                    assert not call('/gateway/queue')[1]['active'] and not waiting.done()
                    assert call('/api/chat',native,extra_headers={'X-Gateway-Deferred-Id':job_id})[0]==409
                    online.set()
                    code,reply=waiting.result(timeout=12)
                    assert code==200 and reply['message']['content']=='local chat: sync chat' and reply['done_reason']=='length'
                    assert get(job_id)['job']['winner']=='local' and local_chats[-1]==transcript
                assert len(cloud_calls)==before
                assert call('/api/chat',native|{'stream':True})[0]==400
                assert call('/api/chat',native|{'tools':[]})[0]==400
                assert call('/v1/embeddings',{'model':'gateway-eventually','input':'not supported'})[0]==400
                until(lambda: not call('/gateway/queue')[1]['active'])
                online.clear();ready.clear();until(lambda: not call('/gateway/queue')[1]['localModelReady'])
                cloud_id=str(uuid.uuid4())
                code,reply=call('/v1/chat/completions',native,extra_headers={'X-Gateway-Cloud-Consent':'allow','X-Gateway-Deferred-Id':cloud_id})
                assert code==200 and reply['choices'][0]['message']['content']=='cloud: sync chat'
                assert cloud_chats[-1]==transcript and get(cloud_id)['job']['cloudProfile']=='eventually'
                private_id=str(uuid.uuid4())
                code,_=call('/api/generate',{'model':'gateway-eventually','prompt':'sync private','stream':False},extra_headers={'X-Gateway-Cloud-Consent':'allow','X-Gateway-Privacy':'local-only','X-Gateway-Deferred-Id':private_id})
                assert code==504
                until(lambda: state(private_id)=='expired')
                assert get(private_id)['job']['privacy']=='local-only' and 'sync private' not in cloud_calls
                print('Eventually HTTP regression passed.')
            except BaseException:
                log.flush();log.seek(0);print(log.read(),file=sys.stderr);raise
            finally:
                local_release.set();cloud_release.set();stop()
    for srv in (local,cloud): srv.shutdown();srv.server_close()

if __name__=='__main__': main()
