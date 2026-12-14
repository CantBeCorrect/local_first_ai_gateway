"""Agent protocol authentication and a real gateway inference lease, without touching power hardware."""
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
import urllib.error
import urllib.request
import uuid
from http_regression import until

AGENT = 'agent-test-' + 'a' * 40
ADMIN = 'admin-test-' + 'b' * 40
started = threading.Event()
finish = threading.Event()

class Local(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def do_GET(self): self.reply({'version':'fake','models':[]})
    def do_POST(self):
        read_request_body(self)
        started.set()
        if finish.wait(20): self.reply({'done':True,'response':'local'})


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = http.server.ThreadingHTTPServer(('127.0.0.1',0),Local)
    threading.Thread(target=local.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    def call(path, body=None, token=None, method=None):
        headers={'Content-Type':'application/json'}
        if token is not None: headers['Authorization']='Bearer '+token
        req=urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
        try:
            with urllib.request.urlopen(req,timeout=25) as response: return response.status,json.loads(response.read())
        except urllib.error.HTTPError as error: return error.code,json.loads(error.read())
    report={'transitionId':str(uuid.uuid4()),'previousState':'shutdown','transitionAgeSeconds':1,'safeToRestore':True,'inhibitionActive':False,'ollamaReachable':True}
    heartbeat='/gateway/agent/heartbeat'; restore='/gateway/agent/restore'
    with tempfile.TemporaryDirectory() as temp:
        env=dict(os.environ,ASPNETCORE_ENVIRONMENT='Production',Urls=url,Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=temp,Management__Token=ADMIN,PowerAgent__Token=AGENT)
        with open(pathlib.Path(temp)/'gateway.log','w+') as log:
            proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                until(lambda: call('/health')[0]==200)
                assert call(heartbeat,report)[0]==401
                assert call(heartbeat,report,ADMIN)[0]==401
                assert call('/gateway/manage/settings',token=AGENT)[0]==401
                assert call(heartbeat,report|{'transitionAgeSeconds':-1},AGENT)[0]==400
                status,doc=call(heartbeat,report,AGENT); assert status==200 and doc['keepAwake'] is False and doc['restoreAction']=='none'
                assert call(restore,report,AGENT)==(200,{'action':'none'})
                assert call('/gateway/manage/power/restore/shutdown?confirm=true',token=AGENT,method='POST')[0]==401
                assert call('/gateway/manage/power/restore/shutdown',token=ADMIN,method='POST')[0]==400
                assert call('/gateway/manage/power/restore/shutdown?confirm=true',token=ADMIN,method='POST')[0]==409
                assert call('/gateway/manage/power/wake',token=ADMIN,method='POST')[0]==400
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    future=pool.submit(call,'/api/generate',{'model':'fake','prompt':'request','stream':False})
                    try:
                        assert started.wait(10)
                        status,doc=call(heartbeat,report,AGENT); assert status==200 and doc['keepAwake'] is True
                        assert call(restore,report,AGENT)==(200,{'action':'none'})
                    finally: finish.set()
                    assert future.result(timeout=10)[0]==200
                until(lambda: call(heartbeat,report,AGENT)[1]['keepAwake'] is False)
                status,doc=call('/gateway/status'); assert status==200 and doc['power']['agentOnline'] and not doc['power']['wakeClaimed']
                assert AGENT not in json.dumps(doc) and ADMIN not in json.dumps(doc)
                assert AGENT not in json.dumps(call('/gateway/manage/settings',token=ADMIN))
                manual='/gateway/manage/power/manual/sleep'
                # Old agent can still report, but cannot receive an independent power directive.
                status,doc=call(manual+'?confirm=true',token=ADMIN,method='POST')
                assert status==409 and doc['reason']=='agent_upgrade_required',doc
                assert call(manual+'?confirm=true',token=AGENT,method='POST')[0]==401
                assert call(manual,token=ADMIN,method='POST')[0]==400
                report2=report|{'transitionId':str(uuid.uuid4()),'previousState':'unknown','safeToRestore':False,'safetyState':'unsafe','safetyReason':'service_started','protocolVersion':2,'activityRevision':0}
                assert call(heartbeat,report2|{'protocolVersion':99},AGENT)[0]==400
                status,doc=call('/gateway/status'); assert doc['power']['agentProtocolCompatibility']=='incompatible' and not doc['power']['agentOnline']
                assert call(manual+'?confirm=true',token=ADMIN,method='POST')[0]==409
                assert call(heartbeat,report2,AGENT)[0]==200
                assert call('/gateway/status')[1]['power']['agentProtocolCompatibility']=='compatible'
                status,doc=call('/gateway/status'); assert doc['power']['agentProtocolVersion']==2 and doc['power']['agentSafetyReason']=='service_started' and doc['power']['agentRawSafeToRestore'] is False
                assert call(manual+'?confirm=true',token=ADMIN,method='POST')[0]==200
                assert call(heartbeat,report2,AGENT)[1]['restoreAction']=='manual_sleep'
                status,doc=call('/gateway/manage/power/manual/shutdown?confirm=true',token=ADMIN,method='POST')
                assert status==409 and doc['reason']=='transition_pending'
                assert call(heartbeat,report2,AGENT)[1]['restoreAction']=='manual_sleep'
                # A session change cancels the queued manual action; a fresh confirmation is required.
                report2=report2|{'activityRevision':1}
                assert call(restore,report2,AGENT)==(200,{'action':'none'})
                assert call(manual+'?confirm=true',token=ADMIN,method='POST')[0]==200
                assert call(restore,report2,AGENT)==(200,{'action':'manual_sleep'})
                assert call(restore,report2,AGENT)==(200,{'action':'none'})
                print('Power agent HTTP regression passed.')
            finally:
                finish.set(); proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait()
                if proc.returncode not in (0,-15):
                    log.seek(0); print(log.read())
    local.shutdown();local.server_close()

if __name__=='__main__': main()
