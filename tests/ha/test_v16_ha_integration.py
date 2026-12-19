"""Pure-Python HA integration tests wiring Track C arbitration events into Track B VoiceSessionBridge."""
import asyncio
import importlib.util
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG_DIR = ROOT / "custom_components" / "local_first_ai_gateway"

pkg = types.ModuleType("local_first_ai_gateway")
pkg.__path__ = [str(PKG_DIR)]
sys.modules.setdefault("local_first_ai_gateway", pkg)


def _load(name):
    spec = importlib.util.spec_from_file_location(
        f"local_first_ai_gateway.{name}", PKG_DIR / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"local_first_ai_gateway.{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


arb = _load("satellite_arbitration")
adapters = _load("satellite_arbitration_adapters")
vs = _load("voice_sessions")


class FakeHass:
    def __init__(self):
        self.tasks = []

    def async_create_task(self, coro):
        self.tasks.append(asyncio.create_task(coro))

    async def drain(self):
        tasks, self.tasks = self.tasks, []
        if tasks:
            await asyncio.gather(*tasks)


class FakeApi:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    async def request(self, path, **kwargs):
        self.calls.append((path, kwargs))
        if self.fail:
            raise RuntimeError("gateway offline")
        return {"accepted": True, "capabilities": {"runEvents": True}}


class V16HaIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_admission_does_not_end_listening_or_split_the_run(self):
        hass, api = FakeHass(), FakeApi()
        entity = "assist_satellite.study"
        bridge = vs.VoiceSessionBridge(hass, types.SimpleNamespace(entry_id="entry"), api,
                                       [entity], extended_events=True)
        sink = adapters.make_voice_bridge_event_sink(bridge, "entry", [entity], state_tracked=True)
        bridge._observe(entity, "listening")
        await hass.drain()
        first = api.calls[-1][1]["data"]
        sink(arb.VoiceRunEvent(entity, first["session"], "admitted", "measured",
                               runId="obs-1-assist_satellite.study", arbitrationOutcome="admitted",
                               reason="admitted:single_candidate"))
        await hass.drain()
        admitted = api.calls[-1][1]["data"]
        self.assertEqual(admitted["phase"], "listening")
        self.assertEqual(admitted["reason"], "admitted_single_candidate")
        self.assertEqual(admitted["runId"], first["runId"])
        self.assertNotIn("intentStartMonotonic", admitted)
        bridge._observe(entity, "processing")
        bridge._observe(entity, "listening")
        sink(arb.VoiceRunEvent(entity, first["session"], "suppressed", "measured"))
        await hass.drain()
        self.assertEqual(bridge.sessions[entity][1], "listening")
        self.assertNotEqual(bridge.sessions[entity][0], first["session"])

    async def test_arbitration_sink_bridges_to_voice_session_bridge_and_survives_offline_gateway(self):
        hass = FakeHass()
        api = FakeApi(fail=False)
        satellites = ["assist_satellite.living_room", "assist_satellite.kitchen"]
        bridge = vs.VoiceSessionBridge(
            hass,
            types.SimpleNamespace(entry_id="entry-v16"),
            api,
            satellites,
            extended_events=True,
        )
        sink = adapters.make_voice_bridge_event_sink(bridge, "entry-v16", satellites)
        now = [100.0]

        def clock():
            return now[0]

        cfg = arb.ArbitrationConfig(
            enabled=True,
            dry_run=False,
            collection_window_ms=0,
            groups={
                "main": arb.OverlapGroupConfig(
                    group_key="main", satellites=tuple(satellites), enabled=True
                )
            },
            satellites={
                "assist_satellite.living_room": arb.SatelliteConfig(
                    satellite_key="assist_satellite.living_room",
                    group_key="main",
                    entity_id="assist_satellite.living_room",
                    priority=10,
                ),
                "assist_satellite.kitchen": arb.SatelliteConfig(
                    satellite_key="assist_satellite.kitchen",
                    group_key="main",
                    entity_id="assist_satellite.kitchen",
                    priority=1,
                ),
            },
            entry_scope_id="entry-v16",
        )
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(
            cfg, adapter, clock=clock, event_sink=sink
        )

        d1, d2 = await asyncio.gather(
            coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    run_id="run-win",
                    satellite_key="assist_satellite.living_room",
                    entity_id="assist_satellite.living_room",
                    monotonic_arrival=100.0,
                    sequence=1,
                    audio_metric=arb.AudioQualitySignal(score=18.0, metric_kind="snr_db"),
                    profile="voice",
                )
            ),
            coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    run_id="run-lose",
                    satellite_key="assist_satellite.kitchen",
                    entity_id="assist_satellite.kitchen",
                    monotonic_arrival=100.02,
                    sequence=1,
                    audio_metric=arb.AudioQualitySignal(score=6.0, metric_kind="snr_db"),
                    profile="voice",
                )
            ),
        )
        await hass.drain()
        self.assertTrue(d1.admitted)
        self.assertFalse(d2.admitted)
        self.assertEqual(d2.outcome, arb.ArbitrationOutcome.SUPPRESSED_DUPLICATE)

        sent = [call[1]["data"] for call in api.calls]
        self.assertEqual(len(sent), 2)
        outcomes = {item["runId"]: item["arbitrationOutcome"] for item in sent}
        self.assertEqual(outcomes["run-win"], "accepted")
        self.assertEqual(outcomes["run-lose"], "rejected")
        self.assertTrue(all(item["groupKey"] == "main" for item in sent))

        # Gateway offline must NEVER block or fail HA-local admission
        api.fail = True
        now[0] = 105.0
        d3 = await coord.submit_and_wait(
            arb.ArbitrationCandidate(
                run_id="run-offline",
                satellite_key="assist_satellite.living_room",
                entity_id="assist_satellite.living_room",
                monotonic_arrival=105.0,
                sequence=2,
                profile="voice",
            )
        )
        await hass.drain()
        self.assertTrue(d3.admitted)
        self.assertEqual(coord.diagnostics_snapshot()["counters"]["sink_errors"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
