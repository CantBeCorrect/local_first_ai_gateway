"""Exercise native cloud SSE translation and first-content arbitration without real providers."""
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

TOKEN = 'stream-regression-token-' + 'x'*40

class Case:
    def __init__(self):
        self.local_started = threading.Event()
        self.cloud_started = threading.Event()
        self.local_first = threading.Event()
        self.cloud_first = threading.Event()
        self.finish = threading.Event()

CASES = {name: Case() for name in ('local-first', 'cloud-first', 'within-grace', 'buffered-local', 'buffered-cloud', 'nonstream-provider')}

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def body(self): return json.loads(read_request_body(self))
    def stream(self, media):
        self.send_response(200); self.send_header('Content-Type', media); self.end_headers()
    def emit(self, data):
        self.wfile.write(data); self.wfile.flush()
    def native(self, content, done=False, **extra):
        self.emit((json.dumps({'model':'fake:latest', 'message':{'role':'assistant','content':content},'done':done,**extra})+'\n').encode())
    def sse(self, payload): self.emit(('data: '+json.dumps(payload)+'\n\n').encode())

class Local(Handler):
    def do_GET(self):
        self.reply({'models':[{'name':'fake:latest','model':'fake:latest'}], 'version':'mock'})
    def do_POST(self):
        body=self.body()
        if self.path=='/api/generate': self.reply({'done':True}); return
        prompt=body['messages'][-1]['content']; case=CASES[prompt]
        assert body['stream'] is True, body
        case.local_started.set()
        try:
            if prompt in ('cloud-first','buffered-cloud','nonstream-provider'):
                assert case.finish.wait(12)
            elif prompt=='within-grace':
                assert case.cloud_first.wait(8); time.sleep(.04)
            self.stream('application/x-ndjson'); self.native('local '); case.local_first.set()
            if prompt in ('local-first','within-grace','buffered-local'): assert case.finish.wait(12)
            self.native('answer',True,prompt_eval_count=4,eval_count=2,eval_duration=500_000_000)
        except (BrokenPipeError,ConnectionResetError): pass

class Cloud(Handler):
    def do_POST(self):
        body=self.body(); prompt=body['messages'][-1]['content']; case=CASES[prompt]
        if prompt=='nonstream-provider':
            assert body['stream'] is False and 'stream_options' not in body, body
            self.reply({'id':'mock-id','model':'mock-cloud','choices':[{'index':0,'message':{'role':'assistant','content':'buffered provider'},'finish_reason':'stop'}], 'usage':{'prompt_tokens':5,'completion_tokens':2}})
            return
        assert body['stream'] is True and body['stream_options']['include_usage'] is True, body
        case.cloud_started.set()
        try:
            if prompt in ('local-first','buffered-local'):
                assert case.local_first.wait(8); time.sleep(.2)
            elif prompt=='within-grace': time.sleep(.35)
            self.stream('text/event-stream')
            self.sse({'id':'mock-id','model':'mock-cloud','choices':[{'index':0,'delta':{'role':'assistant','content':'cloud '},'finish_reason':None}]})
            case.cloud_first.set()
            if prompt in ('cloud-first','buffered-cloud'): assert case.finish.wait(12)
            self.sse({'choices':[{'index':0,'delta':{'content':'answer'},'finish_reason':None}]})
            self.sse({'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]})
            self.sse({'choices':[],'usage':{'prompt_tokens':5,'completion_tokens':2}})
            self.emit(b'data: [DONE]\n\n')
        except (BrokenPipeError,ConnectionResetError): pass

def main():
    exe=pathlib.Path(sys.argv[1]).resolve()
    servers=[http.server.ThreadingHTTPServer(('127.0.0.1',0),cls) for cls in (Local,Cloud)]
    for server in servers: threading.Thread(target=server.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    def request(path,body=None,method=None):
        return urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers={'Authorization':'Bearer '+TOKEN,'Content-Type':'application/json'},method=method)
    def call(path,body=None,method=None):
        try:
            with urllib.request.urlopen(request(path,body,method),timeout=15) as res: return res.status,json.loads(res.read())
        except urllib.error.HTTPError as error: return error.code,json.loads(error.read())
    def idle(): return not call('/gateway/queue')[1]['active']
    def configure():
        status,doc=call('/gateway/manage/settings'); assert status==200
        settings=doc['settings']; settings['cloudNativeStreamingEnabled']=True; settings['handoverLoserWarmupMilliseconds']=0
        settings['profiles']['instant']['cloudPenaltyPercent']=100
        settings['profiles']['instant']['maxCloudGraceMilliseconds']=500
        return call('/gateway/manage/settings',{'revision':doc['revision'],'settings':settings},'PUT')
    def chat(name,stream):
        return request('/api/chat',{'model':'gateway-instant:latest','messages':[{'role':'user','content':name}],'stream':stream})
    with tempfile.TemporaryDirectory() as temp:
        env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,Gateway__Upstream=f'http://127.0.0.1:{servers[0].server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(pathlib.Path(temp)/'cache'),Management__Token=TOKEN,Management__StateFile=str(pathlib.Path(temp)/'settings.json'),Routing__LocalModel='fake:latest',Routing__CloudEnabled='true',Routing__CloudModel='mock-cloud',Routing__CloudApiKey='mock-only',Routing__CloudEndpoint=f'http://127.0.0.1:{servers[1].server_port}/v1/chat/completions')
        with open(pathlib.Path(temp)/'gateway.log','w+') as log:
            proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                until(lambda:call('/health')[0]==200)
                until(lambda:call('/gateway/queue')[1]['localModelReady'] and idle())
                status,doc=configure(); assert status==200,(status,doc)
                until(lambda:call('/gateway/queue')[1]['localModelReady'] and idle())
                for name,expected in [('local-first','local'),('cloud-first','cloud'),('within-grace','local')]:
                    case=CASES[name]
                    with urllib.request.urlopen(chat(name,True),timeout=10) as res:
                        assert res.headers['X-Gateway-Route']==expected,(name,dict(res.headers))
                        assert res.headers.get_content_type()=='application/x-ndjson'
                        first=json.loads(res.readline()); assert first['message']['content']==expected+' ' and not first['done'], first
                        assert not case.finish.is_set(), 'Response was not streamed before completion'
                        # Give the cloud output measurement a nonzero observation window.
                        if expected=='cloud': time.sleep(.35)
                        case.finish.set()
                        rest=[json.loads(line) for line in res if line.strip()]
                        assert rest[-1]['done'] and ''.join(x.get('message',{}).get('content','') for x in rest)=='answer',rest
                        rid=res.headers['X-Gateway-Request-Id']
                    until(idle)
                    if expected=='cloud':
                        def rows(): return call('/gateway/manage/history?limit=50')[1]['requests']
                        until(lambda:any(r['id']==rid for r in rows()))
                        row=next(r for r in rows() if r['id']==rid)
                        assert row['outputTokens']==2 and row['cloudFirstContentSeconds'] is not None and row['cloudOutputWindowSeconds']>=.25,row
                # Buffered native clients participate in the same early race but get exactly one JSON document.
                def buffered(name):
                    with urllib.request.urlopen(chat(name,False),timeout=12) as res: return res.headers['X-Gateway-Route'],res.headers.get_content_type(),json.loads(res.read())
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    for name,expected in [('buffered-local','local'),('buffered-cloud','cloud')]:
                        case=CASES[name]; result=pool.submit(buffered,name)
                        assert (case.local_first if expected=='local' else case.cloud_first).wait(5)
                        time.sleep(.6) # allow grace to expire, but the selected candidate is still generating
                        assert not result.done()
                        case.finish.set()
                        route,content_type,body=result.result(timeout=10)
                        assert route==expected and content_type=='application/json' and body['message']['content']==expected+' answer' and body['done'],(route,body)
                        until(idle)
                # A non-streaming cloud model is usable by a standard OpenAI SSE client.
                code,doc=call('/gateway/manage/settings'); assert code==200
                doc['settings']['providers'][0]['models'][0]['supportsStreaming']=False
                code,reply=call('/gateway/manage/settings',{'revision':doc['revision'],'settings':doc['settings']},'PUT'); assert code==200,(code,reply)
                until(lambda:call('/gateway/queue')[1]['localModelReady'] and idle())
                case=CASES['nonstream-provider']
                req=request('/v1/chat/completions',{'model':'gateway-instant:latest','messages':[{'role':'user','content':'nonstream-provider'}],'stream':True,'stream_options':{'include_usage':True}})
                with urllib.request.urlopen(req,timeout=10) as res:
                    assert res.headers['X-Gateway-Route']=='cloud' and res.headers.get_content_type()=='text/event-stream'
                    body=res.read().decode(); assert 'buffered provider' in body and 'completion_tokens' in body and 'data: [DONE]' in body,body
                case.finish.set(); until(idle)
                print('Cloud SSE, native NDJSON, first-content winner, grace, buffered JSON and nonstreaming-provider adaptation regression passed.')
            except BaseException: log.seek(0); print(log.read(),file=sys.stderr); raise
            finally:
                for case in CASES.values(): case.finish.set()
                proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait()
                for server in servers: server.shutdown(); server.server_close()

if __name__=='__main__': main()
