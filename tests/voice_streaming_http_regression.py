"""Exercise v1.6.0 voice aliases, early visible text with held tools, SSE bridge,
irreversible commitment, hard no-cloud voice-private, and streaming observability."""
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
import time
import urllib.error
import urllib.request

from http_regression import until
from mock_http import read_request_body

READY = threading.Event()
LOCK = threading.Lock()
LOCAL_CALLS = []
CLOUD_CALLS = []


class Barrier:
    def __init__(self):
        self.started = threading.Event()
        self.first_sent = threading.Event()
        self.release = threading.Event()


BARRIERS = {}


def reset_barrier(name):
    b = Barrier()
    BARRIERS[name] = b
    return b


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def body(self):
        return json.loads(read_request_body(self))

    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.end_headers()
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def start_stream(self, media):
        self.send_response(200)
        self.send_header('Content-Type', media)
        self.send_header('Connection', 'close')
        self.end_headers()

    def emit(self, payload):
        self.wfile.write(payload)
        self.wfile.flush()

    def ndjson(self, content='', done=False, **extra):
        msg = {'role': 'assistant', 'content': content}
        if 'tool_calls' in extra:
            msg['tool_calls'] = extra.pop('tool_calls')
        if 'thinking' in extra:
            msg['thinking'] = extra.pop('thinking')
        frame = {'model': 'fake:latest', 'message': msg, 'done': done, **extra}
        self.emit((json.dumps(frame) + '\n').encode())

    def sse(self, payload):
        self.emit(('data: ' + json.dumps(payload) + '\n\n').encode())


class Local(Handler):
    def do_GET(self):
        if self.path == '/api/version':
            self.reply({'version': 'mock'})
            return
        models = [{'name': 'fake:latest', 'model': 'fake:latest', 'context_length': 8192}] if READY.is_set() else []
        self.reply({'models': models, 'version': 'mock'})

    def do_POST(self):
        body = self.body()
        if self.path == '/api/show':
            self.reply({'model': 'fake:latest', 'capabilities': ['completion', 'tools']})
            return
        if self.path == '/api/generate' and body.get('prompt') == '':
            self.reply({'done': True})
            return
        with LOCK:
            LOCAL_CALLS.append(body)
        prompt = body['messages'][-1]['content']
        b = BARRIERS.get(prompt)
        if b:
            b.started.set()
        try:
            if prompt.endswith(('kv1', 'kv2', 'kv3')):
                self.start_stream('application/x-ndjson')
                self.ndjson('Alles klar.')
                self.ndjson('', done=True, done_reason='stop', prompt_eval_count=8, eval_count=3, load_duration=1000000)
                return

            if prompt in ('voice-active-progress-tool', 'schedule-bedroom-curtain-slow'):
                self.start_stream('application/x-ndjson')
                for _ in range(6):
                    self.ndjson('', thinking='planning batch...')
                    time.sleep(0.11)
                self.ndjson('', tool_calls=[{'function': {'name': 'turn_on', 'arguments': {'entity_id': 'light.kitchen'}}}])
                self.ndjson('', done=True, done_reason='tool_calls', prompt_eval_count=8, eval_count=16, load_duration=1000000)
                return

            if prompt == 'voice-adaptive-suppress-narration':
                self.start_stream('application/x-ndjson')
                self.ndjson('Ich suche jetzt die passenden Sensoren und Lichter.')
                self.ndjson('', tool_calls=[{'function': {'name': 'find_entities', 'arguments': {'query': 'Hue Go'}}}])
                self.ndjson('', done=True, done_reason='tool_calls', prompt_eval_count=8, eval_count=6, load_duration=1000000)
                return

            if prompt == 'voice-adaptive-readonly-nudge':
                self.start_stream('application/x-ndjson')
                self.ndjson('Ich suche jetzt die passenden Sensoren und Lichter für deinen Wunsch.')
                self.ndjson('', done=True, done_reason='stop', prompt_eval_count=8, eval_count=6, load_duration=1000000)
                return

            if prompt == 'voice-adaptive-affinity-long-nudge':
                self.start_stream('application/x-ndjson')
                self.ndjson('Ich werde ein Fenster finden, das sich im selben Raum befindet wie UGO (Hue Go), um sicherzustellen, dass ich die richtige Steuerung verwende. ')
                self.ndjson('Lassen Sie mich prüfen, in welchem Bereich sich "Hue Go" befindet und dann einen passenden Fenstersensor suchen.')
                self.ndjson('', done=True, done_reason='stop', prompt_eval_count=8, eval_count=20, load_duration=1000000)
                return

            if prompt == 'voice-local-error-failover':
                self.reply({'error': 'mock local failure'}, status=500)
                return

            if prompt == 'voice-local-when-ready-slow':
                self.start_stream('application/x-ndjson')
                time.sleep(0.55)
                self.ndjson('', tool_calls=[{'function': {'name': 'control', 'arguments': {'entity_id': 'light.hue_go', 'action': 'turn_on'}}}])
                self.ndjson('', done=True, done_reason='tool_calls', prompt_eval_count=8, eval_count=12, load_duration=1000000)
                return

            if prompt.startswith('{"data":{"ok":true,"entities":[{"entity_id":"light.hue_go"'):
                self.start_stream('application/x-ndjson')
                self.ndjson("I'll turn on the Hue Go light now.")
                self.ndjson('', done=True, done_reason='stop', prompt_eval_count=8, eval_count=10, load_duration=1000000)
                return

            if prompt.startswith('{"data":{"ok":true,"status":"completed"'):
                self.start_stream('application/x-ndjson')
                self.ndjson('Done, the Hue Go light is turned on.')
                self.ndjson('', done=True, done_reason='stop', prompt_eval_count=8, eval_count=9, load_duration=1000000)
                return

            if prompt.startswith('Do not narrate, plan, or confirm an unexecuted device action in text.'):
                tool_names = [t['function']['name'] for t in body.get('tools', [])]
                assert tool_names == ['control'], tool_names
                self.reply({
                    'model': 'fake:latest',
                    'message': {
                        'role': 'assistant',
                        'content': '',
                        'tool_calls': [{'function': {'name': 'control', 'arguments': {'entity_id': 'light.hue_go', 'action': 'turn_on'}}}],
                    },
                    'done': True,
                    'done_reason': 'tool_calls',
                })
                return

            if prompt.startswith('Do not announce searching in text.'):
                tool_names = [t['function']['name'] for t in body.get('tools', [])]
                assert 'find_entities' in tool_names and 'turn_on' not in tool_names and 'control' not in tool_names, tool_names
                self.reply({
                    'model': 'fake:latest',
                    'message': {
                        'role': 'assistant',
                        'content': '',
                        'tool_calls': [{'function': {'name': 'find_entities', 'arguments': {'query': 'Hue Go'}}}],
                    },
                    'done': True,
                    'done_reason': 'tool_calls',
                })
                return

            if prompt in ('voice-local-early-tools', 'voice-private-early-tools'):
                assert body.get('stream') is True, body
                self.start_stream('application/x-ndjson')
                self.ndjson('Checking the kitchen light. ')
                if b:
                    b.first_sent.set()
                    assert b.release.wait(10), f'{prompt} release timed out'
                self.ndjson('', tool_calls=[{'function': {'name': 'turn_on', 'arguments': {'entity_id': 'light.kitchen'}}}])
                self.ndjson('', done=True, done_reason='tool_calls', prompt_eval_count=8, eval_count=6, load_duration=1000000)
                return

            if prompt == 'voice-reasoning-then-cloud':
                self.start_stream('application/x-ndjson')
                self.ndjson('', thinking='thinking hard about this')
                if b:
                    b.first_sent.set()
                    b.release.wait(10)
                self.ndjson('too late', done=True)
                return

            if prompt == 'voice-post-commit-invalid-tool':
                self.start_stream('application/x-ndjson')
                self.ndjson('Sure, doing that now. ')
                if b:
                    b.first_sent.set()
                    assert b.release.wait(10)
                # Missing required 'entity_id' -> must fail tool/schema validation post-commit
                self.ndjson('', tool_calls=[{'function': {'name': 'turn_on', 'arguments': {'brightness': 50}}}])
                self.ndjson('', done=True, done_reason='tool_calls')
                return

            if prompt == 'voice-structured':
                self.start_stream('application/x-ndjson')
                self.ndjson('{"ok":')
                if b:
                    b.first_sent.set()
                    assert b.release.wait(10)
                self.ndjson('true}', done=True)
                return

            if prompt == 'legacy-instant-tools':
                self.start_stream('application/x-ndjson')
                self.ndjson('Instant text ')
                if b:
                    b.first_sent.set()
                    assert b.release.wait(10)
                self.ndjson('', tool_calls=[{'function': {'name': 'turn_on', 'arguments': {'entity_id': 'light.kitchen'}}}])
                self.ndjson('', done=True, done_reason='tool_calls')
                return

            if prompt == 'voice-zero-floor':
                if b:
                    b.release.wait(10)
                self.reply({'done': True, 'message': {'role': 'assistant', 'content': 'late local'}})
                return

            if prompt in ('voice-structured', 'legacy-instant-tools'):
                if b:
                    b.release.wait(10)

            if prompt.startswith('voice-adapt-sample-'):
                time.sleep(0.35)
                self.start_stream('application/x-ndjson')
                self.ndjson('Adapted local answer', done=True, load_duration=1000000, prompt_eval_count=5, eval_count=4)
                return

            if prompt == 'voice-adapt-verify':
                time.sleep(0.35)
                self.start_stream('application/x-ndjson')
                self.ndjson('Adapted winner ', done=False, load_duration=1000000)
                self.ndjson('without cloud', done=True, load_duration=1000000, prompt_eval_count=5, eval_count=4)
                return

            self.reply({'done': True, 'message': {'role': 'assistant', 'content': 'local default'}, 'prompt_eval_count': 5, 'eval_count': 3})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


class Cloud(Handler):
    def do_POST(self):
        body = self.body()
        with LOCK:
            CLOUD_CALLS.append(body)
        prompt = body['messages'][-1]['content']
        b = BARRIERS.get(prompt)
        try:
            if prompt in ('voice-reasoning-then-cloud', 'voice-cold-cloud-tools'):
                assert body.get('stream') is True and body.get('stream_options', {}).get('include_usage') is True, body
                self.start_stream('text/event-stream')
                self.sse({'id': 'c1', 'model': 'mock-cloud', 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Turning on '}, 'finish_reason': None}]})
                if b:
                    b.first_sent.set()
                    assert b.release.wait(10)
                # Fragmented tool arguments across multiple SSE chunks
                self.sse({'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'call_1', 'type': 'function', 'function': {'name': 'turn_on', 'arguments': '{"entity_id":'}}]}, 'finish_reason': None}]})
                self.sse({'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '"light.kitchen"}'}}]}, 'finish_reason': None}]})
                self.sse({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]})
                self.sse({'choices': [], 'usage': {'prompt_tokens': 11, 'completion_tokens': 7}})
                self.emit(b'data: [DONE]\n\n')
                return

            if prompt == 'voice-nonstream-provider':
                assert body.get('stream') is False, body
                self.reply({
                    'id': 'ns1', 'model': 'mock-cloud',
                    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Nonstream text', 'tool_calls': [{'id': 'call_ns', 'type': 'function', 'function': {'name': 'turn_on', 'arguments': '{"entity_id":"light.hall"}'}}]}, 'finish_reason': 'tool_calls'}],
                    'usage': {'prompt_tokens': 9, 'completion_tokens': 5}
                })
                return

            if prompt in ('voice-structured', 'legacy-instant-tools'):
                if b:
                    b.release.wait(10)

            if prompt.startswith('voice-adapt-sample-'):
                time.sleep(0.9)

            self.start_stream('text/event-stream')
            self.sse({'id': 'c2', 'model': 'mock-cloud', 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'cloud answer'}, 'finish_reason': None}]})
            self.sse({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})
            self.sse({'choices': [], 'usage': {'prompt_tokens': 4, 'completion_tokens': 2}})
            self.emit(b'data: [DONE]\n\n')
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    servers = [http.server.ThreadingHTTPServer(('127.0.0.1', 0), cls) for cls in (Local, Cloud)]
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'

    token = 'voice-streaming-management-token-32chars'
    admin = {'Authorization': 'Bearer ' + token}
    tools = [{'type': 'function', 'function': {'name': 'turn_on', 'parameters': {
        'type': 'object', 'required': ['entity_id'], 'additionalProperties': False,
        'properties': {'entity_id': {'type': 'string'}, 'brightness': {'type': 'integer'}}
    }}}]

    def req(path, body=None, headers=None, method=None):
        return urllib.request.Request(
            url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={'Content-Type': 'application/json', **(headers or {})},
            method=method)

    def call(path, body=None, headers=None, method=None):
        try:
            with urllib.request.urlopen(req(path, body, headers, method), timeout=15) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else None), r.headers
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, (json.loads(raw) if raw else None), e.headers

    def idle():
        q = call('/gateway/queue')[1]
        return not q['active'] and not q['cloudActive']

    def row(rid):
        def fetch():
            return call('/gateway/manage/history?limit=100', headers=admin)[1]['requests']
        until(lambda: any(r['id'] == rid for r in fetch()))
        return next(r for r in fetch() if r['id'] == rid)

    def update_settings(**updates):
        def apply():
            doc = call('/gateway/manage/settings', headers=admin)[1]
            s = doc['settings']
            for k, v in updates.items():
                if k == 'voice_private_wait':
                    s['profiles']['voice-private']['localWaitSeconds'] = v
                elif k == 'supports_streaming':
                    s['providers'][0]['models'][0]['supportsStreaming'] = v
                else:
                    s[k] = v
            code, body, _ = call('/gateway/manage/settings', {'revision': doc['revision'], 'settings': s}, admin, 'PUT')
            if code == 409:
                return False
            assert code == 200, (code, body)
            return True
        until(apply)

    with tempfile.TemporaryDirectory() as temp:
        env = dict(
            os.environ,
            ASPNETCORE_ENVIRONMENT='Production',
            Urls=url,
            Gateway__Upstream=f'http://127.0.0.1:{servers[0].server_port}/',
            Gateway__Mac='02:00:00:00:00:01',
            Gateway__Broadcast='127.0.0.1',
            Gateway__CacheDirectory=str(pathlib.Path(temp) / 'cache'),
            Gateway__WakeEnabled='false',
            Management__Token=token,
            Management__StateFile=str(pathlib.Path(temp) / 'settings.json'),
            Routing__LocalModel='fake:latest',
            Routing__CloudEnabled='true',
            Routing__CloudModel='mock-cloud',
            Routing__CloudApiKey='mock-only',
            Routing__CloudEndpoint=f'http://127.0.0.1:{servers[1].server_port}/v1/chat/completions')
        with open(pathlib.Path(temp) / 'gateway.log', 'w+') as log:
            proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                until(lambda: call('/health')[0] == 200)
                READY.set()
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())

                # 1. Alias discovery via /gateway/profiles, /api/tags, /api/show
                profiles = {p['model']: p for p in call('/gateway/profiles')[1]}
                assert 'gateway-voice:latest' in profiles and 'gateway-voice-private:latest' in profiles, profiles
                assert profiles['gateway-voice:latest']['profile'] == 'voice' and profiles['gateway-voice:latest']['priority'] == 'instant' and profiles['gateway-voice:latest']['allowCloud'] is True
                assert profiles['gateway-voice-private:latest']['profile'] == 'voice-private' and profiles['gateway-voice-private:latest']['priority'] == 'instant' and profiles['gateway-voice-private:latest']['allowCloud'] is False
                tags = {m['name'] for m in call('/api/tags')[1]['models']}
                assert {'gateway-voice:latest', 'gateway-voice-private:latest'} <= tags, tags
                for alias in ('gateway-voice:latest', 'gateway-voice-private:latest'):
                    code, show, _ = call('/api/show', {'model': alias})
                    assert code == 200 and show['model'] == alias and 'tools' in show['capabilities'], (alias, show)

                # 1b. Default voice delivery mode is 'adaptive': suppresses pre-tool narration and
                #     runs a bounded single read-only nudge on pure-text search promises (stripping write tools).
                assert call('/gateway/manage/settings', headers=admin)[1]['settings']['voiceDeliveryMode'] == 'adaptive'
                mixed_tools = [
                    {
                        'type': 'function',
                        'function': {
                            'name': 'find_entities',
                            'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}}},
                        },
                    },
                    *tools,
                ]
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-adaptive-suppress-narration'}], 'stream': True, 'tools': mixed_tools}), timeout=10) as res:
                    frames = [json.loads(line) for line in res if line.strip()]
                    rid_sup = res.headers['X-Gateway-Request-Id']
                assert all(f['message'].get('content', '') == '' for f in frames), frames
                assert any(f['message'].get('tool_calls', [{}])[0].get('function', {}).get('name') == 'find_entities' for f in frames if f['message'].get('tool_calls')), frames
                until(idle)
                rs = row(rid_sup)
                assert rs['deliveryMode'] == 'adaptive' and rs.get('preambleSuppressed') is True, rs

                conv_adapt = 'conv-adaptive-affinity-nudge'
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-adaptive-readonly-nudge'}], 'stream': True, 'tools': mixed_tools}, {'X-Gateway-Conversation-Id': conv_adapt}), timeout=10) as res:
                    frames = [json.loads(line) for line in res if line.strip()]
                    rid_nudge = res.headers['X-Gateway-Request-Id']
                assert any(f['message'].get('tool_calls', [{}])[0].get('function', {}).get('name') == 'find_entities' for f in frames if f['message'].get('tool_calls')), frames
                until(idle)
                rn = row(rid_nudge)
                assert rn.get('unexecutedPromiseDetected') is True and rn.get('readOnlyNudgeAttempted') is True and rn.get('readOnlyNudgeRecovered') is True, rn

                # Direct local Forward path (voice-private, no handover wrapper):
                # >140-char future/formal German narration stays held through done:true and triggers read-only nudge.
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice-private:latest', 'messages': [{'role': 'user', 'content': 'voice-adaptive-affinity-long-nudge'}], 'stream': True, 'tools': mixed_tools}), timeout=10) as res:
                    frames_aff = [json.loads(line) for line in res if line.strip()]
                    rid_aff = res.headers['X-Gateway-Request-Id']
                assert all(f['message'].get('content', '') == '' for f in frames_aff), frames_aff
                assert any(f['message'].get('tool_calls', [{}])[0].get('function', {}).get('name') == 'find_entities' for f in frames_aff if f['message'].get('tool_calls')), frames_aff
                until(idle)
                ra = row(rid_aff)
                assert ra['route'] == 'local' and ra.get('unexecutedPromiseDetected') is True and ra.get('readOnlyNudgeAttempted') is True and ra.get('readOnlyNudgeRecovered') is True and ra.get('preambleSuppressed') is True, ra

                # 1c. KV-cache prefix stabilization: per-second HA system timestamps are relocated onto the
                #     latest user message so consecutive conversations share byte-identical system prompts.
                with LOCK:
                    kv_start_idx = len(LOCAL_CALLS)
                for ts, utt in (('17:58:54', 'turn on kitchen light kv1'), ('17:59:12', 'check office window kv2')):
                    msgs_kv = [
                        {'role': 'system', 'content': f"Current time is {ts}. Today's date is 2026-12-18.\nStatic HA instructions."},
                        {'role': 'user', 'content': utt},
                    ]
                    with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice-private:latest', 'messages': msgs_kv, 'stream': True, 'tools': mixed_tools}), timeout=10) as res:
                        reply_kv = ''.join(json.loads(line)['message']['content'] for line in res if line.strip())
                    until(idle)
                with LOCK:
                    kv_calls = LOCAL_CALLS[kv_start_idx:]
                assert len(kv_calls) == 2, kv_calls
                assert kv_calls[0]['messages'][0]['content'] == 'Static HA instructions.', kv_calls[0]
                assert kv_calls[1]['messages'][0]['content'] == 'Static HA instructions.', kv_calls[1]
                assert kv_calls[0]['messages'][1]['content'] == "[Current time is 17:58:54. Today's date is 2026-12-18.]\nturn on kitchen light kv1", kv_calls[0]
                assert kv_calls[1]['messages'][1]['content'] == "[Current time is 17:59:12. Today's date is 2026-12-18.]\ncheck office window kv2", kv_calls[1]

                # The agent resends the original chat log. A spoken follow-up with
                # the same HA clock must not rewrite earlier messages or tools.
                msgs_kv.extend([{'role': 'assistant', 'content': reply_kv},
                                {'role': 'user', 'content': 'and the kitchen window kv3'}])
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice-private:latest', 'messages': msgs_kv, 'stream': True, 'tools': mixed_tools}), timeout=10) as res:
                    res.read()
                until(idle)
                with LOCK:
                    follow = LOCAL_CALLS[kv_start_idx + 2:]
                assert len(follow) == 1, follow
                assert follow[0]['messages'][:2] == kv_calls[1]['messages'], follow
                assert follow[0]['messages'][2:] == msgs_kv[2:], follow
                assert follow[0]['tools'] == kv_calls[1]['tools'] == mixed_tools, follow

                # Switch explicitly to early_text_with_tools for legacy early-streaming scenarios below.
                update_settings(voiceDeliveryMode='early_text_with_tools')
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())

                # 2. First-turn with tools and no affinity: warm local head-start skips cloud
                #    and streams visible text while tool batch + terminal are blocked.
                b = reset_barrier('voice-local-early-tools')
                cloud_before = len(CLOUD_CALLS)
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-local-early-tools'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    first = json.loads(res.readline())
                    assert b.first_sent.is_set() and not b.release.is_set(), 'First text did not stream while second chunk was blocked'
                    assert first['done'] is False and first['message']['content'] == 'Checking the kitchen light. '
                    assert 'tool_calls' not in first['message']
                    b.release.set()
                    rest = [json.loads(line) for line in res if line.strip()]
                    assert len(rest) == 2 and rest[0]['message']['tool_calls'][0]['function']['name'] == 'turn_on'
                    assert rest[1]['done'] is True and rest[1]['done_reason'] == 'tool_calls'
                    rid = res.headers['X-Gateway-Request-Id']
                assert len(CLOUD_CALLS) == cloud_before, 'Cloud was dispatched despite local winning before head-start expiry'
                until(idle)
                r = row(rid)
                assert r['deliveryMode'] == 'early_text_with_tools' and r['commitRoute'] == 'local' and r['commitReason'] == 'local_early_text', r
                assert r['cloudDispatchCount'] == 0 and r['terminalStatus'] == 'completed', r
                assert r['firstVisibleUpstreamTextSeconds'] is not None and r['firstDownstreamTextSeconds'] is not None and r['firstUsableToolOfferSeconds'] is not None, r
                assert r['bufferedDelaySeconds'] < 0.5, r

                # 3. Reasoning-only progress does NOT extend 750ms voice deadline; cloud wins race,
                #    streams early text while fragmented SSE tool calls are held until validation.
                lb = reset_barrier('voice-reasoning-then-cloud')
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-reasoning-then-cloud'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'cloud'
                    first = json.loads(res.readline())
                    assert first['done'] is False and first['message']['content'] == 'Turning on '
                    assert not lb.release.is_set()
                    lb.release.set()
                    rest = [json.loads(line) for line in res if line.strip()]
                    assert rest[-1]['done'] is True and rest[-1]['eval_count'] == 7
                    assert rest[-1]['message']['content'] == ''
                    assert rest[-1]['message']['tool_calls'][0]['function']['arguments'] == {'entity_id': 'light.kitchen'}
                    rid = res.headers['X-Gateway-Request-Id']
                until(idle)
                r = row(rid)
                assert r['commitRoute'] == 'cloud' and r['cloudDispatchCount'] == 1 and r['terminalStatus'] == 'completed' and r['outputTokens'] == 7, r

                # 4. Cold direct cloud fallback (local not ready) streams early text + validated tools.
                READY.clear()
                until(lambda: not call('/gateway/queue')[1]['localModelReady'])
                cb = reset_barrier('voice-cold-cloud-tools')
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-cold-cloud-tools'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'cloud'
                    first = json.loads(res.readline())
                    assert cb.first_sent.is_set() and not cb.release.is_set()
                    assert first['message']['content'] == 'Turning on ' and not first['done']
                    cb.release.set()
                    rest = [json.loads(line) for line in res if line.strip()]
                    assert rest[-1]['done'] is True and rest[-1]['message']['tool_calls'][0]['function']['name'] == 'turn_on'
                    rid = res.headers['X-Gateway-Request-Id']
                until(idle)
                r = row(rid)
                assert r['commitRoute'] == 'cloud' and r['arbitrationWaitSeconds'] == 0 and r['terminalStatus'] == 'completed', r

                # 5. gateway-voice-private:latest hard no-cloud invariant (warm + cold).
                update_settings(voice_private_wait=1)
                until(idle)
                cloud_before = len(CLOUD_CALLS)
                code, _, _ = call('/api/chat', {'model': 'gateway-voice-private:latest', 'messages': [{'role': 'user', 'content': 'cold-private'}], 'stream': False}, headers={'X-Gateway-Priority': 'background'})
                assert code == 503 and len(CLOUD_CALLS) == cloud_before, (code, len(CLOUD_CALLS))
                READY.set()
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())
                pb = reset_barrier('voice-private-early-tools')
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice-private:latest', 'messages': [{'role': 'user', 'content': 'voice-private-early-tools'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    first = json.loads(res.readline())
                    assert pb.first_sent.is_set() and not pb.release.is_set()
                    assert first['message']['content'] == 'Checking the kitchen light. '
                    pb.release.set()
                    rest = [json.loads(line) for line in res if line.strip()]
                    assert rest[-1]['done'] is True and rest[-2]['message']['tool_calls'][0]['function']['name'] == 'turn_on'
                    rid = res.headers['X-Gateway-Request-Id']
                assert len(CLOUD_CALLS) == cloud_before
                assert row(rid)['cloudDispatchCount'] == 0

                # 6. Post-commit invalid tool call terminates stream without switching provider.
                ib = reset_barrier('voice-post-commit-invalid-tool')
                cloud_before = len(CLOUD_CALLS)
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-post-commit-invalid-tool'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    first = json.loads(res.readline())
                    assert first['message']['content'] == 'Sure, doing that now. '
                    ib.release.set()
                    try:
                        tail = res.read()
                    except Exception:
                        tail = b''
                    assert b'"done":true' not in tail and b'turn_on' not in tail, tail
                    rid = res.headers['X-Gateway-Request-Id']
                until(idle)
                assert len(CLOUD_CALLS) == cloud_before, 'Switched to cloud after commit'
                r = row(rid)
                assert r['commitRoute'] == 'local' and r['terminalStatus'] == 'aborted' and r['postCommitFailureReason'] is not None, r

                # 7. Non-streaming cloud provider on voice alias delivers buffered and labels it.
                READY.clear()
                until(lambda: not call('/gateway/queue')[1]['localModelReady'])
                update_settings(supports_streaming=False)
                until(idle)
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-nonstream-provider'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'cloud'
                    lines = [json.loads(line) for line in res if line.strip()]
                    assert len(lines) == 1 and lines[0]['done'] is True and lines[0]['message']['tool_calls'][0]['function']['arguments'] == {'entity_id': 'light.hall'}
                    rid = res.headers['X-Gateway-Request-Id']
                assert row(rid)['deliveryMode'] == 'buffered_nonstream_provider'
                update_settings(supports_streaming=True)
                READY.set()
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())

                # 8. Structured output remains buffered; stream:false returns one JSON;
                #    legacy instant alias with tools remains buffered; floor 0 does immediate race.
                sb = reset_barrier('voice-structured')
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(lambda: urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-structured'}], 'stream': True, 'format': 'json'}), timeout=10).read())
                    assert sb.first_sent.wait(5)
                    time.sleep(0.15)
                    assert not fut.done(), 'Structured voice output streamed before completion'
                    sb.release.set()
                    raw = fut.result(timeout=10)
                    lines = [json.loads(line) for line in raw.splitlines() if line.strip()]
                    assert lines and lines[-1]['done'] is True and json.loads(''.join(x['message']['content'] for x in lines)) == {'ok': True}, lines
                until(idle)

                code, body, headers = call('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'stream false'}], 'stream': False, 'tools': tools})
                assert code == 200 and headers.get_content_type() == 'application/json' and body['done'] is True
                assert row(headers['X-Gateway-Request-Id'])['deliveryMode'] == 'legacy_complete'

                lib = reset_barrier('legacy-instant-tools')
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(lambda: urllib.request.urlopen(req('/api/chat', {'model': 'gateway-instant:latest', 'messages': [{'role': 'user', 'content': 'legacy-instant-tools'}], 'stream': True, 'tools': tools}), timeout=10).read())
                    assert lib.first_sent.wait(5)
                    time.sleep(0.15)
                    assert not fut.done(), 'Legacy instant alias streamed early with tools'
                    lib.release.set()
                    assert b'turn_on' in fut.result(timeout=10)
                until(idle)

                update_settings(voiceFirstContentMilliseconds=0, voiceAdaptiveFirstContentEnabled=True, voiceAdaptiveFirstContentMaxMilliseconds=2000)
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())
                zb = reset_barrier('voice-zero-floor')
                t0 = time.monotonic()
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-zero-floor'}], 'stream': True}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'cloud' and time.monotonic() - t0 < 0.6
                    zb.release.set()
                until(idle)

                # 9. Adaptive voice latency learning: floor 150ms, max 2000ms; 3 warm ~350ms samples
                #    adapt budget above 350ms so 4th turn stays local with 0 cloud dispatch.
                update_settings(voiceFirstContentMilliseconds=150, voiceAdaptiveFirstContentEnabled=True, voiceAdaptiveFirstContentMaxMilliseconds=2000)
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())
                for i in range(3):
                    with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': f'voice-adapt-sample-{i}'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                        assert res.headers['X-Gateway-Route'] == 'local'
                        _ = res.read()
                    until(idle)
                cloud_before = len(CLOUD_CALLS)
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-adapt-verify'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    rid = res.headers['X-Gateway-Request-Id']
                    _ = res.read()
                until(idle)
                assert len(CLOUD_CALLS) == cloud_before and row(rid)['cloudDispatchCount'] == 0, 'Adaptive voice budget failed to prevent cloud dispatch'

                # 10. Progress-aware voice continuation budget: on a local_affinity turn where local actively
                #     streams frames (~660ms) past the 300ms first-content cap, local_affinity scope keeps it
                #     local with 0 cloud dispatches; switching scope to 'off' falls back to cloud at 300ms.
                update_settings(
                    voiceFirstContentMilliseconds=300,
                    voiceAdaptiveFirstContentEnabled=False,
                    voiceAdaptiveFirstContentMaxMilliseconds=300,
                    voiceProgressExtensionScope='local_affinity',
                    voiceActiveProgressMaxMilliseconds=3000,
                )
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())
                # Turn 1 establishes local_affinity on this conversation.
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'turn on kitchen light kv1'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    _ = res.read()
                until(idle)
                # Turn 2 continues the conversation with active progress (~660ms > 300ms cap, < 3000ms ceiling).
                cloud_before = len(CLOUD_CALLS)
                cont_msgs = [
                    {'role': 'user', 'content': 'turn on kitchen light kv1'},
                    {'role': 'assistant', 'content': 'Alles klar.'},
                    {'role': 'user', 'content': 'voice-active-progress-tool'},
                ]
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': cont_msgs, 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    rid = res.headers['X-Gateway-Request-Id']
                    lines = [json.loads(line) for line in res if line.strip()]
                    assert any(l.get('message', {}).get('tool_calls') for l in lines), lines
                until(idle)
                assert len(CLOUD_CALLS) == cloud_before and row(rid)['cloudDispatchCount'] == 0, f'Active progress extension failed to keep local_affinity turn local: {row(rid)}'

                # With scope='off', the same ~660ms active local stream hits the 300ms hard deadline and falls back to cloud.
                update_settings(voiceProgressExtensionScope='off')
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'check office window kv2'}], 'stream': True, 'tools': tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    _ = res.read()
                until(idle)
                cont_msgs_off = [
                    {'role': 'user', 'content': 'check office window kv2'},
                    {'role': 'assistant', 'content': 'Alles klar.'},
                    {'role': 'user', 'content': 'schedule-bedroom-curtain-slow'},
                ]
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': cont_msgs_off, 'stream': True, 'tools': tools}), timeout=10) as res:
                    rid_off = res.headers['X-Gateway-Request-Id']
                    route_off = res.headers['X-Gateway-Route']
                    _ = res.read()
                until(idle)
                assert route_off == 'cloud', (route_off, row(rid_off))

                # 11. Safe post-discovery control nudge recovers narrated control actions after find_entities
                #     without leaking narrated prose, while never nudging after a control call already ran.
                v2_tools = [
                    {'type': 'function', 'function': {'name': 'find_entities', 'parameters': {'type': 'object'}}},
                    {'type': 'function', 'function': {'name': 'control', 'parameters': {'type': 'object'}}},
                ]
                update_settings(
                    voiceRoutingMode='local_when_ready',
                    voiceDeliveryMode='adaptive',
                    voiceFirstContentMilliseconds=300,
                    voiceAdaptiveFirstContentEnabled=False,
                    voiceAdaptiveFirstContentMaxMilliseconds=300,
                    voiceProgressExtensionScope='off',
                )
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())
                cloud_before = len(CLOUD_CALLS)
                post_disc_msgs = [
                    {'role': 'user', 'content': 'Turn on the Hue Go'},
                    {'role': 'assistant', 'content': '', 'tool_calls': [{'function': {'name': 'find_entities', 'arguments': {'query': 'Hue Go'}}}]},
                    {'role': 'tool', 'tool_name': 'find_entities', 'content': '{"data":{"ok":true,"entities":[{"entity_id":"light.hue_go","name":"Hue Go"}]},"error":false}'},
                ]
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': post_disc_msgs, 'stream': True, 'tools': v2_tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    rid_ctrl = res.headers['X-Gateway-Request-Id']
                    lines = [json.loads(line) for line in res if line.strip()]
                    assert len(lines) == 1 and lines[0]['done'] is True, lines
                    assert lines[0]['message'].get('content', '') == '', lines
                    assert lines[0]['message']['tool_calls'][0]['function']['name'] == 'control', lines
                until(idle)
                r_ctrl = row(rid_ctrl)
                assert len(CLOUD_CALLS) == cloud_before and r_ctrl['cloudDispatchCount'] == 0, r_ctrl
                assert r_ctrl['unexecutedPromiseDetected'] is True and r_ctrl['readOnlyNudgeAttempted'] is True and r_ctrl['readOnlyNudgeRecovered'] is True, r_ctrl

                # After control has actually executed in this turn, confirmation text must NOT be nudged.
                post_ctrl_msgs = post_disc_msgs + [
                    {'role': 'assistant', 'content': '', 'tool_calls': [{'function': {'name': 'control', 'arguments': {'entity_id': 'light.hue_go', 'action': 'turn_on'}}}]},
                    {'role': 'tool', 'tool_name': 'control', 'content': '{"data":{"ok":true,"status":"completed"},"error":false}'},
                ]
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': post_ctrl_msgs, 'stream': True, 'tools': v2_tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    rid_done = res.headers['X-Gateway-Request-Id']
                    lines = [json.loads(line) for line in res if line.strip()]
                    text_out = ''.join(l.get('message', {}).get('content', '') for l in lines)
                    assert 'Hue Go' in text_out and not any(l.get('message', {}).get('tool_calls') for l in lines), lines
                until(idle)
                r_done = row(rid_done)
                assert not r_done.get('readOnlyNudgeAttempted') and not r_done.get('readOnlyNudgeRecovered'), r_done

                # 12. local_when_ready voice routing mode:
                #     (a) Warm local model exceeding 300ms first-content cap stays 100% local with 0 cloud calls;
                #     (b) Warm local error (HTTP 500) fails over cleanly to cloud;
                #     (c) Cold/unready local model goes immediately to cloud.
                cloud_before = len(CLOUD_CALLS)
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-local-when-ready-slow'}], 'stream': True, 'tools': v2_tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'local'
                    rid_lwr = res.headers['X-Gateway-Request-Id']
                    lines = [json.loads(line) for line in res if line.strip()]
                    assert any(l.get('message', {}).get('tool_calls') for l in lines), lines
                until(idle)
                r_lwr = row(rid_lwr)
                assert len(CLOUD_CALLS) == cloud_before and r_lwr['cloudDispatchCount'] == 0 and r_lwr['reason'] == 'local_when_ready', r_lwr

                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-local-error-failover'}], 'stream': True, 'tools': v2_tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'cloud'
                    rid_err = res.headers['X-Gateway-Request-Id']
                    _ = res.read()
                until(idle)
                r_err = row(rid_err)
                assert r_err['commitRoute'] == 'cloud' and r_err['reason'] == 'local_error', r_err

                READY.clear()
                until(lambda: not call('/gateway/queue')[1]['localModelReady'] and idle())
                with urllib.request.urlopen(req('/api/chat', {'model': 'gateway-voice:latest', 'messages': [{'role': 'user', 'content': 'voice-cold-when-ready'}], 'stream': True, 'tools': v2_tools}), timeout=10) as res:
                    assert res.headers['X-Gateway-Route'] == 'cloud'
                    rid_cold = res.headers['X-Gateway-Request-Id']
                    _ = res.read()
                until(idle)
                r_cold = row(rid_cold)
                assert r_cold['commitRoute'] == 'cloud' and r_cold['arbitrationWaitSeconds'] == 0, r_cold
                READY.set()
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and idle())

                print('Voice streaming, tool holding, SSE bridge, hard privacy, post-commit abort, adaptive budget, control nudge and local_when_ready regression passed.')
            except BaseException:
                log.seek(0)
                print(log.read(), file=sys.stderr)
                raise
            finally:
                for b in BARRIERS.values():
                    b.release.set()
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                for s in servers:
                    s.shutdown()
                    s.server_close()


if __name__ == '__main__':
    main()
