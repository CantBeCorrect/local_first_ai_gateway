"""v1.6.1 Track B HTTP regression: dedicated profile model overrides, safe voice eviction,
proactive preparation modes (off / awake_only / wake_and_prepare), hold=0 independence,
model-aware learned context & digest isolation, and VoiceRunEvent telemetry.
"""
from collections import deque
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
import uuid

from http_regression import until
from mock_http import read_request_body

G = 1024**3
DIGEST_QWEN4 = '4' * 64
DIGEST_VOICE9B_V1 = '9' * 64
DIGEST_VOICE9B_V2 = '8' * 64

TAGS = {
    'qwen4:latest': {'name': 'qwen4:latest', 'size': 10 * G, 'digest': DIGEST_QWEN4},
    'qwen3.5:9b-mtp-q4_K_M': {'name': 'qwen3.5:9b-mtp-q4_K_M', 'size': 6 * G, 'digest': DIGEST_VOICE9B_V1},
}

lock = threading.Lock()
loaded = {'qwen4:latest': 16384}
ollama_reachable = threading.Event()
ollama_reachable.set()
chat_calls = []
generate_calls = []
residency_changes = []
slow_chat_started = threading.Event()
allow_slow_chat = threading.Event()
wire_log = deque(maxlen=80)


class MockServer(http.server.ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True


class MockOllama(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        wire_log.append((type(self).__name__, self.command, self.path, status))
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def body(self):
        raw = read_request_body(self)
        return json.loads(raw) if raw else {}

    def do_GET(self):
        if not ollama_reachable.is_set():
            self.reply({'error': 'asleep'}, 503)
            return
        with lock:
            if self.path == '/api/tags':
                self.reply({'models': list(TAGS.values())})
                return
            if self.path == '/api/ps':
                running = [
                    dict(TAGS[m], size_vram=TAGS[m]['size'], context_length=ctx)
                    for m, ctx in loaded.items()
                    if m in TAGS
                ]
                self.reply({'models': running})
                return
        self.reply({'version': '0.9.0'})

    def do_POST(self):
        if not ollama_reachable.is_set():
            self.reply({'error': 'asleep'}, 503)
            return
        doc = self.body()
        if self.path == '/api/show':
            model = doc.get('model', '')
            self.reply({
                'name': model,
                'capabilities': ['completion', 'tools'],
                'details': {'parameter_size': '9B' if '9b' in model else '32B', 'quantization_level': 'Q4_K_M'},
                'model_info': {'mock.context_length': 32768},
            })
            return
        if self.path == '/api/generate':
            with lock:
                generate_calls.append(doc)
            if doc.get('prompt', '') == '':
                model = doc['model']
                with lock:
                    if doc.get('keep_alive') in (0, '0s'):
                        loaded.pop(model, None)
                        residency_changes.append(('unload', model))
                    else:
                        ctx = doc.get('options', {}).get('num_ctx', 16384)
                        loaded[model] = ctx
                        residency_changes.append(('load', model, ctx))
                self.reply({'done': True, 'response': ''})
                return
            self.reply({'done': True, 'model': doc['model'], 'response': f"gen:{doc['model']}", 'eval_count': 4})
            return
        if self.path == '/api/chat':
            model = doc['model']
            msg = doc['messages'][-1]['content']
            with lock:
                chat_calls.append(doc)
            if msg == 'hold-inference':
                slow_chat_started.set()
                allow_slow_chat.wait(10)
            reply = {
                'model': model,
                'done': True,
                'done_reason': 'stop',
                'message': {'role': 'assistant', 'content': f'model={model}'},
                'prompt_eval_count': 20,
                'prompt_eval_cached_count': 10,
                'eval_count': 5,
                'load_duration': 50_000_000,
                'prompt_eval_duration': 20_000_000,
                'eval_duration': 40_000_000,
            }
            if doc.get('stream'):
                data = (
                    json.dumps(dict(reply, done=False)) + '\n' +
                    json.dumps(dict(reply, message={'role': 'assistant', 'content': ''})) + '\n'
                ).encode()
                wire_log.append((type(self).__name__, self.command, self.path, 200, 'stream'))
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.close_connection = True
            else:
                self.reply(reply)
            return
        self.reply({'error': 'unknown'}, 404)


class MockCloud(MockOllama):
    def do_POST(self):
        doc = self.body()
        time.sleep(0.4)
        self.reply({
            'id': 'cloud-1',
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'cloud-fallback'}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 3},
        })


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = MockServer(('127.0.0.1', 0), MockOllama)
    cloud = MockServer(('127.0.0.1', 0), MockCloud)
    for srv in (local, cloud):
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'

    # Bind a UDP socket to observe whether Wake-on-LAN magic packets are ever sent.
    wol_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    wol_sock.bind(('127.0.0.1', 0))
    wol_sock.settimeout(0.05)

    admin = 'v161-admin-token-12345678901234567890'
    agent = 'v161-agent-token-12345678901234567890'

    def call(path, body=None, method=None, token=None, headers=None):
        h = {'Content-Type': 'application/json'}
        if token:
            h['Authorization'] = 'Bearer ' + token
        if headers:
            h.update(headers)
        req = urllib.request.Request(
            url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers=h,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return res.status, json.loads(res.read()), res.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read()), e.headers

    def update(fn):
        until(lambda: not call('/gateway/queue')[1]['active'])
        doc = call('/gateway/manage/settings', token=admin)[1]
        fn(doc['settings'])
        code, body, _ = call('/gateway/manage/settings', {'revision': doc['revision'], 'settings': doc['settings']}, 'PUT', admin)
        return code, body

    external_gpu = [0]
    stop = threading.Event()

    def telemetry_loop():
        while not stop.is_set():
            if ollama_reachable.is_set():
                with lock:
                    used = 1 * G + sum(TAGS[m]['size'] for m in loaded if m in TAGS)
                try:
                    call(
                        '/gateway/agent/gpu-attribution',
                        {
                            'reliable': True,
                            'externalPercent': external_gpu[0],
                            'managedOllamaPercent': 0,
                            'vramTotalBytes': 16 * G,
                            'vramUsedBytes': used,
                        },
                        token=agent,
                    )
                except OSError:
                    pass
            stop.wait(0.2)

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
            telemetry_thread = threading.Thread(target=telemetry_loop, daemon=True)
            telemetry_thread.start()
            try:
                until(lambda: call('/health')[0] == 200)
                until(lambda: call('/gateway/queue')[1]['localModelReady'])

                # 1. Validation: LocalModelOverride rejects gateway- prefix & LocalPool mutual exclusion
                code, _ = update(lambda s: s['profiles']['instant'].update(localModelOverride='gateway-voice:latest'))
                assert code == 400, f'gateway- prefix override should be rejected, got {code}'
                code, _ = update(lambda s: s['profiles']['instant'].update(localModelOverride='qwen3.5:9b-mtp-q4_K_M', localPool='qwen4:latest'))
                assert code == 400, f'override + pool mutual exclusion should be rejected, got {code}'

                # 2. Configure per-profile overrides on instant & private-interactive; interactive stays qwen4:latest
                # Pre-set calibrated plans & protection settings for safe eviction tests later
                def configure_overrides(s):
                    s.update(
                        desktopProtectionEnabled=True,
                        desktopRecoverySeconds=0,
                        gpuAttributionMaxAgeSeconds=8,
                        exclusiveOllamaModelManagement=True,
                        localPoolIdleEvictionEnabled=True,
                        localPoolHeadroomMiB=2048,
                        instantModelResidencySeconds=60,
                        voiceConversationHoldSeconds=0,
                        voicePreparationMode='off',
                        voicePreparationProfile='instant',
                        voicePreparationContextTokens=16384,
                        voicePreparationCooldownSeconds=0,
                        localPoolColdLoadPlans=(
                            f"qwen4:latest@32768@10240@{DIGEST_QWEN4},"
                            f"qwen3.5:9b-mtp-q4_K_M@16384@6144@{DIGEST_VOICE9B_V1}"
                        ),
                    )
                    s['profiles']['instant']['localModelOverride'] = 'qwen3.5:9b-mtp-q4_K_M'
                    s['profiles']['private-interactive']['localModelOverride'] = 'qwen3.5:9b-mtp-q4_K_M'
                code, body = update(configure_overrides)
                assert code == 200, (code, body)
                until(lambda: call('/gateway/status')[1]['desktopProtection']['state'] == 'available')

                # 3. Verify /gateway/profiles, /api/tags, /api/show reflect override target
                profiles = {p['profile']: p for p in call('/gateway/profiles')[1]}
                assert profiles['instant']['localModel'] == 'qwen3.5:9b-mtp-q4_K_M', profiles['instant']
                assert profiles['interactive']['localModel'] == 'qwen4:latest', profiles['interactive']
                code, show_inst, _ = call('/api/show', {'model': 'gateway-instant:latest'})
                assert code == 200 and show_inst['details']['parameter_size'] == '9B', show_inst

                # 4. Deletion protection checks LocalModelOverride
                code, del_resp, _ = call('/gateway/manage/models/job', {'model': 'qwen3.5:9b-mtp-q4_K_M', 'kind': 'delete', 'confirm': True}, token=admin)
                assert code == 409, (code, del_resp)

                # 5. Preexisting/unowned qwen4:latest must NOT be evicted for 9B; private-interactive blocks rather than evicting unowned or calling cloud
                code, priv_unowned, _ = call('/api/chat', {
                    'model': 'gateway-private-interactive:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'hello'}],
                })
                assert code == 503, f'unowned qwen4 must block eviction, got {code} {priv_unowned}'
                with lock:
                    assert 'qwen4:latest' in loaded and ('unload', 'qwen4:latest') not in residency_changes

                # 6. Simulate gateway-owned qwen4:latest (unload preexisting, load via gateway interactive request)
                with lock:
                    loaded.clear()
                    residency_changes.clear()
                until(lambda: not call('/gateway/status')[1]['localModelReady'])
                code, gen_qwen4, _ = call('/api/chat', {
                    'model': 'gateway-interactive:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'use general'}],
                    'options': {'num_ctx': 32768},
                })
                assert code == 200 and gen_qwen4['message']['content'] == 'model=qwen4:latest', gen_qwen4
                until(lambda: call('/gateway/status')[1]['localModelReady'])

                # 7. Under external GPU busy (gaming), instant voice MUST NOT evict qwen4; falls back to cloud; private never touches cloud
                external_gpu[0] = 95
                until(lambda: call('/gateway/status')[1]['desktopProtection']['state'] == 'external_busy')
                code, priv_busy, _ = call('/api/chat', {
                    'model': 'gateway-private-interactive:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'private while gaming'}],
                })
                assert code == 503, priv_busy
                code, inst_busy, _ = call('/api/chat', {
                    'model': 'gateway-instant:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'voice while gaming'}],
                })
                assert code == 200 and inst_busy['message']['content'] == 'cloud-fallback', inst_busy
                with lock:
                    assert ('unload', 'qwen4:latest') not in residency_changes

                # 8. Clear external GPU -> voice request (private-interactive) safely evicts idle gateway-owned qwen4:latest and loads qwen3.5:9b-mtp-q4_K_M!
                external_gpu[0] = 0
                until(lambda: call('/gateway/status')[1]['desktopProtection']['state'] == 'available')
                code, voice_ok, _ = call('/api/chat', {
                    'model': 'gateway-private-interactive:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'voice local 9b'}],
                    'options': {'num_ctx': 16384},
                })
                assert code == 200 and voice_ok['message']['content'] == 'model=qwen3.5:9b-mtp-q4_K_M', voice_ok
                with lock:
                    assert ('unload', 'qwen4:latest') in residency_changes and 'qwen3.5:9b-mtp-q4_K_M' in loaded, (residency_changes, loaded)

                # 9. Model-aware learned context & digest mismatch isolation:
                # qwen4 learned 32768 and qwen3.5:9b learned 16384 independently; digest change invalidates 9B without corrupting qwen4
                ctx_status = call('/gateway/status')[1]['runnerContext']
                models_map = {m['model']: m for m in ctx_status['models']}
                assert models_map['qwen3.5:9b-mtp-q4_K_M']['learnedContext'] == 16384, models_map
                assert models_map['qwen4:latest']['learnedContext'] == 32768, models_map
                # Change 9B digest -> readiness poll detects digest change and invalidates 9B learned context
                with lock:
                    TAGS['qwen3.5:9b-mtp-q4_K_M']['digest'] = DIGEST_VOICE9B_V2
                until(lambda: {m['model']: m for m in call('/gateway/status')[1]['runnerContext']['models']}['qwen3.5:9b-mtp-q4_K_M']['learnedContext'] is None)
                assert {m['model']: m for m in call('/gateway/status')[1]['runnerContext']['models']}['qwen4:latest']['learnedContext'] == 32768
                with lock:
                    TAGS['qwen3.5:9b-mtp-q4_K_M']['digest'] = DIGEST_VOICE9B_V1
                    loaded.clear()
                    residency_changes.clear()
                until(lambda: not any(m['ready'] for m in call('/gateway/status')[1]['runnerContext']['models']))

                # 10. VoicePreparationMode = off -> listening never loads or wakes, and hold=0 still records telemetry!
                assert call('/gateway/manage/voice/session', {'satellite': 'sat-a', 'session': 's-off', 'phase': 'listening'}, token=admin)[0] == 200
                time.sleep(0.4)
                with lock:
                    assert not residency_changes, f'off mode triggered load: {residency_changes}'
                assert call('/gateway/manage/voice/session', {'satellite': 'sat-a', 'session': 's-off', 'phase': 'release'}, token=admin)[0] == 200

                # 11. VoicePreparationMode = awake_only + hold=0:
                #     - When desktop asleep (unreachable): NEVER wakes, records skipped_asleep
                #     - When desktop awake & idle: loads 9B proactively, while hold=0 leaves voiceHoldRemainingSeconds == 0
                code, _ = update(lambda s: s.update(voicePreparationMode='awake_only'))
                assert code == 200
                ollama_reachable.clear()
                code, resp_asleep, _ = call('/gateway/manage/voice/session', {'satellite': 'sat-a', 'session': 's-asleep', 'phase': 'listening', 'eventVersion': 1, 'runId': 'run-asleep', 'sequence': 1}, token=admin)
                assert code == 200 and resp_asleep['capabilities']['runEvents'] is True, resp_asleep
                until(lambda: call('/gateway/status')[1]['voicePreparation']['lastOutcome'] == 'skipped_asleep')
                ollama_reachable.set()
                until(lambda: call('/gateway/status')[1]['desktopProtection']['state'] == 'available')

                # Now desktop is awake -> listening prepares 9B, and hold=0 still tracks session & correlates VoiceRunEvent!
                with lock:
                    residency_changes.clear()
                req_id = str(uuid.uuid4())
                code, resp_awake, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-a', 'session': 's-awake', 'phase': 'listening',
                    'eventVersion': 1, 'runId': 'run-awake', 'sequence': 1,
                    'monotonicTime': 100.0, 'quality': 'measured', 'profile': 'instant',
                    'arbitrationOutcome': 'accepted', 'groupKey': 'kitchen',
                    'wakeDetectedMonotonic': 99.6, 'vadSpeechStartMonotonic': 100.1,
                }, token=admin)
                assert code == 200 and resp_awake['preparationOutcome'] == 'started_awake_only', resp_awake
                assert resp_awake['capabilities']['endpointTiming'] is True
                assert resp_awake['capabilities']['deviceActionTiming'] is True
                assert resp_awake['voiceHoldRemainingSeconds'] == 0, resp_awake
                until(lambda: call('/gateway/status')[1]['voicePreparation']['lastOutcome'] == 'ready')
                with lock:
                    assert ('load', 'qwen3.5:9b-mtp-q4_K_M', 16384) in residency_changes

                # Duplicate/stale sequence rejected idempotently; heartbeat does not retrigger
                code, resp_dup, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-a', 'session': 's-awake', 'phase': 'listening',
                    'eventVersion': 1, 'runId': 'run-awake', 'sequence': 1,
                }, token=admin)
                assert code == 200 and resp_dup['deduplicated'] is True

                # Reject unknown/transcript fields on /gateway/manage/voice/session (strict DTO validation)
                code, _, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-a', 'session': 's-awake', 'phase': 'processing', 'transcript': 'secret'
                }, token=admin)
                assert code == 400

                # Move to processing, execute voice chat with hold=0, then finish responding -> idle with stage timings
                assert call('/gateway/manage/voice/session', {
                    'satellite': 'sat-a', 'session': 's-awake', 'phase': 'processing',
                    'eventVersion': 1, 'runId': 'run-awake', 'sequence': 2,
                    'listeningMonotonic': 100.0, 'lastSpeechMonotonic': 100.5, 'vadSilenceTargetMs': 250,
                    'monotonicTime': 100.9, 'vadSpeechEndMonotonic': 100.8, 'sttFinalMonotonic': 100.9,
                }, token=admin)[0] == 200

                code, chat_resp, chat_hdrs = call('/api/chat', {
                    'model': 'gateway-instant:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'turn on kitchen light'}],
                })
                assert code == 200 and chat_resp['message']['content'] == 'model=qwen3.5:9b-mtp-q4_K_M', chat_resp
                gw_req_id = chat_hdrs['X-Gateway-Request-Id']
                until(lambda: not call('/gateway/queue')[1]['active'])

                assert call('/gateway/manage/voice/session', {
                    'satellite': 'sat-a', 'session': 's-awake', 'phase': 'idle',
                    'eventVersion': 1, 'runId': 'run-awake', 'sequence': 3,
                    'respondingMonotonic': 101.5, 'intentEndMonotonic': 101.4,
                    'monotonicTime': 101.9, 'firstAudioMonotonic': 101.6,
                    'deviceActionMonotonic': 101.25, 'playbackStartMonotonic': 101.75,
                    'pipelinePath': 'llm', 'gatewayRequestId': gw_req_id,
                }, token=admin)[0] == 200

                code, history, _ = call('/gateway/manage/history', token=admin)
                bound = next(r for r in history['requests'] if r['id'] == gw_req_id)
                assert bound['voiceCorrelationQuality'] == 'explicit' and bound['satelliteKey'] == 'sat-a'
                assert bound['playback']['firstAudioObserved'] and bound['playback']['playbackStartObserved']

                playback = bound['playback']
                assert playback['listeningToProcessingMs'] == 900
                assert playback['listeningToSpeechEndMs'] == 800
                assert playback['vadSilenceTargetMs'] == 250
                assert playback['endOfUtteranceDetectionMs'] == 300
                assert playback['speechEndToSttFinalMs'] == 100
                assert playback['processingToRespondingMs'] == 600
                assert playback['speechEndToRespondingMs'] == 700
                assert playback['endToEndSpeechEndToAudioMs'] == 800
                assert playback['intentDurationMs'] == 500
                last_word = {'lastSpeechToDeviceActionMs': 750, 'lastSpeechToFirstAudioMs': 1100,
                             'lastSpeechToPlaybackStartMs': 1250}
                for key, ms in last_word.items():
                    assert playback[key] == ms, playback
                assert playback['stageAvailability']['endOfUtteranceDetection'] == 'measured'

                # Verify correlated VoiceRunRecord in /gateway/manage/voice/runs
                code, runs_doc, _ = call('/gateway/manage/voice/runs', token=admin)
                assert code == 200, runs_doc
                run_awake = next(r for r in runs_doc['runs'] if r.get('runId') == 'run-awake')
                assert run_awake['correlationQuality'] == 'explicit', run_awake
                assert run_awake['actualModel'] == 'qwen3.5:9b-mtp-q4_K_M', run_awake
                assert run_awake['effectiveContext'] == 16384, run_awake
                assert run_awake['coldLoad'] is False, run_awake
                assert abs(run_awake['endToEndSpeechEndToAudioMs'] - 800.0) < 1.0, run_awake
                assert run_awake['playbackDurationMs'] is None, run_awake  # missing stage remains null
                for key, ms in last_word.items():
                    assert run_awake[key] == ms and runs_doc['summary']['percentiles'][key]['p50'] == ms
                print('Simulated HA timestamps in ms', {key: run_awake[key] for key in last_word})
                assert runs_doc['summary']['percentiles']['endToEndSpeechEndToAudioMs']['count'] >= 1

                assert runs_doc['summary']['percentiles']['endOfUtteranceDetectionMs']['p50'] == 300
                assert runs_doc['summary']['percentiles']['speechEndToSttFinalMs']['p50'] == 100

                # 12. Speculative listening prep must NOT preempt active real inference
                with lock:
                    loaded.clear()
                    residency_changes.clear()
                until(lambda: not any(m['ready'] for m in call('/gateway/status')[1]['runnerContext']['models']))
                code, _ = update(lambda s: s.update(voicePreparationMode='wake_and_prepare'))
                assert code == 200
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    active_req = pool.submit(call, '/api/chat', {
                        'model': 'qwen4:latest',
                        'stream': False,
                        'messages': [{'role': 'user', 'content': 'hold-inference'}],
                    })
                    assert slow_chat_started.wait(5)
                    try:
                        code, busy_prep, _ = call('/gateway/manage/voice/session', {
                            'satellite': 'sat-b', 'session': 's-busy', 'phase': 'listening',
                            'eventVersion': 1, 'runId': 'run-busy', 'sequence': 1,
                        }, token=admin)
                        assert code == 200 and busy_prep['preparationOutcome'] == 'skipped_busy', busy_prep
                    finally:
                        allow_slow_chat.set()
                    assert active_req.result(timeout=10)[0] == 200

                # Coalescing in wake_and_prepare: two satellites simultaneously entering listening only load once
                with lock:
                    loaded.clear()
                    residency_changes.clear()
                until(lambda: not call('/gateway/queue')[1]['active'] and not any(m['ready'] for m in call('/gateway/status')[1]['runnerContext']['models']))
                c1, r1, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-x', 'session': 's-coal-1', 'phase': 'listening',
                    'eventVersion': 1, 'runId': 'run-coal-1', 'sequence': 1,
                }, token=admin)
                c2, r2, _ = call('/gateway/manage/voice/session', {
                    'satellite': 'sat-y', 'session': 's-coal-2', 'phase': 'listening',
                    'eventVersion': 1, 'runId': 'run-coal-2', 'sequence': 1,
                }, token=admin)
                assert c1 == 200 and c2 == 200
                assert r1['preparationOutcome'] == 'started_wake_and_prepare', r1
                assert r2['preparationOutcome'] in ('coalesced_inflight', 'already_ready'), r2
                until(lambda: (
                    (vp := call('/gateway/status')[1]['voicePreparation'])
                    and not vp['active']
                    and vp['lastOutcome'] in ('ready', 'already_ready')
                ))
                with lock:
                    assert residency_changes.count(('load', 'qwen3.5:9b-mtp-q4_K_M', 16384)) == 1, residency_changes

                # 12b. When PC is asleep (stale/unknown desktop protection telemetry), wake_and_prepare MUST still allow WoL
                # on listening start, while awake_only stays blocked_protection.
                with lock:
                    loaded.clear()
                    residency_changes.clear()
                until(lambda: not call('/gateway/queue')[1]['active'] and not any(m['ready'] for m in call('/gateway/status')[1]['runnerContext']['models']))
                code, body = update(lambda s: s.update(gpuAttributionMaxAgeSeconds=3, wakeEnabled=True, voicePreparationMode='awake_only'))
                assert code == 200, (code, body)
                ollama_reachable.clear()
                try:
                    until(lambda: call('/gateway/status')[1]['desktopProtection']['state'] == 'unknown', 10)
                    c_awake, r_awake, _ = call('/gateway/manage/voice/session', {
                        'satellite': 'sat-sleep-1', 'session': 's-sleep-awake', 'phase': 'listening',
                        'eventVersion': 1, 'runId': 'run-sleep-awake', 'sequence': 1,
                    }, token=admin)
                    assert c_awake == 200 and r_awake['preparationOutcome'] == 'blocked_protection', r_awake

                    code, _ = update(lambda s: s.update(voicePreparationMode='wake_and_prepare'))
                    assert code == 200
                    c_wake, r_wake, _ = call('/gateway/manage/voice/session', {
                        'satellite': 'sat-sleep-2', 'session': 's-sleep-wake', 'phase': 'listening',
                        'eventVersion': 1, 'runId': 'run-sleep-wake', 'sequence': 1,
                    }, token=admin)
                    assert c_wake == 200 and r_wake['preparationOutcome'] == 'started_wake_and_prepare', r_wake
                finally:
                    ollama_reachable.set()
                    call('/gateway/manage/voice/session', {
                        'satellite': 'sat-sleep-2', 'session': 's-sleep-wake', 'phase': 'idle',
                        'eventVersion': 1, 'runId': 'run-sleep-wake', 'sequence': 2,
                    }, token=admin)

                # 13. Delete voice telemetry runs with explicit confirmation
                assert call('/gateway/manage/voice/runs?confirm=true', method='DELETE', token=admin)[0] == 200
                assert call('/gateway/manage/voice/runs', token=admin)[1]['runs'] == []

                print('v1.6.1 voice performance HTTP regression passed.')
            except BaseException:
                log.seek(0)
                print(log.read(), file=sys.stderr)
                print('Recent mock HTTP exchanges (metadata only):', list(wire_log), file=sys.stderr)
                raise
            finally:
                stop.set()
                allow_slow_chat.set()
                telemetry_thread.join(timeout=3)
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                wol_sock.close()
                for srv in (local, cloud):
                    srv.shutdown()
                    srv.server_close()


if __name__ == '__main__':
    main()
