"""Unit tests for tools/debug_query.py using local mock Gateway and HA HTTP servers."""
from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import debug_query as dq  # noqa: E402


class MockState:
    def __init__(self) -> None:
        self.ollama_reachable = True
        self.logs_supported = True
        self.snapshot_supported = True
        self.conversation_calls: list[dict] = []


def make_handler(state: MockState):
    now_iso = datetime.now(timezone.utc).isoformat()
    log_stamp = now_iso[:19].replace("T", " ")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send_json(self, code: int, payload):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_text(self, code: int, text: str):
            raw = text.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/gateway/status":
                return self._send_json(
                    200,
                    {
                        "ollamaReachable": state.ollama_reachable,
                        "localModelReady": state.ollama_reachable,
                        "warmupStage": "idle",
                        "desktopProtection": {"state": "clear"},
                    },
                )
            if path == "/gateway/queue":
                return self._send_json(200, {"queue": 0, "active": False})
            if path == "/gateway/statistics":
                return self._send_json(200, {"today": {"local": 10, "cloud": 1}})
            if path == "/gateway/profiles":
                return self._send_json(200, [{"model": "gateway-balanced:latest", "localWaitSeconds": 5}])
            if path == "/gateway/manage/settings":
                return self._send_json(200, {"revision": 3, "settings": {"keepAliveSeconds": 60}})
            if path == "/gateway/manage/models":
                return self._send_json(200, {"installed": [{"id": "qwen2.5:14b"}]})
            if path == "/gateway/manage/history":
                return self._send_json(
                    200,
                    {
                        "requests": [
                            {
                                "id": "req-1",
                                "conversationId": "ha-abc",
                                "submittedAt": now_iso,
                                "profile": "balanced",
                                "route": "local",
                                "actualModel": "qwen2.5:14b",
                                "outcome": "completed",
                                "totalSeconds": 1.4,
                                "reportedLoadSeconds": 0.0,
                                "reportedPromptEvalSeconds": 0.3,
                                "reportedEvalSeconds": 0.9,
                                "inputTokens": 1000,
                                "promptEvalCachedCount": 800,
                                "hasContent": True,
                            }
                        ],
                        "nextOffset": None,
                    },
                )
            if path == "/gateway/manage/history/req-1/content":
                return self._send_json(
                    200,
                    {
                        "id": "req-1",
                        "messages": [
                            {"role": "user", "content": "Which lights are on?\n[lfag-v1:0123456789abcdef0123456789abcdef:-]"},
                            {"role": "assistant", "tool_calls": [{"function": {"name": "query_states", "arguments": {"domain": "light"}}}]},
                            {"role": "tool", "content": '{"matches": ["light.kitchen"]}'},
                        ],
                        "response": "The kitchen light is on.",
                    },
                )
            if path == "/gateway/manage/voice/runs":
                return self._send_json(
                    200,
                    {
                        "runs": [
                            {
                                "runKey": "run:1",
                                "gatewayRequestId": "req-1",
                                "createdAt": now_iso,
                                "updatedAt": now_iso,
                                "speechEndToSttFinalMs": 320.0,
                                "haContextBuildMs": 12.5,
                                "ttsToFirstAudioMs": 210.0,
                                "audioEndpointReason": "smart_turn",
                                "audioListenMs": 1650.0,
                                "audioEndpointLatencyMs": 384.0,
                                "audioSmartTurnMs": 22.4,
                                "audioSpeakerGateMs": 19.1,
                                "audioGpuTseUsed": False,
                                "audioGpuTseSkipReason": "llm_not_resident",
                                "audioUpstreamSttMs": 140.0,
                            }
                        ]
                    },
                )
            if path == "/gateway/manage/logs":
                if not state.logs_supported:
                    return self._send_json(404, {"error": "not found"})
                return self._send_json(
                    200,
                    {
                        "entries": [
                            {
                                "sequence": 1,
                                "timestampUtc": now_iso,
                                "source": "gateway",
                                "level": "warning",
                                "category": "Power",
                                "message": "Desktop wake requested",
                            },
                            {
                                "sequence": 2,
                                "timestampUtc": now_iso,
                                "source": "ollama_stderr",
                                "level": "info",
                                "category": None,
                                "message": "model loaded",
                            },
                        ],
                        "returned": 2,
                        "truncated": False,
                        "sources": {},
                    },
                )
            if path == "/api/error_log":
                return self._send_text(
                    200,
                    f"{log_stamp}.100 WARNING (MainThread) [custom_components.local_first_ai_gateway] slow context build\n"
                    f"{log_stamp}.000 INFO (MainThread) [homeassistant.components.sensor] unrelated\n",
                )
            if path == "/api/states":
                return self._send_json(
                    200,
                    [
                        {"entity_id": "assist_satellite.study", "state": "idle"},
                        {"entity_id": "sensor.unrelated", "state": "ok"},
                    ],
                )
            return self._send_json(404, {"error": "unknown route"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            path = self.path.split("?", 1)[0]
            if path == "/api/services/local_first_ai_gateway/get_debug_snapshot":
                if not state.snapshot_supported:
                    return self._send_json(404, {"error": "not found"})
                return self._send_json(
                    200,
                    {
                        "service_response": {
                            "schemaVersion": 1,
                            "gatewayReachable": True,
                            "integrationDiagnostics": {"dynamic_entities": {"counters": {"tool_invocations": 5, "errors": 0}}},
                        }
                    },
                )
            if path == "/api/services/local_first_ai_gateway/export_conversation_debug":
                return self._send_json(
                    200,
                    {
                        "service_response": {
                            "schemaVersion": 1,
                            "conversations": [{"gatewayConversationId": "ha-abc", "homeAssistant": {"assistPipelineDebug": {"matchedRuns": []}}}],
                        }
                    },
                )
            if path == "/api/services/conversation/process":
                state.conversation_calls.append(body)
                return self._send_json(
                    200,
                    {
                        "service_response": {
                            "conversation_id": body.get("conversation_id") or "ha-conv-99",
                            "response": {
                                "response_type": "query_answer",
                                "speech": {"plain": {"speech": "The kitchen light is on."}},
                            },
                        }
                    },
                )
            return self._send_json(404, {"error": "unknown post"})

    return Handler


class DebugQueryTests(unittest.TestCase):
    def setUp(self):
        self.state = MockState()
        self.server = HTTPServer(("127.0.0.1", 0), make_handler(self.state))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.env_path = pathlib.Path(self.tmpdir.name) / ".env.debug"
        self.env_path.write_text(
            f"GATEWAY_URL=http://127.0.0.1:{self.port}\n"
            "GATEWAY_MANAGE_TOKEN=test-manage-token-12345678901234567890\n"
            f"HA_URL=http://127.0.0.1:{self.port}\n"
            "HA_TOKEN=test-ha-token\n"
            "HA_CONVERSATION_AGENT=conversation.ollama_test\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmpdir.cleanup()

    def _run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dq.main(["--env-file", str(self.env_path), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_summary_perf_logs_trace_utterances_config(self):
        code, out, _ = self._run_cli("summary", "--since", "2h", "--json")
        self.assertEqual(code, 0)
        summary = json.loads(out)
        self.assertTrue(summary["gateway"]["reachable"])
        self.assertEqual(summary["requests"]["local"], 1)

        code, out, _ = self._run_cli("perf", "--since", "24h", "--json")
        self.assertEqual(code, 0)
        perf = json.loads(out)
        self.assertEqual(perf["routing"]["kvCacheHitPctP50"], 80.0)
        self.assertEqual(perf["voiceStageMs"]["haContextBuildMs"]["p50"], 12.5)
        self.assertEqual(perf["audioPipeline"]["endpointReasons"], {"smart_turn": 1})
        self.assertEqual(perf["audioPipeline"]["voxLockSkipped"], {"llm_not_resident": 1})
        self.assertEqual(perf["audioPipeline"]["stageMs"]["audioSmartTurnMs"]["p50"], 22.4)

        code, out, _ = self._run_cli("logs", "--source", "all", "--since", "24h", "--level", "info", "--json")
        self.assertEqual(code, 0)
        logs = json.loads(out)
        sources = {e["source"] for e in logs["entries"]}
        self.assertIn("gateway", sources)
        self.assertIn("ollama_stderr", sources)
        self.assertIn("ha", sources)
        self.assertIn("audio_tse", dq.expand_sources("all"))
        self.assertEqual(dq.expand_sources("audio_tse"), {"audio_tse"})

        code, out, _ = self._run_cli("utterances", "--latest", "5", "--json")
        self.assertEqual(code, 0)
        utt = json.loads(out)
        self.assertEqual(utt["count"], 1)
        self.assertEqual(utt["turns"][0]["utterance"], "Which lights are on?")
        self.assertEqual(utt["turns"][0]["toolCalls"][0]["name"], "query_states")

        code, out, _ = self._run_cli("trace", "--latest", "1", "--with-content", "--json")
        self.assertEqual(code, 0)
        tr = json.loads(out)
        self.assertEqual(len(tr["requests"]), 1)
        self.assertEqual(len(tr["audioRuns"]), 1)
        self.assertEqual(tr["audioRuns"][0]["audioEndpointReason"], "smart_turn")
        self.assertIsNotNone(tr["haDebugBundle"])

        code, out, _ = self._run_cli("config")
        self.assertEqual(code, 0)
        cfg = json.loads(out)
        self.assertEqual(cfg["gatewaySettings"]["revision"], 3)
        self.assertEqual(len(cfg["haEntities"]), 1)

    def test_graceful_404_degradation(self):
        self.state.logs_supported = False
        self.state.snapshot_supported = False
        code, out, _ = self._run_cli("summary", "--since", "2h", "--json")
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertFalse(doc["homeAssistant"]["snapshotAvailable"])
        self.assertTrue(any("/gateway/manage/logs" in n for n in doc["notes"]))

    def test_say_safety_guards_and_execution(self):
        # Refuses without --execute
        code, _, err = self._run_cli("say", "Which lights are on?")
        self.assertEqual(code, 2)
        self.assertIn("--execute", err)

        # Refuses to wake sleeping desktop without --allow-wake
        self.state.ollama_reachable = False
        code, _, err = self._run_cli("say", "Which lights are on?", "--execute")
        self.assertEqual(code, 2)
        self.assertIn("--allow-wake", err)

        # Succeeds when awake with --execute
        self.state.ollama_reachable = True
        code, out, _ = self._run_cli("say", "Which lights are on?", "--execute", "--json")
        self.assertEqual(code, 0)
        res = json.loads(out)
        self.assertEqual(res["speech"], "The kitchen light is on.")
        self.assertEqual(self.state.conversation_calls[-1]["agent_id"], "conversation.ollama_test")

    def test_eval_suite_and_baseline_compare(self):
        suite_path = pathlib.Path(self.tmpdir.name) / "suite.json"
        baseline_path = pathlib.Path(self.tmpdir.name) / "base.json"
        suite_path.write_text(
            json.dumps(
                {
                    "cases": [
                        {
                            "id": "lights",
                            "utterance": "Which lights are on?",
                            "expect_route": "local",
                            "max_latency_ms": 5000,
                            "expect_tools": ["query_states"],
                            "expect_contains": ["kitchen"],
                            "expect_no_tool_errors": True,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        code, out, _ = self._run_cli("eval", "--suite", str(suite_path), "--execute", "--save-baseline", str(baseline_path), "--json")
        self.assertEqual(code, 0)
        first = json.loads(out)
        self.assertEqual(first["passed"], 1)
        self.assertTrue(baseline_path.is_file())

        code, out, _ = self._run_cli("eval", "--suite", str(suite_path), "--execute", "--compare", str(baseline_path), "--json")
        self.assertEqual(code, 0)
        second = json.loads(out)
        self.assertEqual(second["comparison"]["passRateDeltaPct"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
