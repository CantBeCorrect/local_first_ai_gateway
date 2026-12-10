"""v1.7.0 Option 1 Dynamic Tainting end-to-end HTTP regression against the real gateway binary."""
from __future__ import annotations

import importlib.util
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

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCOPE_PATH = ROOT / "custom_components" / "local_first_ai_gateway" / "dynamic_entities" / "scope.py"
_scope_spec = importlib.util.spec_from_file_location("dyn_scope_e2e", SCOPE_PATH)
scope_mod = importlib.util.module_from_spec(_scope_spec)
sys.modules["dyn_scope_e2e"] = scope_mod
_scope_spec.loader.exec_module(scope_mod)

G = 1024 ** 3
DIGEST_VOICE = "7" * 64
LOCK = threading.Lock()
LOADED = {"qwen3.5:9b-mtp-q4_K_M": 16384}
LOCAL_CALLS: list[dict] = []
CLOUD_CALLS: list[dict] = []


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
                self.reply({"models": [{"name": "qwen3.5:9b-mtp-q4_K_M", "size": 6 * G, "digest": DIGEST_VOICE}]})
                return
            if self.path == "/api/ps":
                running = [
                    {"name": m, "size": 6 * G, "size_vram": 6 * G, "digest": DIGEST_VOICE, "context_length": ctx}
                    for m, ctx in LOADED.items()
                ]
                self.reply({"models": running})
                return
        self.reply({"version": "0.9.0"})

    def do_POST(self):
        doc = self.body()
        if self.path == "/api/show":
            model = doc.get("model", "")
            self.reply({
                "name": model,
                "capabilities": ["completion", "tools"],
                "details": {"parameter_size": "9B"},
                "model_info": {"mock.context_length": 32768},
            })
            return
        if self.path == "/api/generate" and doc.get("prompt", "") == "":
            model = doc["model"]
            with LOCK:
                LOADED[model] = doc.get("options", {}).get("num_ctx", 16384)
            self.reply({"done": True, "response": ""})
            return
        if self.path == "/api/chat":
            with LOCK:
                LOCAL_CALLS.append(doc)
            msgs = doc.get("messages", [])
            last = msgs[-1] if msgs else {}
            stream = bool(doc.get("stream", False))

            if last.get("role") == "tool":
                reply_msg = {"role": "assistant", "content": "Der Status wurde lokal geprüft."}
            elif "Haustür" in str(last.get("content", "")) or "front_door" in str(last.get("content", "")):
                reply_msg = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call_priv_1",
                        "function": {
                            "name": "get_entity_states",
                            "arguments": {"entity_ids": ["lock.front_door"]},
                        },
                    }],
                }
            else:
                reply_msg = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call_pub_1",
                        "function": {
                            "name": "get_entity_states",
                            "arguments": {"entity_ids": ["light.kitchen"]},
                        },
                    }],
                }

            if not stream:
                self.reply({
                    "model": doc["model"],
                    "message": reply_msg,
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 20,
                    "eval_count": 10,
                })
                return

            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Connection", "close")
            self.end_headers()
            frames = [
                {"model": doc["model"], "message": reply_msg, "done": False},
                {"model": doc["model"], "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop", "prompt_eval_count": 20, "eval_count": 10},
            ]
            for frame in frames:
                self.wfile.write((json.dumps(frame) + "\n").encode())
                self.wfile.flush()


class MockCloud(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_POST(self):
        doc = json.loads(read_request_body(self))
        with LOCK:
            CLOUD_CALLS.append(doc)
        msgs = doc.get("messages", [])
        last_text = str(msgs[-1].get("content", "")) if msgs else ""
        if "Haustür" in last_text or "front_door" in last_text:
            msg = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "cloud_call_1",
                    "type": "function",
                    "function": {
                        "name": "get_entity_states",
                        "arguments": json.dumps({"entity_ids": ["lock.front_door"]}),
                    },
                }],
            }
        else:
            msg = {"role": "assistant", "content": "Cloud fallback response."}
        payload = json.dumps({
            "id": "chatcmpl-mock",
            "model": "mock-cloud",
            "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 8},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        self.wfile.flush()


class MockServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64


def read_ndjson_chat(raw_bytes: bytes) -> dict:
    msg = {"role": "assistant", "content": "", "tool_calls": []}
    for line in raw_bytes.decode("utf-8").splitlines():
        if not line.strip():
            continue
        frame = json.loads(line)
        m = frame.get("message") or {}
        if m.get("content"):
            msg["content"] += m["content"]
        if m.get("tool_calls"):
            msg["tool_calls"].extend(m["tool_calls"])
    return msg


def run():
    exe = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "bin" / "Release" / "net10.0" / "LocalFirstAiGateway.exe"
    if not exe.exists():
        raise SystemExit(f"Gateway binary not found: {exe}")

    local = MockServer(("127.0.0.1", 0), MockOllama)
    cloud = MockServer(("127.0.0.1", 0), MockCloud)
    threading.Thread(target=local.serve_forever, daemon=True).start()
    threading.Thread(target=cloud.serve_forever, daemon=True).start()

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    admin = "v17-dyn-admin-token-12345678901234567890"
    agent = "v17-dyn-agent-token-12345678901234567890"

    def call(path, body=None, method=None, token=None):
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = "Bearer " + token
        req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(), headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return res.status, res.read(), res.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def call_json(path, body=None, method=None, token=None):
        st, raw, hdrs = call(path, body, method, token)
        return st, (json.loads(raw) if raw else {}), hdrs

    def update(fn):
        until(lambda: not call_json("/gateway/queue")[1]["active"])
        doc = call_json("/gateway/manage/settings", token=admin)[1]
        fn(doc["settings"])
        return call_json("/gateway/manage/settings", {"revision": doc["revision"], "settings": doc["settings"]}, "PUT", admin)

    external_gpu = [0]
    stop = threading.Event()

    def telemetry_loop():
        while not stop.is_set():
            try:
                call_json("/gateway/agent/gpu-attribution", {
                    "reliable": True,
                    "externalPercent": external_gpu[0],
                    "managedOllamaPercent": 0,
                    "vramTotalBytes": 16 * G,
                    "vramUsedBytes": 6 * G,
                }, token=agent)
            except OSError:
                pass
            stop.wait(0.2)

    tools_schema = [{
        "type": "function",
        "function": {
            "name": "get_entity_states",
            "parameters": {
                "type": "object",
                "required": ["entity_ids"],
                "additionalProperties": False,
                "properties": {"entity_ids": {"type": "array", "items": {"type": "string"}}},
            },
        },
    }]

    with tempfile.TemporaryDirectory() as td:
        env = dict(
            os.environ,
            ASPNETCORE_ENVIRONMENT="Production",
            Urls=url,
            Gateway__Upstream=f"http://127.0.0.1:{local.server_port}/",
            Gateway__Mac="02:00:00:00:00:01",
            Gateway__Broadcast="127.0.0.1",
            Gateway__CacheDirectory=str(pathlib.Path(td) / "cache"),
            Management__Token=admin,
            PowerAgent__Token=agent,
            Routing__LocalModel="qwen3.5:9b-mtp-q4_K_M",
            Routing__CloudEnabled="true",
            Routing__CloudModel="mock-cloud",
            Routing__CloudApiKey="mock-only",
            Routing__CloudEndpoint=f"http://127.0.0.1:{cloud.server_port}/v1/chat/completions",
            Gateway__WakeEnabled="true",
            Gateway__WakeTimeoutSeconds="2",
            Gateway__ProbeTimeoutSeconds="1",
        )
        with open(pathlib.Path(td) / "gateway.log", "w+") as log:
            proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            threading.Thread(target=telemetry_loop, daemon=True).start()
            try:
                until(lambda: call_json("/health")[0] == 200)
                until(lambda: call_json("/gateway/queue")[1]["localModelReady"])

                def configure(s):
                    s.update(
                        desktopProtectionEnabled=True,
                        desktopRecoverySeconds=0,
                        gpuAttributionMaxAgeSeconds=8,
                        localPoolColdLoadPlans=f"qwen3.5:9b-mtp-q4_K_M@16384@6144@{DIGEST_VOICE}",
                    )
                    s["profiles"]["voice"]["localModelOverride"] = "qwen3.5:9b-mtp-q4_K_M"

                st, _, _ = update(configure)
                assert st == 200
                until(lambda: call_json("/gateway/status")[1]["desktopProtection"]["state"] == "available")

                # Scenario 4: Auth and input validation on /gateway/manage/tool-route-check
                st_unauth, _, _ = call_json("/gateway/manage/tool-route-check", {"fingerprint": "a" * 64}, "POST")
                assert st_unauth == 401, f"Expected 401 unauth, got {st_unauth}"
                st_bad, _, _ = call_json("/gateway/manage/tool-route-check", {"fingerprint": "bad"}, "POST", admin)
                assert st_bad == 400, f"Expected 400 invalid fp, got {st_bad}"
                st_big, _, _ = call("/gateway/manage/tool-route-check", {"fingerprint": "a" * 600}, "POST", admin)
                assert st_big == 413, f"Expected 413 oversized, got {st_big}"

                # Scenario 1: Local tool call -> tool-route-check=="local" -> tainted follow-up disables cloud forever in conversation
                with LOCK:
                    LOCAL_CALLS.clear()
                    CLOUD_CALLS.clear()

                t1_msgs = [{"role": "user", "content": "Ist die Haustür abgeschlossen?"}]
                st1, raw1, hdr1 = call("/api/chat", {
                    "model": "gateway-voice:latest",
                    "stream": True,
                    "messages": t1_msgs,
                    "tools": tools_schema,
                }, "POST")
                assert st1 == 200, f"Turn 1 Round 1 failed: {st1} {raw1}"
                assert hdr1.get("X-Gateway-Route") == "local"
                assistant_calls = read_ndjson_chat(raw1)
                assert assistant_calls["tool_calls"], assistant_calls
                assert len(CLOUD_CALLS) == 0

                fp_lock = scope_mod.tool_call_fingerprint("get_entity_states", {"entity_ids": ["lock.front_door"]})
                st_chk1, chk1, _ = call_json("/gateway/manage/tool-route-check", {"fingerprint": fp_lock}, "POST", admin)
                assert st_chk1 == 200 and chk1["route"] == "local", (st_chk1, chk1)
                st_chk2, chk2, _ = call_json("/gateway/manage/tool-route-check", {"fingerprint": fp_lock}, "POST", admin)
                assert st_chk2 == 200 and chk2["route"] == "unknown", (st_chk2, chk2)

                tainted_tool_content = json.dumps({
                    "data": {
                        "ok": True,
                        "entities": [{"entity_id": "lock.front_door", "state": "locked"}],
                        "_gateway_privacy": "local_only",
                    },
                    "error": False,
                })
                t1_r2_msgs = [
                    *t1_msgs,
                    assistant_calls,
                    {"role": "tool", "content": tainted_tool_content},
                ]
                st2, raw2, hdr2 = call("/api/chat", {
                    "model": "gateway-voice:latest",
                    "stream": True,
                    "messages": t1_r2_msgs,
                    "tools": tools_schema,
                }, "POST")
                assert st2 == 200
                assert hdr2.get("X-Gateway-Route") == "local"
                assert hdr2.get("X-Gateway-Privacy-Scope") == "local-only"
                assert len(CLOUD_CALLS) == 0
                assistant_final = read_ndjson_chat(raw2)

                # Switch desktop to protected -> normally falls back to cloud, MUST fail closed locally on tainted conversation!
                external_gpu[0] = 95
                until(lambda: call_json("/gateway/status")[1]["desktopProtection"]["blockLocal"])
                t2_msgs = [
                    *t1_r2_msgs,
                    {"role": "assistant", "content": assistant_final["content"]},
                    {"role": "user", "content": "Danke, und ist noch etwas offen?"},
                ]
                st_t2, _, hdr_t2 = call("/api/chat", {
                    "model": "gateway-voice:latest",
                    "stream": False,
                    "messages": t2_msgs,
                    "tools": tools_schema,
                }, "POST")
                assert st_t2 == 503, f"Tainted conversation must fail closed locally when desktop protected, got {st_t2}"
                assert hdr_t2.get("X-Gateway-Privacy-Scope") == "local-only"
                assert len(CLOUD_CALLS) == 0, f"Zero cloud requests allowed after tainting, got {len(CLOUD_CALLS)}"

                # Scenario 2: While desktop is protected, a fresh untainted turn routes to cloud -> tool-route-check returns "cloud"
                st_c1, raw_c1, hdr_c1 = call("/api/chat", {
                    "model": "gateway-voice:latest",
                    "stream": True,
                    "messages": [{"role": "user", "content": "Prüfe Haustür"}],
                    "tools": tools_schema,
                }, "POST")
                assert st_c1 == 200
                assert hdr_c1.get("X-Gateway-Route") == "cloud"
                assert len(CLOUD_CALLS) == 1
                st_chk_cloud, chk_cloud, _ = call_json("/gateway/manage/tool-route-check", {"fingerprint": fp_lock}, "POST", admin)
                assert st_chk_cloud == 200 and chk_cloud["route"] == "cloud", (st_chk_cloud, chk_cloud)

                # Scenario 3: Public-only conversation without taint still allows cloud fallback later
                external_gpu[0] = 0
                until(lambda: not call_json("/gateway/status")[1]["desktopProtection"]["blockLocal"])
                CLOUD_CALLS.clear()
                pub_msgs = [{"role": "user", "content": "Wie ist das Küchenlicht?"}]
                st_p1, raw_p1, hdr_p1 = call("/api/chat", {
                    "model": "gateway-voice:latest",
                    "stream": True,
                    "messages": pub_msgs,
                    "tools": tools_schema,
                }, "POST")
                assert st_p1 == 200 and hdr_p1.get("X-Gateway-Route") == "local"
                pub_assistant_calls = read_ndjson_chat(raw_p1)
                pub_r2_msgs = [
                    *pub_msgs,
                    pub_assistant_calls,
                    {"role": "tool", "content": json.dumps({"data": {"ok": True, "entities": [{"entity_id": "light.kitchen", "state": "on"}]}, "error": False})},
                ]
                st_p2, raw_p2, hdr_p2 = call("/api/chat", {
                    "model": "gateway-voice:latest",
                    "stream": True,
                    "messages": pub_r2_msgs,
                    "tools": tools_schema,
                }, "POST")
                assert st_p2 == 200 and hdr_p2.get("X-Gateway-Route") == "local"
                assert hdr_p2.get("X-Gateway-Privacy-Scope") is None
                pub_final = read_ndjson_chat(raw_p2)

                external_gpu[0] = 95
                until(lambda: call_json("/gateway/status")[1]["desktopProtection"]["blockLocal"])
                st_p3, _, hdr_p3 = call("/api/chat", {
                    "model": "gateway-voice:latest",
                    "stream": False,
                    "messages": [*pub_r2_msgs, {"role": "assistant", "content": pub_final["content"]}, {"role": "user", "content": "Mach weiter"}],
                    "tools": tools_schema,
                }, "POST")
                assert st_p3 == 200 and hdr_p3.get("X-Gateway-Route") == "cloud"
                assert len(CLOUD_CALLS) == 1

                print("Dynamic privacy E2E HTTP regression passed.")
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
