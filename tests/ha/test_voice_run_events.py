"""Pure Python tests for extended VoiceSessionBridge VoiceRunEvent reporting and legacy fallback."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import importlib.util
import pathlib
import types
import unittest

spec = importlib.util.spec_from_file_location(
    'voice_sessions',
    pathlib.Path(__file__).resolve().parents[2] / 'custom_components/local_first_ai_gateway/voice_sessions.py',
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class FakeHass:
    def __init__(self):
        self.tasks = []

    def async_create_task(self, coro):
        self.tasks.append(asyncio.create_task(coro))

    async def drain(self):
        while self.tasks:
            tasks, self.tasks = self.tasks, []
            await asyncio.gather(*tasks)


class FakeGatewayError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class Api:
    def __init__(self, capabilities=None, fail_extended=False):
        self.calls = []
        self.capabilities = capabilities
        self.fail_extended = fail_extended

    async def request(self, path, **kwargs):
        data = kwargs.get('data', {})
        self.calls.append((path, kwargs))
        if self.fail_extended and len(data) > 3:
            raise FakeGatewayError('invalid_settings')
        reply = {'accepted': True}
        if self.capabilities is not None:
            reply['capabilities'] = self.capabilities
        return reply


class VoiceRunEventBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_default_payload_unchanged(self):
        hass = FakeHass()
        api = Api({'protocolVersion': 1, 'runEvents': True})
        bridge = mod.VoiceSessionBridge(
            hass,
            types.SimpleNamespace(entry_id='entry-legacy'),
            api,
            ['assist_satellite.kitchen'],
        )
        bridge._observe('assist_satellite.kitchen', 'listening')
        await hass.drain()
        payload = api.calls[-1][1]['data']
        self.assertEqual(set(payload), {'satellite', 'session', 'phase'})

    async def test_extended_run_events_and_privacy(self):
        hass = FakeHass()
        api = Api({'protocolVersion': 1, 'runEvents': True})
        bridge = mod.VoiceSessionBridge(
            hass,
            types.SimpleNamespace(entry_id='entry-ext'),
            api,
            ['assist_satellite.kitchen', 'assist_satellite.living'],
            estimate_only=['assist_satellite.living'],
            extended_events=True,
            profile='instant',
            group_map={'assist_satellite.kitchen': 'downstairs'},
        )
        bridge._observe(
            'assist_satellite.kitchen',
            'listening',
            {'run_id': 'ha-run-1', 'transcript': 'secret spoken text', 'audio': 'raw-pcm'},
        )
        await hass.drain()
        first = api.calls[-1][1]['data']
        self.assertEqual(first['eventVersion'], 1)
        self.assertEqual(first['runId'], 'ha-run-1')
        self.assertNotEqual(first['runId'], first['session'])
        self.assertEqual(first['sequence'], 1)
        self.assertEqual(first['quality'], 'measured')
        self.assertEqual(first['profile'], 'instant')
        self.assertEqual(first['groupKey'], 'downstairs')
        self.assertIsInstance(first['monotonicTime'], float)
        self.assertNotIn('secret', repr(first))
        self.assertNotIn('raw-pcm', repr(first))

        # Explicit pipeline stage marks and arbitration outcome
        ok = bridge.report_run_event(
            'assist_satellite.kitchen',
            'responding',
            arbitration_outcome='accepted',
            pipeline_path='llm',
            vadSpeechStartMonotonic=10.1,
            vadSpeechEndMonotonic=11.0,
            firstAudioMonotonic=11.6,
        )
        self.assertTrue(ok)
        await hass.drain()
        second = api.calls[-1][1]['data']
        self.assertEqual(second['sequence'], 2)
        self.assertEqual(second['arbitrationOutcome'], 'accepted')
        self.assertEqual(second['pipelinePath'], 'llm')
        self.assertEqual(second['vadSpeechEndMonotonic'], 11.0)
        self.assertEqual(second['firstAudioMonotonic'], 11.6)

        # Estimate-only satellite reports idle_estimated and estimated quality
        bridge._observe('assist_satellite.living', 'processing')
        await hass.drain()
        bridge._observe('assist_satellite.living', 'idle')
        await hass.drain()
        idle_evt = api.calls[-1][1]['data']
        self.assertEqual(idle_evt['phase'], 'idle_estimated')
        self.assertEqual(idle_evt['quality'], 'estimated')

    async def test_assist_pipeline_timing_is_scoped_and_content_free(self):
        entity = "assist_satellite.kitchen"
        hass, api = FakeHass(), Api({"runEvents": True, "endpointTiming": True})
        now = datetime.now(timezone.utc)
        def event(kind, seconds, **data):
            return types.SimpleNamespace(type=kind, timestamp=(now + timedelta(seconds=seconds)).isoformat(), data=data)

        events = [event("run-start", -60, satellite_id=entity, conversation_id="secret"),
                  event("stt-start", 0)]
        debug = {"pipeline": {
            "other": types.SimpleNamespace(events=[event("run-start", 0, satellite_id="assist_satellite.hall"),
                                                    event("stt-start", 0), event("stt-vad-end", 0.1)]),
            "old": types.SimpleNamespace(events=[event("run-start", -12, satellite_id=entity),
                                                  event("stt-start", -10), event("stt-vad-end", -8)]),
            "secret-run": types.SimpleNamespace(events=events),
        }}
        satellite = types.SimpleNamespace(_resolve_vad_sensitivity=lambda: 0.7)
        hass.data = {"assist_pipeline": types.SimpleNamespace(pipeline_debug=debug),
                     "entity_components": {"assist_satellite": types.SimpleNamespace(get_entity=lambda _: satellite)}}
        bridge = mod.VoiceSessionBridge(hass, types.SimpleNamespace(entry_id="entry"), api, [entity], extended_events=True)
        with patch.object(mod, "time") as clock, patch.object(mod, "datetime", wraps=datetime) as wall:
            def advance(seconds):
                clock.monotonic.return_value = 100 + seconds
                wall.now.return_value = now + timedelta(seconds=seconds)

            advance(0)
            bridge._observe(entity, "listening")
            await hass.drain()
            first = api.calls[-1][1]["data"]
            self.assertNotIn("vadSilenceTargetMs", first)  # strict v1 until capability reply
            self.assertNotIn("vadSpeechEndMonotonic", first)
            events.extend([event("stt-vad-start", 0.4, timestamp=901),
                           event("stt-vad-end", 3, timestamp=3501),
                           event("stt-end", 3.8, stt_output={"text": "secret"}),
                           event("intent-start", 3.9, intent_input="secret")])
            advance(3.9)
            bridge._observe(entity, "processing")
            await hass.drain()
            events.extend([event("intent-progress", 4.1, text="secret"),
                           event("intent-progress", 4.2), event("intent-end", 5),
                           event("tts-start", 5.1, tts_input="secret")])
            advance(5.1)
            bridge._observe(entity, "responding")
            await hass.drain()
            data = api.calls[-1][1]["data"]
            self.assertEqual(len(api.calls), 3)
            self.assertEqual(data["runId"], first["runId"])
            self.assertEqual(data["listeningMonotonic"], 100)
            self.assertEqual(data["vadSilenceTargetMs"], 700)
            self.assertEqual(data["vadSpeechStartMonotonic"], 100.4)
            self.assertEqual(data["vadSpeechEndMonotonic"], 103)
            self.assertEqual(data["sttFinalMonotonic"], 103.8)
            self.assertEqual(data["intentFirstProgressMonotonic"], 104.1)
            self.assertEqual(data["intentEndMonotonic"], 105)
            self.assertEqual(data["respondingMonotonic"], 105.1)
            self.assertEqual(data["ttsStartMonotonic"], 105.1)
            self.assertNotIn("lastSpeechMonotonic", data)
            self.assertNotIn("firstAudioMonotonic", data)
            self.assertNotIn("secret", repr(api.calls) + repr(bridge.diagnostics_snapshot()))
            advance(6)
            bridge._observe(entity, "listening")
            await hass.drain()
            self.assertNotIn("vadSpeechEndMonotonic", api.calls[-1][1]["data"])

    async def test_ambiguous_or_incompatible_pipeline_keeps_state_timing(self):
        entity = "assist_satellite.study"
        hass, api = FakeHass(), Api({"runEvents": True, "endpointTiming": True})
        now = datetime.now(timezone.utc).isoformat()
        events = [types.SimpleNamespace(type=kind, timestamp=now, data={"satellite_id": entity})
                  for kind in ("run-start", "stt-start", "stt-vad-end")]
        record = types.SimpleNamespace(events=events)
        hass.data = {"assist_pipeline": types.SimpleNamespace(pipeline_debug={"p": {"a": record, "b": record}})}
        bridge = mod.VoiceSessionBridge(hass, types.SimpleNamespace(entry_id="entry"), api, [entity], extended_events=True)
        bridge._observe(entity, "listening")
        await hass.drain()
        bridge._observe(entity, "processing")
        await hass.drain()
        self.assertNotIn("vadSpeechEndMonotonic", api.calls[-1][1]["data"])
        hass.data["assist_pipeline"].pipeline_debug = {"p": {"bad": object()}}
        bridge._observe(entity, "responding")
        await hass.drain()
        data = api.calls[-1][1]["data"]
        self.assertIn("listeningMonotonic", data)
        self.assertIn("intentStartMonotonic", data)
        self.assertNotIn("vadSpeechEndMonotonic", data)
        self.assertEqual(bridge.counters["pipeline_timing_errors"], 1)

    async def test_capability_fallback_on_older_gateway(self):
        hass = FakeHass()
        api = Api(fail_extended=True)
        bridge = mod.VoiceSessionBridge(
            hass,
            types.SimpleNamespace(entry_id='entry-old-gw'),
            api,
            ['assist_satellite.kitchen'],
            extended_events=True,
        )
        bridge._observe('assist_satellite.kitchen', 'listening')
        await hass.drain()
        # First call attempted extended payload, caught invalid_settings, retried legacy 3-key payload.
        self.assertEqual(len(api.calls), 2)
        self.assertGreater(len(api.calls[0][1]['data']), 3)
        self.assertEqual(set(api.calls[1][1]['data']), {'satellite', 'session', 'phase'})

        bridge._observe('assist_satellite.kitchen', 'processing')
        await hass.drain()
        self.assertEqual(len(api.calls), 3)
        self.assertEqual(set(api.calls[2][1]['data']), {'satellite', 'session', 'phase'})


if __name__ == '__main__':
    unittest.main(verbosity=2)
