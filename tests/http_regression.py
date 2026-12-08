"""Exercise published gateway against a fake local Ollama HTTP server (no GPU/WOL)."""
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

started = threading.Event()
release = threading.Event()
order = []


class Upstream(http.server.BaseHTTPRequestHandler):
    def respond(self, payload, content_type="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.respond(b'{"version":"test","models":[]}')

    def do_POST(self):
        raw = read_request_body(self)
        prompt = json.loads(raw)["prompt"]
        order.append(prompt)
        if prompt == "hold":
            started.set()
            if not release.wait(20):
                self.send_error(500)
                return
        self.respond(b'{"response":"first","done":false}\n{"done":true}\n', "application/x-ndjson")

    def log_message(self, *_):
        pass


def until(predicate, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.05)
    raise AssertionError("Condition timed out")


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"

    def call(path, body=None, priority=None):
        headers = {} if body is None else {"Content-Type": "application/json"}
        if priority is not None:
            headers["X-Gateway-Priority"] = priority
        req = urllib.request.Request(url + path, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=25) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            return error.code, error.read(), error.headers

    def queue():
        status, body, _ = call("/gateway/queue")
        assert status == 200
        return json.loads(body)

    def infer(name, priority=None):
        return call("/api/generate", json.dumps({"model": "fake", "prompt": name}).encode(), priority)

    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, ASPNETCORE_ENVIRONMENT="Production", Urls=url,
                   Gateway__Upstream=f"http://127.0.0.1:{upstream.server_port}/",
                   Gateway__Mac="02:00:00:00:00:01", Gateway__Broadcast="127.0.0.1",
                   Gateway__CacheDirectory=temp, Gateway__QueueLimit="2",
                   Gateway__DefaultPriority="normal", Gateway__PriorityAgingSeconds="300")
        with open(pathlib.Path(temp) / "gateway.log", "w+") as log:
            process = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                until(lambda: call("/health")[0] == 200)
                assert call("/api/tags")[2]["X-Gateway-Cache"] == "MISS"
                assert call("/api/tags")[2]["X-Gateway-Cache"] == "HIT"
                assert infer("invalid", "unknown")[0] == 400
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    try:
                        first = pool.submit(infer, "hold")
                        assert started.wait(10)
                        low = pool.submit(infer, "low", "background")
                        until(lambda: queue()["queue"] == 1)
                        high = pool.submit(infer, "high", "interactive")
                        until(lambda: queue()["queue"] == 2)
                        snap = queue()
                        assert snap["activeRequest"]["stage"] == "forwarding"
                        assert [x["priority"] for x in snap["waiting"]] == ["interactive", "background"]
                        assert "prompt" not in json.dumps(snap)
                        assert infer("rejected")[0] == 429
                        status = json.loads(call("/gateway/status")[1])
                        assert status["active"] and status["queue"] == 2
                        release.set()
                        for future in (first, high, low):
                            status, body, headers = future.result(timeout=10)
                            assert status == 200 and body == b'{"response":"first","done":false}\n{"done":true}\n'
                            assert headers["X-Gateway-Request-Id"]
                        assert order == ["hold", "high", "low"], order
                        until(lambda: not queue()["active"] and queue()["queue"] == 0)
                    finally:
                        release.set()
                print("HTTP regression tests passed.")
            except BaseException:
                log.seek(0)
                print(log.read(), file=sys.stderr)
                raise
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                upstream.shutdown()
                upstream.server_close()


if __name__ == "__main__":
    main()
