"""Mock Ollama gaming eviction: opt-in, reliable external load, configured models only."""
import http.server, json, os, pathlib, socket, subprocess, sys, tempfile, threading, time
import urllib.error, urllib.request
from http_regression import until
from hybrid_regression import Handler

G=1024**3
TAGS=[{'name':'fake:latest','size':4*G,'digest':'fake-digest'}, {'name':'unmanaged:latest','size':2*G,'digest':'unmanaged-digest'}]
loaded={m['name'] for m in TAGS}
unloads=[]
mutex=threading.Lock()
class Local(Handler):
    def do_GET(self):
        with mutex:
            if self.path=='/api/tags': result={'models':TAGS}
            elif self.path=='/api/ps': result={'models':[dict(m,size_vram=m['size'],context_length=8192) for m in TAGS if m['name'] in loaded]}
            else: result={'version':'mock'}
        self.reply(result)
    def do_POST(self):
        body=self.body()
        if self.path=='/api/show': self.reply({'capabilities':['completion']}); return
        if self.path=='/api/generate' and body.get('keep_alive')==0:
            assert body.get('prompt')=='' and body['model']=='fake:latest',body
            with mutex: unloads.append(body['model']);loaded.discard(body['model'])
            self.reply({'done':True});return
        if self.path=='/api/generate' and body.get('model')=='fake:latest':
            with mutex:loaded.add('fake:latest')
            self.reply({'done':True,'model':'fake:latest','response':'local'});return
        self.reply({'error':'unexpected request'},500)

def main():
    exe=pathlib.Path(sys.argv[1]).resolve(); local=http.server.ThreadingHTTPServer(('127.0.0.1',0),Local)
    threading.Thread(target=local.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    admin='gaming-test-admin-1234567890123456789';agent='gaming-test-agent-1234567890123456789'
    def call(path,body=None,token=None,method=None):
        h={'Content-Type':'application/json'}
        if token:h['Authorization']='Bearer '+token
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers=h,method=method)
        try:
            with urllib.request.urlopen(req,timeout=10) as res:return res.status,json.loads(res.read())
        except urllib.error.HTTPError as e:return e.code,json.loads(e.read())
    def report(external,managed=0,reliable=True):
        assert call('/gateway/agent/gpu-attribution',{'reliable':reliable,'externalPercent':external,'managedOllamaPercent':managed,'vramTotalBytes':16*G,'vramUsedBytes':8*G},agent)[0]==200
    def state():return call('/gateway/status')[1]['gamingEviction']
    with tempfile.TemporaryDirectory() as td:
        env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(pathlib.Path(td)/'cache'),Management__Token=admin,PowerAgent__Token=agent,Routing__LocalModel='fake:latest')
        with open(pathlib.Path(td)/'gateway.log','w+') as log:
            proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                until(lambda:call('/health')[0]==200)
                doc=call('/gateway/manage/settings',token=admin)[1];cfg=doc['settings'];cfg.update(desktopProtectionEnabled=True,desktopRecoverySeconds=0,gpuAttributionMaxAgeSeconds=8,gamingModelEvictionEnabled=True)
                assert call('/gateway/manage/settings',{'revision':doc['revision'],'settings':cfg},admin,'PUT')[0]==400
                cfg.update(exclusiveOllamaModelManagement=True)
                assert call('/gateway/manage/settings',{'revision':doc['revision'],'settings':cfg},admin,'PUT')[0]==200
                # Even the configured default is not adopted if already resident.
                report(95);time.sleep(1.3);report(95);time.sleep(2.2);assert not unloads
                def gateway_load():
                    report(0);until(lambda:state()['state']=='idle')
                    with mutex:loaded.discard('fake:latest')
                    assert call('/api/generate',{'model':'fake:latest','prompt':'local','stream':False})[0]==200
                    until(lambda:not call('/gateway/queue')[1]['active'])
                gateway_load()
                report(95,managed=70);time.sleep(2.2);report(95,managed=70);time.sleep(1.2);assert not unloads
                report(95);time.sleep(1.3);assert not unloads,'one sample is insufficient'
                report(95);until(lambda:state()['evictedCount']==1)
                with mutex:assert unloads==['fake:latest'] and loaded=={'unmanaged:latest'}
                # A reappearing model is not repeatedly unloaded in the same episode.
                with mutex:loaded.add('fake:latest')
                report(95);time.sleep(2.2);assert len(unloads)==1
                report(0);until(lambda:state()['state']=='idle')
                report(95);time.sleep(1.3);report(95);time.sleep(2.2);assert len(unloads)==1
                gateway_load()
                report(95);time.sleep(1.3);report(95);until(lambda:state()['evictedCount']==2)
                with mutex:assert loaded=={'unmanaged:latest'}
                print('Gaming eviction HTTP regression passed.')
            finally:
                proc.terminate();proc.wait(timeout=10);log.seek(0)
                if sys.exc_info()[0]:print(log.read(),file=sys.stderr)
    local.shutdown()
if __name__=='__main__':main()
