"""End-to-end HTTP regression test for evidence-based voice duplicate handling, corrections, and arbitration refs."""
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

CALLS = []
FAKE_HA_STATE = {
    'light.kitchen': {'state': 'off', 'brightness_pct': 0},
    'light.bedroom': {'state': 'off', 'brightness_pct': 0},
    'light.lamp': {'state': 'off', 'brightness_pct': 0},
}


def apply_fake_ha_command(text: str) -> str:
    """Apply simple mock device commands to verify service calls & final HA state end-to-end."""
    low = text.lower().strip()
    if low == 'turn on the kitchen lights':
        FAKE_HA_STATE['light.kitchen']['state'] = 'on'
        return 'Kitchen lights are on.'
    if low == 'turn off the kitchen lights':
        FAKE_HA_STATE['light.kitchen']['state'] = 'off'
        return 'Kitchen lights are off.'
    if low == 'turn on the bedroom lights':
        FAKE_HA_STATE['light.bedroom']['state'] = 'on'
        return 'Bedroom lights are on.'
    if low == 'set the lamp to 20 percent':
        FAKE_HA_STATE['light.lamp'] = {'state': 'on', 'brightness_pct': 20}
        return 'Lamp set to 20 percent.'
    if low == 'set the lamp to 80 percent':
        FAKE_HA_STATE['light.lamp'] = {'state': 'on', 'brightness_pct': 80}
        return 'Lamp set to 80 percent.'
    return 'Es war einmal ein Kater.'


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
            msgs = req.get('messages') or []
            last_user = next((m.get('content', '') for m in reversed(msgs) if m.get('role') == 'user'), '')
            reply_text = apply_fake_ha_command(last_user)
            stream = req.get('stream', True)
            if stream:
                lines = [
                    json.dumps({'model': req['model'], 'created_at': '2026-12-13T01:46:55Z', 'message': {'role': 'assistant', 'content': reply_text}, 'done': False}),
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
                    'message': {'role': 'assistant', 'content': reply_text},
                    'done': True,
                    'done_reason': 'stop',
                    'prompt_eval_count': 20,
                    'eval_count': 8,
                })
            return
        self._send_json({}, 404)


def run_with_gateway(exe, fn):
    CALLS.clear()
    FAKE_HA_STATE['light.kitchen'] = {'state': 'off', 'brightness_pct': 0}
    FAKE_HA_STATE['light.bedroom'] = {'state': 'off', 'brightness_pct': 0}
    FAKE_HA_STATE['light.lamp'] = {'state': 'off', 'brightness_pct': 0}

    local = http.server.ThreadingHTTPServer(('127.0.0.1', 0), MockOllama)
    threading.Thread(target=local.serve_forever, daemon=True).start()

    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    admin = 'voice-dedup-admin-token-12345678901234567890'
    auth = {'Authorization': 'Bearer ' + admin}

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
                fn(call_raw, auth)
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


def parse_chat_content(raw: str, stream: bool) -> str:
    if not stream:
        return json.loads(raw)['message']['content']
    parts = []
    for line in raw.strip().splitlines():
        if line.strip():
            parts.append(json.loads(line)['message']['content'])
    return ''.join(parts)


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    sat_a, sat_b = 'a' * 64, 'b' * 64

    # Part 1: A1 P0 correction & distinct command pairs (fresh gateway per pair, JSON and streaming)
    p0_pairs = [
        (
            'Turn on the kitchen lights',
            'Turn off the kitchen lights',
            'Kitchen lights are off.',
            lambda: FAKE_HA_STATE['light.kitchen']['state'] == 'off',
        ),
        (
            'Turn on the kitchen lights',
            'Turn on the bedroom lights',
            'Bedroom lights are on.',
            lambda: FAKE_HA_STATE['light.kitchen']['state'] == 'on' and FAKE_HA_STATE['light.bedroom']['state'] == 'on',
        ),
        (
            'Set the lamp to 20 percent',
            'Set the lamp to 80 percent',
            'Lamp set to 80 percent.',
            lambda: FAKE_HA_STATE['light.lamp']['brightness_pct'] == 80,
        ),
    ]

    for idx, (first_cmd, second_cmd, expected_reply, check_state) in enumerate(p0_pairs):
        for streaming in (False, True):
            for profile_model in ('gateway-voice-private:latest', 'gateway-voice:latest', 'gateway-instant:latest'):
                if idx > 0 and profile_model != 'gateway-voice-private:latest':
                    continue

                def run_pair(call_raw, auth, u1=first_cmd, u2=second_cmd, exp=expected_reply, chk=check_state, strm=streaming, mdl=profile_model):
                    for sat, sess in ((sat_a, 'sess-a'), (sat_b, 'sess-b')):
                        code, resp, _ = call_raw('/gateway/manage/voice/session', {'satellite': sat, 'session': sess, 'phase': 'processing'}, method='POST', headers=auth)
                        assert code == 200, resp

                    c1 = '1' * 32
                    c2 = '2' * 32
                    st1, raw1, hdr1 = call_raw('/api/chat', {
                        'model': mdl, 'stream': strm,
                        'messages': [
                            {'role': 'system', 'content': f'Help.\n[lfag-v1:{c1}:{sat_a}]\n'},
                            {'role': 'user', 'content': u1},
                        ],
                    })
                    assert st1 == 200, (st1, raw1)
                    assert hdr1.get('X-Gateway-Deduplicated') is None
                    assert len(CALLS) == 1

                    time.sleep(0.05)
                    st2, raw2, hdr2 = call_raw('/api/chat', {
                        'model': mdl, 'stream': strm,
                        'messages': [
                            {'role': 'system', 'content': f'Help.\n[lfag-v1:{c2}:{sat_b}]\n'},
                            {'role': 'user', 'content': u2},
                        ],
                    })
                    assert st2 == 200, (st2, raw2)
                    assert hdr2.get('X-Gateway-Deduplicated') is None, f'Lost correction/command! hdr={dict(hdr2)} raw={raw2}'
                    assert hdr2.get('X-Gateway-Route') != 'clarification', f'Unexpected clarification for distinct command: {raw2}'
                    assert len(CALLS) == 2, f'Expected 2 upstream calls, got {len(CALLS)}'
                    assert exp in parse_chat_content(raw2, strm), raw2
                    assert chk(), f'Final fake HA state wrong: {FAKE_HA_STATE}'

                run_with_gateway(exe, run_pair)

    # Part 2: Shared-wake evidence, no-evidence clarification + non-looping repeat, forged/stale refs,
    # correlated playback echo, verified acknowledgements, and history correlation.
    def run_evidence_suite(call_raw, auth):
        # Capability negotiation exposes voiceArbitrationRefV1 and arbitrationDecisions
        st_status, raw_status, _ = call_raw('/gateway/status')
        assert st_status == 200
        status_doc = json.loads(raw_status)
        assert status_doc.get('voiceArbitrationRefV1') is True, status_doc

        def event(satellite, phase, session=None, run_id=None, **extra):
            payload = dict(satellite=satellite, session=session or ('sess-' + satellite[:4]), phase=phase, **extra)
            if run_id:
                payload['runId'] = run_id
            code, response, _ = call_raw('/gateway/manage/voice/session', payload, method='POST', headers=auth)
            assert code == 200, response
            return json.loads(response)

        def register_arb(ref, wake_id, satellite, session, decision, run_id=None):
            payload = dict(reference=ref, wakeId=wake_id, satellite=satellite, session=session, decision=decision)
            if run_id:
                payload['runId'] = run_id
            code, response, _ = call_raw('/gateway/manage/voice/arbitration', payload, method='POST', headers=auth)
            assert code == 200 and json.loads(response)['registered'], (code, response)

        ev_a = event(sat_a, 'processing', session='sess-a-1', run_id='run-a-1')
        assert ev_a['capabilities'].get('arbitrationDecisions') is True, ev_a
        event(sat_b, 'processing', session='sess-b-1', run_id='run-b-1')

        # 1. Shared-wake confirmed exact duplicate (streaming) -> suppressed
        register_arb('arb-ref-wake1-winner-001', 'wake-1', sat_a, 'sess-a-1', 'winner', 'run-a-1')
        register_arb('arb-ref-wake1-loser-002', 'wake-1', sat_b, 'sess-b-1', 'loser', 'run-b-1')
        st1, raw1, hdr1 = call_raw('/api/chat', {
            'model': 'gateway-instant:latest', 'stream': True,
            'messages': [
                {'role': 'system', 'content': f'Help.\n[lfag-v1:{"1" * 32}:{sat_a}]\n[lfag-arb-v1:arb-ref-wake1-winner-001]\n'},
                {'role': 'user', 'content': 'Erzähl mir eine kurze Geschichte.'},
            ],
        })
        assert st1 == 200 and hdr1.get('X-Gateway-Deduplicated') is None
        assert len(CALLS) == 1 and 'Kater' in raw1
        assert 'lfag-arb-v1' not in json.dumps(CALLS) and 'lfag-v1' not in json.dumps(CALLS)

        st2, raw2, hdr2 = call_raw('/api/chat', {
            'model': 'gateway-instant:latest', 'stream': True,
            'messages': [
                {'role': 'system', 'content': f'Help.\n[lfag-v1:{"2" * 32}:{sat_b}]\n[lfag-arb-v1:arb-ref-wake1-loser-002]\n'},
                {'role': 'user', 'content': 'Erzähl mir eine kurze Geschichte.'},
            ],
        })
        assert st2 == 200 and hdr2.get('X-Gateway-Deduplicated') == 'duplicate-utterance', dict(hdr2)
        assert len(CALLS) == 1
        frame2 = json.loads(raw2.strip())
        assert frame2['done'] is True and frame2['message']['content'] == ''

        # 2. Shared-wake confirmed clipped suffix (non-streaming) -> suppressed
        register_arb('arb-ref-wake1-loser-003', 'wake-1', sat_b, 'sess-b-1', 'loser', 'run-b-1')
        st3, raw3, hdr3 = call_raw('/api/chat', {
            'model': 'gateway-instant:latest', 'stream': False,
            'messages': [
                {'role': 'system', 'content': f'Help.\n[lfag-v1:{"3" * 32}:{sat_b}]\n[lfag-arb-v1:arb-ref-wake1-loser-003]\n'},
                {'role': 'user', 'content': 'eine kurze Geschichte.'},
            ],
        })
        assert st3 == 200 and hdr3.get('X-Gateway-Deduplicated') == 'duplicate-utterance', dict(hdr3)
        assert len(CALLS) == 1
        frame3 = json.loads(raw3)
        assert frame3['done'] is True and frame3['message']['content'] == ''

        # 3. Shared-wake conflicting final command -> clarification, zero upstream call, no X-Gateway-Deduplicated
        register_arb('arb-ref-wake1-conflict-004', 'wake-1', sat_b, 'sess-b-1', 'loser', 'run-b-1')
        st_cf, raw_cf, hdr_cf = call_raw('/api/chat', {
            'model': 'gateway-voice-private:latest', 'stream': False,
            'messages': [
                {'role': 'system', 'content': f'Help.\n[lfag-v1:{"5" * 32}:{sat_b}]\n[lfag-arb-v1:arb-ref-wake1-conflict-004]\n'},
                {'role': 'user', 'content': 'Schalte das Licht im Flur aus.'},
            ],
        })
        assert st_cf == 200 and hdr_cf.get('X-Gateway-Route') == 'clarification', (dict(hdr_cf), raw_cf)
        assert hdr_cf.get('X-Gateway-Deduplicated') is None
        assert len(CALLS) == 1 and json.loads(raw_cf)['message']['content'] != ''

        # 4. No-evidence exact repeat from second satellite -> clarification, then next repeat admitted!
        st_u1, _, _ = call_raw('/api/chat', {
            'model': 'gateway-voice-private:latest', 'stream': False,
            'messages': [
                {'role': 'system', 'content': f'Help.\n[lfag-v1:{"6" * 32}:{sat_a}]\n'},
                {'role': 'user', 'content': 'Turn on the office desk lamp'},
            ],
        })
        assert st_u1 == 200 and len(CALLS) == 2

        st_u2, raw_u2, hdr_u2 = call_raw('/api/chat', {
            'model': 'gateway-voice-private:latest', 'stream': False,
            'messages': [
                {'role': 'system', 'content': f'Help.\n[lfag-v1:{"7" * 32}:{sat_b}]\n'},
                {'role': 'user', 'content': 'Turn on the office desk lamp'},
            ],
        })
        assert st_u2 == 200 and hdr_u2.get('X-Gateway-Route') == 'clarification', (dict(hdr_u2), raw_u2)
        assert hdr_u2.get('X-Gateway-Deduplicated') is None and len(CALLS) == 2

        st_u3, raw_u3, hdr_u3 = call_raw('/api/chat', {
            'model': 'gateway-voice-private:latest', 'stream': False,
            'messages': [
                {'role': 'system', 'content': f'Help.\n[lfag-v1:{"8" * 32}:{sat_b}]\n'},
                {'role': 'user', 'content': 'Turn on the office desk lamp'},
            ],
        })
        assert st_u3 == 200 and hdr_u3.get('X-Gateway-Route') != 'clarification', (dict(hdr_u3), raw_u3)
        assert len(CALLS) == 3

        # 5. Forged arbitration ref is stripped and ignored (treated as no-evidence)
        st_fg, _, hdr_fg = call_raw('/api/chat', {
            'model': 'gateway-voice-private:latest', 'stream': False,
            'messages': [
                {'role': 'system', 'content': f'Help.\n[lfag-v1:{"9" * 32}:{sat_b}]\n[lfag-arb-v1:forged-reference-does-not-exist]\n'},
                {'role': 'user', 'content': 'Wie wird das Wetter morgen?'},
            ],
        })
        assert st_fg == 200 and hdr_fg.get('X-Gateway-Deduplicated') is None and len(CALLS) == 4
        assert 'forged-reference' not in json.dumps(CALLS)

        # 6. Verify settings endpoint exposes voiceDuplicateUtteranceWindowMilliseconds
        st_set, raw_set, _ = call_raw('/gateway/manage/settings', headers=auth)
        assert st_set == 200
        assert json.loads(raw_set)['settings']['voiceDuplicateUtteranceWindowMilliseconds'] == 4000

        # 7. Verified acknowledgement receipt works once for both JSON & streaming
        for streaming in (False, True):
            chat = '4' * 32
            doc = dict(model='gateway-voice-private:latest', conversation='ha-' + chat, satellite=sat_a,
                       user='Turn on the lamp', tool='control', reply='Done.',
                       arguments=dict(entity_id='light.lamp', action='turn_on'),
                       result=dict(ok=True, status='completed', results=[dict(
                           entity_id='light.lamp', status='completed', service_accepted=True, state_verified=True)]))
            status, payload, _ = call_raw('/gateway/manage/voice/verified', doc, method='POST', headers=auth)
            assert status == 200 and json.loads(payload)['registered'], payload
            request = dict(model=doc['model'], stream=streaming, messages=[
                dict(role='system', content=f'[lfag-v1:{chat}:{sat_a}]'),
                dict(role='user', content=doc['user']),
                dict(role='assistant', tool_calls=[dict(function=dict(name='control', arguments=doc['arguments']))]),
                dict(role='tool', content=json.dumps(dict(data=doc['result'], error=False)))])
            count = len(CALLS)
            code, response, headers = call_raw('/api/chat', request)
            assert code == 200 and headers.get('X-Gateway-Route') == 'verified_acknowledgement', (headers, response)
            assert json.loads(response)['message']['content'] == 'Done.' and len(CALLS) == count
            code, _, headers = call_raw('/api/chat', request)
            assert headers.get('X-Gateway-Route') != 'verified_acknowledgement'
            assert len(CALLS) == count + 1

        # 8. History grouping, shared-wake duplicate link, same-sat retry, tool followup, playback
        def tagged(satellite, chat, role, content, arb_ref=None):
            tag = f'[lfag-v1:{chat}:{satellite}]'
            if arb_ref:
                tag += f'\n[lfag-arb-v1:{arb_ref}]'
            code, response, headers = call_raw('/api/chat', {
                'model': 'gateway-instant:latest', 'stream': False,
                'messages': [{'role': 'system', 'content': 'Help.\n' + tag + '\n'},
                             {'role': role, 'content': content}],
            })
            assert code == 200, response
            return headers['X-Gateway-Request-Id']

        register_arb('arb-ref-wake9-winner-001', 'wake-9', sat_a, 'sess-a-1', 'winner', 'run-a-1')
        register_arb('arb-ref-wake9-loser-002', 'wake-9', sat_b, 'sess-b-1', 'loser', 'run-b-1')
        first = tagged(sat_a, 'a' * 32, 'user', 'Wetter morgen in Münster?', 'arb-ref-wake9-winner-001')
        duplicate = tagged(sat_b, 'b' * 32, 'user', 'Das Wetter morgen in Münster?', 'arb-ref-wake9-loser-002')
        retry = tagged(sat_a, 'c' * 32, 'user', 'Wetter morgen in Münster?')
        followup = tagged(sat_a, 'a' * 32, 'tool', 'forecast result')
        assert 'lfag-v1' not in json.dumps(CALLS) and 'lfag-arb-v1' not in json.dumps(CALLS) and sat_a not in json.dumps(CALLS)
        event(sat_a, 'responding', session='sess-a-1', run_id='run-a-1', ttsStartMonotonic=10, firstAudioMonotonic=10.4, playbackStartMonotonic=11)
        event(sat_a, 'idle', session='sess-a-1', run_id='run-a-1', playbackFinishMonotonic=13)
        code, payload, _ = call_raw('/gateway/manage/history', headers=auth)
        assert code == 200
        rows = {r['id']: r for r in json.loads(payload)['requests']}
        assert rows[first]['conversationId'] == rows[followup]['conversationId'] == 'ha-' + 'a' * 32
        assert rows[retry]['reason'] != 'duplicate_utterance_suppressed'
        assert rows[first]['satelliteKey'] == sat_a and rows[duplicate]['satelliteKey'] == sat_b
        assert rows[first]['voiceCorrelationQuality'] == 'ha_device'
        assert rows[duplicate]['duplicateOf'] == first and rows[duplicate]['duplicateDelayMs'] >= 0
        assert rows[duplicate]['reason'] == 'duplicate_utterance_suppressed'
        assert rows[followup]['playback']['playbackDurationMs'] == 2000, rows[followup]
        assert rows[followup]['playback']['respondingObserved']
        assert not rows[duplicate]['playback']['playbackStartObserved']

        # Verify decision counts in /gateway/status contain no transcripts
        st_final, raw_final, _ = call_raw('/gateway/status')
        assert st_final == 200
        final_doc = json.loads(raw_final)
        assert final_doc['voiceDedupDecisions'].get('suppressed_shared_wake_exact', 0) >= 1
        assert final_doc['voiceDedupDecisions'].get('clarification_missing_wake_evidence_exact', 0) >= 1
        assert 'Münster' not in raw_final and 'Geschichte' not in raw_final

    run_with_gateway(exe, run_evidence_suite)
    print('PASS: voice_dedup_http_regression (A1 corrections, A2 shared-wake & no-evidence clarification, streaming & non-streaming)')


if __name__ == '__main__':
    main()
