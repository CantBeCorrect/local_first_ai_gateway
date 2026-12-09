"""Mock local and cloud providers; no API costs, GPU or real Wake-on-LAN target."""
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

ready = threading.Event()
warm_started = threading.Event()
allow_warm = threading.Event()
hold_started = threading.Event()
allow_hold = threading.Event()
show_unavailable = threading.Event()
empty_inventory = threading.Event()
inventory_unavailable = threading.Event()
cloud_calls = []
local_calls = []


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *_):
        pass

    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def body(self):
        return json.loads(read_request_body(self))


class Local(Handler):
    def do_GET(self):
        if self.path == '/api/ps':
            self.reply({'models': [{'name': 'fake:latest', 'context_length': 4096}] if ready.is_set() else []})
        elif self.path == '/api/tags':
            if inventory_unavailable.is_set():
                self.close_connection = True
                return
            self.reply({'models': [] if empty_inventory.is_set() else [{'name': 'fake:latest', 'model': 'fake:latest'}]})
        elif self.path == '/v1/models':
            self.reply({'data': [{'id': 'fake:latest'}]})
        else:
            self.reply({'version': 'mock'})

    def do_POST(self):
        body = self.body()
        if self.path == '/api/show':
            if show_unavailable.is_set():
                self.close_connection = True
                return
            assert body['model'] == 'fake:latest', body
            self.reply({'capabilities': ['completion', 'tools']})
            return
        if self.path == '/api/generate' and body.get('prompt') == '':
            local_calls.append(('warm', body['model']))
            warm_started.set()
            if not allow_warm.wait(20):
                self.reply({'error': 'warm blocked'}, 500)
                return
            ready.set()
            self.reply({'done': True, 'model': body['model']})
            return
        assert body['model'] == 'fake:latest', body
        local_calls.append(('infer', body))
        if body.get('prompt') == 'hold':
            hold_started.set()
            allow_hold.wait(20)
        self.reply({'done': True, 'model': body['model'], 'response': 'local', 'message': {'role': 'assistant', 'content': 'local'}})


class Cloud(Handler):
    def do_POST(self):
        body = self.body()
        assert self.headers['Authorization'] == 'Bearer mock-only'
        assert body['model'] == 'mock-cloud'
        cloud_calls.append(body)
        message = {'role': 'assistant', 'content': 'cloud'}
        reason = 'stop'
        if body.get('response_format'):
            message['content'] = json.dumps({'status': 'GATEWAY_OK'})
        elif body.get('tools') and not any(m['role'] == 'tool' for m in body['messages']):
            message['content'] = None
            message['tool_calls'] = [{'id':'mock-call','type':'function','function':{'name':'read_test','arguments':'{}'}}]
            reason = 'tool_calls'
        self.reply({'choices': [{'message': message, 'finish_reason': reason}], 'usage': {'prompt_tokens': 3, 'completion_tokens': 1}})


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Local)
    cloud = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Cloud)
    for server in (local, cloud):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'

    def call(path, body=None, headers=None):
        req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=25) as response:
                return response.status, json.loads(response.read()), response.headers
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read()), error.headers

    def infer(alias, prompt='test', headers=None):
        return call('/api/generate', {'model': alias, 'prompt': prompt, 'stream': False}, headers)

    def queue():
        return call('/gateway/queue')[1]

    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, ASPNETCORE_ENVIRONMENT='Production', Urls=url,
                   Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/', Gateway__Mac='02:00:00:00:00:01',
                   Gateway__Broadcast='127.0.0.1', Gateway__CacheDirectory=temp, Gateway__PriorityAgingSeconds='1',
                   Gateway__MetadataCacheSeconds='0', Gateway__MetadataTimeoutSeconds='1',
                   Routing__LocalModel='fake:latest', Routing__CloudEnabled='true', Routing__CloudModel='mock-cloud',
                   Routing__CloudApiKey='mock-only', Routing__CloudEndpoint=f'http://127.0.0.1:{cloud.server_port}/v1/chat/completions',
                   Routing__Profiles__private__LocalWaitSeconds='2', Routing__Profiles__balanced__LocalWaitSeconds='1')
        with open(pathlib.Path(temp) / 'gateway.log', 'w+') as log:
            process = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                until(lambda: call('/health')[0] == 200)
                profiles = call('/gateway/profiles')[1]
                assert len(profiles) == 9
                names={p['model']:p for p in profiles}
                assert names['gateway-balanced:latest']['profile']==names['gateway-interactive:latest']['profile']=='interactive'
                assert names['gateway-voice:latest']['profile']=='voice' and names['gateway-voice:latest']['priority']=='instant' and names['gateway-voice:latest']['allowCloud'] is True
                assert names['gateway-voice-private:latest']['profile']=='voice-private' and names['gateway-voice-private:latest']['priority']=='instant' and names['gateway-voice-private:latest']['allowCloud'] is False
                assert names['gateway-eventually:latest']['cloudConsentRequired'] is True
                assert all(not p['allowCloud'] for p in profiles if p['profile'].startswith('private') or p['profile']=='voice-private')
                expected = {p['model'] for p in profiles}
                inventory_unavailable.set()
                try:
                    code, doc, headers = call('/api/tags')
                    assert code == 200 and headers['X-Gateway-Cache'] == 'VIRTUAL'
                    assert {m['model'] for m in doc['models']} == expected
                finally:
                    inventory_unavailable.clear()
                empty_inventory.set()
                try:
                    assert {m['model'] for m in call('/api/tags')[1]['models']} == expected
                finally:
                    empty_inventory.clear()
                assert call('/v1/models/gateway-instant:latest')[1]['id'] == 'gateway-instant:latest'
                tags = call('/api/tags')[1]['models']
                assert 'gateway-private:latest' in [m['name'] for m in tags]
                assert call('/api/show', {'model': 'gateway-private:latest'})[0] == 200
                # The same show metadata must be reused for clients that use name,
                # explicit false, different field order or another alias.
                show_unavailable.set()
                try:
                    code, doc, headers = call('/api/show', {'verbose': False, 'name': 'gateway-instant:latest'})
                    assert code == 200 and 'tools' in doc['capabilities'] and headers['X-Gateway-Cache'] == 'STALE'
                    assert call('/api/show', {'model': 'gateway-instant:latest', 'verbose': True})[0] == 503
                finally:
                    show_unavailable.clear()
                assert not warm_started.is_set(), 'metadata woke local provider'
                # Immediate cold fallback must finish before the blocked preload finishes.
                code, result, headers = infer('gateway-instant:latest')
                assert code == 200 and result['response'] == 'cloud' and headers['X-Gateway-Route'] == 'cloud'
                assert warm_started.wait(5) and not ready.is_set()
                assert queue()['warmupStage'] == 'loading_model'
                assert len(cloud_calls) == 1
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    p = pool.submit(infer, 'gateway-private:latest', 'PRIVATE', {'X-Gateway-Priority': 'interactive'})
                    until(lambda: queue()['activeRequest'] is not None)
                    assert queue()['activeRequest']['allowCloud'] is False
                    assert p.result(timeout=6)[0] == 503
                assert len(cloud_calls) == 1, 'private timeout leaked to cloud'
                assert infer('gateway-instant:latest', 'PRIVATE', {'X-Gateway-Privacy': 'local-only'})[0] == 503
                assert len(cloud_calls) == 1
                assert infer('gateway-balanced:latest')[1]['response'] == 'cloud'
                assert len(cloud_calls) == 2
                # Unsupported native fields must not leave the LAN.
                assert call('/api/chat', {'model':'gateway-instant:latest','messages':[{'role':'user','content':'private image','images':['abc']}], 'stream':False})[0] == 503
                assert len(cloud_calls) == 2
                assert sum(x[0] == 'warm' for x in local_calls) == 1
                allow_warm.set()
                until(lambda: queue()['localModelReady'] and not queue()['active'])
                assert infer('gateway-instant:latest')[1]['response'] == 'local'
                assert infer('gateway-private:latest')[1]['response'] == 'local'
                assert infer('fake:latest')[1]['response'] == 'local'
                assert len(cloud_calls) == 2
                # These protocol adapters share alias priority and local admission,
                # but must not send embeddings or unsupported payloads to chat providers.
                # Even a cold native endpoint must not trigger generation warmup.
                native_warmups=sum(x[0]=='warm' for x in local_calls)
                ready.clear()
                until(lambda:not queue()['localModelReady'])
                for path,fields in [('/api/embed',{'input':'text'}),('/api/embeddings',{'prompt':'text'}),('/v1/embeddings',{'input':'text'}),('/v1/completions',{'prompt':'text','stream':False}),('/v1/responses',{'input':'text'})]:
                    code,_,headers=call(path,{'model':'gateway-instant:latest',**fields})
                    assert code==200 and headers['X-Gateway-Route']=='local',(path,code)
                    assert call(path,{'model':'gateway-eventually:latest',**fields})[0]==400,path
                assert len(cloud_calls)==2
                assert sum(x[0]=='warm' for x in local_calls)==native_warmups
                ready.set()
                until(lambda:queue()['localModelReady'])

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    hold = pool.submit(infer, 'fake:latest', 'hold')
                    assert hold_started.wait(5)
                    assert call('/api/embed',{'model':'gateway-instant:latest','input':'private vector'})[0]==503
                    assert len(cloud_calls)==2
                    assert infer('gateway-instant:latest')[1]['response'] == 'cloud'
                    assert len(cloud_calls) == 3
                    # HA's Ollama adapter requests native chat streaming, context options,
                    # structured output, and a multi-turn tool loop. The fallback emits
                    # a complete one-line NDJSON response (not true token streaming).
                    messages = [{'role':'system','content':'Test only'}, {'role':'user','content':'Return status'}]
                    common = {'model':'gateway-instant:latest', 'messages':messages, 'stream':True,
                              'keep_alive':'60s','options':{'num_ctx':4096},'think':False}
                    schema = {'type':'object','properties':{'status':{'type':'string'}},'required':['status']}
                    code, reply, headers = call('/api/chat', common | {'format':schema})
                    assert code == 200 and headers['X-Gateway-Route'] == 'cloud'
                    assert headers.get_content_type() == 'application/x-ndjson' and reply['done']
                    assert json.loads(reply['message']['content']) == {'status':'GATEWAY_OK'}
                    assert cloud_calls[-1]['response_format']['json_schema']['schema'] == schema
                    tools = [{'type':'function','function':{'name':'read_test','description':'Synthetic tool','parameters':{'type':'object','properties':{}}}}]
                    code, reply, headers = call('/api/chat', common | {'tools':tools})
                    assert code == 200 and headers['X-Gateway-Route'] == 'cloud'
                    calls = reply['message']['tool_calls']
                    assert calls[0]['function'] == {'name':'read_test','arguments':{}}
                    history = messages + [reply['message'], {'role':'tool','content':'synthetic result'}]
                    code, reply, headers = call('/api/chat', common | {'messages':history,'tools':tools})
                    assert code == 200 and reply['message']['content'] == 'cloud'
                    sent = cloud_calls[-1]['messages']
                    assert sent[-1]['tool_call_id'] == sent[-2]['tool_calls'][0]['id']
                    allow_hold.set()
                    assert hold.result(timeout=5)[0] == 200
                until(lambda: not queue()['active'])
                assert not any('PRIVATE' in json.dumps(c) for c in cloud_calls)
                print('Hybrid regression tests passed.')
            except BaseException:
                log.seek(0)
                print(log.read(), file=sys.stderr)
                raise
            finally:
                allow_warm.set()
                allow_hold.set()
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                for server in (local, cloud):
                    server.shutdown()
                    server.server_close()


if __name__ == '__main__':
    main()
