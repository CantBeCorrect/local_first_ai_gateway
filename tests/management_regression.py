"""Exercise runtime settings, privacy, migration and multiple mock cloud providers."""
import copy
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
from http_regression import until

TOKEN = 'management-test-' + 'x'*40
KEY_A, KEY_B = 'test-key-a', 'test-key-b'
calls = []
ready = threading.Event()
warm_started = threading.Event()
allow_warm = threading.Event()
rate_limit = threading.Event()

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        try: self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError): pass
    def body(self): return json.loads(read_request_body(self))

class Local(Handler):
    def do_GET(self):
        self.reply({'models':[{'name':'fake:latest'}] if ready.is_set() else [],'version':'fake'})
    def do_POST(self):
        body = self.body()
        if body.get('prompt') == '':
            warm_started.set()
            if not allow_warm.wait(15):
                self.reply({'error':'blocked'},500); return
            ready.set()
        self.reply({'done':True,'response':'local'})

class Cloud(Handler):
    def do_POST(self):
        body = self.body()
        key = self.headers.get('Authorization')
        calls.append((key,body))
        if key == 'Bearer '+KEY_A and rate_limit.is_set():
            self.reply({'error':'rate limited'},429); return
        self.reply({'choices':[{'message':{'content':body['model']},'finish_reason':'stop'}]})


def main():
    exe=pathlib.Path(sys.argv[1]).resolve()
    local=http.server.ThreadingHTTPServer(('127.0.0.1',0),Local)
    cloud_a=http.server.ThreadingHTTPServer(('127.0.0.1',0),Cloud)
    cloud_b=http.server.ThreadingHTTPServer(('127.0.0.1',0),Cloud)
    for server in (local,cloud_a,cloud_b): threading.Thread(target=server.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    endpoint=lambda server: f'http://127.0.0.1:{server.server_port}/v1/chat/completions'
    def call(path, body=None, method=None, auth=True):
        headers={'Content-Type':'application/json'}
        if auth: headers['Authorization']='Bearer '+TOKEN
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        try:
            with urllib.request.urlopen(req,timeout=25) as r: return r.status,json.loads(r.read()),r.headers
        except urllib.error.HTTPError as e: return e.code,json.loads(e.read()),e.headers
    route='/gateway/manage/settings'
    def read():
        status,body,_=call(route); assert status==200,body
        assert KEY_A not in json.dumps(body) and KEY_B not in json.dumps(body) and TOKEN not in json.dumps(body)
        return {'revision':body['revision'],'settings':body['settings']}
    def put(doc, expected=200):
        status,body,_=call(route,doc,'PUT'); assert status==expected,(status,body)
        assert KEY_A not in json.dumps(body) and KEY_B not in json.dumps(body)
        return body
    def infer(alias,prompt='test'):
        return call('/api/generate',{'model':alias,'prompt':prompt,'stream':False})
    with tempfile.TemporaryDirectory() as temp:
        state=pathlib.Path(temp)/'runtime.json'
        env=dict(os.environ, ASPNETCORE_ENVIRONMENT='Production', Urls=url,
                 Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=temp,
                 Management__Token=TOKEN,Management__StateFile=str(state),Management__PerformanceRetentionDays="111",
                 Routing__LocalModel='fake:latest',Routing__CloudEnabled='true',Routing__CloudModel='legacy-model',Routing__CloudApiKey=KEY_A,Routing__CloudEndpoint=endpoint(cloud_a))
        with open(pathlib.Path(temp)/'gateway.log','w+') as log:
            def start():
                proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
                until(lambda: call('/health')[0]==200); return proc
            def stop(proc):
                proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait()
            process=start()
            try:
                assert call(route,auth=False)[0]==401
                ready.set()
                def epoch():
                    return call('/gateway/status')[1]['runnerContext']['models'][0]
                until(lambda: epoch()['ready'])
                perf='/gateway/manage/performance'
                assert call(perf,{},auth=False)[0]==401
                assert call(perf,{'days':0})[0]==400
                assert call(perf,{'groupBy':'secret'})[0]==400
                assert call(perf,{'filters':{'profile':'voice'}})[0]==200
                original_epoch = epoch()['residencyEpoch']
                change = read()
                assert change['settings']['performanceRetentionDays']==111
                assert change['settings']['audioClipQueueCapacity']==8 and change['settings']['audioClipQueueMiB']==16
                for key, invalid in [('performanceRetentionDays',-1),('performanceRetentionDays',731),
                                     ('audioClipQueueCapacity',0),('audioClipQueueMiB',129)]:
                    bad=copy.deepcopy(change)
                    bad['settings'][key]=invalid
                    put(bad,400)
                change['settings'].update(performanceRetentionDays=0, audioClipQueueCapacity=5, audioClipQueueMiB=12)
                change['settings']['historyRetentionDays'] = 7
                put(change)
                until(lambda: epoch()['ready'])
                assert epoch()['residencyEpoch'] == original_epoch
                change = read()
                for field in ('performanceRetentionDays','audioClipQueueCapacity','audioClipQueueMiB'):
                    del change['settings'][field]  # Simulate an older management client.
                change['settings']['warmupContextTokens'] = 4096
                put(change)
                until(lambda: epoch()['ready'])
                assert epoch()['residencyEpoch'] != original_epoch
                stop(process)
                process=start()
                saved=read()['settings']
                assert (saved['performanceRetentionDays'],saved['audioClipQueueCapacity'],saved['audioClipQueueMiB'])==(0,5,12)
                stop(process)
                ready.clear()
                state.unlink()
                process=start()
                original=read(); assert original['revision']==0
                assert original['settings']['providers'][0]['models'][0]['model']=='legacy-model'
                assert original['settings']['providers'][0]['apiKey'] is None
                bad=copy.deepcopy(original); bad['settings']['profiles']['private']['allowCloud']=True; put(bad,400)
                bad=copy.deepcopy(original); bad['settings']['providers'][0]['endpoint']=endpoint(cloud_b); put(bad,400)
                changed=copy.deepcopy(original); s=changed['settings']
                s['queueLimit']=7; s['priorityAgingSeconds']=2; s['wakeRetrySeconds']=3
                s['profiles']['instant']['modelOrder']=['legacy/default','second/fast']
                s['profiles']['private']['localWaitSeconds']=1
                s['providers'].append({'id':'second','endpoint':endpoint(cloud_b),'apiKey':KEY_B,'enabled':True,'concurrency':2,
                                       'models':[{'id':'fast','model':'second-fast','reasoningEffort':'none'},{'id':'other','model':'second-other'}]})
                result=put(changed); assert result['revision']==1 and set(result['configuredKeys'])=={'legacy','second'}
                assert call('/gateway/queue')[1]['queueLimit']==7
                assert state.exists() and (state.stat().st_mode & 0o777)==0o600
                put(original,409)
                # Explicit rate limit can fall through to a second provider, preserving its own key.
                rate_limit.set()
                code,result,headers=infer('gateway-instant:latest')
                assert code==200 and result['response']=='second-fast' and headers['X-Gateway-Provider']=='second',(code,result)
                assert [c[0] for c in calls]==['Bearer '+KEY_A,'Bearer '+KEY_B]
                assert calls[-1][1]['reasoning_effort']=='none'
                assert warm_started.wait(5)
                put(read(),409) # in-flight warmup is an admission barrier
                assert infer('gateway-private:latest','SECRET')[0]==503
                assert len(calls)==2
                allow_warm.set()
                until(lambda:not call('/gateway/queue')[1]['active'])
                assert infer('gateway-private:latest','SECRET')[1]['response']=='local'
                assert len(calls)==2
                # Runtime settings persist, credentials remain write-only.
                stop(process); process=start()
                doc=read(); assert doc['revision']==1 and doc['settings']['queueLimit']==7
                assert doc['settings']['providers'][1]['apiKey'] is None
                assert call('/gateway/queue')[1]['queueLimit']==7
                doc['settings']['profiles']['instant']['modelOrder']=['second/other']
                put(doc); assert read()['revision']==2
                print('Management regression tests passed.')
            except BaseException:
                log.seek(0); print(log.read(),file=sys.stderr); raise
            finally:
                allow_warm.set(); stop(process)
                for server in (local,cloud_a,cloud_b): server.shutdown(); server.server_close()
if __name__=='__main__': main()
