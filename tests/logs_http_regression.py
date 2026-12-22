#!/usr/bin/env python3
"""End-to-end HTTP regression test for /gateway/agent/logs and /gateway/manage/logs."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(url: str, method: str = "GET", token: str | None = None, body=None) -> tuple[int, dict | None]:
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw}


def main() -> int:
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <gateway-binary>", file=sys.stderr)
        return 2
    binary = sys.argv[1]
    port = free_port()
    upstream_port = free_port()
    manage_token = "m" * 40
    agent_token = "a" * 40

    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env.update(
            {
                "ASPNETCORE_ENVIRONMENT": "Production",
                "Urls": f"http://127.0.0.1:{port}",
                "Gateway__Upstream": f"http://127.0.0.1:{upstream_port}/",
                "Gateway__Mac": "00:11:22:33:44:55",
                "Gateway__Broadcast": "127.0.0.1",
                "Gateway__CacheDirectory": os.path.join(tmp, "cache"),
                "Management__Token": manage_token,
                "PowerAgent__Token": agent_token,
            }
        )
        proc = subprocess.Popen([binary], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        base = f"http://127.0.0.1:{port}"
        try:
            ready = False
            for _ in range(50):
                try:
                    code, _ = call(f"{base}/health")
                    if code == 200:
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.1)
            assert ready, "Gateway did not become healthy"

            # 1. Auth enforcement: unauthenticated / wrong token must be 401.
            code, _ = call(f"{base}/gateway/manage/logs")
            assert code == 401, f"Expected 401 for unauth manage/logs, got {code}"
            code, _ = call(f"{base}/gateway/manage/logs", token=agent_token)
            assert code == 401, f"Expected 401 for agent token on manage/logs, got {code}"
            code, _ = call(
                f"{base}/gateway/agent/logs",
                method="POST",
                token=manage_token,
                body={"entries": [{"source": "agent", "message": "wrong token"}]},
            )
            assert code == 401, f"Expected 401 for manage token on agent/logs, got {code}"

            # 2. Agent log ingestion accepts valid sources and rejects spoofed 'gateway' source.
            code, _ = call(
                f"{base}/gateway/agent/logs",
                method="POST",
                token=agent_token,
                body={"entries": [{"source": "gateway", "message": "spoof"}]},
            )
            assert code == 400, f"Expected 400 for spoofed gateway source, got {code}"

            code, doc = call(
                f"{base}/gateway/agent/logs",
                method="POST",
                token=agent_token,
                body={
                    "entries": [
                        {"source": "agent", "level": "info", "message": "Agent started with Bearer secretvalue123456"},
                        {"source": "ollama_stderr", "level": "error", "message": "CUDA OOM while loading model"},
                    ]
                },
            )
            assert code == 200 and doc and doc.get("accepted") == 2, f"Expected accepted=2, got {code} {doc}"

            # 3. Query logs via management token: verify redaction and filtering.
            code, doc = call(f"{base}/gateway/manage/logs?source=agent,ollama&level=info", token=manage_token)
            assert code == 200 and doc is not None, f"Expected 200 from manage/logs, got {code}"
            entries = doc.get("entries") or []
            assert len(entries) == 2, f"Expected 2 entries, got {entries}"
            agent_msg = next(e["message"] for e in entries if e["source"] == "agent")
            assert "secretvalue123456" not in agent_msg and "[redacted]" in agent_msg, f"Secret not scrubbed: {agent_msg}"

            code, doc = call(f"{base}/gateway/manage/logs?source=ollama&level=error&contains=CUDA", token=manage_token)
            assert code == 200 and doc and doc.get("returned") == 1, f"Expected 1 filtered entry, got {code} {doc}"

            print("Gateway logs HTTP regression test passed.")
            return 0
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()


if __name__ == "__main__":
    sys.exit(main())
