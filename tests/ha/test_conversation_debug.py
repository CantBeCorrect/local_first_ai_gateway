"""Pure-Python tests for conversation_debug correlation, redaction, and bundle assembly."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import importlib
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG_DIR = ROOT / "custom_components" / "local_first_ai_gateway"

pkg = types.ModuleType("local_first_ai_gateway")
pkg.__path__ = [str(PKG_DIR)]
sys.modules.setdefault("local_first_ai_gateway", pkg)

vs = importlib.import_module("local_first_ai_gateway.voice_sessions")
cd = importlib.import_module("local_first_ai_gateway.conversation_debug")


class FakeState:
    def __init__(self, state, attributes=None, when=None):
        self.state = state
        self.attributes = attributes or {}
        self.last_changed = when
        self.last_updated = when


class FakeStates:
    def __init__(self, mapping):
        self._mapping = mapping

    def get(self, entity_id):
        return self._mapping.get(entity_id)


class FakeEnum(Enum):
    RUN_START = "run-start"


@dataclass
class FakeChatMessage:
    role: str
    content: str
    created: datetime
    api_key: str = "should-be-redacted"


class ConversationDebugTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_ha_hash_and_sibling_and_chat_log_and_voice_runs(self):
        entry_id = "entry-123"
        ha_conv_id = "01JCONV_REAL_HA_ID"
        gw_conv_id = cd.gateway_conversation_hash(entry_id, ha_conv_id)
        sat_entity = "assist_satellite.study"
        sat_key = vs.satellite_key(entry_id, sat_entity)
        other_sat_key = vs.satellite_key(entry_id, "assist_satellite.kitchen")
        t0 = datetime(2026, 12, 19, 14, 0, 0, tzinfo=timezone.utc)

        def ev(kind, offset_s, data=None):
            return types.SimpleNamespace(
                type=kind,
                timestamp=(t0 + timedelta(seconds=offset_s)).isoformat(),
                data=data,
            )

        run_turn1 = types.SimpleNamespace(
            timestamp=t0.isoformat(),
            events=[
                ev("run-start", 0, {"satellite_id": sat_entity, "conversation_id": ha_conv_id, "pipeline": "pipe-1"}),
                ev("stt-start", 0.1),
                ev("stt-end", 1.2, {"stt_output": {"text": "What is the living room temp?"}}),
                ev("intent-start", 1.3, {"intent_input": "What is the living room temp?", "conversation_id": ha_conv_id}),
                ev("intent-end", 3.5, {"intent_output": {"conversation_id": ha_conv_id, "response": {"speech": {"plain": {"speech": "It is 21 degrees."}}}}}),
                ev("run-end", 4.5),
            ],
        )
        run_turn2_native = types.SimpleNamespace(
            timestamp=(t0 + timedelta(seconds=10)).isoformat(),
            events=[
                ev("run-start", 10, {"satellite_id": sat_entity, "conversation_id": ha_conv_id}),
                ev("intent-start", 11, {"intent_input": "Turn on the desk lamp", "conversation_id": ha_conv_id}),
                ev("intent-end", 11.2, {"processed_locally": True, "intent_output": {"conversation_id": ha_conv_id}}),
            ],
        )
        run_unrelated = types.SimpleNamespace(
            timestamp=t0.isoformat(),
            events=[
                ev("run-start", 0, {"satellite_id": "assist_satellite.kitchen", "conversation_id": "other-conv"}),
                ev("intent-start", 1, {"intent_input": "Unrelated question", "conversation_id": "other-conv"}),
            ],
        )

        ap_data = types.SimpleNamespace(
            pipeline_debug={
                "pipe-1": {
                    "ap-run-1": run_turn1,
                    "ap-run-2": run_turn2_native,
                    "ap-other": run_unrelated,
                }
            },
            pipeline_store=types.SimpleNamespace(
                data={"pipe-1": {"id": "pipe-1", "name": "Study Assist", "language": "en", "conversation_engine": "conversation.ollama"}}
            ),
        )
        chat_logs = {
            ha_conv_id: types.SimpleNamespace(
                conversation_id=ha_conv_id,
                created=t0,
                turn_active=False,
                extra_system_prompt="Study context",
                llm_api=types.SimpleNamespace(
                    api=types.SimpleNamespace(id="assist", name="Assist"),
                    tools=[types.SimpleNamespace(name="HassTurnOn")],
                ),
                content=[
                    FakeChatMessage("user", "What is the living room temp?", t0 + timedelta(seconds=1)),
                    FakeChatMessage("assistant", "It is 21 degrees.", t0 + timedelta(seconds=3)),
                ],
            ),
            "other-conv": types.SimpleNamespace(conversation_id="other-conv", content=[]),
        }
        sys_log = types.SimpleNamespace(
            records=[
                types.SimpleNamespace(
                    name="custom_components.local_first_ai_gateway.voice_sessions",
                    level="WARNING",
                    timestamp=(t0 + timedelta(seconds=2)).timestamp(),
                    message="Slow response detected",
                    exception="",
                    count=1,
                ),
                types.SimpleNamespace(
                    name="homeassistant.components.mqtt",
                    level="ERROR",
                    timestamp=(t0 + timedelta(seconds=2)).timestamp(),
                    message="Unrelated MQTT noise",
                    exception="",
                    count=1,
                ),
            ]
        )
        hass = types.SimpleNamespace(
            data={
                "assist_pipeline": ap_data,
                "conversation_chat_logs": chat_logs,
                "system_log": sys_log,
            },
            states=FakeStates({sat_entity: FakeState("idle", {"friendly_name": "Study Voice"}, t0)}),
        )

        class FakeBridge:
            extended_events = True
            _legacy_fallback = False
            counters = {"transitions": 4}
            lifecycle_events = [
                {"utc": (t0 + timedelta(seconds=1)).isoformat(), "satellite": sat_key, "run_id": "gw-run-1", "event": "phase_transition"},
                {"utc": (t0 + timedelta(seconds=1)).isoformat(), "satellite": other_sat_key, "run_id": "other", "event": "phase_transition"},
            ]
            listening_timings = [
                {"satellite": sat_key, "run_id": "gw-run-1", "listening_utc": t0.isoformat(), "intervals": {"vadAudioSpanMs": 900}},
            ]
            recent_pipeline_links = [
                {"run_id": "gw-run-1", "session_id": "s1", "entity_id": sat_entity, "satellite": sat_key, "pipeline_id": "pipe-1", "pipeline_run_id": "ap-run-1", "listening_utc": t0.isoformat()},
            ]
            runs = {}

        runtime = types.SimpleNamespace(
            voice_sessions=FakeBridge(),
            arbitration=types.SimpleNamespace(
                diagnostics_snapshot=lambda: {
                    "enabled": True,
                    "dry_run": False,
                    "active_enforcement_enabled": True,
                    "adapter_capabilities": {"early_cancel": True},
                    "counters": {"admitted": 1},
                    "recent_decisions": [{"winner_run_id": "gw-run-1", "conversation_id": ha_conv_id, "winner_satellite": sat_key}],
                },
                _adapter=types.SimpleNamespace(actions=[{"action": "admit", "run_id": "gw-run-1", "satellite_key": sat_key}]),
            ),
            progress_cue=types.SimpleNamespace(
                diagnostics_snapshot=lambda: {
                    "threshold_ms": 1500,
                    "sound": "chime",
                    "recent_events": [{"entity_id": sat_entity, "utc": (t0 + timedelta(seconds=2)).isoformat(), "cue": "played"}],
                }
            ),
            dynamic_entities=types.SimpleNamespace(
                diagnostics_snapshot=lambda: {"enabled": True, "context_mode": "compact"},
                taint_tracker=types.SimpleNamespace(is_tainted=lambda cid, gen: cid == ha_conv_id),
                config=types.SimpleNamespace(policy_generation=2),
            ),
            status=types.SimpleNamespace(data={"assistContextV1": True, "installedVersion": "1.6.3"}),
            settings=types.SimpleNamespace(data={"settings": {"historyContentEnabled": True, "voiceRoutingMode": "local_when_ready", "providers": [{"apiKey": "SECRET"}]}}),
        )
        entry = types.SimpleNamespace(entry_id=entry_id)

        req1_id = "11111111-1111-1111-1111-111111111111"
        requests = [{
            "id": req1_id,
            "conversationId": gw_conv_id,
            "conversationAttribution": "home_assistant",
            "submittedAt": (t0 + timedelta(seconds=1.4)).isoformat(),
            "startedAt": (t0 + timedelta(seconds=1.45)).isoformat(),
            "completedAt": (t0 + timedelta(seconds=3.4)).isoformat(),
            "satelliteKey": sat_key,
            "satelliteEntityId": sat_entity,
            "voiceRunKey": "run:gw-run-1",
            "hasContent": True,
            "route": "local",
            "outcome": "completed",
        }]
        contents = {
            req1_id: {"id": req1_id, "hasContent": True, "promptText": "What is the living room temp?", "responseText": "It is 21 degrees."}
        }
        voice_runs = [
            {"runKey": "run:gw-run-1", "runId": "gw-run-1", "gatewayRequestId": req1_id, "satelliteKey": sat_key, "createdAt": t0.isoformat()},
            {"runKey": "run:ap-run-2", "runId": "ap-run-2", "satelliteKey": sat_key, "pipelinePath": "native_fast_path", "createdAt": (t0 + timedelta(seconds=10)).isoformat()},
            {"runKey": "run:earlier-other-conv", "runId": "earlier-other-conv", "gatewayRequestId": "22222222-2222-2222-2222-222222222222", "satelliteKey": sat_key, "createdAt": (t0 - timedelta(seconds=30)).isoformat()},
            {"runKey": "run:unrelated", "runId": "unrelated", "satelliteKey": other_sat_key, "createdAt": t0.isoformat()},
        ]

        bundle = await cd.build_conversation_debug_bundle(
            hass,
            entry,
            runtime,
            requests=requests,
            contents_by_id=contents,
            voice_runs=voice_runs,
            integration_version="1.6.3",
        )

        self.assertEqual(bundle["schemaVersion"], 1)
        self.assertEqual(bundle["gatewayIntegrationVersion"], "1.6.3")
        conv = bundle["conversations"][0]
        self.assertEqual(conv["gatewayConversationId"], gw_conv_id)
        self.assertEqual(conv["haConversationId"], ha_conv_id)
        self.assertEqual(conv["satellites"], [sat_entity])

        gw_req = conv["gateway"]["requests"][0]
        self.assertEqual(gw_req["content"]["promptText"], "What is the living room temp?")
        self.assertEqual(gw_req["voiceRun"]["runKey"], "run:gw-run-1")
        self.assertEqual([r["runKey"] for r in conv["gateway"]["unlinkedVoiceRuns"]], ["run:ap-run-2"])

        ap_runs = conv["homeAssistant"]["assistPipelineDebug"]["matchedRuns"]
        self.assertEqual([r["pipelineRunId"] for r in ap_runs], ["ap-run-1", "ap-run-2"])
        self.assertEqual(ap_runs[0]["correlation"]["method"], "conversation_id_hash")
        self.assertEqual(ap_runs[1]["correlation"]["method"], "conversation_id_hash")
        self.assertEqual(conv["homeAssistant"]["assistPipelineDebug"]["pipelines"]["pipe-1"]["name"], "Study Assist")

        self.assertEqual(conv["homeAssistant"]["chatLog"]["conversationId"], ha_conv_id)
        self.assertEqual(conv["homeAssistant"]["chatLog"]["content"][0]["api_key"], "[redacted]")
        self.assertEqual(conv["homeAssistant"]["satellites"][sat_entity]["state"], "idle")
        self.assertEqual(len(conv["homeAssistant"]["systemLogEntries"]), 1)
        self.assertIn("Slow response", conv["homeAssistant"]["systemLogEntries"][0]["message"])

        diag = conv["integrationDiagnostics"]
        self.assertEqual(len(diag["voiceSessions"]["lifecycleEvents"]), 1)
        self.assertEqual(diag["arbitration"]["recentDecisions"][0]["winner_run_id"], "gw-run-1")
        self.assertTrue(diag["dynamicEntities"]["conversationTainted"][ha_conv_id])
        self.assertNotIn("SECRET", repr(bundle))

    async def test_inferred_and_text_only_and_pipeline_link_correlation(self):
        entry_id = "entry-xyz"
        sat_entity = "assist_satellite.hall"
        sat_key = vs.satellite_key(entry_id, sat_entity)
        t0 = datetime(2026, 12, 19, 15, 0, 0, tzinfo=timezone.utc)

        def ev(kind, offset_s, data=None):
            return types.SimpleNamespace(type=kind, timestamp=(t0 + timedelta(seconds=offset_s)).isoformat(), data=data)

        ap_data = types.SimpleNamespace(
            pipeline_debug={
                "voice-pipe": {
                    "ulid-sat-match": types.SimpleNamespace(events=[
                        ev("run-start", 0, {"satellite_id": sat_entity}),
                        ev("intent-start", 1, {"intent_input": "Lights off please"}),
                        ev("intent-end", 2.5),
                    ]),
                    "ulid-sat-wrong-text": types.SimpleNamespace(events=[
                        ev("run-start", 0, {"satellite_id": sat_entity}),
                        ev("intent-start", 1, {"intent_input": "Completely different prompt"}),
                        ev("intent-end", 2.5),
                    ]),
                },
                "text-pipe": {
                    "ulid-text-only": types.SimpleNamespace(events=[
                        ev("run-start", 20, {"conversation_id": "text-conv-1"}),
                        ev("intent-start", 20.1, {"intent_input": "Summarize today", "conversation_id": "text-conv-1"}),
                        ev("intent-end", 22.0, {"intent_output": {"conversation_id": "text-conv-1"}}),
                    ]),
                },
            }
        )
        hass = types.SimpleNamespace(data={"assist_pipeline": ap_data}, states=FakeStates({}))
        runtime = types.SimpleNamespace(status=types.SimpleNamespace(data={}), settings=types.SimpleNamespace(data={}))
        entry = types.SimpleNamespace(entry_id=entry_id)

        # Case 1: inferred conversation with satellite + time + text match
        bundle_sat = await cd.build_conversation_debug_bundle(
            hass,
            entry,
            runtime,
            requests=[{
                "id": "req-sat",
                "conversationId": "inferred-1",
                "conversationAttribution": "inferred",
                "submittedAt": (t0 + timedelta(seconds=1.1)).isoformat(),
                "completedAt": (t0 + timedelta(seconds=2.4)).isoformat(),
                "satelliteKey": sat_key,
                "satelliteEntityId": sat_entity,
                "hasContent": True,
            }],
            contents_by_id={"req-sat": {"id": "req-sat", "hasContent": True, "promptText": "Lights off please"}},
            voice_runs=(),
        )
        matched_sat = bundle_sat["conversations"][0]["homeAssistant"]["assistPipelineDebug"]["matchedRuns"]
        self.assertEqual([r["pipelineRunId"] for r in matched_sat], ["ulid-sat-match"])
        self.assertEqual(matched_sat[0]["correlation"]["method"], "time_and_text_match")

        # Case 2: text-only Assist (no satellite)
        bundle_text = await cd.build_conversation_debug_bundle(
            hass,
            entry,
            runtime,
            requests=[{
                "id": "req-text",
                "conversationId": "inferred-2",
                "submittedAt": (t0 + timedelta(seconds=20.2)).isoformat(),
                "completedAt": (t0 + timedelta(seconds=21.9)).isoformat(),
                "hasContent": True,
            }],
            contents_by_id={"req-text": {"id": "req-text", "hasContent": True, "promptText": "Summarize today"}},
            voice_runs=(),
        )
        matched_text = bundle_text["conversations"][0]["homeAssistant"]["assistPipelineDebug"]["matchedRuns"]
        self.assertEqual([r["pipelineRunId"] for r in matched_text], ["ulid-text-only"])

    async def test_voice_bridge_retains_pipeline_links_across_turns(self):
        entity = "assist_satellite.kitchen"
        now = datetime.now(timezone.utc)

        class FakeHass:
            def __init__(self):
                self.tasks = []
                self.data = {}

            def async_create_task(self, coro):
                self.tasks.append(asyncio.create_task(coro))

            async def drain(self):
                while self.tasks:
                    tasks, self.tasks = self.tasks, []
                    await asyncio.gather(*tasks)

        class FakeApi:
            async def request(self, path, **kwargs):
                return {"accepted": True, "capabilities": {"runEvents": True}}

        hass = FakeHass()
        def make_debug(offset_base):
            return {
                "pipe-a": {
                    "ap-turn-1": types.SimpleNamespace(events=[
                        types.SimpleNamespace(type="run-start", timestamp=(now + timedelta(seconds=offset_base)).isoformat(), data={"satellite_id": entity}),
                        types.SimpleNamespace(type="stt-start", timestamp=(now + timedelta(seconds=offset_base)).isoformat(), data={}),
                        types.SimpleNamespace(type="stt-vad-end", timestamp=(now + timedelta(seconds=offset_base + 1)).isoformat(), data={"timestamp": 1000}),
                    ])
                }
            }

        hass.data = {"assist_pipeline": types.SimpleNamespace(pipeline_debug=make_debug(0))}
        bridge = vs.VoiceSessionBridge(hass, types.SimpleNamespace(entry_id="e1"), FakeApi(), [entity], extended_events=True)
        with patch.object(vs, "time") as clock, patch.object(vs, "datetime", wraps=datetime) as wall:
            clock.monotonic.return_value = 100.0
            wall.now.return_value = now
            bridge._observe(entity, "listening")
            await hass.drain()
            clock.monotonic.return_value = 101.5
            wall.now.return_value = now + timedelta(seconds=1.5)
            bridge._observe(entity, "processing")
            await hass.drain()
            first_run_id = bridge.runs[entity]["run_id"]
            # Start second turn on same satellite — self.runs[entity] is replaced, but recent_pipeline_links retains turn 1!
            clock.monotonic.return_value = 105.0
            wall.now.return_value = now + timedelta(seconds=5.0)
            bridge._observe(entity, "listening")
            await hass.drain()
            self.assertNotEqual(bridge.runs[entity]["run_id"], first_run_id)
            self.assertEqual(len(bridge.recent_pipeline_links), 1)
            self.assertEqual(bridge.recent_pipeline_links[0]["run_id"], first_run_id)
            self.assertEqual(bridge.recent_pipeline_links[0]["pipeline_run_id"], "ap-turn-1")

    def test_safe_serialize_bounds_cycles_and_redaction(self):
        cyclic = {}
        cyclic["self"] = cyclic
        cyclic["api_key"] = "secret-val"
        cyclic["enum"] = FakeEnum.RUN_START
        cyclic["nan"] = float("nan")
        cyclic["long"] = "a" * 100
        out = cd.safe_serialize(cyclic, max_str=10)
        self.assertEqual(out["self"], "<circular>")
        self.assertEqual(out["api_key"], "[redacted]")
        self.assertEqual(out["enum"], "run-start")
        self.assertIsNone(out["nan"])
        self.assertEqual(out["long"], "a" * 10 + " [truncated]")

    async def test_build_debug_snapshot_without_gateway_request(self):
        now = datetime.now(timezone.utc)
        sat_entity = "assist_satellite.living_room"
        run = types.SimpleNamespace(
            timestamp=(now - timedelta(seconds=30)).isoformat(),
            events=[
                types.SimpleNamespace(
                    type="run-start",
                    timestamp=(now - timedelta(seconds=30)).isoformat(),
                    data={"satellite_id": sat_entity, "conversation_id": "conv-local-1"},
                ),
                types.SimpleNamespace(
                    type="intent-start",
                    timestamp=(now - timedelta(seconds=29)).isoformat(),
                    data={"intent_input": "Turn on lamp", "conversation_id": "conv-local-1"},
                ),
                types.SimpleNamespace(
                    type="intent-end",
                    timestamp=(now - timedelta(seconds=28)).isoformat(),
                    data={"processed_locally": True},
                ),
            ],
        )
        ap_data = types.SimpleNamespace(pipeline_debug={"pipe-1": {"run-local-1": run}})
        hass = types.SimpleNamespace(
            data={"assist_pipeline": ap_data},
            states=FakeStates({sat_entity: FakeState("idle", when=now)}),
        )
        entry = types.SimpleNamespace(entry_id="entry-snap")
        runtime = types.SimpleNamespace(
            status=types.SimpleNamespace(last_update_success=True),
            dynamic_entities=types.SimpleNamespace(
                diagnostics_snapshot=lambda: {"counters": {"tool_invocations": 4, "errors": 0}}
            ),
        )
        snap = await cd.build_debug_snapshot(
            hass,
            entry,
            runtime,
            since_seconds=600,
            max_runs=10,
            satellite_entities=[sat_entity],
            integration_version="1.9.20",
        )
        self.assertEqual(snap["schemaVersion"], 1)
        self.assertTrue(snap["gatewayReachable"])
        self.assertEqual(len(snap["homeAssistant"]["assistPipelineDebug"]["recentRuns"]), 1)
        self.assertEqual(snap["integrationDiagnostics"]["dynamicEntities"]["diagnostics"]["counters"]["tool_invocations"], 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
