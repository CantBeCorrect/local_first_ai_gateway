"""End-to-end HTTP regression test for Layer 2 Gateway voice duplicate utterance suppression."""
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
from mock_http import read_request_body

CALLS = []


class MockOllama(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def _send_json(self, payload, status=200):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def do_GET(self):
        if self.path == '/api/tags':
            self._send_json({'models': [{'name': 'qwen4:latest', 'size': 1024, 'digest': '4' * 64}]})
        elif self.path == '/api/ps':
            self._send_json({'models': [{'name': 'qwen4:latest', 'size': 1024, 'context_length': 16384}]})
        else:
            self._send_json({}, 404)

    def do_POST(self):
        raw = read_request_body(self)
        req = json.loads(raw) if raw else {}
        if self.path == '/api/show':
            self._send_json({'model_info': {'general.architecture': 'qwen', 'qwen.context_length': 32768}})
            return
        if self.path == '/api/chat':
            CALLS.append(req)
            stream = req.get('stream', True)
            if stream:
                lines = [
                    json.dumps({'model': req['model'], 'created_at': '2026-12-13T01:46:55Z', 'message': {'role': 'assistant', 'content': 'Es war einmal ein Kater.'}, 'done': False}),
                    json.dumps({'model': req['model'], 'created_at': '2026-12-13T01:46:55Z', 'message': {'role': 'assistant', 'content': ''}, 'done': True, 'done_reason': 'stop', 'prompt_eval_count': 20, 'eval_count': 8}),
                ]
                body = ('\n'.join(lines) + '\n').encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            else:
                self._send_json({
                    'model': req['model'],
                    'created_at': '2026-12-13T01:46:55Z',
                    'message': {'role': 'assistant', 'content': 'Es war einmal ein Kater.'},
                    'done': True,
                    'done_reason': 'stop',
                    'prompt_eval_count': 20,
                    'eval_count': 8,
                })
            return
        self._send_json({}, 404)


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = http.server.ThreadingHTTPServer(('127.0.0.1', 0), MockOllama)
    threading.Thread(target=local.serve_forever, daemon=True).start()

    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    admin = 'voice-dedup-admin-token-12345678901234567890'

    def call_raw(path, body=None, method=None, headers=None):
        h = {'Content-Type': 'application/json'}
        if headers:
            h.update(headers)
        req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(), headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return res.status, res.read().decode(), res.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers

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
            Routing__LocalModel='qwen4:latest',
            Routing__CloudEnabled='false',
            Gateway__WakeEnabled='false',
            Gateway__ProbeTimeoutSeconds='1',
        )
        with open(pathlib.Path(td) / 'gateway.log', 'w+') as log:
            proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                until(lambda: call_raw('/health')[0] == 200)
                until(lambda: json.loads(call_raw('/gateway/queue')[1])['localModelReady'])

                # Register two active voice satellites via management endpoint
                for sat, sess in (('sat-vaca', 'sess-vaca-1'), ('sat-vpe', 'sess-vpe-1')):
                    st, _, _ = call_raw(
                        '/gateway/manage/voice/session',
                        {'satellite': sat, 'session': sess, 'phase': 'processing'},
                        method='POST',
                        headers={'Authorization': 'Bearer ' + admin},
                    )
                    assert st == 200, f'voice session register failed: {st}'

                # 1. First satellite sends streaming /api/chat -> reaches upstream Ollama
                st1, raw1, hdr1 = call_raw('/api/chat', {
                    'model': 'gateway-instant:latest',
                    'stream': True,
                    'messages': [{'role': 'user', 'content': 'Erzähl mir eine kurze Geschichte.'}],
                })
                assert st1 == 200, (st1, raw1)
                assert hdr1.get('X-Gateway-Deduplicated') is None
                assert len(CALLS) == 1, f'expected 1 upstream call, got {len(CALLS)}'
                assert 'Kater' in raw1

                # 2. Second satellite sends identical German utterance shortly after -> suppressed (0 upstream calls!)
                st2, raw2, hdr2 = call_raw('/api/chat', {
                    'model': 'gateway-instant:latest',
                    'stream': True,
                    'messages': [{'role': 'user', 'content': 'Erzähl mir eine kurze Geschichte.'}],
                })
                assert st2 == 200, (st2, raw2)
                assert hdr2.get('X-Gateway-Deduplicated') == 'duplicate-utterance', dict(hdr2)
                assert len(CALLS) == 1, f'duplicate must NOT call upstream! got {len(CALLS)}'
                frame2 = json.loads(raw2.strip())
                assert frame2['done'] is True
                assert frame2['message']['content'] == ''

                # 3. Continuous-speech clipped-prefix duplicate (non-streaming) -> suppressed via containment!
                st3, raw3, hdr3 = call_raw('/api/chat', {
                    'model': 'gateway-instant:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'eine kurze Geschichte.'}],
                })
                assert st3 == 200, (st3, raw3)
                assert hdr3.get('X-Gateway-Deduplicated') == 'duplicate-utterance', dict(hdr3)
                assert len(CALLS) == 1
                frame3 = json.loads(raw3)
                assert frame3['done'] is True and frame3['message']['content'] == ''

                # 4. Distinct utterance -> NOT suppressed!
                st4, raw4, hdr4 = call_raw('/api/chat', {
                    'model': 'gateway-instant:latest',
                    'stream': False,
                    'messages': [{'role': 'user', 'content': 'Wie wird das Wetter morgen?'}],
                })
                assert st4 == 200, (st4, raw4)
                assert hdr4.get('X-Gateway-Deduplicated') is None
                assert len(CALLS) == 2

                # Verify settings endpoint exposes voiceDuplicateUtteranceWindowMilliseconds
                st_set, raw_set, _ = call_raw('/gateway/manage/settings', headers={'Authorization': 'Bearer ' + admin})
                assert st_set == 200
                settings_doc = json.loads(raw_set)['settings']
                assert settings_doc['voiceDuplicateUtteranceWindowMilliseconds'] == 4000

                # Two active sessions: resolve the caller, strip HA labels before inference and
                # preserve history grouping even when the tool continuation has no usable prefix.
                auth = {'Authorization': 'Bearer ' + admin}
                def event(satellite, phase, **extra):
                    payload = dict(satellite=satellite, session='sess-' + satellite[:4], phase=phase, **extra)
                    code, response, _ = call_raw('/gateway/manage/voice/session', payload, headers=auth)
                    assert code == 200, response

                def tagged(satellite, chat, role, content):
                    tag = f'[lfag-v1:{chat}:{satellite}]'
                    code, response, headers = call_raw('/api/chat', {
                        'model': 'gateway-instant:latest', 'stream': False,
                        'messages': [{'role': 'system', 'content': 'Help.\n' + tag + '\n'},
                                     {'role': role, 'content': content}],
                    })
                    assert code == 200, response
                    return headers['X-Gateway-Request-Id']

                a, b = 'a' * 64, 'b' * 64
                event(a, 'processing')
                event(b, 'processing')
                # The management receipt authorizes only this exact verified result, once.
                for streaming in (False, True):
                    chat = "4" * 32
                    doc = dict(model="gateway-voice-private:latest", conversation="ha-" + chat, satellite=a,
                               user="Turn on the lamp", tool="control", reply="Done.",
                               arguments=dict(entity_id="light.lamp", action="turn_on"),
                               result=dict(ok=True, status="completed", results=[dict(
                                   entity_id="light.lamp", status="completed", service_accepted=True, state_verified=True)]))
                    status, payload, _ = call_raw("/gateway/manage/voice/verified", doc, headers=auth)
                    assert status == 200 and json.loads(payload)["registered"], payload
                    request = dict(model=doc["model"], stream=streaming, messages=[
                        dict(role="system", content=f"[lfag-v1:{chat}:{a}]"),
                        dict(role="user", content=doc["user"]),
                        dict(role="assistant", tool_calls=[dict(function=dict(name="control", arguments=doc["arguments"]))]),
                        dict(role="tool", content=json.dumps(dict(data=doc["result"], error=False)))])
                    count = len(CALLS)
                    code, response, headers = call_raw("/api/chat", request)
                    assert code == 200 and headers.get("X-Gateway-Route") == "verified_acknowledgement", (headers, response)
                    assert json.loads(response)["message"]["content"] == "Done." and len(CALLS) == count
                    code, _, headers = call_raw("/api/chat", request)
                    assert headers.get("X-Gateway-Route") != "verified_acknowledgement"
                    assert len(CALLS) == count + 1

                first = tagged(a, '1' * 32, 'user', 'Wetter morgen in Münster?')
                duplicate = tagged(b, '2' * 32, 'user', 'Das Wetter morgen in Münster?')
                retry = tagged(a, '3' * 32, 'user', 'Wetter morgen in Münster?')
                followup = tagged(a, '1' * 32, 'tool', 'forecast result')
                assert 'lfag-v1' not in json.dumps(CALLS) and a not in json.dumps(CALLS)
                event(a, 'responding', ttsStartMonotonic=10, firstAudioMonotonic=10.4, playbackStartMonotonic=11)
                event(a, 'idle', playbackFinishMonotonic=13)
                code, payload, _ = call_raw('/gateway/manage/history', headers=auth)
                assert code == 200
                rows = {r['id']: r for r in json.loads(payload)['requests']}
                assert rows[first]['conversationId'] == rows[followup]['conversationId'] == 'ha-' + '1' * 32
                assert rows[retry]['reason'] != 'duplicate_utterance_suppressed'
                assert rows[first]['satelliteKey'] == a and rows[duplicate]['satelliteKey'] == b
                assert rows[first]['voiceCorrelationQuality'] == 'ha_device'
                assert rows[duplicate]['duplicateOf'] == first and rows[duplicate]['duplicateDelayMs'] >= 0
                assert rows[duplicate]['reason'] == 'duplicate_utterance_suppressed'
                assert rows[followup]['playback']['playbackDurationMs'] == 2000, rows[followup]
                assert rows[followup]['playback']['respondingObserved']
                assert not rows[duplicate]['playback']['playbackStartObserved']

                print('PASS: voice_dedup_http_regression (exact, containment, distinct, streaming & non-streaming)')
            except Exception:
                log.flush()
                log.seek(0)
                print('--- GATEWAY LOG ---\n' + log.read(), file=sys.stderr)
                raise
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                local.shutdown()


if __name__ == '__main__':
    main()
