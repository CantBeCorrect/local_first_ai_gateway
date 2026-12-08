"""Model library HTTP lifecycle, secure settings, power-safe local job activation."""
import http.server, json, os, pathlib, socket, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error
from http_regression import until
from mock_http import read_request_body
from collections import deque

installed = {'fake:latest'}
inventory_lock = threading.Lock()
wire_log = deque(maxlen=80)
started, release = threading.Event(), threading.Event()
class Ollama(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *_): pass
    def reply(self, body, code=200, raw=False):
        data = body.encode() if raw else json.dumps(body).encode()
        wire_log.append((self.command, self.path, code, len(data)))
        self.send_response(code); self.send_header('Content-Type','application/x-ndjson' if raw else 'application/json'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); self.wfile.flush()
    def do_GET(self):
        if self.path=='/api/tags':
            with inventory_lock: names = sorted(installed)
            self.reply({'models':[{'name':m,'size':1024,'details':{'parameter_size':'8B'}} for m in names]})
        elif self.path=='/api/ps': self.reply({'models':[]})
        else: self.reply({'version':'mock'})
    def read_json(self):
        wire_log.append((self.command, self.path, 'request', self.headers.get('Transfer-Encoding'), self.headers.get('Content-Length')))
        return json.loads(read_request_body(self))
    def do_POST(self):
        body=self.read_json()
        if self.path=='/api/pull':
            started.set(); assert release.wait(20)
            with inventory_lock: installed.add(body['model'])
            self.reply('{"status":"success"}\n',raw=True)
        elif self.path=='/api/show': self.reply({'capabilities':['completion','tools'],'model_info':{'mock.context_length':8192}})
        elif self.path=='/api/generate': self.reply({'done':True,'response':'1,2,3','eval_count':10,'eval_duration':500000000,'load_duration':10000000})
        else: self.reply({'error':'unknown path'},404)
    def do_DELETE(self):
        body=self.read_json()
        with inventory_lock: installed.discard(body['model'])
        self.reply({})

def main():
    exe=pathlib.Path(sys.argv[1]).resolve(); server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Ollama); threading.Thread(target=server.serve_forever,daemon=True).start()
    with socket.socket() as sock: sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    token='model-library-regression-token-123456789'
    def call(path,body=None,method=None,auth=True):
        headers={'Content-Type':'application/json'}
        if auth: headers['Authorization']='Bearer '+token
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        try:
            with urllib.request.urlopen(req,timeout=15) as res: return res.status,json.loads(res.read())
        except urllib.error.HTTPError as e: return e.code,json.loads(e.read())
    base='/gateway/manage/models'
    with tempfile.TemporaryDirectory() as temp:
        state=pathlib.Path(temp)/'settings.json'; env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,Gateway__Upstream=f'http://127.0.0.1:{server.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(pathlib.Path(temp)/'cache'),Management__Token=token,Management__StateFile=str(state),Routing__LocalModel='fake:latest',Routing__CloudEnabled='false',Routing__CloudModel='mock',Routing__CloudApiKey='secret-fixture-only',Routing__CloudEndpoint='http://127.0.0.1:1/v1/chat/completions')
        with open(pathlib.Path(temp)/'gateway.log','w+') as log:
            proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                until(lambda:call('/health')[0]==200)
                assert call(base,auth=False)[0]==401
                assert call(base+'/job',{'kind':'select','model':'new:8b','confirm':False})[0]==400
                assert call(base+'/job',{'kind':'select','model':'model:cloud','confirm':True})[0]==400
                assert call(base+'/job',{'kind':'delete','model':'fake:latest','confirm':True})[0]==409
                assert call(base+'/discover',{'provider':'https://evil.test','apiKey':'secret'})[0]==400
                code,job=call(base+'/job',{'kind':'select','model':'new:8b','confirm':True,'wake':False}); assert code==200,(code,job)
                def download_started():
                    j=next(j for j in call(base)[1]['jobs'] if j['id']==job['id'])
                    assert j['state'] not in ('failed','cancelled','installed_not_selected'),j
                    return started.is_set()
                until(download_started,seconds=10)
                assert call(base)[1]['activeModel']=='fake:latest'
                release.set()
                def completed():
                    doc=call(base)[1]; j=next(j for j in doc['jobs'] if j['id']==job['id']); assert j['state'] not in ('failed','cancelled','installed_not_selected'),j
                    return doc['activeModel']=='new:8b' and j['state']=='completed'
                until(completed,seconds=25)
                assert state.exists() and b'secret-fixture-only' not in state.read_bytes()
                settings=call('/gateway/manage/settings')[1]; assert settings['settings']['providers'][0]['apiKey'] is None
                out=pathlib.Path(temp)/'rollback.json'; subprocess.run([str(exe),'--export-rollback-settings',str(state),str(out)],check=True,timeout=10)
                assert json.loads(out.read_text())['settings']['providers'][0]['apiKey']=='secret-fixture-only'; assert out.stat().st_mode & 0o777==0o600; out.unlink()
                code,b=call(base+'/job',{'kind':'benchmark','model':'new:8b','confirm':True}); assert code==200,(code,b)
                until(lambda:next(j for j in call(base)[1]['jobs'] if j['id']==b['id'])['state']=='completed',seconds=20)
                measured=next(j for j in call(base)[1]['jobs'] if j['id']==b['id']); assert measured['tokensPerSecond']==20,measured
                assert call(base+'/job',{'kind':'delete','model':'new:8b','confirm':True})[0]==409
                code,d=call(base+'/job',{'kind':'delete','model':'fake:latest','confirm':True}); assert code==200,(code,d)
                until(lambda:next(j for j in call(base)[1]['jobs'] if j['id']==d['id'])['state']=='completed',seconds=20)
                assert 'fake:latest' not in installed
                print('Model library authenticated selection, download, benchmarking, encryption and deletion regression passed.')
            except BaseException:
                log.seek(0); print(log.read(),file=sys.stderr)
                print('Recent mock HTTP exchanges (metadata only):', list(wire_log),file=sys.stderr)
                raise
            finally: release.set(); proc.terminate(); proc.wait(timeout=10); server.shutdown(); server.server_close()
if __name__=='__main__': main()
