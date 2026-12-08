"""Opt-in desktop protection and resident pool against mock Ollama/cloud (no GPU or API costs)."""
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
import urllib.error
import urllib.request

from http_regression import until
from hybrid_regression import Local, Cloud, cloud_calls, ready, hold_started, allow_hold, allow_warm

G = 1024**3
MODEL_TAGS = [
    {'name': 'fake:latest', 'size': 4*G, 'digest': 'default-digest'},
    {'name': 'pool-text:latest', 'size': 4*G, 'digest': 'text-digest'},
    {'name': 'pool-tools:latest', 'size': 4*G, 'digest': 'tools-digest'},
]
POOL_CALLS = []

class PoolLocal(Local):
    def body(self):
        if self.headers.get('Transfer-Encoding', '').lower() == 'chunked':
            chunks = bytearray()
            while True:
                line = self.rfile.readline(128)
                if not line: raise IOError('unexpected end of chunked request')
                size = int(line.split(b';', 1)[0].strip(), 16)
                if size == 0:
                    while self.rfile.readline(1024) not in (b'\r\n', b'\n', b''): pass
                    break
                chunks += self.rfile.read(size)
                assert self.rfile.read(2) == b'\r\n'
                assert len(chunks) < 1024**2
            return json.loads(chunks)
        return super().body()

    def do_GET(self):
        if self.path == '/api/tags': self.reply({'models': MODEL_TAGS})
        elif self.path == '/api/ps':
            self.reply({'models': [dict(m, size_vram=m['size'], context_length=8192) for m in MODEL_TAGS]})
        else: super().do_GET()

    def do_POST(self):
        if self.path == '/api/show':
            model = self.body()['model']
            caps = ['completion', 'tools'] if model in ('fake:latest', 'pool-tools:latest') else ['completion']
            self.reply({'capabilities': caps, 'model_info': {'fixture.context_length': 8192}})
        elif self.path == '/api/chat':
            body = self.body(); POOL_CALLS.append(body)
            message = {'role':'assistant', 'content':body['model']}
            answer = {'model':body['model'], 'done':True, 'done_reason':'stop', 'message':message, 'eval_count':3}
            if body.get('stream'):
                data = (json.dumps(dict(answer, done=False))+'\n'+json.dumps(dict(answer, message={'role':'assistant','content':''}))+'\n').encode()
                self.send_response(200); self.send_header('Content-Type','application/x-ndjson'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
            else: self.reply(answer)
        else: super().do_POST()


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = http.server.ThreadingHTTPServer(('127.0.0.1',0), PoolLocal)
    cloud = http.server.ThreadingHTTPServer(('127.0.0.1',0), Cloud)
    for server in (local,cloud): threading.Thread(target=server.serve_forever,daemon=True).start()
    ready.set(); allow_warm.set()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url = f'http://127.0.0.1:{sock.getsockname()[1]}'
    admin='resource-test-management-1234567890123456'; agent='resource-test-agent-1234567890123456789'
    def call(path, body=None, method=None, token=None):
        headers={'Content-Type':'application/json'}
        if token: headers['Authorization']='Bearer '+token
        req=urllib.request.Request(url+path, data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        try:
            with urllib.request.urlopen(req,timeout=20) as res: return res.status,json.loads(res.read())
        except urllib.error.HTTPError as e: return e.code,json.loads(e.read())
    def report(external, own=0, used=8*G, token=agent):
        return call('/gateway/agent/gpu-attribution',{'reliable':True,'externalPercent':external,'managedOllamaPercent':own,'vramTotalBytes':16*G,'vramUsedBytes':used},token=token)
    def status(): return call('/gateway/status')[1]['desktopProtection']
    def generate(alias, prompt='test'):
        return call('/api/generate',{'model':alias,'prompt':prompt,'stream':False})
    def chat(alias, tools=False, privacy=False):
        body={'model':alias,'stream':False,'messages':[{'role':'user','content':'test'}]}
        if tools: body['tools']=[{'type':'function','function':{'name':'read_test','description':'fixture','parameters':{'type':'object','properties':{}}}}]
        if privacy:
            # Use explicit private profile rather than injecting a header into the fixture.
            body['model']='gateway-private:latest'
        return call('/api/chat',body)
    with tempfile.TemporaryDirectory() as td:
        env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(pathlib.Path(td)/'cache'),Management__Token=admin,PowerAgent__Token=agent,Routing__LocalModel='fake:latest',Routing__CloudEnabled='true',Routing__CloudModel='mock-cloud',Routing__CloudApiKey='mock-only',Routing__CloudEndpoint=f'http://127.0.0.1:{cloud.server_port}/v1/chat/completions')
        with open(pathlib.Path(td)/'gateway.log','w+') as log:
            proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                until(lambda:call('/health')[0]==200)
                until(lambda:call('/gateway/queue')[1]['localModelReady'])
                assert report(0, token=None)[0]==401
                assert report(0, token=admin)[0]==401
                assert report(101)[0]==400
                doc=call('/gateway/manage/settings',token=admin)[1]
                settings=doc['settings']; settings.update(desktopProtectionEnabled=True,desktopRecoverySeconds=0,gpuAttributionMaxAgeSeconds=60)
                settings['profiles']['instant']['queueFirst']=True
                assert call('/gateway/manage/settings',{'revision':doc['revision'],'settings':settings},'PUT',admin)[0]==200
                assert status()['state']=='unknown'
                assert report(95)[0]==200 and status()['state']=='external_busy'
                assert generate('gateway-instant:latest')[0]==200 and len(cloud_calls)==1
                assert generate('gateway-private:latest')[0]==503 and len(cloud_calls)==1
                assert generate('fake:latest')[0]==503 and len(cloud_calls)==1
                assert report(0)[0]==200 and status()['state']=='available'
                until(lambda:not call('/gateway/queue')[1]['active'])
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    active=pool.submit(generate,'fake:latest','hold')
                    try:
                        assert hold_started.wait(5)
                        assert report(5,95)[0]==200 and status()['state']=='gateway_busy'
                        assert len(cloud_calls)==1
                        assert report(95,90)[0]==200 and status()['state']=='external_busy'
                    finally: allow_hold.set()
                    assert active.result(timeout=10)[0]==200
                assert report(0)[0]==200
                until(lambda:not call('/gateway/queue')[1]['active'])
                doc=call('/gateway/manage/settings',token=admin)[1]; settings=doc['settings']
                settings['profiles']['instant']['localPool']='pool-text:latest,pool-tools:latest'
                settings['profiles']['private']['localPool']='pool-text:latest,pool-tools:latest'
                assert call('/gateway/manage/settings',{'revision':doc['revision'],'settings':settings},'PUT',admin)[0]==200
                code,body=chat('gateway-instant:latest'); assert code==200 and body['message']['content']=='pool-text:latest',(code,body)
                code,body=chat('gateway-instant:latest',tools=True); assert code==200 and body['message']['content']=='pool-tools:latest',(code,body)
                assert POOL_CALLS[-1]['options']['num_ctx']==8192
                assert report(0,used=15*G)[0]==200
                code,body=chat('gateway-private:latest'); assert code==503,(code,body)
                assert len(cloud_calls)==1,'private VRAM rejection reached cloud'
                assert len(POOL_CALLS)==2,'insufficient VRAM reached Ollama'
                assert generate('gateway-instant:latest')[0]==400,'unsupported pool path silently used default model'
                print('GPU attribution, privacy, resident capability selection and VRAM headroom regression passed.')
            except BaseException: log.seek(0); print(log.read(),file=sys.stderr); raise
            finally:
                allow_hold.set();proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill();proc.wait()
                for server in (local,cloud): server.shutdown();server.server_close()

if __name__=='__main__': main()
