"""Saturated Instant reserve, non-destructive tail displacement and restoration.
Run against the published gateway. Only loopback mock Ollama is contacted.
"""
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


class Local(http.server.BaseHTTPRequestHandler):
    # Use fully framed persistent responses instead of the default HTTP/1.0
    # close-after-response fixture. The gateway reuses upstream connections;
    # an abrupt mock close must not be mistaken for a scheduler regression.
    protocol_version = 'HTTP/1.1'
    calls = []
    hold = threading.Event()
    first_voice = threading.Event()

    def log_message(self, *_):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError) as error:
            print(f"Mock Ollama response interrupted: {self.command} {self.path}: {error!r}", file=sys.stderr, flush=True)

    def do_GET(self):
        if self.path in ('/api/ps', '/api/tags'):
            self.reply({'models': [{'name': 'fake:latest', 'model': 'fake:latest'}]})
        else:
            self.reply({'version': 'mock'})

    def do_POST(self):
        if self.headers.get('Transfer-Encoding', '').lower() == 'chunked':
            data = bytearray()
            while True:
                line = self.rfile.readline(128)
                if not line:
                    raise IOError('unexpected end of chunked request')
                size = int(line.split(b';', 1)[0].strip(), 16)
                if not size:
                    while self.rfile.readline(1024) not in (b'\r\n', b'\n', b''):
                        pass
                    break
                data += self.rfile.read(size)
                assert self.rfile.read(2) == b'\r\n'
                assert len(data) < 1024**2
        else:
            data = self.rfile.read(int(self.headers['Content-Length']))
        body = json.loads(data)
        if self.path == '/api/show':
            self.reply({'capabilities': ['completion']})
            return
        prompt = body.get('prompt', '')
        if prompt:
            Local.calls.append(prompt)
        if prompt == 'hold':
            assert Local.hold.wait(35), 'hold gate was not released'
        if prompt == 'instant1':
            assert Local.first_voice.wait(35), 'voice gate was not released'
        self.reply({'model': 'fake:latest', 'done': True, 'response': prompt, 'eval_count': 1})


def until(fn, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if fn():
                return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(.05)
    raise AssertionError('condition did not become true')


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Local)
    threading.Thread(target=local.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
    admin = 'queue-http-regression-' + 'k' * 40

    def call(path, body=None, headers=None, method=None):
        req = urllib.request.Request(url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={'Content-Type': 'application/json', **(headers or {})}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                return response.status, json.loads(response.read()), response.headers
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read()), error.headers

    def infer(prompt, priority):
        return call('/api/generate', {'model': 'fake:latest', 'prompt': prompt, 'stream': False},
                    {'X-Gateway-Priority': priority, 'X-Gateway-Privacy': 'local-only'})

    def queue():
        return call('/gateway/queue')[1]

    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, ASPNETCORE_ENVIRONMENT='Production', Urls=url,
            Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/',
            Gateway__Mac='02:00:00:00:00:01', Gateway__Broadcast='127.0.0.1',
            Gateway__CacheDirectory=str(pathlib.Path(temp)/'cache'), Management__Token=admin,
            Gateway__QueueLimit='2', Gateway__PriorityAgingSeconds='3600',
            Routing__LocalModel='fake:latest', Routing__CloudEnabled='false')
        with open(pathlib.Path(temp)/'gateway.log', 'w+') as log:
            proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                until(lambda: call('/health')[0] == 200)
                until(lambda: not queue()['active'])
                hdr = {'Authorization': 'Bearer ' + admin}
                code, doc, _ = call('/gateway/manage/settings', headers=hdr)
                assert code == 200, doc
                doc['settings'].update(queueLimit=2, instantQueueReserve=3, preemptBufferedForInstant=False, preemptDeferredForInstant=False, desktopProtectionEnabled=False, priorityAgingSeconds=3600)
                code, result, _ = call('/gateway/manage/settings', {'revision':doc['revision'], 'settings':doc['settings']}, hdr, 'PUT')
                assert code == 200, result
                with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                    try:
                        active = pool.submit(infer, 'hold', 'instant')
                        until(lambda: 'hold' in Local.calls)
                        older = pool.submit(infer, 'older', 'background')
                        until(lambda: queue()['queue'] == 1)
                        older_snapshot = queue()['waiting'][0]
                        newer = pool.submit(infer, 'newer', 'background')
                        until(lambda: queue()['queue'] == 2)
                        newer_snapshot = queue()['waiting'][1]
                        voices = []
                        for n in range(1, 6):
                            voices.append(pool.submit(infer, f'instant{n}', 'instant'))
                            until(lambda: queue()['queue'] == n + 2)
                            state = queue()
                            assert state['readyQueue'] == min(5, n+2), state
                            assert state['displacedQueue'] == max(0, n-3), state
                            if n == 4:
                                assert [r['id'] for r in state['waiting'] if r['stage']=='displaced_waiting'] == [newer_snapshot['id']], state
                                assert not newer.done() and not older.done()
                        assert infer('rejected-instant', 'instant')[0] == 429
                        assert infer('rejected-ordinary', 'interactive')[0] == 429
                        assert queue()['instantRejections'] == 1
                        Local.hold.set()
                        until(lambda: 'instant1' in Local.calls)
                        restored = queue()
                        assert restored['instantRestorations'] == 1 and restored['displacedQueue'] == 1, restored
                        older_restored = next(r for r in restored['waiting'] if r['id']==older_snapshot['id'])
                        assert older_restored['stage']=='queued' and older_restored['enqueuedAt']==older_snapshot['enqueuedAt'], restored
                        assert not older_restored['allowCloud'] and older_restored['waitSeconds']>=older_snapshot['waitSeconds']
                        assert not older.done() and not newer.done()
                    finally:
                        Local.hold.set()
                        Local.first_voice.set()
                    expected = ['hold', 'instant1', 'instant2', 'instant3', 'instant4', 'instant5', 'older', 'newer']
                    for prompt, task in zip(expected, [active, *voices, older, newer], strict=True):
                        code, body, headers = task.result(timeout=15)
                        assert code == 200, (prompt, code, body, headers.get('X-Gateway-Request-Id'), list(Local.calls))
                        assert body.get('done') is True and body.get('response') == prompt, (prompt, body)
                    assert older.result()[2]['X-Gateway-Request-Id'] == older_snapshot['id']
                    assert newer.result()[2]['X-Gateway-Request-Id'] == newer_snapshot['id']
                assert Local.calls == expected, Local.calls
                until(lambda: not queue()['active'])
                final = queue()
                assert final['queue']==final['displacedQueue']==final['readyQueue']==0 and final['instantDisplacements']==final['instantRestorations']==2, final
                print('Instant queue reserve, tail displacement, automatic restoration and private FIFO regression passed.')
            except BaseException:
                print(f"Mock Ollama prompts received: {Local.calls!r}", file=sys.stderr)
                log.seek(0)
                print(log.read(), file=sys.stderr)
                raise
            finally:
                Local.hold.set()
                Local.first_voice.set()
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                local.shutdown()
                local.server_close()


if __name__ == '__main__':
    main()
