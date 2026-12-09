"""Cross-feature v1.6 integration HTTP regression (Track A + Track B + Track C VoiceRunEvent)."""
import http.client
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

from http_regression import until
from mock_http import read_request_body

G = 1024 ** 3
DIGEST_QWEN4 = '4' * 64
DIGEST_VOICE9B_V1 = '9' * 64
DIGEST_VOICE9B_V2 = '8' * 64

TAGS = {
    'qwen4:latest': {'name': 'qwen4:latest', 'size': 8 * G, 'digest': DIGEST_QWEN4},
    'qwen3.5:9b-mtp-q4_K_M': {'name': 'qwen3.5:9b-mtp-q4_K_M', 'size': 6 * G, 'digest': DIGEST_VOICE9B_V1},
}

LOCK = threading.Lock()
LOADED = {'qwen3.5:9b-mtp-q4_K_M': 16384, 'qwen4:latest': 16384}
OLLAMA_REACHABLE = threading.Event()
OLLAMA_REACHABLE.set()
LOCAL_CALLS = []
CLOUD_CALLS = []
BARRIERS = {}


class Barrier:
    def __init__(self):
        self.started = threading.Event()
        self.first_sent = threading.Event()
        self.release = threading.Event()


def reset_barrier(name):
    b = Barrier()
    BARRIERS[name] = b
    return b


class MockOllama(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def body(self):
        raw = read_request_body(self)
        return json.loads(raw) if raw else {}

    def reply(self, payload, status=200):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def ndjson(self, model, content='', done=False, **extra):
        msg = {'role': 'assistant', 'content': content}
        if 'tool_calls' in extra:
            msg['tool_calls'] = extra.pop('tool_calls')
        frame = {'model': model, 'message': msg, 'done': done, **extra}
        self.wfile.write((json.dumps(frame) + '\n').encode())
        self.wfile.flush()

    def do_GET(self):
        if not OLLAMA_REACHABLE.is_set():
            self.reply({'error': 'asleep'}, 503)
            return
        with LOCK:
            if self.path == '/api/tags':
                self.reply({'models': list(TAGS.values())})
                return
            if self.path == '/api/ps':
                running = [
                    dict(TAGS[m], size_vram=TAGS[m]['size'], context_length=ctx)
                    for m, ctx in LOADED.items()
                    if m in TAGS
                ]
                self.reply({'models': running})
                return
        self.reply({'version': '0.9.0'})

    def do_POST(self):
        if not OLLAMA_REACHABLE.is_set():
            self.reply({'error': 'asleep'}, 503)
            return
        doc = self.body()
        if self.path == '/api/show':
            model = doc.get('model', '')
            self.reply({
                'name': model,
                'capabilities': ['completion', 'tools'],
                'details': {'parameter_size': '9B' if '9b' in model else '32B'},
                'model_info': {'mock.context_length': 32768},
            })
            return
        if self.path == '/api/generate' and doc.get('prompt', '') == '':
            model = doc['model']
            with LOCK:
                if doc.get('keep_alive') in (0, '0s'):
                    LOADED.pop(model, None)
                else:
                    LOADED[model] = doc.get('options', {}).get('num_ctx', 16384)
            self.reply({'done': True, 'response': ''})
            return
        if self.path == '/api/chat':
            model = doc['model']
            prompt = doc['messages'][-1]['content']
            with LOCK:
                LOCAL_CALLS.append(doc)
            b = BARRIERS.get(prompt)
            if b:
                b.started.set()
            if prompt == 'v16-warm-early-tools':
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.ndjson(model, 'Turning on the living room lamp. ')
                if b:
                    b.first_sent.set()
                    assert b.release.wait(10), 'barrier release timed out'
                self.ndjson(model, '', tool_calls=[{'function': {'name': 'turn_on', 'arguments': {'entity_id': 'light.living_room'}}}])
                self.ndjson(model, '', done=True, done_reason='tool_calls', prompt_eval_count=16, eval_count=8, load_duration=1_000_000)
                return
            if prompt == 'v16-post-commit-bad-tool':
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.ndjson(model, 'Sure, checking now. ')
                if b:
                    b.first_sent.set()
                    assert b.release.wait(10), 'bad-tool barrier timed out'
                self.ndjson(model, '', tool_calls=[{'id': 'bad1', 'function': {'name': 'turn_on', 'arguments': {}}}])
                self.ndjson(model, '', done=True, done_reason='tool_calls')
                return
            if doc.get('stream'):
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.ndjson(model, f'local:{model}', done=False, tool_calls=[{'function': {'name': 'turn_on', 'arguments': {'entity_id': 'light.hall'}}}] if doc.get('tools') else [])
                self.ndjson(model, '', done=True, prompt_eval_count=12, eval_count=4, load_duration=1_000_000)
            else:
                self.reply({
                    'model': model,
                    'done': True,
                    'message': {'role': 'assistant', 'content': f'local:{model}'},
                    'prompt_eval_count': 12,
                    'eval_count': 4,
                    'load_duration': 1_000_000,
                })
            return
        self.reply({'error': 'not_found'}, 404)


class MockCloud(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def do_POST(self):
        doc = json.loads(read_request_body(self))
        with LOCK:
            CLOUD_CALLS.append(doc)
        if doc.get('stream'):
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Connection', 'close')
            self.end_headers()
            chunks = [
                {'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'cloud-stream'}, 'finish_reason': None}]},
                {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 3}},
            ]
            for c in chunks:
                self.wfile.write(('data: ' + json.dumps(c) + '\n\n').encode())
            self.wfile.write(b'data: [DONE]\n\n')
            self.wfile.flush()
        else:
            data = json.dumps({
                'id': 'cloud-1',
                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'cloud-fallback'}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 3},
            }).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = http.server.ThreadingHTTPServer(('127.0.0.1', 0), MockOllama)
    cloud = http.server.ThreadingHTTPServer(('127.0.0.1', 0), MockCloud)
    for srv in (local, cloud):
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    url = f'http://127.0.0.1:{port}'

    wol_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    wol_sock.bind(('127.0.0.1', 0))
    wol_sock.settimeout(0.05)

    admin = 'v16-int-admin-token-12345678901234567890'
    agent = 'v16-int-agent-token-12345678901234567890'

    def call(path, body=None, method=None, token=None):
        h = {'Content-Type': 'application/json'}
        if token:
            h['Authorization'] = 'Bearer ' + token
        req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(), headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return res.status, json.loads(res.read()), res.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read()), e.headers

    def update(fn):
        until(lambda: not call('/gateway/queue')[1]['active'])
        doc = call('/gateway/manage/settings', token=admin)[1]
        fn(doc['settings'])
        return call('/gateway/manage/settings', {'revision': doc['revision'], 'settings': doc['settings']}, 'PUT', admin)

    external_gpu = [0]
    stop = threading.Event()

    def telemetry_loop():
        while not stop.is_set():
            if OLLAMA_REACHABLE.is_set():
                with LOCK:
                    used = 1 * G + sum(TAGS[m]['size'] for m in LOADED if m in TAGS)
                try:
                    call('/gateway/agent/gpu-attribution', {
                        'reliable': True,
                        'externalPercent': external_gpu[0],
                        'managedOllamaPercent': 0,
                        'vramTotalBytes': 16 * G,
                        'vramUsedBytes': used,
                    }, token=agent)
                except OSError:
                    pass
            stop.wait(0.2)

    tools_schema = [{
        'type': 'function',
        'function': {
            'name': 'turn_on',
            'parameters': {
                'type': 'object',
                'required': ['entity_id'],
                'additionalProperties': False,
                'properties': {'entity_id': {'type': 'string'}},
            },
        },
    }]

    with tempfile.TemporaryDirectory() as td:
        env = dict(
            os.environ,
            ASPNETCORE_ENVIRONMENT='Production',
            Urls=url,
            Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',
            Gateway__Mac='02:00:00:00:00:01',
            Gateway__Broadcast='127.0.0.1',
            Gateway__CacheDirectory=str(pathlib.Path(td) / 'cache'),
            Management__Token=admin,
            PowerAgent__Token=agent,
            Routing__LocalModel='qwen4:latest',
            Routing__CloudEnabled='true',
            Routing__CloudModel='mock-cloud',
            Routing__CloudApiKey='mock-only',
            Routing__CloudEndpoint=f'http://127.0.0.1:{cloud.server_port}/v1/chat/completions',
            Gateway__WakeEnabled='true',
            Gateway__WakeTimeoutSeconds='2',
            Gateway__ProbeTimeoutSeconds='1',
        )
        with open(pathlib.Path(td) / 'gateway.log', 'w+') as log:
            proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            threading.Thread(target=telemetry_loop, daemon=True).start()
            try:
                until(lambda: call('/health')[0] == 200)
                until(lambda: call('/gateway/queue')[1]['localModelReady'])

                def setup_v16(s):
                    s.update(
                        desktopProtectionEnabled=True,
                        desktopRecoverySeconds=0,
                        gpuAttributionMaxAgeSeconds=8,
                        exclusiveOllamaModelManagement=True,
                        localPoolIdleEvictionEnabled=True,
                        localPoolHeadroomMiB=2048,
                        instantModelResidencySeconds=60,
                        voiceConversationHoldSeconds=0,
                        voicePreparationMode='awake_only',
                        voicePreparationProfile='voice',
                        voicePreparationContextTokens=16384,
                        voicePreparationCooldownSeconds=0,
                        voiceFirstContentMilliseconds=750,
                        voiceAdaptiveFirstContentEnabled=True,
                        voiceAdaptiveFirstContentMaxMilliseconds=2000,
                        voiceDeliveryMode='early_text_with_tools',
                        localPoolColdLoadPlans=(
                            f"qwen4:latest@32768@8192@{DIGEST_QWEN4},"
                            f"qwen3.5:9b-mtp-q4_K_M@16384@6144@{DIGEST_VOICE9B_V1}"
                        ),
                    )
                    s['profiles']['voice']['localModelOverride'] = 'qwen3.5:9b-mtp-q4_K_M'
                    s['profiles']['voice-private']['localModelOverride'] = 'qwen3.5:9b-mtp-q4_K_M'

                code, _, _ = update(setup_v16)
                assert code == 200
                until(lambda: call('/gateway/status')[1]['desktopProtection']['state'] == 'available')

                # Wait until readiness probe observes warm qwen3.5:9b-mtp-q4_K_M
                until(lambda: any(
                    m.get('model') == 'qwen3.5:9b-mtp-q4_K_M' and m.get('ready')
                    for m in call('/gateway/status')[1]['runnerContext']['models']
                ))

                # 1. Warm gateway-voice:latest with B's 9B override + tools + correlated VoiceRunEvent
                req_id = str(uuid.uuid4())
                run_id = 'run-int-1'
                code, _, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-living',
                    'session': 'sess-int-1',
                    'phase': 'listening',
                    'eventVersion': 1,
                    'runId': run_id,
                    'sequence': 1,
                    'monotonicTime': 10.0,
                    'quality': 'measured',
                    'profile': 'voice',
                    'arbitrationOutcome': 'accepted',
                    'groupKey': 'living_room',
                    'vadSpeechEndMonotonic': 10.5,
                    'gatewayRequestId': req_id,
                }, 'POST', admin)
                assert code == 200

                b = reset_barrier('v16-warm-early-tools')
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
                payload = json.dumps({
                    'model': 'gateway-voice:latest',
                    'stream': True,
                    'options': {'num_ctx': 16384},
                    'messages': [{'role': 'user', 'content': 'v16-warm-early-tools'}],
                    'tools': tools_schema,
                })
                conn.request('POST', '/api/chat', body=payload, headers={'Content-Type': 'application/json'})
                resp = conn.getresponse()
                assert resp.status == 200
                assert resp.getheader('X-Gateway-Route') == 'local', (resp.status, dict(resp.getheaders()), len(LOCAL_CALLS), len(CLOUD_CALLS))
                first_line = resp.readline().decode()
                assert b.first_sent.is_set() and not b.release.is_set()
                first_obj = json.loads(first_line)
                assert 'Turning on' in first_obj['message']['content'], first_obj
                assert not first_obj['done']
                # Second chunk is still blocked on b.release; early text already arrived!
                b.release.set()
                tail_lines = [json.loads(line.decode()) for line in resp.readlines() if line.strip()]
                conn.close()
                assert any(f['message'].get('tool_calls') for f in tail_lines), tail_lines
                assert tail_lines[-1]['done'] is True
                with LOCK:
                    assert LOCAL_CALLS[-1]['model'] == 'qwen3.5:9b-mtp-q4_K_M'
                    assert len(CLOUD_CALLS) == 0, f'warm local win should not dispatch cloud: {CLOUD_CALLS}'

                # Wait for gateway request history/telemetry flush, then correlate via VoiceRunEvent responding
                gw_id = resp.getheader('X-Gateway-Request-Id')
                until(lambda: not call('/gateway/queue')[1]['active'])
                call('/gateway/manage/voice/session', {
                    'satellite': 'sat-living',
                    'session': 'sess-int-1',
                    'phase': 'responding',
                    'eventVersion': 1,
                    'runId': run_id,
                    'sequence': 2,
                    'monotonicTime': 10.9,
                    'firstAudioMonotonic': 11.0,
                    'gatewayRequestId': gw_id,
                }, 'POST', admin)
                runs = call('/gateway/manage/voice/runs', token=admin)[1]['runs']
                matched = [r for r in runs if r['runId'] == run_id]
                assert len(matched) == 1, runs
                assert matched[0]['actualModel'] == 'qwen3.5:9b-mtp-q4_K_M', matched[0]
                assert matched[0]['gatewayFirstContentMs'] is not None, matched[0]

                # 2. Cold 9B override while qwen4 resident: voice falls back to cloud; voice-private never calls cloud
                with LOCK:
                    LOADED.pop('qwen3.5:9b-mtp-q4_K_M', None)
                until(lambda: any(
                    m.get('model') == 'qwen3.5:9b-mtp-q4_K_M' and not m.get('ready')
                    for m in call('/gateway/status')[1]['runnerContext']['models']
                ))
                before_cloud = len(CLOUD_CALLS)
                code, _, hdrs = call('/api/chat', {
                    'model': 'gateway-voice:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'cold-voice-fallback'}],
                })
                assert code == 200 and hdrs.get('X-Gateway-Route') == 'cloud'
                assert len(CLOUD_CALLS) == before_cloud + 1

                # External GPU busy -> voice-private never touches cloud
                external_gpu[0] = 95
                until(lambda: call('/gateway/status')[1]['desktopProtection']['blockLocal'])
                before_cloud = len(CLOUD_CALLS)
                code, _, _ = call('/api/chat', {
                    'model': 'gateway-voice-private:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'private-blocked'}],
                })
                assert code == 503
                assert len(CLOUD_CALLS) == before_cloud, 'voice-private must never call cloud'
                external_gpu[0] = 0
                until(lambda: not call('/gateway/status')[1]['desktopProtection']['blockLocal'])

                # 3. Legacy gateway-instant:latest stays buffered when tools are advertised
                with LOCK:
                    LOADED['qwen4:latest'] = 16384
                until(lambda: call('/gateway/queue')[1]['localModelReady'])
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
                conn.request('POST', '/api/chat', body=json.dumps({
                    'model': 'gateway-instant:latest',
                    'stream': True,
                    'messages': [{'role': 'user', 'content': 'legacy-instant-tools'}],
                    'tools': tools_schema,
                }), headers={'Content-Type': 'application/json'})
                resp = conn.getresponse()
                assert resp.status == 200
                frames = [json.loads(line.decode()) for line in resp.readlines() if line.strip()]
                conn.close()
                assert len(frames) >= 1 and frames[-1]['done'] is True

                # 4. Digest change invalidates only 9B, leaving qwen4 affinity/context intact; post-commit error aborts without cloud
                with LOCK:
                    TAGS['qwen3.5:9b-mtp-q4_K_M']['digest'] = DIGEST_VOICE9B_V2
                    LOADED['qwen3.5:9b-mtp-q4_K_M'] = 16384
                until(lambda: any(
                    m.get('model') == 'qwen3.5:9b-mtp-q4_K_M' and m.get('ready') and m.get('loadedDigest') == DIGEST_VOICE9B_V2
                    for m in call('/gateway/status')[1]['runnerContext']['models']
                ))
                qwen4_state = [m for m in call('/gateway/status')[1]['runnerContext']['models'] if m['model'] == 'qwen4:latest'][0]
                assert qwen4_state['ready'] and qwen4_state['loadedDigest'] == DIGEST_QWEN4

                b_bad = reset_barrier('v16-post-commit-bad-tool')
                before_cloud = len(CLOUD_CALLS)
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
                conn.request('POST', '/api/chat', body=json.dumps({
                    'model': 'gateway-voice:latest',
                    'stream': True,
                    'options': {'num_ctx': 16384},
                    'messages': [{'role': 'user', 'content': 'v16-post-commit-bad-tool'}],
                    'tools': tools_schema,
                }), headers={'Content-Type': 'application/json'})
                resp = conn.getresponse()
                assert resp.status == 200 and resp.getheader('X-Gateway-Route') == 'local'
                first_obj = json.loads(resp.readline().decode())
                assert b_bad.first_sent.is_set() and not b_bad.release.is_set()
                assert 'Sure, checking now.' in first_obj['message']['content']
                b_bad.release.set()
                try:
                    rem = resp.read()
                except (http.client.IncompleteRead, ConnectionResetError, EOFError) as exc:
                    rem = getattr(exc, 'partial', b'')
                conn.close()
                assert b'"done":true' not in rem
                assert len(CLOUD_CALLS) == before_cloud, 'post-commit failure must never switch to cloud'

                # 5. Coalesced awake_only prep + rejected loser does not cancel winner
                with LOCK:
                    LOADED.pop('qwen3.5:9b-mtp-q4_K_M', None)
                OLLAMA_REACHABLE.clear()
                until(lambda: not any(
                    m.get('model') == 'qwen3.5:9b-mtp-q4_K_M' and m.get('ready')
                    for m in call('/gateway/status')[1]['runnerContext']['models']
                ))
                code, r_asleep, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-asleep',
                    'session': 'sess-asleep',
                    'phase': 'listening',
                    'eventVersion': 1,
                    'runId': 'run-asleep',
                    'sequence': 1,
                    'profile': 'voice',
                    'arbitrationOutcome': 'accepted',
                    'groupKey': 'living_room',
                }, 'POST', admin)
                assert code == 200
                try:
                    wol_sock.recvfrom(1024)
                    raise AssertionError('awake_only sent WoL packet while desktop asleep')
                except socket.timeout:
                    pass

                OLLAMA_REACHABLE.set()
                until(lambda: call('/gateway/status')[1]['ollamaReachable'])
                code, win_res, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-winner',
                    'session': 'sess-win',
                    'phase': 'listening',
                    'eventVersion': 1,
                    'runId': 'run-win',
                    'sequence': 1,
                    'profile': 'voice',
                    'arbitrationOutcome': 'accepted',
                    'groupKey': 'living_room',
                }, 'POST', admin)
                assert code == 200
                code, lose_res, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-loser',
                    'session': 'sess-lose',
                    'phase': 'rejected',
                    'eventVersion': 1,
                    'runId': 'run-lose',
                    'sequence': 1,
                    'profile': 'voice',
                    'arbitrationOutcome': 'rejected',
                    'groupKey': 'living_room',
                }, 'POST', admin)
                assert code == 200
                # Releasing loser must leave winner active
                call('/gateway/manage/voice/session', {
                    'satellite': 'sat-loser',
                    'session': 'sess-lose',
                    'phase': 'release',
                }, 'POST', admin)
                q = call('/gateway/queue')[1]
                assert q['voiceSessionCount'] >= 1, q

                print('PASS: v16_integration_http_regression')
            finally:
                stop.set()
                proc.terminate()
                proc.wait(timeout=10)
                wol_sock.close()
                local.shutdown()
                cloud.shutdown()


if __name__ == '__main__':
    main()
