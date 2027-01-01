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
    def test_prefill_requires_unique_live_stt_context(self):
        obj = types.SimpleNamespace
        entity = "assist_satellite.kitchen"
        run = obj(context=object(), satellite_id=entity, _started=True, _ended=False, end_stage="tts")
        events = [obj(type="run-start", data={"satellite_id":entity, "conversation_id":"turn"}), obj(type="stt-start")]
        runs = {"run":run}
        hass = obj(data={"assist_pipeline":obj(pipeline_debug={"pipeline":{"run":obj(events=events)}},
                                               pipeline_runs=obj(_pipeline_runs={"pipeline":runs}))})
        self.assertIs(mod._listening_run(hass, entity), run)
        self.assertIsNone(mod._listening_run(hass, "assist_satellite.other"))
        runs["other"] = run
        self.assertIsNone(mod._listening_run(hass, entity))
        del runs["other"]
        hass.data["conversation_chat_logs"] = {"turn":object()}
        self.assertIsNone(mod._listening_run(hass, entity))
        del hass.data["conversation_chat_logs"]
        events.append(obj(type="stt-end"))
        self.assertIsNone(mod._listening_run(hass, entity))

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
            deviceActionMonotonic=11.4,
        )
        self.assertTrue(ok)
        await hass.drain()
        second = api.calls[-1][1]['data']
        self.assertEqual(second['sequence'], 2)
        self.assertEqual(second['arbitrationOutcome'], 'accepted')
        self.assertEqual(second['pipelinePath'], 'llm')
        self.assertEqual(second['vadSpeechEndMonotonic'], 11.0)
        self.assertEqual(second['firstAudioMonotonic'], 11.6)
        self.assertNotIn('deviceActionMonotonic', second)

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
        hass, api = FakeHass(), Api({"runEvents": True, "endpointTiming": True, "deviceActionTiming": True})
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
            events.extend([event("stt-vad-start", 0.4, timestamp=1948, extra="secret"),
                           event("stt-vad-end", 3, timestamp=3948),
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
            diag = bridge.diagnostics_snapshot()
            self.assertNotIn("secret", repr(api.calls) + repr(diag))
            self.assertEqual(len(diag["recent_listening_timings"]), 1)
            self.assertNotIn("vadAudioSpanMs", repr(api.calls))
            key = "run:" + first["runId"]
            rows = [
                {"satelliteKey": first["satellite"], "voiceRunKey": key, "playback": {}},
                {"satelliteKey": first["satellite"], "voiceRunKey": "run:other", "playback": {}},
                {"satelliteKey": mod.satellite_key("entry", "assist_satellite.hall"),
                 "voiceRunKey": key, "playback": {}},
            ]
            mod.label_satellites(rows, "entry", [entity, "assist_satellite.hall"], bridge.listening_timings)
            self.assertEqual(rows[0]["playback"], {
                "vadAudioSpanMs": 2000, "vadEventSpanMs": 2600, "vadEventMinusAudioMs": 600,
            })
            self.assertFalse(rows[1]["playback"])
            self.assertFalse(rows[2]["playback"])
            registry = types.SimpleNamespace(async_get=lambda _: types.SimpleNamespace(device_id="speaker"))
            self.assertIsNone(bridge.action_marks("other", "secret", registry))
            self.assertIsNone(bridge.action_marks("speaker", "other", registry))
            marks = bridge.action_marks("speaker", "secret", registry)
            marks["deviceActionMonotonic"] = 104.5
            events[0].data["tts_output"] = {"url": "/api/tts_proxy/stream.mp3", "stream_response": True}
            bridge._observe_playback(entity, "http://ha/api/tts_proxy/stream.mp3")
            self.assertEqual(marks.pop("playbackStartMonotonic"), 105.1)
            events.append(event("tts-end", 5.2, tts_output={"url": "/api/tts_proxy/secret.mp3"}))
            advance(5.4)
            bridge._observe_playback(entity, "http://ha/cue.wav")
            self.assertNotIn("playbackStartMonotonic", marks)
            bridge._observe_playback(entity, "http://ha/api/tts_proxy/secret.mp3")
            advance(5.9)
            bridge._observe(entity, "idle")
            await hass.drain()
            data = api.calls[-1][1]["data"]
            self.assertEqual(data["firstAudioMonotonic"], 105.2)
            self.assertEqual(data["playbackStartMonotonic"], 105.4)
            self.assertEqual(data["playbackFinishMonotonic"], 105.9)
            self.assertEqual(data["deviceActionMonotonic"], 104.5)
            self.assertNotIn("secret", repr(data))
            advance(6)
            bridge._observe(entity, "listening")
            await hass.drain()
            self.assertNotIn("vadSpeechEndMonotonic", api.calls[-1][1]["data"])

            # Direct Assist satellite playback without media_player media_content_id falls back to firstAudio/responding -> idle.
            events2 = [event("run-start", 6.0, satellite_id=entity, conversation_id="conv2"),
                       event("stt-start", 6.0),
                       event("tts-start", 7.1)]
            hass.data["assist_pipeline"].pipeline_debug["pipeline"]["r2"] = types.SimpleNamespace(events=events2)
            advance(7.1)
            bridge._observe(entity, "responding")
            await hass.drain()
            events2.append(event("tts-end", 7.3))
            advance(9.5)
            bridge._observe(entity, "idle")
            await hass.drain()
            data2 = api.calls[-1][1]["data"]
            self.assertEqual(data2["firstAudioMonotonic"], 107.3)
            self.assertEqual(data2["playbackStartMonotonic"], 107.3)
            self.assertEqual(data2["playbackFinishMonotonic"], 109.5)

    def test_vad_audio_positions_are_optional_and_independent_of_wall_clock(self):
        for start, end, seconds, expected in [
            (1948, 4636, 4.022779, 1334.779),
            (2108, 10908, 11.427435, 2627.435),
            (0, 1000, 0.8, -200),
            (0, 1000, 1, 0),
            (None, 1000, 1, None),
            (2000, 1000, 1, None),
            (0, True, 1, None),
            (0, "secret", 1, None),
            (0, 600001, 1, None),
        ]:
            with self.subTest(start=start, end=end):
                now = datetime.now(timezone.utc) - timedelta(seconds=15)
                events = [
                    types.SimpleNamespace(type="stt-vad-start", timestamp=now.isoformat(), data={"timestamp": start}),
                    types.SimpleNamespace(type="stt-vad-end", timestamp=(now + timedelta(seconds=seconds)).isoformat(),
                                          data={"timestamp": end}),
                ]
                debug = {"p": {"k": types.SimpleNamespace(events=events)}}
                hass = types.SimpleNamespace(data={"assist_pipeline": types.SimpleNamespace(pipeline_debug=debug)})
                run = dict(listening_utc=now, pipeline_key=("p", "k"),
                           marks={"listeningMonotonic": mod.time.monotonic() - 15})
                mod._assist_pipeline_marks(hass, "assist_satellite.test", run)
                self.assertIn("vadSpeechEndMonotonic", run["marks"])
                intervals = mod._vad_intervals(run)
                if expected is None:
                    self.assertIsNone(intervals)
                else:
                    self.assertEqual(intervals["vadEventMinusAudioMs"], expected)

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
