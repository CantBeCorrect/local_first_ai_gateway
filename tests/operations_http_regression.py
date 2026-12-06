"""Exercise maintenance, authenticated waiting-queue mutations, and cancellation without cloud replay."""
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
import urllib.error
import urllib.request
from http_regression import until
from hybrid_regression import Local, Cloud, ready, hold_started, allow_hold, allow_warm, cloud_calls

TOKEN = 'operations-test-' + 'x'*40


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    local = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Local)
    cloud = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Cloud)
    for server in (local, cloud):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    ready.set(); allow_warm.set()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); url = f'http://127.0.0.1:{sock.getsockname()[1]}'
    def call(path, body=None, method=None, auth=True):
        headers = {'Content-Type': 'application/json'}
        if auth: headers['Authorization'] = 'Bearer ' + TOKEN
        req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(), headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())
    def manage(path, auth=True): return call('/gateway/manage/' + path, method='POST', auth=auth)
    def infer(alias, prompt): return call('/api/generate', {'model': alias, 'prompt': prompt, 'stream': False})
    def queue(): return call('/gateway/queue')[1]
    with tempfile.TemporaryDirectory() as temp:
        path = pathlib.Path(temp)
        env = dict(os.environ, ASPNETCORE_ENVIRONMENT='Production', Urls=url,
                   Gateway__Upstream=f'http://127.0.0.1:{local.server_port}/', Gateway__Mac='02:00:00:00:00:01',
                   Gateway__Broadcast='127.0.0.1', Gateway__CacheDirectory=str(path/'cache'), Management__Token=TOKEN,
                   Routing__LocalModel='fake:latest', Routing__CloudEnabled='true', Routing__CloudModel='mock-cloud',
                   Routing__CloudApiKey='mock-only', Routing__CloudEndpoint=f'http://127.0.0.1:{cloud.server_port}/v1/chat/completions',
                   Routing__Profiles__balanced__LocalWaitSeconds='120')
        with open(path/'gateway.log', 'w+') as log:
            proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                until(lambda: call('/health')[0] == 200)
                until(lambda: queue()['localModelReady'])
                assert manage('queue/clear', auth=False)[0] == 401
                assert manage('maintenance/start', auth=False)[0] == 401
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    active = pool.submit(infer, 'fake:latest', 'hold')
                    try:
                        assert hold_started.wait(5)
                        waiting = pool.submit(infer, 'gateway-balanced:latest', 'cancel this')
                        until(lambda: queue()['queue'] == 1)
                        row = queue()['waiting'][0]
                        assert row['allowCloud'] is True
                        assert manage(f"queue/{row['id']}/priority/interactive")[0] == 200
                        assert queue()['waiting'][0]['priority'] == 'interactive'
                        assert queue()['waiting'][0]['allowCloud'] is True
                        assert manage('deployment/prepare')[0] == 409
                        assert manage('maintenance/start')[0] == 200
                        assert infer('gateway-instant:latest', 'blocked')[0] == 503
                        assert manage(f"queue/{row['id']}/cancel")[0] == 200
                        assert waiting.result(timeout=5)[0] == 409
                        assert not cloud_calls, 'Cancelled or blocked request reached the cloud'
                        assert queue()['activeRequest'] is not None
                        assert manage('maintenance/stop')[0] == 200
                    finally:
                        allow_hold.set()
                    assert active.result(timeout=10)[0] == 200
                until(lambda: not queue()['active'])
                status, lease = manage('deployment/prepare'); assert status == 200
                assert manage('deployment/prepare')[0] == 409
                assert infer('gateway-instant:latest', 'blocked')[0] == 503
                assert manage('deployment/release/' + lease['leaseId']) == (200, {'released': True})
                assert infer('gateway-instant:latest', 'now local')[0] == 200
                assert not cloud_calls
                assert manage('deployment/poll') == (200, {'check': True})
                assert manage('deployment/poll') == (200, {'check': False})
                assert manage('deployment/check') == (200, {'requested': True})
                assert manage('deployment/poll') == (200, {'check': True})
                assert call('/gateway/manage/pricing')[0] == 200
                print('Operations HTTP regression passed.')
            except BaseException:
                log.seek(0); print(log.read(), file=sys.stderr); raise
            finally:
                allow_hold.set(); proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait()
                for server in (local, cloud): server.shutdown(); server.server_close()

if __name__ == '__main__': main()
