"""Durable local-only deferred jobs, without real cloud credentials or power hardware."""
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

TOKEN = 'deferred-test-' + 'd' * 40
ready = threading.Event()
held = threading.Event()
release = threading.Event()
requests = []
cloud_calls = []

class Local(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try: self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError): pass
    def do_GET(self):
        self.reply({'models': [{'name': 'fake:latest'}] if ready.is_set() else []} if self.path == '/api/ps' else {'version': 'fake'})
    def do_POST(self):
        doc = json.loads(read_request_body(self))
        if self.path == '/api/show':
            self.reply({'capabilities': ['completion'], 'model_info': {}}); return
        requests.append(doc)
        if doc['prompt'] == '': ready.set()
        elif doc['prompt'] in ('foreground hold', 'interrupt me'):
            held.set(); release.wait(25)
        self.reply({'done': True, 'response': 'answer: ' + doc['prompt']})

class Cloud(Local):
    def do_POST(self):
        cloud_calls.append(True)
        self.reply({'error': 'unexpected cloud call'}, 500)

def until(fn, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if fn(): return
        except (urllib.error.URLError, ConnectionError, OSError): pass
        time.sleep(.15)
    raise AssertionError('condition did not become true')

def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = http.server.ThreadingHTTPServer(('127.0.0.1',0),Local)
    cloud = http.server.ThreadingHTTPServer(('127.0.0.1',0),Cloud)
    for srv in (local,cloud): threading.Thread(target=srv.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url = f'http://127.0.0.1:{sock.getsockname()[1]}'
    base='/gateway/manage/deferred'
    def call(path, body=None, method=None, auth=True):
        headers={'Content-Type':'application/json'}
        if auth: headers['Authorization']='Bearer '+TOKEN
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        try:
            with urllib.request.urlopen(req,timeout=10) as r: return r.status,json.loads(r.read())
        except urllib.error.HTTPError as e: return e.code,json.loads(e.read())
    def get(job): return call(base+'/'+job)[1]
    def state(job): return get(job)['job']['state']
    def submit(prompt,wait=60,delay=0,job_id=None):
        status,doc=call(base,{'prompt':prompt,'policy':'legacy','waitSeconds':wait,'delaySeconds':delay,'id':job_id or str(uuid.uuid4())})
        assert status==200, (status,doc)
        assert doc['privacy']=='local-only' and 'prompt' not in doc and 'result' not in doc
        return doc['id']
    def configure(**fields):
        status,doc=call('/gateway/manage/settings'); assert status==200
        doc['settings'].update(fields)
        status,result=call('/gateway/manage/settings',{'revision':doc['revision'],'settings':doc['settings']},'PUT')
        assert status==200,(status,result)
    with tempfile.TemporaryDirectory() as temp:
        path=pathlib.Path(temp)
        env=dict(os.environ, ASPNETCORE_ENVIRONMENT='Production', Urls=url,
                 Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/', Gateway__Mac='02:00:00:00:00:01',
                 Gateway__Broadcast='127.0.0.1', Gateway__CacheDirectory=str(path/'cache'), Management__Token=TOKEN,
                 Management__DeferredFile=str(path/'deferred.json'), Routing__LocalModel='fake:latest',
                 Routing__CloudEnabled='true',Routing__CloudModel='mock',Routing__CloudApiKey='mock',
                 Routing__CloudEndpoint=f'http://127.0.0.1:{cloud.server_port}/v1/chat/completions')
        with open(path/'gateway.log','w+') as log:
            proc=None
            def start():
                nonlocal proc
                proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
                until(lambda: call('/health')[0]==200)
            def stop(force=False):
                nonlocal proc
                if proc is None: return
                if force: proc.kill()
                else: proc.terminate()
                try: proc.wait(timeout=10)
                except subprocess.TimeoutExpired: proc.kill();proc.wait()
                proc=None
            try:
                start()
                assert call(base,auth=False)[0]==401
                assert call(base,{'prompt':'disabled'})[0]==400
                configure(deferredEnabled=True,deferredPollSeconds=1,readinessPollSeconds=1,automaticPricingEnabled=False)
                assert call(base,{'prompt':'invalid','waitSeconds':1,'delaySeconds':1})[0]==400
                job=submit('stored private prompt')
                assert call(base,{'prompt':'duplicate','id':job})[0]==400
                time.sleep(2)
                assert state(job)=='waiting' and not requests
                assert call(base+'/'+job,auth=False)[0]==401
                assert 'stored private prompt' not in json.dumps(call('/gateway/status',auth=False)[1])
                if os.name!='nt': assert (path/'deferred.json').stat().st_mode & 0o777 == 0o600
                stop();start();assert state(job)=='waiting'
                # Interactive work already admitted prevents deferred dispatch.
                ready.set(); until(lambda: call('/gateway/queue')[1]['localModelReady'])
                # Place gateway in maintenance before creating foreground/second test job.
                # First waiting job is allowed to complete as soon as the model becomes ready.
                until(lambda: state(job)=='completed');assert get(job)['result']=='answer: stored private prompt'
                assert 'stored private prompt' not in json.dumps(call(base)[1])
                assert 'stored private prompt' not in json.dumps(call('/gateway/status',auth=False)[1])
                # Completion is persisted before the transport releases its admission lease.
                def deleted_after_drain():
                    code, response = call(base+'/'+job, method='DELETE')
                    if code == 409 and response.get('error') == 'Job transport still draining.':
                        return False
                    assert code == 200 and response['deleted'], (code, response)
                    return True
                until(deleted_after_drain)
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    held.clear();release.clear()
                    foreground=pool.submit(call,'/api/generate',{'model':'fake:latest','prompt':'foreground hold','stream':False})
                    try:
                        assert held.wait(5)
                        queued=submit('later batch')
                        time.sleep(2);assert state(queued)=='waiting'
                        assert call('/gateway/manage/deployment/prepare',method='POST')[0]==409
                        cancelled=submit('cancel me');assert call(base+'/'+cancelled+'/cancel',method='POST')[0]==200
                        assert state(cancelled)=='cancelled'
                    finally: release.set()
                    assert foreground.result(timeout=10)[0]==200
                until(lambda: state(queued)=='completed')
                assert not any(r['prompt']=='cancel me' for r in requests)
                until(lambda: not call('/gateway/queue')[1]['active'])
                # Expiration without waking a cold desktop.
                ready.clear();until(lambda: not call('/gateway/queue')[1]['localModelReady'])
                before=len(requests); exp=submit('expire me',wait=2)
                until(lambda: state(exp)=='expired');assert len(requests)==before
                # Explicit deadline wake policy uses shared warmup, never cloud.
                configure(deferredWakeAtDeadline=True,deferredDeadlineGraceSeconds=15)
                wake=submit('deadline batch',wait=3)
                until(lambda: state(wake)=='completed');assert any(r['prompt']=='' for r in requests)
                # Crash with an active job: mark interrupted and never replay.
                until(lambda: not call('/gateway/queue')[1]['active']);held.clear();release.clear()
                interrupted=submit('interrupt me');assert held.wait(10);assert state(interrupted)=='running'
                assert call(base+'/'+interrupted+'/cancel',method='POST')[0]==409
                stop(force=True);release.set();start();assert state(interrupted)=='interrupted'
                time.sleep(2);assert sum(r['prompt']=='interrupt me' for r in requests)==1
                assert not cloud_calls
                assert all(r.get('model')=='fake:latest' for r in requests)
                print('Deferred HTTP regression passed.')
            except BaseException:
                log.seek(0); print(log.read());raise
            finally:
                release.set();stop()
    for srv in (local,cloud): srv.shutdown();srv.server_close()

if __name__=='__main__': main()
