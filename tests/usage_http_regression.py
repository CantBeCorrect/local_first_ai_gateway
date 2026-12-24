"""Exercise real routing, usage accounting and budget rejection against mock HTTP providers."""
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
from management_regression import Handler, Local, ready, allow_warm

TOKEN = 'management-usage-test-' + 'x'*40
calls = []

class Cloud(Handler):
    def do_POST(self):
        body = self.body()
        calls.append(body['model'])
        self.reply({'choices':[{'message':{'content':body['model']},'finish_reason':'stop'}],
                    'usage':{'prompt_tokens':4000,'completion_tokens':3000}})


def main():
    exe=pathlib.Path(sys.argv[1]).resolve()
    local=http.server.ThreadingHTTPServer(('127.0.0.1',0),Local)
    cloud=http.server.ThreadingHTTPServer(('127.0.0.1',0),Cloud)
    for server in (local,cloud): threading.Thread(target=server.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    def call(path, body=None, method=None, auth=True):
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),method=method,
            headers={'Content-Type':'application/json','X-Gateway-Conversation-Id':'synthetic-conversation','X-Gateway-Source':'test-suite', **({'Authorization':'Bearer '+TOKEN} if auth else {})})
        try:
            with urllib.request.urlopen(req,timeout=25) as r: return r.status,json.loads(r.read()),r.headers
        except urllib.error.HTTPError as e: return e.code,json.loads(e.read()),e.headers
    def infer(alias): return call('/api/generate',{'model':alias,'prompt':'PRIVATE TEST CONTENT','stream':False})
    def stats(): return call('/gateway/statistics')[1]
    with tempfile.TemporaryDirectory() as temp:
        path=pathlib.Path(temp)
        env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,
            Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(path/'cache'),
            Management__Token=TOKEN,Management__StateFile=str(path/'settings.json'),Management__UsageFile=str(path/'usage.json'),
            Routing__LocalModel='fake:latest',Routing__CloudEnabled='true',Routing__CloudModel='expensive',Routing__CloudApiKey='mock-secret',Routing__CloudEndpoint=f'http://127.0.0.1:{cloud.server_port}/v1/chat/completions')
        with open(path/'gateway.log','w+') as log:
            process=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                until(lambda: call('/health')[0]==200)
                doc=call('/gateway/manage/settings')[1]; s=doc['settings']
                s['cloudDailyBudgetCents']=2
                s['profiles']['instant']['selectionStrategy']='cheapest'
                s['profiles']['private']['localWaitSeconds']=1
                s['providers'][0]['models'][0].update(inputUsdPerMillion=3,outputUsdPerMillion=4)
                s['providers'][0]['models'].append({'id':'cheap','model':'cheap','inputUsdPerMillion':1,'outputUsdPerMillion':2,'dailyBudgetCents':1})
                assert call('/gateway/manage/settings',{'revision':doc['revision'],'settings':s},'PUT')[0]==200
                assert infer('gateway-instant:latest')[1]['response']=='cheap'
                until(lambda:stats()['today']['cloud']['successes']==1)
                assert stats()['today']['cloud']['knownCostUsd']==0.01
                # The cheap model hit its threshold; select the remaining eligible model.
                assert infer('gateway-instant:latest')[1]['response']=='expensive'
                until(lambda:stats()['today']['cloud']['successes']==2)
                assert abs(stats()['today']['cloud']['knownCostUsd']-0.034)<1e-8
                assert stats()['dailyBudgetReached']
                assert infer('gateway-instant:latest')[0]==429
                assert infer('gateway-private:latest')[0]==503
                assert calls==['cheap','expensive'], calls
                assert 'PRIVATE TEST CONTENT' not in (path/'usage.json').read_text()
                assert 'mock-secret' not in (path/'usage.json').read_text()
                allow_warm.set()
                # Queue admission can end before the asynchronous warm-up has
                # reported its model. The next assertion concerns billing only.
                until(lambda: ready.is_set() and call('/gateway/queue')[1]['localModelReady'])
                assert infer('gateway-private:latest')[1]['response']=='local'
                until(lambda:stats()['today']['local']['successes']==1)
                assert calls==['cheap','expensive']
                def history(): return call('/gateway/manage/history?conversation=synthetic-conversation')[1]['requests']
                until(lambda:len(history())==5)
                rows=history()
                assert sum(r['outcome']=='completed' for r in rows)==3
                assert all(r['source']=='test-suite' for r in rows)
                cloud_rows=[r for r in rows if r['route']=='cloud']
                assert len(cloud_rows)==2
                assert abs(sum(r['estimatedApiCostUsd'] for r in cloud_rows)-0.034)<1e-8
                assert all(r['inputTokens']==4000 and r['outputTokens']==3000 for r in cloud_rows)
                assert all(r['estimatedApiCostUsd']==0 for r in rows if r['route']=='local')
                assert 'PRIVATE TEST CONTENT' not in json.dumps(rows)
                assert 'mock-secret' not in json.dumps(rows)
                assert call('/gateway/manage/history',auth=False)[0]==401
                page=call('/gateway/manage/history?limit=2')[1]
                assert len(page['requests'])==2 and page['nextOffset']==2
                assert call('/gateway/manage/history',method='DELETE')[0]==400
                assert call('/gateway/manage/history/'+rows[0]['id'],method='DELETE')[1]['deleted']==1
                assert len(history())==4
                assert call('/gateway/manage/history?confirm=true',method='DELETE')[1]['deleted']==4
                assert history()==[]
                print('Usage and request history HTTP regression passed.')
            except BaseException:
                log.seek(0); print(log.read(),file=sys.stderr); raise
            finally:
                allow_warm.set(); process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait()
                for server in (local,cloud): server.shutdown(); server.server_close()

if __name__=='__main__': main()
