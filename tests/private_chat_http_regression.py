"""End-to-end HTTP regression for zero-log local-only private chat and /private UI."""
from __future__ import annotations

import http.server
import json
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

ROOT = pathlib.Path(__file__).resolve().parents[1]
G = 1024 ** 3
DIGEST = "8" * 64
LOCK = threading.Lock()
LOADED = {"qwen3:8b": 8192}
LOCAL_CALLS: list[dict] = []
LOCAL_HEADERS: list[dict[str, str]] = []
CLOUD_CALLS: list[dict] = []
FAIL_LOCAL_CHAT = [False]


class MockOllama(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def body(self):
        raw = read_request_body(self)
        return json.loads(raw) if raw else {}

    def reply(self, payload, status=200):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def do_GET(self):
        with LOCK:
            if self.path == "/api/tags":
                self.reply({"models": [{"name": "qwen3:8b", "size": 5 * G, "digest": DIGEST}]})
                return
            if self.path == "/api/ps":
                running = [
                    {"name": m, "size": 5 * G, "size_vram": 5 * G, "digest": DIGEST, "context_length": ctx}
                    for m, ctx in LOADED.items()
                ]
                self.reply({"models": running})
                return
        self.reply({"version": "0.9.0"})

    def do_POST(self):
        doc = self.body()
        if self.path == "/api/show":
            self.reply({
                "name": doc.get("model", ""),
                "capabilities": ["completion"],
                "details": {"parameter_size": "8B"},
                "model_info": {"mock.context_length": 32768},
            })
            return
        if self.path == "/api/generate" and doc.get("prompt", "") == "":
            model = doc["model"]
            with LOCK:
                LOADED[model] = doc.get("options", {}).get("num_ctx", 8192)
            self.reply({"done": True, "response": ""})
            return
        if self.path == "/api/chat":
            if FAIL_LOCAL_CHAT[0]:
                self.close_connection = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.connection.close()
                return
            with LOCK:
                LOCAL_CALLS.append(doc)
                LOCAL_HEADERS.append({k.lower(): v for k, v in self.headers.items()})
            stream = bool(doc.get("stream", True))
            if stream:
                frames = [
                    {"model": doc.get("model", "qwen3:8b"), "message": {"role": "assistant", "content": "Private "}, "done": False},
                    {"model": doc.get("model", "qwen3:8b"), "message": {"role": "assistant", "content": "local reply."}, "done": True, "prompt_eval_count": 12, "eval_count": 5},
                ]
                body = ("\n".join(json.dumps(f) for f in frames) + "\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
            else:
                self.reply({
                    "model": doc.get("model", "qwen3:8b"),
                    "message": {"role": "assistant", "content": "Private local reply."},
                    "done": True,
                    "prompt_eval_count": 12,
                    "eval_count": 5,
                })
            return
        if self.path == "/v1/chat/completions":
            with LOCK:
                LOCAL_CALLS.append(doc)
                LOCAL_HEADERS.append({k.lower(): v for k, v in self.headers.items()})
            self.reply({
                "id": "chatcmpl-local",
                "object": "chat.completion",
                "model": doc.get("model", "qwen3:8b"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Private OpenAI local reply."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 6, "total_tokens": 16},
            })
            return
        self.reply({"error": "unknown"}, 404)


class MockCloud(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_POST(self):
        doc = json.loads(read_request_body(self))
        with LOCK:
            CLOUD_CALLS.append(doc)
        data = json.dumps({
            "id": "chatcmpl-cloud",
            "object": "chat.completion",
            "model": doc.get("model", "cloud-fast"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "Cloud reply."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run():
    exe = sys.argv[1] if len(sys.argv) > 1 else None
    local = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockOllama)
    cloud = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockCloud)
    threading.Thread(target=local.serve_forever, daemon=True).start()
    threading.Thread(target=cloud.serve_forever, daemon=True).start()

    gw_port = free_port()
    base = f"http://127.0.0.1:{gw_port}"
    mgmt_token = "private-chat-mgmt-token-1234567890"
    agent_token = "private-chat-agent-token-123456789"
    admin = {"Authorization": f"Bearer {mgmt_token}"}
    agent_hdr = {"Authorization": f"Bearer {agent_token}"}

    def call(path, body=None, method="GET", headers=None):
        data = json.dumps(body).encode() if body is not None else None
        hdrs = dict(headers or {})
        if data is not None and "Content-Type" not in hdrs:
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read(), dict(resp.headers.items())
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers.items())

    def call_json(path, body=None, method="GET", headers=None):
        st, raw, hdr = call(path, body, method, headers)
        return st, (json.loads(raw) if raw else {}), hdr

    with tempfile.TemporaryDirectory(prefix="private-chat-e2e-") as td:
        tmp = pathlib.Path(td)
        cfg = {
            "Urls": base,
            "Gateway": {
                "Upstream": f"http://127.0.0.1:{local.server_port}/",
                "Mac": "AA:BB:CC:DD:EE:FF",
                "Broadcast": "127.0.0.1",
                "CacheDirectory": str(tmp / "cache"),
                "AllowedNetworks": ["127.0.0.0/8"],
            },
            "Management": {
                "Token": mgmt_token,
                "StateFile": str(tmp / "settings.json"),
                "UsageFile": str(tmp / "usage.json"),
                "HistoryFile": str(tmp / "history.db"),
                "PricingFile": str(tmp / "pricing.json"),
            },
            "PowerAgent": {"Token": agent_token},
            "Routing": {
                "LocalModel": "qwen3:8b",
                "CloudEnabled": True,
                "CloudEndpoint": f"http://127.0.0.1:{cloud.server_port}/v1/chat/completions",
                "CloudModel": "cloud-fast",
                "CloudApiKey": "sk-test-private-chat",
                "ReadinessPollSeconds": 1,
            },
        }
        cfg_file = tmp / "appsettings.json"
        cfg_file.write_text(json.dumps(cfg), encoding="utf-8")

        cmd = [exe] if exe else ["dotnet", "run", "--project", str(ROOT / "LocalFirstAiGateway.csproj"), "--configuration", "Release", "--no-build"]
        proc = subprocess.Popen(
            cmd + [f"--contentRoot={tmp}"],
            cwd=str(tmp),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        stop = threading.Event()
        external_gpu = [0]

        def report_gpu():
            while not stop.is_set():
                try:
                    call("/gateway/agent/gpu-attribution", {
                        "reliable": True,
                        "externalPercent": external_gpu[0],
                        "managedOllamaPercent": 0,
                        "vramTotalBytes": 16 * G,
                        "vramUsedBytes": 5 * G,
                    }, "POST", agent_hdr)
                except Exception:
                    pass
                stop.wait(0.5)

        try:
            until(lambda: call("/health")[0] == 200, 30)
            threading.Thread(target=report_gpu, daemon=True).start()

            # Enable history + content capture + desktop protection to prove zero-log bypasses ALL of them.
            st, doc, _ = call_json("/gateway/manage/settings", headers=admin)
            assert st == 200
            s = doc["settings"]
            s["historyEnabled"] = True
            s["historyContentEnabled"] = True
            s["desktopProtectionEnabled"] = True
            s["externalGpuThresholdPercent"] = 70
            s["desktopRecoverySeconds"] = 1
            s["cloudEnabled"] = True
            st, _, _ = call_json("/gateway/manage/settings", {"revision": doc["revision"], "settings": s}, "PUT", admin)
            assert st == 200

            until(lambda: (
                (st_doc := call_json("/gateway/status")[1]).get("localModelReady") is True
                and not st_doc.get("desktopProtection", {}).get("blockLocal", True)
            ), 20)

            # 1. Verify /private and /private/ UI & strict headers.
            for ui_path in ("/private", "/private/"):
                st, raw, hdr = call(ui_path)
                assert st == 200, f"{ui_path} returned {st}"
                html = raw.decode("utf-8")
                hdr_lower = {k.lower(): v for k, v in hdr.items()}
                assert "text/html" in hdr_lower.get("content-type", "")
                assert "no-store" in hdr_lower.get("cache-control", "")
                assert hdr_lower.get("referrer-policy") == "no-referrer"
                assert hdr_lower.get("x-frame-options") == "DENY"
                assert "connect-src 'self'" in hdr_lower.get("content-security-policy", "")
                assert "X-Gateway-Privacy" in html and "zero-log" in html
                assert 'id="reasoningSelect"' in html and "requestBody.think = true" in html and "requestBody.think = false" in html
                for forbidden in ("localStorage", "sessionStorage", "indexedDB", "document.cookie"):
                    assert forbidden not in html, f"/private must not reference {forbidden}"

            # 2. Zero-log local chat: succeeds locally, zero history rows, zero request ID, zero logs,
            #    header stripped upstream, anonymous daily usage still incremented.
            _, stats_before, _ = call_json("/gateway/statistics")
            attempts_before = stats_before["today"]["local"]["attempts"]
            successes_before = stats_before["today"]["local"]["successes"]

            secret_phrase = "ULTRA_SECRET_ZERO_LOG_MARKER_987654"
            st, raw, hdr = call("/api/chat", {
                "model": "gateway-private-interactive:latest",
                "stream": True,
                "think": False,
                "messages": [{"role": "user", "content": secret_phrase}],
            }, "POST", {"X-Gateway-Privacy": "zero-log", "X-Gateway-Priority": "interactive"})
            assert st == 200, f"Expected 200 for zero-log chat, got {st}: {raw}"
            assert LOCAL_CALLS[-1].get("think") is False, f"Expected think=False forwarded locally, got {LOCAL_CALLS[-1]}"
            hdr_lower = {k.lower(): v for k, v in hdr.items()}
            assert hdr_lower.get("x-gateway-route") == "local"
            assert hdr_lower.get("x-gateway-privacy-scope") == "zero-log"
            assert "no-store" in hdr_lower.get("cache-control", "")
            assert "x-gateway-request-id" not in hdr_lower, f"Must not emit X-Gateway-Request-Id: {hdr_lower}"
            assert "Private " in raw.decode("utf-8") and "local reply." in raw.decode("utf-8")
            assert len(CLOUD_CALLS) == 0
            assert "x-gateway-privacy" not in LOCAL_HEADERS[-1], "X-Gateway-Privacy must not be forwarded upstream"

            # Verify zero rows in RequestHistory.
            st, hist, _ = call_json("/gateway/manage/history", headers=admin)
            assert st == 200 and len(hist["requests"]) == 0, f"Expected 0 history rows, got {hist}"

            # Verify secret marker never appears in gateway logs.
            st, logs, _ = call_json("/gateway/manage/logs?source=gateway", headers=admin)
            assert st == 200
            for entry in logs.get("entries", []):
                assert secret_phrase not in entry.get("message", ""), f"Secret leaked into logs: {entry}"

            # Verify anonymous daily local usage totals ARE still counted.
            _, stats_after, _ = call_json("/gateway/statistics")
            assert stats_after["today"]["local"]["attempts"] == attempts_before + 1
            assert stats_after["today"]["local"]["successes"] == successes_before + 1

            # 4. Zero-log also works with /v1/chat/completions and raw local models with zero history.
            st, raw, hdr = call("/v1/chat/completions", {
                "model": "qwen3:8b",
                "stream": False,
                "messages": [{"role": "user", "content": secret_phrase}],
            }, "POST", {"X-Gateway-Privacy": "zero-log"})
            assert st == 200, f"Expected 200 for /v1/chat/completions zero-log, got {st}"
            hdr_lower = {k.lower(): v for k, v in hdr.items()}
            assert hdr_lower.get("x-gateway-privacy-scope") == "zero-log"
            assert "x-gateway-request-id" not in hdr_lower
            st, hist, _ = call_json("/gateway/manage/history", headers=admin)
            assert st == 200 and len(hist["requests"]) == 0, f"Expected 0 history rows after raw model, got {hist}"

            # 5. Zero-log rejects deferred eventually profile (which persists prompts to disk).
            st, _, _ = call("/api/chat", {
                "model": "gateway-eventually:latest",
                "stream": False,
                "messages": [{"role": "user", "content": secret_phrase}],
            }, "POST", {"X-Gateway-Privacy": "zero-log"})
            assert st == 400, f"Expected 400 for zero-log + eventually, got {st}"

            # 6. Zero-log NEVER falls back to cloud even on a cloud-capable profile when desktop is protected.
            external_gpu[0] = 95
            until(lambda: call_json("/gateway/status")[1]["desktopProtection"]["blockLocal"])

            st, _, hdr = call("/api/chat", {
                "model": "gateway-interactive:latest",
                "stream": False,
                "messages": [{"role": "user", "content": secret_phrase}],
            }, "POST", {"X-Gateway-Privacy": "zero-log"})
            assert st == 503, f"Zero-log must fail closed locally when desktop protected, got {st}"
            assert hdr.get("X-Gateway-Privacy-Scope") == "zero-log"
            assert len(CLOUD_CALLS) == 0, f"Zero cloud calls allowed in zero-log mode, got {len(CLOUD_CALLS)}"
            st, hist, _ = call_json("/gateway/manage/history", headers=admin)
            assert st == 200 and len(hist["requests"]) == 0, f"Failed zero-log turn must not write history: {hist}"

            # Control check: normal request on same profile DOES route to cloud and writes history.
            st, _, hdr = call("/api/chat", {
                "model": "gateway-interactive:latest",
                "stream": False,
                "messages": [{"role": "user", "content": "normal non-private check"}],
            }, "POST")
            assert st == 200 and hdr.get("X-Gateway-Route") == "cloud"
            assert len(CLOUD_CALLS) == 1
            until(lambda: len(call_json("/gateway/manage/history", headers=admin)[1]["requests"]) == 1)

            # 7. Upstream failure during zero-log must NOT log warning to LogRingBuffer or add history.
            external_gpu[0] = 0
            until(lambda: not call_json("/gateway/status")[1]["desktopProtection"]["blockLocal"])
            _, logs_before_err, _ = call_json("/gateway/manage/logs?source=gateway", headers=admin)
            err_warn_before = sum(1 for e in logs_before_err.get("entries", []) if "Upstream request failed" in e.get("message", ""))
            FAIL_LOCAL_CHAT[0] = True
            st, _, hdr = call("/api/chat", {
                "model": "gateway-private-interactive:latest",
                "stream": False,
                "messages": [{"role": "user", "content": secret_phrase}],
            }, "POST", {"X-Gateway-Privacy": "zero-log"})
            FAIL_LOCAL_CHAT[0] = False
            assert st == 502, f"Expected 502 on upstream failure, got {st}"
            _, logs_after_err, _ = call_json("/gateway/manage/logs?source=gateway", headers=admin)
            err_warn_after = sum(1 for e in logs_after_err.get("entries", []) if "Upstream request failed" in e.get("message", ""))
            assert err_warn_after == err_warn_before, "Zero-log upstream failure must not write gateway warning log"
            st, hist, _ = call_json("/gateway/manage/history", headers=admin)
            assert st == 200 and len(hist["requests"]) == 1, f"Expected only the 1 normal control row, got {hist}"

            # 8. Invalid X-Gateway-Privacy header returns 400.
            st, _, _ = call("/api/chat", {
                "model": "qwen3:8b",
                "stream": False,
                "messages": [{"role": "user", "content": "hi"}],
            }, "POST", {"X-Gateway-Privacy": "invalid-mode"})
            assert st == 400, f"Expected 400 for invalid privacy header, got {st}"

            print("Private chat zero-log E2E HTTP regression passed.")
        finally:
            stop.set()
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            local.shutdown()
            cloud.shutdown()


if __name__ == "__main__":
    run()
