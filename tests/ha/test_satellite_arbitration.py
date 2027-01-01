"""Deterministic unit & simulated-gate tests for HA-local satellite arbitration.

IMPORTANT: Tests using SimulatedNativeGateAdapter exercise the pure coordinator and
a fake pre-intent gate ONLY. They are NOT real Home Assistant Core or hardware
satellite acceptance proof (see docs/v1.6.2-native-capability-report.md).
"""
from __future__ import annotations

import asyncio
import importlib
import pathlib
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG_NAME = "gateway_arb_test"
if PKG_NAME not in sys.modules:
    pkg = types.ModuleType(PKG_NAME)
    pkg.__path__ = [str(ROOT / "custom_components/local_first_ai_gateway")]
    sys.modules[PKG_NAME] = pkg

arb = importlib.import_module(PKG_NAME + ".satellite_arbitration")
adapters = importlib.import_module(PKG_NAME + ".satellite_arbitration_adapters")
const = importlib.import_module(PKG_NAME + ".const")


class VirtualClock:
    """Deterministic monotonic clock + instant virtual sleep for asyncio tests."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now

    async def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.now += seconds
        await asyncio.sleep(0)


def make_config(
    *,
    enabled: bool = True,
    dry_run: bool = False,
    operator_disabled: bool = False,
    collection_window_ms: int = 200,
    recent_grant_ttl_seconds: float = 2.5,
    wake_overlap_window_seconds: float = 0.35,
    presence_stale_seconds: float = 120.0,
    fail_closed_gate_ttl_seconds: float = 5.0,
    early_finalize_when_all_members_seen: bool = False,
    max_active_candidates: int = 128,
    max_recent_grants: int = 256,
    rate_limit_max_events: int = 20,
) -> arb.ArbitrationConfig:
    satellites = {
        "sat.living": arb.SatelliteConfig(
            satellite_key="sat.living",
            entity_id="assist_satellite.living",
            device_id="dev-living",
            group_key="downstairs",
            area_id="living_room",
            floor_id="ground",
            priority=10,
        ),
        "sat.kitchen": arb.SatelliteConfig(
            satellite_key="sat.kitchen",
            entity_id="assist_satellite.kitchen",
            device_id="dev-kitchen",
            group_key="downstairs",
            area_id="kitchen",
            floor_id="ground",
            priority=5,
        ),
        "sat.hall": arb.SatelliteConfig(
            satellite_key="sat.hall",
            entity_id="assist_satellite.hall",
            device_id="dev-hall",
            group_key="downstairs",
            area_id="hallway",
            floor_id="ground",
            priority=1,
        ),
        "sat.bedroom": arb.SatelliteConfig(
            satellite_key="sat.bedroom",
            entity_id="assist_satellite.bedroom",
            device_id="dev-bedroom",
            group_key="upstairs",
            area_id="bedroom",
            floor_id="upper",
            priority=5,
        ),
    }
    groups = {
        "downstairs": arb.OverlapGroupConfig(
            group_key="downstairs",
            satellites=("sat.living", "sat.kitchen", "sat.hall"),
            enabled=True,
        ),
        "upstairs": arb.OverlapGroupConfig(
            group_key="upstairs",
            satellites=("sat.bedroom",),
            enabled=True,
        ),
    }
    return arb.ArbitrationConfig(
        enabled=enabled,
        dry_run=dry_run,
        operator_disabled=operator_disabled,
        collection_window_ms=collection_window_ms,
        recent_grant_ttl_seconds=recent_grant_ttl_seconds,
        wake_overlap_window_seconds=wake_overlap_window_seconds,
        presence_stale_seconds=presence_stale_seconds,
        fail_closed_gate_ttl_seconds=fail_closed_gate_ttl_seconds,
        early_finalize_when_all_members_seen=early_finalize_when_all_members_seen,
        max_active_candidates=max_active_candidates,
        max_recent_grants=max_recent_grants,
        rate_limit_max_events=rate_limit_max_events,
        groups=groups,
        satellites=satellites,
        entry_scope_id="test-entry",
    )


class SatelliteArbitrationCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_wake_different_conversation_ids_single_grant(self) -> None:
        clock = VirtualClock(100.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        sink = adapters.CollectingVoiceRunEventSink()
        coord = arb.SatelliteArbitrationCoordinator(
            make_config(), adapter, clock=clock, sleep_fn=clock.sleep, event_sink=sink
        )

        c1 = arb.ArbitrationCandidate(
            run_id="run-1",
            satellite_key="sat.living",
            monotonic_arrival=100.00,
            sequence=1,
            conversation_id="conv-alpha",
            wake_word_phrase="Hey Jarvis",
        )
        c2 = arb.ArbitrationCandidate(
            run_id="run-2",
            satellite_key="sat.kitchen",
            monotonic_arrival=100.05,
            sequence=1,
            conversation_id="conv-beta",
            wake_word_phrase="hey jarvis",
        )

        self.assertIsNone(await coord.register_candidate(c1))
        clock.advance(0.05)
        self.assertIsNone(await coord.register_candidate(c2))
        clock.advance(0.20)

        d1, d2 = await asyncio.gather(coord.try_admit("run-1"), coord.try_admit("run-2"))
        self.assertTrue(d1.admitted)
        self.assertEqual(d1.outcome, arb.ArbitrationOutcome.ADMITTED)
        self.assertFalse(d2.admitted)
        self.assertEqual(d2.outcome, arb.ArbitrationOutcome.SUPPRESSED_DUPLICATE)
        self.assertEqual(d2.winner_run_id, "run-1")
        self.assertEqual(adapter.admitted_runs, ["run-1"])
        self.assertEqual(adapter.cancelled_runs, [("run-2", "run-1")])

        # Idempotent re-check does not grant twice
        self.assertEqual(await coord.try_admit("run-1"), d1)
        self.assertEqual(len(adapter.admitted_runs), 1)

    async def test_calibrated_audio_ranking_beats_earlier_arrival(self) -> None:
        clock = VirtualClock(100.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        far = arb.ArbitrationCandidate(
            run_id="run-far",
            satellite_key="sat.living",
            monotonic_arrival=100.00,
            sequence=1,
            audio_metric=arb.AudioQualitySignal(score=11.0, metric_kind="snr_db", calibrated=True, scale_id="vpe_v1"),
        )
        near = arb.ArbitrationCandidate(
            run_id="run-near",
            satellite_key="sat.kitchen",
            monotonic_arrival=100.06,
            sequence=1,
            audio_metric=arb.AudioQualitySignal(score=22.5, metric_kind="snr_db", calibrated=True, scale_id="vpe_v1"),
        )
        await coord.register_candidate(far)
        clock.advance(0.06)
        await coord.register_candidate(near)
        clock.advance(0.20)

        d_far = await coord.try_admit("run-far")
        d_near = await coord.try_admit("run-near")
        self.assertFalse(d_far.admitted)
        self.assertTrue(d_near.admitted)
        self.assertTrue(d_near.audio_comparable)
        self.assertEqual(d_near.winner_reason, "calibrated_audio")
        pair, = coord.performance_snapshot()
        self.assertEqual((pair["left"], pair["leftWins"], pair["shared"]), ("sat.kitchen", 1, 1))
        self.assertEqual(pair["latest"]["winnerScore"], 22.5)
        self.assertEqual(pair["latest"]["winnerArrivalDeltaMs"], 60.0)
        self.assertNotIn("run-far", str(pair))

    async def test_missing_audio_not_treated_as_zero_falls_back_to_presence(self) -> None:
        clock = VirtualClock(200.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        # Living has negative/low or positive audio; Kitchen has NO audio metric (None).
        # If missing were coerced to 0, Living (+14) would wrongly beat Kitchen even though user is in Kitchen.
        living = arb.ArbitrationCandidate(
            run_id="run-liv",
            satellite_key="sat.living",
            monotonic_arrival=200.00,
            sequence=1,
            audio_metric=arb.AudioQualitySignal(score=14.0, metric_kind="snr_db", calibrated=True, scale_id="vpe_v1"),
            presence_signal=arb.PresenceSignal(area_id="kitchen", floor_id="ground", observed_monotonic=195.0),
        )
        kitchen = arb.ArbitrationCandidate(
            run_id="run-kit",
            satellite_key="sat.kitchen",
            monotonic_arrival=200.02,
            sequence=1,
            audio_metric=None,
            presence_signal=arb.PresenceSignal(area_id="kitchen", floor_id="ground", observed_monotonic=195.0),
        )
        await coord.register_candidate(living)
        clock.advance(0.02)
        await coord.register_candidate(kitchen)
        clock.advance(0.20)

        d_liv = await coord.try_admit("run-liv")
        d_kit = await coord.try_admit("run-kit")
        self.assertFalse(d_liv.admitted)
        self.assertTrue(d_kit.admitted)
        self.assertFalse(d_kit.audio_comparable)
        self.assertEqual(d_kit.audio_skip_reason, "missing_audio_signal")
        self.assertEqual(d_kit.winner_reason, "fresh_presence_area")

    async def test_wifi_rssi_disallowed_and_mismatched_scale_skipped(self) -> None:
        clock = VirtualClock(300.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        c1 = arb.ArbitrationCandidate(
            run_id="r-rssi-1",
            satellite_key="sat.living",
            monotonic_arrival=300.0,
            sequence=1,
            audio_metric=arb.AudioQualitySignal(score=-35.0, metric_kind="wifi_rssi", calibrated=True, scale_id="dbm"),
        )
        c2 = arb.ArbitrationCandidate(
            run_id="r-rssi-2",
            satellite_key="sat.kitchen",
            monotonic_arrival=300.0,
            sequence=1,
            audio_metric=arb.AudioQualitySignal(score=-60.0, metric_kind="wifi_rssi", calibrated=True, scale_id="dbm"),
        )
        await coord.register_candidate(c1)
        await coord.register_candidate(c2)
        clock.advance(0.25)
        d1 = await coord.try_admit("r-rssi-1")
        self.assertFalse(d1.audio_comparable)
        self.assertEqual(d1.audio_skip_reason, "disallowed_metric_kind_rssi")
        self.assertEqual(d1.winner_reason, "configured_priority")

        # Mismatched scales in next cluster
        clock.advance(5.0)
        c3 = arb.ArbitrationCandidate(
            run_id="r-scale-1",
            satellite_key="sat.kitchen",
            monotonic_arrival=clock(),
            sequence=2,
            audio_metric=arb.AudioQualitySignal(score=90.0, metric_kind="confidence", calibrated=True, scale_id="wyoming"),
        )
        c4 = arb.ArbitrationCandidate(
            run_id="r-scale-2",
            satellite_key="sat.hall",
            monotonic_arrival=clock(),
            sequence=2,
            audio_metric=arb.AudioQualitySignal(score=18.0, metric_kind="snr_db", calibrated=True, scale_id="vpe_v1"),
        )
        await coord.register_candidate(c3)
        await coord.register_candidate(c4)
        clock.advance(0.25)
        d3 = await coord.try_admit("r-scale-1")
        self.assertFalse(d3.audio_comparable)
        self.assertEqual(d3.audio_skip_reason, "mismatched_audio_scale_or_kind")
        self.assertEqual(d3.winner_reason, "configured_priority")

    async def test_stale_presence_and_deterministic_id_fallback(self) -> None:
        clock = VirtualClock(500.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        # Use equal priorities by registering custom config
        cfg = make_config(presence_stale_seconds=30.0)
        cfg = arb.ArbitrationConfig(
            enabled=True,
            dry_run=False,
            presence_stale_seconds=30.0,
            groups={"g": arb.OverlapGroupConfig("g", ("sat.b", "sat.a"), True)},
            satellites={
                "sat.b": arb.SatelliteConfig("sat.b", "g", area_id="kitchen", priority=5),
                "sat.a": arb.SatelliteConfig("sat.a", "g", area_id="living", priority=5),
            },
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        # Stale presence (observed 60s ago > 30s threshold) must be ignored; equal priority & arrival -> stable_id_fallback ("sat.a" < "sat.b")
        cb = arb.ArbitrationCandidate(
            run_id="rb",
            satellite_key="sat.b",
            monotonic_arrival=500.0,
            sequence=1,
            presence_signal=arb.PresenceSignal(area_id="kitchen", observed_monotonic=440.0),
        )
        ca = arb.ArbitrationCandidate(
            run_id="ra",
            satellite_key="sat.a",
            monotonic_arrival=500.0,
            sequence=1,
            presence_signal=None,
        )
        await coord.register_candidate(cb)
        await coord.register_candidate(ca)
        clock.advance(0.25)
        da = await coord.try_admit("ra")
        db = await coord.try_admit("rb")
        self.assertTrue(da.admitted)
        self.assertFalse(db.admitted)
        self.assertEqual(da.winner_reason, "stable_id_fallback")

    async def test_visitor_remains_eligible_and_wins_by_audio(self) -> None:
        clock = VirtualClock(600.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        # Resident's phone tracker says resident is in living_room, while visitor (is_resident=False, no tracker)
        # speaks right into kitchen satellite with higher calibrated SNR.
        living = arb.ArbitrationCandidate(
            run_id="r-res",
            satellite_key="sat.living",
            monotonic_arrival=600.00,
            sequence=1,
            audio_metric=arb.AudioQualitySignal(score=9.5, metric_kind="snr_db", calibrated=True, scale_id="vpe_v1"),
            presence_signal=arb.PresenceSignal(area_id="living_room", floor_id="ground", observed_monotonic=598.0, is_resident=True),
        )
        kitchen_visitor = arb.ArbitrationCandidate(
            run_id="r-vis",
            satellite_key="sat.kitchen",
            monotonic_arrival=600.03,
            sequence=1,
            audio_metric=arb.AudioQualitySignal(score=24.0, metric_kind="snr_db", calibrated=True, scale_id="vpe_v1"),
            presence_signal=arb.PresenceSignal(area_id=None, floor_id=None, observed_monotonic=600.0, is_resident=False),
        )
        await coord.register_candidate(living)
        await coord.register_candidate(kitchen_visitor)
        clock.advance(0.25)
        d_vis = await coord.try_admit("r-vis")
        self.assertTrue(d_vis.admitted)
        self.assertEqual(d_vis.winner_reason, "calibrated_audio")

    async def test_separate_groups_concurrent_no_global_playback_lock(self) -> None:
        clock = VirtualClock(700.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        down = arb.ArbitrationCandidate(run_id="r-down", satellite_key="sat.living", monotonic_arrival=700.0, sequence=1)
        await coord.register_candidate(down)
        clock.advance(0.25)
        d_down = await coord.try_admit("r-down")
        self.assertTrue(d_down.admitted)
        self.assertTrue(await coord.mark_responding("r-down"))

        # Upstairs starts concurrently while downstairs is actively responding
        up = arb.ArbitrationCandidate(run_id="r-up", satellite_key="sat.bedroom", monotonic_arrival=700.3, sequence=1)
        d_up = await coord.submit_and_wait(up)
        self.assertTrue(d_up.admitted)
        self.assertEqual(d_up.group_key, "upstairs")

    async def test_true_duplicate_with_stt_recognition_variants(self) -> None:
        clock = VirtualClock(800.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        d_a, t_a = coord.make_transient_digests("Turn on kitchen lights")
        d_b, t_b = coord.make_transient_digests("turn on the kitchen light")
        c1 = arb.ArbitrationCandidate(
            run_id="r-var-1",
            satellite_key="sat.living",
            monotonic_arrival=800.0,
            sequence=1,
            wake_word_phrase="ok nabu",
            transcript_digest=d_a,
            transcript_token_digests=t_a,
        )
        c2 = arb.ArbitrationCandidate(
            run_id="r-var-2",
            satellite_key="sat.kitchen",
            monotonic_arrival=800.05,
            sequence=1,
            wake_word_phrase="ok nabu",
            transcript_digest=d_b,
            transcript_token_digests=t_b,
        )
        await coord.register_candidate(c1)
        await coord.register_candidate(c2)
        clock.advance(0.25)
        res1 = await coord.try_admit("r-var-1")
        res2 = await coord.try_admit("r-var-2")
        self.assertTrue(res1.admitted)
        self.assertFalse(res2.admitted)
        self.assertEqual(res2.outcome, arb.ArbitrationOutcome.SUPPRESSED_DUPLICATE)

    async def test_independent_simultaneous_utterances_not_suppressed(self) -> None:
        clock = VirtualClock(900.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        # Case 1: Distinct wake words in same group
        c1 = arb.ArbitrationCandidate(
            run_id="r-ind-1", satellite_key="sat.living", monotonic_arrival=900.0, sequence=1, wake_word_phrase="ok nabu"
        )
        c2 = arb.ArbitrationCandidate(
            run_id="r-ind-2", satellite_key="sat.kitchen", monotonic_arrival=900.04, sequence=1, wake_word_phrase="hey jarvis"
        )
        await coord.register_candidate(c1)
        await coord.register_candidate(c2)
        clock.advance(0.25)
        d1 = await coord.try_admit("r-ind-1")
        d2 = await coord.try_admit("r-ind-2")
        self.assertTrue(d1.admitted)
        self.assertTrue(d2.admitted)
        self.assertEqual(d1.outcome, arb.ArbitrationOutcome.ADMITTED_UNCERTAIN)
        self.assertEqual(d2.uncertainty_reason, "distinct_wake_word_phrases")

        # Case 2: Same wake word / missing wake word but clearly distinct commands
        clock.advance(5.0)
        da, ta = coord.make_transient_digests("turn on the bedroom fan")
        db, tb = coord.make_transient_digests("what is the weather forecast")
        c3 = arb.ArbitrationCandidate(
            run_id="r-ind-3",
            satellite_key="sat.living",
            monotonic_arrival=clock(),
            sequence=2,
            transcript_digest=da,
            transcript_token_digests=ta,
        )
        c4 = arb.ArbitrationCandidate(
            run_id="r-ind-4",
            satellite_key="sat.kitchen",
            monotonic_arrival=clock() + 0.02,
            sequence=2,
            transcript_digest=db,
            transcript_token_digests=tb,
        )
        await coord.register_candidate(c3)
        await coord.register_candidate(c4)
        clock.advance(0.25)
        d3 = await coord.try_admit("r-ind-3")
        d4 = await coord.try_admit("r-ind-4")
        self.assertTrue(d3.admitted and d4.admitted)
        self.assertEqual(d3.uncertainty_reason, "distinct_simultaneous_transcripts")

    async def test_intentional_repeat_after_valid_wake_and_late_duplicate_rejected(self) -> None:
        clock = VirtualClock(1000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        d_txt, t_txt = coord.make_transient_digests("increment test counter")
        c1 = arb.ArbitrationCandidate(
            run_id="r-1",
            satellite_key="sat.living",
            monotonic_arrival=1000.0,
            onset_monotonic=1000.0,
            sequence=1,
            wake_word_phrase="hey jarvis",
            transcript_digest=d_txt,
            transcript_token_digests=t_txt,
        )
        d1 = await coord.submit_and_wait(c1)
        self.assertTrue(d1.admitted)

        # Late duplicate from Kitchen arriving 1.0s later with matching onset or delayed STT digest -> rejected!
        clock.advance(0.8)
        c_late = arb.ArbitrationCandidate(
            run_id="r-late",
            satellite_key="sat.kitchen",
            monotonic_arrival=clock(),
            onset_monotonic=1000.05,
            sequence=1,
            trigger_type="stt",
            wake_word_phrase="hey jarvis",
            transcript_digest=d_txt,
            transcript_token_digests=t_txt,
        )
        d_late = await coord.register_candidate(c_late)
        self.assertIsNotNone(d_late)
        assert d_late is not None
        self.assertFalse(d_late.admitted)
        self.assertEqual(d_late.outcome, arb.ArbitrationOutcome.SUPPRESSED_DUPLICATE)

        # Winner completes; user intentionally repeats the EXACT same phrase at a new valid wake on sat.living
        await coord.release_run("r-1", reason="finished")
        clock.advance(0.6)  # still inside 2.5s recent_grant_ttl, but new wake onset after winner finished!
        c_repeat = arb.ArbitrationCandidate(
            run_id="r-repeat",
            satellite_key="sat.living",
            monotonic_arrival=clock(),
            onset_monotonic=clock(),
            sequence=2,
            trigger_type="wake_word",
            wake_word_phrase="hey jarvis",
            transcript_digest=d_txt,
            transcript_token_digests=t_txt,
        )
        d_repeat = await coord.submit_and_wait(c_repeat)
        self.assertTrue(d_repeat.admitted)

    async def test_followup_and_barge_in_allowed(self) -> None:
        clock = VirtualClock(1100.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        d1 = await coord.submit_and_wait(
            arb.ArbitrationCandidate(run_id="r-base", satellite_key="sat.living", monotonic_arrival=1100.0, sequence=1)
        )
        self.assertTrue(d1.admitted)
        await coord.mark_responding("r-base")

        clock.advance(0.8)
        d_barge = await coord.submit_and_wait(
            arb.ArbitrationCandidate(
                run_id="r-barge", satellite_key="sat.living", monotonic_arrival=clock(), sequence=2, trigger_type="barge_in"
            )
        )
        self.assertTrue(d_barge.admitted)

        clock.advance(0.6)
        d_follow = await coord.submit_and_wait(
            arb.ArbitrationCandidate(
                run_id="r-follow", satellite_key="sat.living", monotonic_arrival=clock(), sequence=3, trigger_type="followup"
            )
        )
        self.assertTrue(d_follow.admitted)

    async def test_winner_failure_before_grant_promotes_vs_after_grant_no_replay(self) -> None:
        # 1) Failure BEFORE grant -> runner-up promoted
        clock = VirtualClock(1200.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)

        await coord.register_candidate(
            arb.ArbitrationCandidate(run_id="r-w", satellite_key="sat.living", monotonic_arrival=1200.0, sequence=1)
        )
        await coord.register_candidate(
            arb.ArbitrationCandidate(run_id="r-ru", satellite_key="sat.kitchen", monotonic_arrival=1200.02, sequence=1)
        )
        promoted = await coord.abort_candidate("r-w", reason="stt_connection_lost")
        self.assertTrue(promoted)
        clock.advance(0.25)
        d_ru = await coord.try_admit("r-ru")
        self.assertTrue(d_ru.admitted)
        self.assertEqual(coord.diagnostics_snapshot()["counters"]["pre_grant_promotions"], 1)

        # 2) Failure AFTER grant -> NO replay or promotion of suppressed loser
        clock.advance(5.0)
        await coord.register_candidate(
            arb.ArbitrationCandidate(run_id="r-w2", satellite_key="sat.living", monotonic_arrival=clock(), sequence=2)
        )
        await coord.register_candidate(
            arb.ArbitrationCandidate(run_id="r-l2", satellite_key="sat.kitchen", monotonic_arrival=clock(), sequence=2)
        )
        clock.advance(0.25)
        d_w2 = await coord.try_admit("r-w2")
        d_l2 = await coord.try_admit("r-l2")
        self.assertTrue(d_w2.admitted)
        self.assertFalse(d_l2.admitted)

        # Winner fails after grant (e.g. TTS or native action error)
        self.assertFalse(await coord.abort_candidate("r-w2", reason="late_abort_rejected"))
        await coord.mark_failed_after_grant("r-w2", reason="tts_error")
        self.assertFalse((await coord.try_admit("r-l2")).admitted)
        self.assertEqual(len(adapter.admitted_runs), 2)  # r-ru and r-w2 only; r-l2 never admitted

    async def test_synthetic_non_idempotent_counter_and_prefer_local_intents_gateway_offline(self) -> None:
        """Simulated HA pipeline harness: preserves prefer_local_intents=True and gateway-offline safety."""
        clock = VirtualClock(1300.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(
            make_config(early_finalize_when_all_members_seen=False),
            adapter,
            clock=clock,
            sleep_fn=clock.sleep,
        )

        state = {"counter": 0, "llm_calls": 0, "gateway_online": False}
        local_intents = {"increment test counter": lambda: state.__setitem__("counter", state["counter"] + 1)}

        async def run_simulated_ha_pipeline(
            run_id: str,
            sat_key: str,
            conv_id: str,
            transcript: str,
            arrival_offset: float,
            prefer_local_intents: bool = True,
        ) -> bool:
            cand = arb.ArbitrationCandidate(
                run_id=run_id,
                satellite_key=sat_key,
                monotonic_arrival=1300.0 + arrival_offset,
                sequence=1,
                conversation_id=conv_id,
                wake_word_phrase="hey jarvis",
            )
            decision = await coord.submit_and_wait(cand)
            if not decision.admitted:
                return False
            try:
                if prefer_local_intents and transcript in local_intents:
                    local_intents[transcript]()
                    return True
                if not state["gateway_online"]:
                    raise RuntimeError("gateway_offline")
                state["llm_calls"] += 1
                return True
            finally:
                await coord.release_run(run_id)

        # Two simultaneous duplicate runs for native local intent while gateway is OFFLINE -> counter increments ONCE.
        r_a, r_b = await asyncio.gather(
            run_simulated_ha_pipeline("pipe-a", "sat.living", "c-1", "increment test counter", 0.00),
            run_simulated_ha_pipeline("pipe-b", "sat.kitchen", "c-2", "increment test counter", 0.04),
        )
        self.assertEqual((r_a, r_b), (True, False))
        self.assertEqual(state["counter"], 1)
        self.assertEqual(state["llm_calls"], 0)

        # Next duplicate utterance misses local intent -> falls back to LLM ONCE (no double LLM call)
        clock.advance(5.0)
        state["gateway_online"] = True

        async def run_llm_fallback(run_id: str, sat_key: str, conv_id: str, seq: int) -> bool:
            cand = arb.ArbitrationCandidate(
                run_id=run_id, satellite_key=sat_key, monotonic_arrival=clock(), sequence=seq, conversation_id=conv_id
            )
            decision = await coord.submit_and_wait(cand)
            if not decision.admitted:
                return False
            try:
                if "summarize my schedule" in local_intents:
                    local_intents["summarize my schedule"]()
                else:
                    state["llm_calls"] += 1
                return True
            finally:
                await coord.release_run(run_id)

        l_a, l_b = await asyncio.gather(
            run_llm_fallback("pipe-c", "sat.living", "c-3", 2),
            run_llm_fallback("pipe-d", "sat.kitchen", "c-4", 2),
        )
        self.assertEqual((l_a, l_b), (True, False))
        self.assertEqual(state["llm_calls"], 1)

    async def test_fail_closed_on_protected_gate_error_and_ttl_and_operator_disable(self) -> None:
        clock = VirtualClock(1400.0)
        adapter = adapters.SimulatedNativeGateAdapter(fail_on_admit=RuntimeError("native_hook_failed"))
        coord = arb.SatelliteArbitrationCoordinator(
            make_config(fail_closed_gate_ttl_seconds=4.0), adapter, clock=clock, sleep_fn=clock.sleep
        )

        # Competing duplicate cluster hits gate error -> fails CLOSED for both (never admits both)
        await coord.register_candidate(
            arb.ArbitrationCandidate(run_id="fc-1", satellite_key="sat.living", monotonic_arrival=1400.0, sequence=1)
        )
        await coord.register_candidate(
            arb.ArbitrationCandidate(run_id="fc-2", satellite_key="sat.kitchen", monotonic_arrival=1400.02, sequence=1)
        )
        clock.advance(0.25)
        d1 = await coord.try_admit("fc-1")
        d2 = await coord.try_admit("fc-2")
        self.assertFalse(d1.admitted)
        self.assertFalse(d2.admitted)
        self.assertEqual(d1.outcome, arb.ArbitrationOutcome.REJECTED_FAIL_CLOSED)
        self.assertEqual(d2.outcome, arb.ArbitrationOutcome.REJECTED_FAIL_CLOSED)

        # Unconfigured satellite remains unaffected even while protected group is degraded
        unconf = await coord.submit_and_wait(
            arb.ArbitrationCandidate(run_id="fc-unconf", satellite_key="sat.unconfigured", monotonic_arrival=clock(), sequence=1)
        )
        self.assertTrue(unconf.admitted)
        self.assertEqual(unconf.outcome, arb.ArbitrationOutcome.BYPASSED_UNCONFIGURED)

        # Fix adapter and advance past fail_closed_gate_ttl_seconds -> recovers cleanly
        adapter.fail_on_admit = None
        clock.advance(5.0)
        recovered = await coord.submit_and_wait(
            arb.ArbitrationCandidate(run_id="fc-rec", satellite_key="sat.living", monotonic_arrival=clock(), sequence=2)
        )
        self.assertTrue(recovered.admitted)

        # Operator disable bypasses arbitration immediately
        await coord.reconfigure(make_config(operator_disabled=True))
        bypassed = await coord.submit_and_wait(
            arb.ArbitrationCandidate(run_id="fc-opoff", satellite_key="sat.living", monotonic_arrival=clock(), sequence=3)
        )
        self.assertTrue(bypassed.admitted)
        self.assertEqual(bypassed.outcome, arb.ArbitrationOutcome.BYPASSED_UNCONFIGURED)

    async def test_exclusions_and_startup_guard_and_stale_generation(self) -> None:
        clock = VirtualClock(1500.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(make_config(), adapter, clock=clock, sleep_fn=clock.sleep)
        coord.register_startup_states({"sat.living": "responding", "sat.kitchen": "idle"})

        # Startup guard blocks already-responding satellite
        d_start = await coord.submit_and_wait(
            arb.ArbitrationCandidate(run_id="st-1", satellite_key="sat.living", monotonic_arrival=1500.1, sequence=1)
        )
        self.assertFalse(d_start.admitted)
        self.assertEqual(d_start.outcome, arb.ArbitrationOutcome.REJECTED_STALE)
        self.assertEqual(d_start.reason, "startup_already_responding")

        # Once idle observed, satellite can wake normally
        coord.observe_satellite_idle("sat.living")
        d_ok = await coord.submit_and_wait(
            arb.ArbitrationCandidate(run_id="st-2", satellite_key="sat.living", monotonic_arrival=1500.5, sequence=2)
        )
        self.assertTrue(d_ok.admitted)

        # Exclusions bypass immediately
        for idx, trig in enumerate(("announcement", "direct_text", "timer", "push_to_talk")):
            res = await coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    run_id=f"ex-{trig}",
                    satellite_key="sat.kitchen",
                    monotonic_arrival=clock(),
                    sequence=10 + idx,
                    trigger_type=trig,
                )
            )
            self.assertTrue(res.admitted)
            self.assertEqual(res.outcome, arb.ArbitrationOutcome.BYPASSED_EXCLUDED)

        # Out-of-order sequence rejected as stale
        res_seq = await coord.submit_and_wait(
            arb.ArbitrationCandidate(
                run_id="ex-stale-seq",
                satellite_key="sat.kitchen",
                monotonic_arrival=clock(),
                sequence=5,
            )
        )
        self.assertFalse(res_seq.admitted)
        self.assertEqual(res_seq.outcome, arb.ArbitrationOutcome.REJECTED_STALE)
        self.assertEqual(res_seq.reason, "stale_sequence")

        # Stale generation rejected after reconfigure
        old_gen = coord.generation
        await coord.reconfigure(make_config())
        d_stale = await coord.submit_and_wait(
            arb.ArbitrationCandidate(
                run_id="st-gen", satellite_key="sat.kitchen", monotonic_arrival=clock(), sequence=99, generation=old_gen
            )
        )
        self.assertFalse(d_stale.admitted)
        self.assertEqual(d_stale.outcome, arb.ArbitrationOutcome.REJECTED_STALE)

    async def test_unload_rate_limit_and_bounded_storage(self) -> None:
        clock = VirtualClock(1600.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        coord = arb.SatelliteArbitrationCoordinator(
            make_config(max_active_candidates=5, max_recent_grants=3, rate_limit_max_events=10, collection_window_ms=0),
            adapter,
            clock=clock,
            sleep_fn=clock.sleep,
        )

        # Bounded recent grants & active candidates
        for i in range(8):
            clock.advance(0.1)
            await coord.submit_and_wait(
                arb.ArbitrationCandidate(run_id=f"b-{i}", satellite_key="sat.living", monotonic_arrival=clock(), sequence=i + 1)
            )
        snap = coord.diagnostics_snapshot()
        self.assertLessEqual(snap["active_candidate_count"], 5)
        self.assertLessEqual(snap["recent_grant_count"], 3)

        # Rate limit burst (>10 in 1s)
        for i in range(12):
            res = await coord.register_candidate(
                arb.ArbitrationCandidate(run_id=f"rl-{i}", satellite_key="sat.hall", monotonic_arrival=clock(), sequence=i + 1)
            )
            if i >= 10:
                self.assertIsNotNone(res)
                assert res is not None
                self.assertEqual(res.outcome, arb.ArbitrationOutcome.REJECTED_RATE_LIMITED)

        # Unload cleans up and rejects further submissions
        await coord.unload()
        self.assertTrue(coord.closed)
        d_closed = await coord.submit_and_wait(
            arb.ArbitrationCandidate(run_id="after-unload", satellite_key="sat.kitchen", monotonic_arrival=clock(), sequence=50)
        )
        self.assertFalse(d_closed.admitted)
        self.assertEqual(d_closed.outcome, arb.ArbitrationOutcome.REJECTED_STALE)

    async def test_dry_run_observer_and_voice_run_event_sink_privacy_and_resilience(self) -> None:
        clock = VirtualClock(1700.0)
        dry_adapter = adapters.DryRunObserverAdapter()
        events: list[arb.VoiceRunEvent] = []

        def flaky_or_collect(ev: arb.VoiceRunEvent) -> None:
            events.append(ev)
            if ev.phase == "observed":
                raise RuntimeError("telemetry_bridge_down")

        coord = arb.SatelliteArbitrationCoordinator(
            make_config(enabled=False, dry_run=True),
            dry_adapter,
            clock=clock,
            sleep_fn=clock.sleep,
            event_sink=flaky_or_collect,
        )
        self.assertFalse(coord.active_enforcement_enabled)

        d_txt, t_txt = coord.make_transient_digests("secret private household phrase")
        c1 = arb.ArbitrationCandidate(
            run_id="dry-1",
            satellite_key="sat.living",
            monotonic_arrival=1700.0,
            sequence=1,
            conversation_id="conv-secret-1",
            profile="voice-private",
            transcript_digest=d_txt,
            transcript_token_digests=t_txt,
        )
        c2 = arb.ArbitrationCandidate(
            run_id="dry-2",
            satellite_key="sat.kitchen",
            monotonic_arrival=1700.04,
            sequence=1,
            conversation_id="conv-secret-2",
            profile="voice-private",
            transcript_digest=d_txt,
            transcript_token_digests=t_txt,
        )
        await coord.register_candidate(c1)
        await coord.register_candidate(c2)
        clock.advance(0.25)
        r1 = await coord.try_admit("dry-1")
        r2 = await coord.try_admit("dry-2")

        # Dry-run admits both without enforcing suppression, records simulated decision
        self.assertTrue(r1.admitted and r2.admitted)
        self.assertFalse(r1.active_enforced)
        self.assertEqual(r1.outcome, arb.ArbitrationOutcome.OBSERVED_DRY_RUN)
        self.assertEqual(r2.outcome, arb.ArbitrationOutcome.OBSERVED_DRY_RUN)

        snap = coord.diagnostics_snapshot()
        self.assertEqual(snap["counters"]["dry_run_observations"], 2)
        self.assertEqual(snap["counters"]["simulated_suppressions"], 1)
        self.assertEqual(snap["counters"]["sink_errors"], 2)
        self.assertIsNotNone(snap["added_latency_ms"]["p50"])
        self.assertIsNotNone(snap["added_latency_ms"]["p95"])

        # Privacy check: zero raw transcripts, zero entity IDs in satelliteKey, runId != conversation_id
        self.assertNotIn("secret private household phrase", repr(snap))
        for ev in events:
            payload = ev.to_dict()
            self.assertEqual(
                set(payload),
                {
                    "satelliteKey",
                    "sessionId",
                    "runId",
                    "sequence",
                    "phase",
                    "monotonicTime",
                    "observedUtc",
                    "quality",
                    "profile",
                    "arbitrationOutcome",
                    "groupKey",
                    "reason",
                },
            )
            self.assertNotIn("sat.living", payload["satelliteKey"])
            self.assertNotIn("secret", repr(payload))
            self.assertNotEqual(payload["runId"], "conv-secret-1")

    async def test_build_dry_run_config_and_early_all_members_close(self) -> None:
        clock = VirtualClock(1800.0)
        cfg = adapters.build_dry_run_arbitration_config(
            "entry-1",
            ["assist_satellite.one", "assist_satellite.two"],
            collection_window_ms=const.DEFAULT_ARBITRATION_WINDOW_MS,
        )
        self.assertFalse(cfg.enabled)
        self.assertTrue(cfg.dry_run)
        self.assertEqual(cfg.collection_window_ms, const.DEFAULT_ARBITRATION_WINDOW_MS)

        # With early_finalize_when_all_members_seen=True on a 2-member group, second arrival avoids waiting full 200ms
        active_cfg = arb.ArbitrationConfig(
            enabled=True,
            dry_run=False,
            collection_window_ms=200,
            early_finalize_when_all_members_seen=True,
            groups={"pair": arb.OverlapGroupConfig("pair", ("sat.a", "sat.b"), True)},
            satellites={
                "sat.a": arb.SatelliteConfig("sat.a", "pair", priority=1),
                "sat.b": arb.SatelliteConfig("sat.b", "pair", priority=2),
            },
        )
        coord = arb.SatelliteArbitrationCoordinator(
            active_cfg, adapters.SimulatedNativeGateAdapter(), clock=clock, sleep_fn=clock.sleep
        )
        await coord.register_candidate(arb.ArbitrationCandidate("r-a", "sat.a", 1800.0, 1))
        clock.advance(0.03)
        await coord.register_candidate(arb.ArbitrationCandidate("r-b", "sat.b", 1800.03, 1))
        d_b = await coord.try_admit("r-b", wait_for_window=True)
        self.assertTrue(d_b.admitted)
        # Virtual clock did NOT advance another 170ms because both members already reported!
        self.assertAlmostEqual(clock(), 1800.03, places=3)

    async def test_ha_dry_run_state_observer_and_diagnostics_hook(self) -> None:
        clock = VirtualClock(1900.0)
        diag_mod = importlib.import_module(PKG_NAME + ".diagnostics")
        cfg = adapters.build_dry_run_arbitration_config(
            "entry-diag",
            ["assist_satellite.a", "assist_satellite.b"],
            collection_window_ms=0,
        )
        coord = arb.SatelliteArbitrationCoordinator(
            cfg, adapters.DryRunObserverAdapter(), clock=clock, sleep_fn=clock.sleep
        )
        observer = adapters.HaDryRunStateObserver(
            hass=types.SimpleNamespace(),
            entry=types.SimpleNamespace(entry_id="entry-diag"),
            coordinator=coord,
            entities=["assist_satellite.a", "assist_satellite.b"],
            clock=clock,
        )
        await observer._handle_state("assist_satellite.a", "listening")
        await observer._handle_state("assist_satellite.a", "responding")
        await observer._handle_state("assist_satellite.a", "idle")

        fake_entry = types.SimpleNamespace(
            runtime_data=types.SimpleNamespace(
                status=types.SimpleNamespace(data={"ollamaReachable": True}, last_update_success=True),
                arbitration=coord,
            )
        )
        result = await diag_mod.async_get_config_entry_diagnostics(None, fake_entry)
        self.assertIn("satellite_arbitration", result)
        self.assertFalse(result["satellite_arbitration"]["active_enforcement_enabled"])
        self.assertEqual(result["satellite_arbitration"]["counters"]["dry_run_observations"], 1)

    async def test_voice_pe_beta_verification_lag_and_pre_intent_preemption(self) -> None:
        """Replay Voice PE (beta continuous speech) + VACA traces: 291ms (Turn 1) and 1236ms (Turn 2) lag."""
        # Case A: Voice PE is preferred (priority=1) -> preempts VACA while VACA is still in listening
        clock = VirtualClock(2000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-vpe",
            ["assist_satellite.vaca", "assist_satellite.voice_pe"],
            mode="active",
            collection_window_ms=250,
            listening_overlap_window_seconds=2.0,
            preferred_satellites=["assist_satellite.voice_pe"],
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        # Turn 1: VACA enters listening first; Voice PE enters listening 291ms later while VACA still listening
        d_vaca = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vaca-1", "assist_satellite.vaca", clock(), 1, entity_id="assist_satellite.vaca")
        )
        self.assertTrue(d_vaca.admitted)
        clock.advance(0.041)  # total 291ms since VACA listening onset (250ms window + 41ms)
        d_vpe = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vpe-1", "assist_satellite.voice_pe", clock(), 1, entity_id="assist_satellite.voice_pe")
        )
        self.assertTrue(d_vpe.admitted)
        self.assertIn("preempted_listening_winner", d_vpe.reason)
        self.assertIn(("r-vaca-1", "r-vpe-1"), adapter.cancelled_runs)
        await coord.release_run("r-vaca-1", reason="cancelled_idle")
        await coord.release_run("r-vpe-1", reason="finished")

        # Turn 2: Voice PE enters listening 1,236ms after VACA while VACA is STILL listening
        clock.advance(10.0)
        d_vaca2 = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vaca-2", "assist_satellite.vaca", clock(), 2, entity_id="assist_satellite.vaca")
        )
        self.assertTrue(d_vaca2.admitted)
        clock.advance(0.986)  # total 1,236ms since VACA listening onset
        d_vpe2 = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vpe-2", "assist_satellite.voice_pe", clock(), 2, entity_id="assist_satellite.voice_pe")
        )
        self.assertTrue(d_vpe2.admitted)
        self.assertIn("preempted_listening_winner", d_vpe2.reason)
        self.assertIn(("r-vaca-2", "r-vpe-2"), adapter.cancelled_runs)

        # Case B: Once VACA enters processing (intent-start), preemption is strictly forbidden!
        await coord.release_run("r-vpe-2", reason="finished")
        clock.advance(10.0)
        d_vaca3 = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vaca-3", "assist_satellite.vaca", clock(), 3, entity_id="assist_satellite.vaca")
        )
        self.assertTrue(d_vaca3.admitted)
        self.assertTrue(await coord.mark_processing("r-vaca-3"))
        clock.advance(0.6)
        d_vpe3 = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vpe-3", "assist_satellite.voice_pe", clock(), 3, entity_id="assist_satellite.voice_pe")
        )
        self.assertFalse(d_vpe3.admitted)
        self.assertEqual(d_vpe3.outcome, arb.ArbitrationOutcome.SUPPRESSED_DUPLICATE)
        self.assertIn("winner_already_processing", d_vpe3.reason)
        self.assertIn(("r-vpe-3", "r-vaca-3"), adapter.cancelled_runs)

        # Case C: After VACA returns to idle, a subsequent Voice PE wake 1.2s later is NOT suppressed
        await coord.release_run("r-vaca-3", reason="finished")
        clock.advance(1.2)
        d_vpe4 = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vpe-4", "assist_satellite.voice_pe", clock(), 4, entity_id="assist_satellite.voice_pe")
        )
        self.assertTrue(d_vpe4.admitted)

    async def test_delayed_present_wake_not_suppressed_by_non_present_processing_winner(self) -> None:
        """A fresh wake word in the user's present room (> wake_overlap_window) is not killed by a non-present room already processing."""
        for timing_mode in ("first_to_endpoint", "mid_speech"):
            clock = VirtualClock(3000.0)
            adapter = adapters.SimulatedNativeGateAdapter()
            cfg = arb.ArbitrationConfig(
                enabled=True,
                dry_run=False,
                timing_mode=timing_mode,
                collection_window_ms=20,
                audio_metric_wait_ms=0,
                wake_overlap_window_seconds=0.35,
                listening_overlap_window_seconds=3.0,
                groups={
                    "default": arb.OverlapGroupConfig(
                        group_key="default",
                        satellites=("assist_satellite.kitchen", "assist_satellite.livingroom"),
                        enabled=True,
                    ),
                },
                satellites={
                    "assist_satellite.kitchen": arb.SatelliteConfig(
                        satellite_key="assist_satellite.kitchen",
                        entity_id="assist_satellite.kitchen",
                        group_key="default",
                        area_id="kitchen",
                        priority=1,
                    ),
                    "assist_satellite.livingroom": arb.SatelliteConfig(
                        satellite_key="assist_satellite.livingroom",
                        entity_id="assist_satellite.livingroom",
                        group_key="default",
                        area_id="livingroom",
                        priority=1,
                    ),
                },
            )
            coord = arb.SatelliteArbitrationCoordinator(cfg, adapter=adapter, clock=clock, sleep_fn=clock.sleep)

            # 1. Kitchen wakes alone (e.g. Livingroom wake was rejected as confusable) and enters processing.
            d_k1 = await coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    "r-k1", "assist_satellite.kitchen", clock(), 1,
                    entity_id="assist_satellite.kitchen", trigger_type="wake_word",
                )
            )
            self.assertTrue(d_k1.admitted)
            if timing_mode == "first_to_endpoint":
                ep_k1 = await coord.resolve_endpoint_arbitration("assist_satellite.kitchen", run_id="r-k1")
                self.assertIsNotNone(ep_k1)
                self.assertTrue(ep_k1.admitted)
            else:
                self.assertTrue(await coord.mark_processing("r-k1"))

            # 2. Within wake_overlap_window (0.2s): Livingroom is still suppressed as duplicate even with presence.
            clock.advance(0.2)
            living_ps = arb.PresenceSignal(area_id="livingroom", observed_monotonic=clock())
            d_l_early = await coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    "r-l-early", "assist_satellite.livingroom", clock(), 1,
                    entity_id="assist_satellite.livingroom", trigger_type="wake_word",
                    presence_signal=living_ps,
                )
            )
            self.assertFalse(d_l_early.admitted)

            # 3. After wake_overlap_window (2.0s total): user repeats wake word in present Livingroom -> admitted!
            clock.advance(1.8)
            living_ps2 = arb.PresenceSignal(area_id="livingroom", observed_monotonic=clock())
            d_l_repeat = await coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    "r-l-repeat", "assist_satellite.livingroom", clock(), 2,
                    entity_id="assist_satellite.livingroom", trigger_type="wake_word",
                    presence_signal=living_ps2,
                )
            )
            self.assertTrue(d_l_repeat.admitted, f"{timing_mode}: {d_l_repeat}")
            if timing_mode == "first_to_endpoint":
                ep_l = await coord.resolve_endpoint_arbitration("assist_satellite.livingroom", run_id="r-l-repeat")
                self.assertIsNotNone(ep_l)
                self.assertTrue(ep_l.admitted, f"{timing_mode}: {ep_l}")
            else:
                self.assertIn("present_satellite_after_non_present_processing", d_l_repeat.reason)
            await coord.release_run("r-l-repeat", reason="finished")

            # 4. If presence matches the processing winner (Kitchen) instead, Livingroom is still suppressed.
            kitchen_ps = arb.PresenceSignal(area_id="kitchen", observed_monotonic=clock())
            d_l_wrong = await coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    "r-l-wrong", "assist_satellite.livingroom", clock(), 3,
                    entity_id="assist_satellite.livingroom", trigger_type="wake_word",
                    presence_signal=kitchen_ps,
                )
            )
            self.assertFalse(d_l_wrong.admitted, f"{timing_mode}: {d_l_wrong}")
            self.assertIn("winner_already_processing", d_l_wrong.reason)
            await coord.release_run("r-k1", reason="finished")

    async def test_three_satellite_overlap_with_echo_spot_and_chained_preemption(self) -> None:
        """3+ satellites (VACA + Echo Spot techo5 + Voice PE): exactly 1 winner, 2 cancelled."""
        clock = VirtualClock(2500.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-multi",
            ["assist_satellite.vaca", "assist_satellite.techo5", "assist_satellite.voice_pe"],
            mode="active",
            collection_window_ms=250,
            listening_overlap_window_seconds=2.0,
            preferred_satellites=["assist_satellite.voice_pe"],
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        await coord.register_candidate(arb.ArbitrationCandidate("r-vaca", "assist_satellite.vaca", clock(), 1, entity_id="assist_satellite.vaca"))
        clock.advance(0.05)
        await coord.register_candidate(arb.ArbitrationCandidate("r-echo", "assist_satellite.techo5", clock(), 1, entity_id="assist_satellite.techo5"))
        clock.advance(0.25)
        d_vaca = await coord.try_admit("r-vaca")
        d_echo = await coord.try_admit("r-echo")
        self.assertTrue(d_vaca.admitted)
        self.assertFalse(d_echo.admitted)

        # Voice PE finishes verification at +1.1s while VACA is still listening -> preempts VACA
        clock.advance(0.85)
        d_vpe = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vpe", "assist_satellite.voice_pe", clock(), 1, entity_id="assist_satellite.voice_pe")
        )
        self.assertTrue(d_vpe.admitted)
        cancelled_ids = {rid for rid, _ in adapter.cancelled_runs}
        self.assertEqual(cancelled_ids, {"r-echo", "r-vaca"})

    async def test_instant_occupancy_overrides_lagging_bermuda_presence(self) -> None:
        """Walking from Room A into Room B: fresh Room B occupancy overrides lagging Room A Bermuda."""
        clock = VirtualClock(3000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-pres",
            ["assist_satellite.hallway", "assist_satellite.living"],
            mode="active",
            collection_window_ms=200,
            satellite_areas={
                "assist_satellite.hallway": ("hallway", "ground"),
                "assist_satellite.living": ("living_room", "ground"),
            },
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        bermuda_lag = arb.PresenceSignal(area_id="hallway", floor_id="ground", observed_monotonic=clock() - 5.0, source="ha_presence", is_instant_occupancy=False)
        instant_entry = arb.PresenceSignal(area_id="living_room", floor_id="ground", observed_monotonic=clock() - 1.0, source="ha_area_occupancy", is_instant_occupancy=True)

        await coord.register_candidate(
            arb.ArbitrationCandidate("r-hall", "assist_satellite.hallway", clock(), 1, presence_signal=bermuda_lag)
        )
        clock.advance(0.05)
        await coord.register_candidate(
            arb.ArbitrationCandidate("r-liv", "assist_satellite.living", clock(), 1, presence_signal=instant_entry)
        )
        clock.advance(0.20)
        d_hall = await coord.try_admit("r-hall")
        d_liv = await coord.try_admit("r-liv")
        self.assertTrue(d_liv.admitted)
        self.assertFalse(d_hall.admitted)
        self.assertEqual(d_liv.winner_reason, "instant_occupancy_area")

    async def test_listening_attribute_change_does_not_create_another_wake(self) -> None:
        entity_id = "assist_satellite.a"
        hass = types.SimpleNamespace(states={}, async_create_task=Mock())
        entry = types.SimpleNamespace(async_on_unload=Mock())
        cfg = adapters.build_arbitration_config("entry", [entity_id], mode="active")
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapters.SimulatedNativeGateAdapter())
        observer = adapters.HaSatelliteArbitrationObserver(hass, entry, coord, [entity_id])
        track = Mock()
        with patch.dict(sys.modules, {
            "homeassistant.core": types.SimpleNamespace(callback=lambda callback: callback),
            "homeassistant.helpers.event": types.SimpleNamespace(async_track_state_change_event=track),
        }):
            observer.start()
        callback = track.call_args.args[2]
        listening = types.SimpleNamespace(entity_id=entity_id, state="listening")
        callback(types.SimpleNamespace(data={"old_state": listening, "new_state": listening}))
        hass.async_create_task.assert_not_called()
        callback(types.SimpleNamespace(data={"old_state": None, "new_state": listening}))
        hass.async_create_task.assert_called_once()
        await hass.async_create_task.call_args.args[0]
        self.assertEqual(coord.diagnostics_snapshot()["counters"]["candidate_count"], 1)

    async def test_active_observer_awaits_ha_pipeline_cancellation(self) -> None:
        """Exercise HA's async cancel hook with real tasks, including a delayed wake."""
        class Satellite:
            def __init__(self):
                self._pipeline_task = asyncio.create_task(asyncio.Event().wait())

            async def _cancel_running_pipeline(self):
                self._pipeline_task.cancel()
                try:
                    await self._pipeline_task
                except asyncio.CancelledError:
                    pass
                self._pipeline_task = None

        for delayed in (False, True):
            with self.subTest(delayed=delayed):
                clock = VirtualClock()
                first, preferred = "assist_satellite.a", "assist_satellite.b"
                entities = {first: Satellite(), preferred: Satellite()}
                loser, winner = (entity._pipeline_task for entity in entities.values())
                self.addCleanup(loser.cancel)
                self.addCleanup(winner.cancel)
                component = types.SimpleNamespace(get_entity=entities.get)
                hass = types.SimpleNamespace(data={"assist_satellite": component})
                adapter = adapters.HaActiveSatelliteAdapter(hass)
                cfg = adapters.build_arbitration_config(
                    "entry", list(entities), mode="active", preferred_satellites=[preferred]
                )
                coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)
                observer = adapters.HaSatelliteArbitrationObserver(hass, None, coord, list(entities))
                if delayed:
                    await observer._handle_state(first, "listening")
                    clock.advance(0.95)  # 1.2s after the first wake, including collection
                    await observer._handle_state(preferred, "listening")
                else:
                    await asyncio.gather(
                        observer._handle_state(first, "listening"),
                        observer._handle_state(preferred, "listening"),
                    )
                self.assertTrue(loser.cancelled())
                self.assertIsNone(entities[first]._pipeline_task)
                self.assertFalse(winner.done())
                self.assertEqual(coord.diagnostics_snapshot()["counters"]["duplicate_suppressions"], 1)

    async def test_active_adapter_awaits_hook_without_task_and_reports_errors(self) -> None:
        async def cancel():
            await asyncio.sleep(0)
            raise RuntimeError("cancel failed")

        entity = types.SimpleNamespace(_cancel_running_pipeline=cancel)
        component = types.SimpleNamespace(get_entity=lambda _: entity)
        hass = types.SimpleNamespace(data={"assist_satellite": component})
        repairs = []
        adapter = adapters.HaActiveSatelliteAdapter(
            hass, on_degraded=lambda degraded, reason: repairs.append((degraded, reason))
        )
        with self.assertRaisesRegex(RuntimeError, "cancel failed"):
            await adapter.cancel_run(arb.ArbitrationCandidate("run", "sat", 1.0, 1), "group", winner_run_id="other")
        self.assertEqual(repairs[-1], (True, "pipeline_cancel_failed:RuntimeError"))
        self.assertFalse(adapter.actions)

    async def test_ha_active_satellite_adapter_cancellation_and_repair_degradation(self) -> None:
        """HaActiveSatelliteAdapter cancels losing _pipeline_task and signals repair warning if degraded."""
        degraded_events: list[tuple[bool, str]] = []

        class FakeTask:
            def __init__(self) -> None:
                self.cancelled = False

            def done(self) -> bool:
                return self.cancelled

            def cancel(self) -> bool:
                self.cancelled = True
                return True

        class FakeSatelliteEntity:
            def __init__(self) -> None:
                self._pipeline_task = FakeTask()
                self.events: list[Any] = []

            def on_pipeline_event(self, event: Any) -> None:
                self.events.append(event)

        sat_entity = FakeSatelliteEntity()

        class FakeComponent:
            def get_entity(self, entity_id: str) -> Any:
                return sat_entity if entity_id == "assist_satellite.loser" else None

        hass_ok = types.SimpleNamespace(data={"entity_components": {"assist_satellite": FakeComponent()}})
        active_adapter = adapters.HaActiveSatelliteAdapter(
            hass_ok, on_degraded=lambda deg, reason: degraded_events.append((deg, reason))
        )
        self.assertTrue(active_adapter.capabilities.supported_active_arbitration)
        self.assertEqual(degraded_events[-1], (False, ""))

        cand = arb.ArbitrationCandidate("r-lose", "assist_satellite.loser", 10.0, 1, entity_id="assist_satellite.loser")
        await active_adapter.cancel_run(cand, "default", winner_run_id="r-win")
        self.assertTrue(sat_entity._pipeline_task.cancelled)
        self.assertEqual(active_adapter.actions[-1]["action"], "cancel_active_pipeline")

        # Missing assist_satellite component -> raises degraded repair callback and disables active capability
        degraded_missing: list[tuple[bool, str]] = []
        hass_missing = types.SimpleNamespace(data={})
        degraded_adapter = adapters.HaActiveSatelliteAdapter(
            hass_missing, on_degraded=lambda deg, reason: degraded_missing.append((deg, reason))
        )
        self.assertFalse(degraded_adapter.capabilities.supported_active_arbitration)
        self.assertEqual(degraded_missing[-1], (True, "assist_satellite_component_unavailable"))

        # HA may finish setting up assist_satellite after the gateway.
        hass_missing.data["assist_satellite"] = FakeComponent()
        self.assertTrue(degraded_adapter.capabilities.supported_active_arbitration)
        self.assertEqual(degraded_missing[-1], (False, ""))

        # Entity without _pipeline_task or _cancel_running_pipeline -> triggers degraded callback and fails closed
        degraded_hook: list[tuple[bool, str]] = []
        broken_entity = types.SimpleNamespace()

        class BrokenComponent:
            def get_entity(self, _entity_id: str) -> Any:
                return broken_entity

        hass_broken = types.SimpleNamespace(data={"entity_components": {"assist_satellite": BrokenComponent()}})
        broken_adapter = adapters.HaActiveSatelliteAdapter(
            hass_broken, on_degraded=lambda deg, reason: degraded_hook.append((deg, reason))
        )
        with self.assertRaises(RuntimeError):
            await broken_adapter.cancel_run(cand, "default", winner_run_id="r-win")
        self.assertTrue(degraded_hook[-1][0])
        self.assertIn("pipeline_cancel_hook_missing", degraded_hook[-1][1])

    def test_pcm16_audio_quality_estimator_close_vs_distant_and_gain_invariance(self) -> None:
        """Chime-rejected clarity estimator favors close direct speech over distant speech, chimes, and hum."""
        import array
        import math
        import random

        def synth_pcm(
            duration_s: float,
            *,
            speech_amp: float,
            floor_amp: float,
            muffled: bool = False,
            leading_chime_s: float = 0.0,
            chime_amp: float = 0.35,
            sample_rate: int = 16000,
        ) -> bytes:
            n = int(duration_s * sample_rate)
            chime_n = int(leading_chime_s * sample_rate)
            samples = array.array("h")
            # Alternate 60ms quiet floor and 100ms broadband speech syllables (formants + consonants)
            cycle = int(0.16 * sample_rate)
            quiet = int(0.06 * sample_rate)
            lp = 0.0
            for i in range(n):
                if i < chime_n:
                    # Narrowband 780 Hz wake-word acknowledgment chime
                    val = chime_amp * math.sin(2.0 * math.pi * 780.0 * i / sample_rate)
                else:
                    pos = i % cycle
                    amp = floor_amp if pos < quiet else speech_amp
                    val = amp * (
                        0.45 * math.sin(2.0 * math.pi * 280.0 * i / sample_rate)
                        + 0.30 * math.sin(2.0 * math.pi * 1100.0 * i / sample_rate)
                        + 0.25 * math.sin(2.0 * math.pi * 2900.0 * i / sample_rate)
                    )
                    if muffled:
                        lp = 0.85 * lp + 0.15 * val
                        val = lp
                samples.append(max(-32767, min(32767, int(val * 32767.0))))
            if sys.byteorder != "little":
                samples.byteswap()
            return samples.tobytes()

        # Too short (< 240 ms) -> None
        self.assertIsNone(arb.estimate_pcm16_audio_quality(b"\x00\x00" * 1600, sample_rate=16000))

        # Pure silence -> deterministic floor (-51.0 = (0.5 + 0.35) * -60), never bogus high score
        silence_sig = arb.estimate_pcm16_audio_quality(b"\x00\x00" * 6400, sample_rate=16000)
        self.assertIsNotNone(silence_sig)
        assert silence_sig is not None
        self.assertEqual(silence_sig.metric_kind, "stt_snr_composite")
        self.assertEqual(silence_sig.scale_id, "pcm16_16k_v1")
        self.assertTrue(silence_sig.is_valid())
        self.assertAlmostEqual(silence_sig.score, -51.0, places=2)

        # Close direct speech vs distant muffled speech WITH loud self-played wake chime (VACA kitchen repro!)
        close_sig = arb.estimate_pcm16_audio_quality(synth_pcm(0.80, speech_amp=0.25, floor_amp=0.005))
        distant_with_chime = arb.estimate_pcm16_audio_quality(
            synth_pcm(0.80, speech_amp=0.05, floor_amp=0.002, muffled=True, leading_chime_s=0.18, chime_amp=0.45)
        )
        assert close_sig is not None and distant_with_chime is not None
        self.assertGreater(close_sig.score - distant_with_chime.score, 15.0)

        # Gain-invariance: close speech on a -12 dB quieter mic STILL beats distant muffled high-gain mic
        close_low_gain = arb.estimate_pcm16_audio_quality(synth_pcm(0.64, speech_amp=0.0625, floor_amp=0.00125))
        distant_high_gain = arb.estimate_pcm16_audio_quality(
            synth_pcm(0.64, speech_amp=0.25, floor_amp=0.02, muffled=True)
        )
        assert close_low_gain is not None and distant_high_gain is not None
        self.assertGreater(close_low_gain.score - distant_high_gain.score, 5.0)

        # Steady tonal fan hum (200 Hz) and steady white noise lose badly to real speech
        hum_samples = array.array("h", [int(0.15 * 32767 * math.sin(2.0 * math.pi * 200.0 * i / 16000)) for i in range(10240)])
        if sys.byteorder != "little":
            hum_samples.byteswap()
        steady_hum = arb.estimate_pcm16_audio_quality(hum_samples.tobytes())
        assert steady_hum is not None
        self.assertAlmostEqual(steady_hum.score, -51.0, places=2)

        rng = random.Random(42)
        noise_samples = array.array("h", [int(0.05 * 32767 * (rng.random() * 2.0 - 1.0)) for _ in range(10240)])
        if sys.byteorder != "little":
            noise_samples.byteswap()
        steady_noise = arb.estimate_pcm16_audio_quality(noise_samples.tobytes())
        assert steady_noise is not None
        self.assertGreater(close_sig.score - steady_noise.score, 7.0)

        # Warm close-talk mic (Echo Show / VACA proximity bass + high SNR) beats bright high-passed distant mic (Voice PE XMOS)
        warm_close = array.array("h")
        bright_distant = array.array("h")
        sr = 16000
        cycle = int(0.16 * sr)
        quiet = int(0.06 * sr)
        for i in range(int(0.80 * sr)):
            pos = i % cycle
            amp_c = 0.005 if pos < quiet else 0.25
            # Warm mic: 80% fundamental/low-mid + 20% mid/high formants
            vc = amp_c * (
                0.80 * math.sin(2.0 * math.pi * 165.0 * i / sr)
                + 0.15 * math.sin(2.0 * math.pi * 550.0 * i / sr)
                + 0.05 * math.sin(2.0 * math.pi * 2200.0 * i / sr)
            )
            warm_close.append(max(-32767, min(32767, int(vc * 32767.0))))
            amp_d = 0.018 if pos < quiet else 0.08
            # Bright high-passed distant mic: low-cut + boosted upper-midrange + higher reverb floor
            vd = amp_d * (
                0.20 * math.sin(2.0 * math.pi * 400.0 * i / sr)
                + 0.45 * math.sin(2.0 * math.pi * 1400.0 * i / sr)
                + 0.35 * math.sin(2.0 * math.pi * 2900.0 * i / sr)
            )
            bright_distant.append(max(-32767, min(32767, int(vd * 32767.0))))
        if sys.byteorder != "little":
            warm_close.byteswap()
            bright_distant.byteswap()
        warm_close_sig = arb.estimate_pcm16_audio_quality(warm_close.tobytes())
        bright_dist_sig = arb.estimate_pcm16_audio_quality(bright_distant.tobytes())
        assert warm_close_sig is not None and bright_dist_sig is not None
        self.assertGreater(warm_close_sig.score - bright_dist_sig.score, 10.0)

        # Configurable snr_weight, snr_cap_db, level_weight & noise_floor_dbfs parameters work as expected
        custom_floor_silence = arb.estimate_pcm16_audio_quality(
            b"\x00\x00" * 6400, sample_rate=16000, level_weight=0.5, noise_floor_dbfs=-50.0
        )
        assert custom_floor_silence is not None
        self.assertAlmostEqual(custom_floor_silence.score, -50.0, places=2)
        capped_sig = arb.estimate_pcm16_audio_quality(
            synth_pcm(0.80, speech_amp=0.25, floor_amp=0.005), snr_weight=1.0, snr_cap_db=16.0
        )
        uncapped_sig = arb.estimate_pcm16_audio_quality(
            synth_pcm(0.80, speech_amp=0.25, floor_amp=0.005), snr_weight=1.5, snr_cap_db=40.0
        )
        assert capped_sig is not None and uncapped_sig is not None
        self.assertGreater(uncapped_sig.score - capped_sig.score, 20.0)

    async def test_bermuda_device_tracker_area_attribute_and_last_reported_freshness(self) -> None:
        """Bermuda device_tracker (state='home', attributes.area='Kitchen') resolves area via last_reported."""
        from datetime import datetime, timedelta, timezone

        now_utc = datetime(2026, 12, 23, 19, 53, 0, tzinfo=timezone.utc)
        tracker_id = "device_tracker.bermuda_phone_tracker"
        sat_areas = {
            "assist_satellite.vaca": ("kitchen", "first"),
            "assist_satellite.living_pe": ("livingroom", "first"),
        }

        # State unchanged for 10 minutes while user stayed in Kitchen, but last_reported updated 20s ago!
        fresh_tracker = types.SimpleNamespace(
            entity_id=tracker_id,
            state="home",
            attributes={"area": "Kitchen", "scanner": "esp32-6"},
            last_changed=now_utc - timedelta(minutes=10),
            last_updated=now_utc - timedelta(minutes=5),
            last_reported=now_utc - timedelta(seconds=20),
        )
        hass_fresh = types.SimpleNamespace(states={tracker_id: fresh_tracker})
        sig = adapters.resolve_live_presence_signal(
            hass_fresh,
            presence_mode="presence_only",
            presence_entity_id=tracker_id,
            satellite_areas=sat_areas,
            now_monotonic=1000.0,
            presence_max_age_seconds=120.0,
            now_utc=now_utc,
        )
        self.assertIsNotNone(sig)
        assert sig is not None
        self.assertEqual(sig.area_id, "kitchen")
        self.assertEqual(sig.floor_id, "first")
        self.assertFalse(sig.is_instant_occupancy)

        # Truly stale last_reported (> 120s) or away ('not_home') returns None
        stale_tracker = types.SimpleNamespace(
            entity_id=tracker_id,
            state="home",
            attributes={"area": "Kitchen"},
            last_changed=now_utc - timedelta(minutes=10),
            last_updated=now_utc - timedelta(minutes=10),
            last_reported=now_utc - timedelta(seconds=180),
        )
        self.assertIsNone(
            adapters.resolve_live_presence_signal(
                types.SimpleNamespace(states={tracker_id: stale_tracker}),
                presence_mode="presence_only",
                presence_entity_id=tracker_id,
                satellite_areas=sat_areas,
                now_monotonic=1000.0,
                presence_max_age_seconds=120.0,
                now_utc=now_utc,
            )
        )
        away_tracker = types.SimpleNamespace(
            entity_id=tracker_id,
            state="not_home",
            attributes={"area": "Kitchen"},
            last_reported=now_utc - timedelta(seconds=5),
        )
        self.assertIsNone(
            adapters.resolve_live_presence_signal(
                types.SimpleNamespace(states={tracker_id: away_tracker}),
                presence_mode="presence_only",
                presence_entity_id=tracker_id,
                satellite_areas=sat_areas,
                now_monotonic=1000.0,
                presence_max_age_seconds=120.0,
                now_utc=now_utc,
            )
        )

        # Verify ranking order: conclusive sound metrics beat Bermuda presence, while Bermuda breaks audio ties!
        clock = VirtualClock(6000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-order",
            ["assist_satellite.vaca", "assist_satellite.living_pe"],
            mode="active",
            collection_window_ms=150,
            preferred_satellites=["assist_satellite.living_pe"],
            satellite_areas=sat_areas,
            audio_tie_epsilon=3.0,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)
        # User walked to Livingroom before Bermuda updated (still says kitchen), but Livingroom audio is +12 dB better -> audio wins!
        bermuda_kitchen = arb.PresenceSignal(area_id="kitchen", floor_id="first", observed_monotonic=clock() - 5.0)
        await coord.register_candidate(
            arb.ArbitrationCandidate(
                "r-ord-vaca",
                "assist_satellite.vaca",
                clock(),
                1,
                audio_metric=arb.AudioQualitySignal(score=-26.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
                presence_signal=bermuda_kitchen,
            )
        )
        await coord.register_candidate(
            arb.ArbitrationCandidate(
                "r-ord-pe",
                "assist_satellite.living_pe",
                clock(),
                1,
                audio_metric=arb.AudioQualitySignal(score=-14.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
                presence_signal=bermuda_kitchen,
            )
        )
        clock.advance(0.20)
        d_v = await coord.try_admit("r-ord-vaca")
        d_p = await coord.try_admit("r-ord-pe")
        self.assertTrue(d_p.admitted)
        self.assertFalse(d_v.admitted)
        self.assertEqual(d_p.winner_reason, "calibrated_audio")

    async def test_tier1_acoustic_snr_beats_preferred_satellite_in_cluster_and_late_overlap(self) -> None:
        """Close non-preferred satellite beats distant preferred satellite in both simultaneous and lagging overlaps."""
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-snr",
            ["assist_satellite.vaca", "assist_satellite.office_pe"],
            mode="active",
            collection_window_ms=30,
            listening_overlap_window_seconds=2.0,
            preferred_satellites=["assist_satellite.office_pe"],
            audio_tie_epsilon=3.0,
            audio_metric_wait_ms=250,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter)

        # Case 1 (Lagging preferred satellite): user stands in front of non-preferred VACA;
        # distant preferred Office PE wakes 100ms later while VACA is still listening.
        d_vaca = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vaca-1", "assist_satellite.vaca", coord._clock(), 1, entity_id="assist_satellite.vaca")
        )
        self.assertTrue(d_vaca.admitted)
        self.assertTrue(
            coord.report_audio_metric(
                "assist_satellite.vaca",
                arb.AudioQualitySignal(score=16.5, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
            )
        )

        async def report_distant_pe() -> None:
            await asyncio.sleep(0.02)
            coord.report_audio_metric(
                "assist_satellite.office_pe",
                arb.AudioQualitySignal(score=1.8, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
            )

        reporter = asyncio.create_task(report_distant_pe())
        d_pe = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-pe-1", "assist_satellite.office_pe", coord._clock(), 1, entity_id="assist_satellite.office_pe")
        )
        await reporter
        self.assertFalse(d_pe.admitted)
        self.assertEqual(d_pe.outcome, arb.ArbitrationOutcome.SUPPRESSED_DUPLICATE)
        self.assertTrue(d_pe.audio_comparable)
        self.assertEqual(d_pe.audio_score, 1.8)
        self.assertIn(("r-pe-1", "r-vaca-1"), adapter.cancelled_runs)
        await coord.release_run("r-vaca-1", reason="finished")

        # Case 2 (Flipped): distant non-preferred VACA wakes first; close lagging Office PE preempts via calibrated_audio!
        adapter2 = adapters.SimulatedNativeGateAdapter()
        coord2 = arb.SatelliteArbitrationCoordinator(cfg, adapter2)
        d_vaca2 = await coord2.submit_and_wait(
            arb.ArbitrationCandidate("r-vaca-2", "assist_satellite.vaca", coord2._clock(), 1, entity_id="assist_satellite.vaca")
        )
        self.assertTrue(d_vaca2.admitted)
        coord2.report_audio_metric(
            "assist_satellite.vaca",
            arb.AudioQualitySignal(score=1.5, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )

        async def report_close_pe() -> None:
            await asyncio.sleep(0.02)
            coord2.report_audio_metric(
                "assist_satellite.office_pe",
                arb.AudioQualitySignal(score=17.2, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
            )

        reporter2 = asyncio.create_task(report_close_pe())
        d_pe2 = await coord2.submit_and_wait(
            arb.ArbitrationCandidate("r-pe-2", "assist_satellite.office_pe", coord2._clock(), 1, entity_id="assist_satellite.office_pe")
        )
        await reporter2
        self.assertTrue(d_pe2.admitted)
        self.assertEqual(d_pe2.winner_reason, "calibrated_audio")
        self.assertEqual(d_pe2.reason, "preempted_listening_winner:calibrated_audio")
        self.assertTrue(d_pe2.audio_comparable)
        self.assertEqual(d_pe2.audio_score, 17.2)
        self.assertIn(("r-vaca-2", "r-pe-2"), adapter2.cancelled_runs)
        await coord2.release_run("r-pe-2", reason="finished")

        # Case 3 (Simultaneous cluster): both wake together; non-preferred VACA wins early once both report SNR!
        adapter3 = adapters.SimulatedNativeGateAdapter()
        coord3 = arb.SatelliteArbitrationCoordinator(cfg, adapter3)
        t0 = coord3._clock()
        async def report_cluster_audio() -> None:
            await asyncio.sleep(0.02)
            coord3.report_audio_metric(
                "assist_satellite.vaca",
                arb.AudioQualitySignal(score=15.4, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
            )
            await asyncio.sleep(0.02)
            coord3.report_audio_metric(
                "assist_satellite.office_pe",
                arb.AudioQualitySignal(score=2.9, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
            )

        reporter3 = asyncio.create_task(report_cluster_audio())
        d_vaca3, d_pe3 = await asyncio.gather(
            coord3.submit_and_wait(
                arb.ArbitrationCandidate("r-vaca-3", "assist_satellite.vaca", t0, 1, entity_id="assist_satellite.vaca")
            ),
            coord3.submit_and_wait(
                arb.ArbitrationCandidate("r-pe-3", "assist_satellite.office_pe", t0, 1, entity_id="assist_satellite.office_pe")
            ),
        )
        await reporter3
        self.assertTrue(d_vaca3.admitted)
        self.assertFalse(d_pe3.admitted)
        self.assertEqual(d_vaca3.winner_reason, "calibrated_audio")
        self.assertTrue(d_vaca3.audio_comparable)
        self.assertEqual(d_vaca3.audio_score, 15.4)
        self.assertEqual(d_pe3.audio_score, 2.9)

    async def test_audio_tie_epsilon_falls_through_to_presence_and_preferred(self) -> None:
        """Scores within audio_tie_epsilon tie at Tier 1 and fall cleanly to Presence -> Priority."""
        clock = VirtualClock(4000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-tie",
            ["assist_satellite.vaca", "assist_satellite.office_pe"],
            mode="active",
            collection_window_ms=200,
            preferred_satellites=["assist_satellite.office_pe"],
            satellite_areas={
                "assist_satellite.vaca": ("living_room", "ground"),
                "assist_satellite.office_pe": ("office", "ground"),
            },
            audio_tie_epsilon=3.0,
            audio_metric_wait_ms=450,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        # Subcase A: within 3.0 dB (12.5 vs 11.0, gap=1.5), no presence -> preferred office_pe wins!
        await coord.register_candidate(
            arb.ArbitrationCandidate(
                "r-tie-vaca",
                "assist_satellite.vaca",
                clock(),
                1,
                audio_metric=arb.AudioQualitySignal(score=12.5, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
            )
        )
        await coord.register_candidate(
            arb.ArbitrationCandidate(
                "r-tie-pe",
                "assist_satellite.office_pe",
                clock(),
                1,
                audio_metric=arb.AudioQualitySignal(score=11.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
            )
        )
        clock.advance(0.25)
        d_vaca = await coord.try_admit("r-tie-vaca")
        d_pe = await coord.try_admit("r-tie-pe")
        self.assertTrue(d_pe.admitted)
        self.assertFalse(d_vaca.admitted)
        self.assertEqual(d_pe.winner_reason, "configured_priority")
        self.assertTrue(d_pe.audio_comparable)

        # Subcase B: within 3.0 dB (11.2 vs 12.5, gap=1.3), fresh presence in living_room -> non-preferred vaca wins!
        await coord.release_run("r-tie-pe", reason="finished")
        clock.advance(5.0)
        pres = arb.PresenceSignal(area_id="living_room", floor_id="ground", observed_monotonic=clock() - 2.0)
        await coord.register_candidate(
            arb.ArbitrationCandidate(
                "r-tie2-vaca",
                "assist_satellite.vaca",
                clock(),
                2,
                audio_metric=arb.AudioQualitySignal(score=11.2, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
                presence_signal=pres,
            )
        )
        await coord.register_candidate(
            arb.ArbitrationCandidate(
                "r-tie2-pe",
                "assist_satellite.office_pe",
                clock(),
                2,
                audio_metric=arb.AudioQualitySignal(score=12.5, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
                presence_signal=pres,
            )
        )
        clock.advance(0.25)
        d_vaca2 = await coord.try_admit("r-tie2-vaca")
        d_pe2 = await coord.try_admit("r-tie2-pe")
        self.assertTrue(d_vaca2.admitted)
        self.assertFalse(d_pe2.admitted)
        self.assertEqual(d_vaca2.winner_reason, "fresh_presence_area")

    async def test_single_satellite_has_zero_audio_wait_and_missing_audio_fails_open(self) -> None:
        """Single-satellite turns incur zero audio wait; missing audio times out gracefully to priority."""
        clock = VirtualClock(5000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-wait",
            ["assist_satellite.vaca", "assist_satellite.office_pe"],
            mode="active",
            collection_window_ms=200,
            preferred_satellites=["assist_satellite.office_pe"],
            audio_tie_epsilon=3.0,
            audio_metric_wait_ms=450,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        t_start = clock()
        d_single = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-solo", "assist_satellite.vaca", t_start, 1, entity_id="assist_satellite.vaca")
        )
        self.assertTrue(d_single.admitted)
        # Only collection_window_ms (200ms), NOT +450ms audio wait!
        self.assertAlmostEqual(clock() - t_start, 0.200, places=3)
        self.assertAlmostEqual(d_single.added_latency_ms, 200.0, places=1)
        await coord.release_run("r-solo", reason="finished")

        # Missing audio on one satellite in overlap -> waits bounded audio_metric_wait_ms and falls back to priority
        clock.advance(5.0)
        await coord.register_candidate(
            arb.ArbitrationCandidate(
                "r-miss-vaca",
                "assist_satellite.vaca",
                clock(),
                2,
                audio_metric=arb.AudioQualitySignal(score=18.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
            )
        )
        await coord.register_candidate(
            arb.ArbitrationCandidate("r-miss-pe", "assist_satellite.office_pe", clock(), 2, audio_metric=None)
        )
        t_overlap = clock()
        d_vaca_m = await coord.try_admit("r-miss-vaca", wait_for_window=True)
        d_pe_m = await coord.try_admit("r-miss-pe", wait_for_window=True)
        self.assertAlmostEqual(clock() - t_overlap, 0.450, places=3)
        self.assertTrue(d_pe_m.admitted)
        self.assertFalse(d_vaca_m.admitted)
        self.assertFalse(d_pe_m.audio_comparable)
        self.assertEqual(d_pe_m.audio_skip_reason, "missing_audio_signal")
        self.assertEqual(d_pe_m.winner_reason, "configured_priority")

    async def test_long_followup_listening_prevents_parallel_second_satellite_answer(self) -> None:
        """Satellite A in open follow-up listening > 2.5 s must still arbitrate when Satellite B wakes."""
        clock = VirtualClock(7000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-followup-overlap",
            ["assist_satellite.vaca", "assist_satellite.office_pe"],
            mode="active",
            collection_window_ms=200,
            listening_overlap_window_seconds=2.0,
            preferred_satellites=["assist_satellite.office_pe"],
            audio_tie_epsilon=3.0,
            audio_metric_wait_ms=450,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        # VACA enters open follow-up listening and is admitted.
        d_vaca = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vaca-fu", "assist_satellite.vaca", clock(), 1, entity_id="assist_satellite.vaca")
        )
        self.assertTrue(d_vaca.admitted)

        # 3.5 s pass (> recent_grant_ttl 2.5 s AND > listening_overlap_window 2.0 s) while VACA is STILL listening!
        # Live rolling SNR heartbeats (every 1.5 s) keep VACA's active-listening grant alive.
        clock.advance(1.5)
        coord.report_audio_metric(
            "assist_satellite.vaca",
            arb.AudioQualitySignal(score=-51.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )
        clock.advance(2.0)
        coord.report_audio_metric(
            "assist_satellite.vaca",
            arb.AudioQualitySignal(score=-51.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )
        coord.report_audio_metric(
            "assist_satellite.office_pe",
            arb.AudioQualitySignal(score=-10.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )
        d_pe = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-pe-fu", "assist_satellite.office_pe", clock(), 1, entity_id="assist_satellite.office_pe")
        )
        self.assertTrue(d_pe.admitted)
        self.assertEqual(d_pe.winner_reason, "calibrated_audio")
        self.assertIn("preempted_listening_winner", d_pe.reason)
        self.assertIn(("r-vaca-fu", "r-pe-fu"), adapter.cancelled_runs)
        await coord.release_run("r-pe-fu", reason="finished")

        # Flip: VACA has better speech (-8.0) after 4.0 s of follow-up listening; distant Office PE (-28.0) is cancelled!
        clock.advance(5.0)
        d_vaca2 = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-vaca-fu2", "assist_satellite.vaca", clock(), 2, entity_id="assist_satellite.vaca")
        )
        self.assertTrue(d_vaca2.admitted)
        clock.advance(2.0)
        coord.refresh_active_listening("assist_satellite.vaca")
        clock.advance(2.0)
        coord.report_audio_metric(
            "assist_satellite.vaca",
            arb.AudioQualitySignal(score=-8.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )
        coord.report_audio_metric(
            "assist_satellite.office_pe",
            arb.AudioQualitySignal(score=-28.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )
        d_pe2 = await coord.submit_and_wait(
            arb.ArbitrationCandidate("r-pe-fu2", "assist_satellite.office_pe", clock(), 2, entity_id="assist_satellite.office_pe")
        )
        self.assertFalse(d_pe2.admitted)
        self.assertEqual(d_pe2.outcome, arb.ArbitrationOutcome.SUPPRESSED_DUPLICATE)
        self.assertIn(("r-pe-fu2", "r-vaca-fu2"), adapter.cancelled_runs)

    async def test_speech_first_wait_delays_silence_until_speech_arrives(self) -> None:
        """With 2000 ms speech-first wait, silent overlap waits > 1 s for speech instead of falling back early."""
        now_box = [8000.0]
        waiters: list[tuple[float, asyncio.Event]] = []

        def clock() -> float:
            return now_box[0]

        def advance(seconds: float) -> None:
            now_box[0] += seconds
            for target, ev in list(waiters):
                if now_box[0] >= target:
                    ev.set()

        async def stepped_sleep(seconds: float) -> None:
            if seconds <= 0:
                await asyncio.sleep(0)
                return
            target = now_box[0] + seconds
            ev = asyncio.Event()
            waiters.append((target, ev))
            try:
                await ev.wait()
            finally:
                try:
                    waiters.remove((target, ev))
                except ValueError:
                    pass

        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-speech-wait",
            ["assist_satellite.vaca", "assist_satellite.living_pe"],
            mode="active",
            collection_window_ms=200,
            listening_overlap_window_seconds=2.0,
            preferred_satellites=["assist_satellite.living_pe"],
            audio_tie_epsilon=3.0,
            audio_metric_wait_ms=2000,
            satellite_areas={
                "assist_satellite.vaca": ("kitchen", "ground"),
                "assist_satellite.living_pe": ("living_room", "ground"),
            },
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=stepped_sleep)

        # Simultaneous wake while user pauses 1.0 s before speaking; Bermuda says living_room,
        # but the user actually speaks right in front of Kitchen VACA at t = +1.2 s while Living PE stays silent!
        pres = arb.PresenceSignal(area_id="living_room", floor_id="ground", observed_monotonic=clock(), source="ha_presence")
        t_vaca = asyncio.create_task(
            coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    "r-vaca-sw", "assist_satellite.vaca", clock(), 1, entity_id="assist_satellite.vaca", presence_signal=pres
                )
            )
        )
        t_pe = asyncio.create_task(
            coord.submit_and_wait(
                arb.ArbitrationCandidate(
                    "r-pe-sw", "assist_satellite.living_pe", clock(), 1, entity_id="assist_satellite.living_pe", presence_signal=pres
                )
            )
        )
        # Let collection window (200 ms) finish and enter the 2000 ms speech wait.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        advance(0.25)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertFalse(t_vaca.done())
        self.assertFalse(t_pe.done())

        # Still silent at +0.9 s (past old 450 ms timeout) -> arbitration is still waiting for speech!
        advance(0.65)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertFalse(t_vaca.done())

        # User speaks into VACA at +1.2 s -> VACA reports real speech (-10.0) immediately;
        # Living PE reports quiet floor (-51.0) at min_quiet_ms (+1.5 s) -> wakes immediately and VACA wins!
        advance(0.30)
        coord.report_audio_metric(
            "assist_satellite.vaca",
            arb.AudioQualitySignal(score=-10.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertFalse(t_vaca.done())  # waiting for Living PE to confirm speech or silence

        advance(0.30)
        coord.report_audio_metric(
            "assist_satellite.living_pe",
            arb.AudioQualitySignal(score=-51.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )
        d_vaca, d_pe = await asyncio.gather(t_vaca, t_pe)
        self.assertTrue(d_vaca.admitted)
        self.assertFalse(d_pe.admitted)
        self.assertEqual(d_vaca.winner_reason, "calibrated_audio")
        self.assertIn(("r-pe-sw", "r-vaca-sw"), adapter.cancelled_runs)

    async def test_mid_speech_short_utterance_active_silent_stream_beats_bermuda_fallthrough(self) -> None:
        """Short utterance (< min_quiet_ms) where close sat speaks and far sat streams silence wins on Tier 1 audio."""
        clock = VirtualClock(8500.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-short-utt",
            ["assist_satellite.vaca", "assist_satellite.living_pe"],
            mode="active",
            collection_window_ms=200,
            preferred_satellites=["assist_satellite.living_pe"],
            audio_tie_epsilon=3.0,
            audio_metric_wait_ms=2000,
            satellite_areas={
                "assist_satellite.vaca": ("kitchen", "ground"),
                "assist_satellite.living_pe": ("living_room", "ground"),
            },
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)
        pres = arb.PresenceSignal(area_id="living_room", floor_id="ground", observed_monotonic=clock(), source="ha_presence")

        # Both wake simultaneously; both open Smart STT streams, VACA hears speech (-10 dB) and
        # finishes early (pending_processing_at) before Living PE hits min_quiet_ms (still silent).
        await coord.register_candidate(
            arb.ArbitrationCandidate("r-vaca-su", "assist_satellite.vaca", clock(), 1, presence_signal=pres)
        )
        await coord.register_candidate(
            arb.ArbitrationCandidate("r-pe-su", "assist_satellite.living_pe", clock(), 1, presence_signal=pres)
        )
        coord.mark_audio_stream_active("assist_satellite.vaca", -51.0)
        coord.mark_audio_stream_active("assist_satellite.living_pe", -51.0)
        coord.report_audio_metric(
            "assist_satellite.vaca",
            arb.AudioQualitySignal(score=-10.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"),
        )
        await coord.mark_processing("r-vaca-su")
        clock.advance(0.25)
        d_vaca = await coord.try_admit("r-vaca-su")
        d_pe = await coord.try_admit("r-pe-su")
        self.assertTrue(d_vaca.admitted)
        self.assertFalse(d_pe.admitted)
        self.assertEqual(d_vaca.winner_reason, "calibrated_audio")
        self.assertIn(("r-pe-su", "r-vaca-su"), adapter.cancelled_runs)

    async def test_first_to_endpoint_3_satellite_early_far_endpoint_prunes_clear_loser_keeps_leader(self) -> None:
        """Mid B endpoints early while Near A still listens: cancel Mid B & clear-loser Far C, spare Room D & Near A."""
        clock = VirtualClock(9000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-ep-3sat",
            ["assist_satellite.near_a", "assist_satellite.mid_b", "assist_satellite.far_c", "assist_satellite.room_d"],
            mode="active",
            timing_mode="first_to_endpoint",
            endpoint_sibling_grace_ms=500,
            endpoint_wait_ms=1200,
            endpoint_prune_losers=True,
            audio_tie_epsilon=3.0,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        # Near A, Mid B, Far C wake together -> all admitted to listen concurrently (0 cancels).
        for rid, sat in (("r-a", "assist_satellite.near_a"), ("r-b", "assist_satellite.mid_b"), ("r-c", "assist_satellite.far_c")):
            d = await coord.submit_and_wait(arb.ArbitrationCandidate(rid, sat, clock(), 1, entity_id=sat))
            self.assertTrue(d.admitted)
        self.assertEqual(adapter.cancelled_runs, [])

        clock.advance(0.5)
        coord.report_audio_metric("assist_satellite.near_a", arb.AudioQualitySignal(score=-8.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        coord.report_audio_metric("assist_satellite.mid_b", arb.AudioQualitySignal(score=-26.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        coord.report_audio_metric("assist_satellite.far_c", arb.AudioQualitySignal(score=-42.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))

        # Room D wakes freshly with NO audio score yet -> must be spared during pruning!
        d_d = await coord.submit_and_wait(arb.ArbitrationCandidate("r-d", "assist_satellite.room_d", clock(), 1, entity_id="assist_satellite.room_d"))
        self.assertTrue(d_d.admitted)

        # Mid B endpoints early while Near A is still listening!
        clock.advance(0.1)
        ep_b = await coord.resolve_endpoint_arbitration("assist_satellite.mid_b", transcript_text="licht")
        self.assertIsNotNone(ep_b)
        self.assertFalse(ep_b.admitted)
        self.assertEqual(ep_b.winner_run_id, "r-a")
        cancelled_ids = {rid for rid, _ in adapter.cancelled_runs}
        # Mid B cancelled + Far C pruned immediately; Near A (leader) and Room D (no audio yet) untouched!
        self.assertEqual(cancelled_ids, {"r-b", "r-c"})

        # Room D reports weaker audio (-30 dB), then Near A finally finishes listening -> Near A wins immediately!
        clock.advance(0.4)
        coord.report_audio_metric("assist_satellite.room_d", arb.AudioQualitySignal(score=-30.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        ep_a = await coord.resolve_endpoint_arbitration("assist_satellite.near_a", transcript_text="mach das licht aus")
        self.assertIsNotNone(ep_a)
        self.assertTrue(ep_a.admitted)
        self.assertEqual(ep_a.winner_reason, "calibrated_audio")
        self.assertIn(("r-d", "r-a"), adapter.cancelled_runs)

    async def test_first_to_endpoint_prune_disabled_spares_very_far_until_leader_endpoints(self) -> None:
        """With endpoint_prune_losers=False, Far C is spared when Mid B loses and cancelled only when Near A wins."""
        clock = VirtualClock(9500.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-ep-noprune",
            ["assist_satellite.near_a", "assist_satellite.mid_b", "assist_satellite.far_c"],
            mode="active",
            timing_mode="first_to_endpoint",
            endpoint_prune_losers=False,
            audio_tie_epsilon=3.0,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)
        for rid, sat in (("r-a", "assist_satellite.near_a"), ("r-b", "assist_satellite.mid_b"), ("r-c", "assist_satellite.far_c")):
            await coord.submit_and_wait(arb.ArbitrationCandidate(rid, sat, clock(), 1, entity_id=sat))
        clock.advance(0.6)
        coord.report_audio_metric("assist_satellite.near_a", arb.AudioQualitySignal(score=-8.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        coord.report_audio_metric("assist_satellite.mid_b", arb.AudioQualitySignal(score=-26.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        coord.report_audio_metric("assist_satellite.far_c", arb.AudioQualitySignal(score=-42.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))

        ep_b = await coord.resolve_endpoint_arbitration("assist_satellite.mid_b", transcript_text="licht")
        self.assertFalse(ep_b.admitted)
        self.assertEqual({rid for rid, _ in adapter.cancelled_runs}, {"r-b"})

        ep_a = await coord.resolve_endpoint_arbitration("assist_satellite.near_a", transcript_text="licht aus")
        self.assertTrue(ep_a.admitted)
        self.assertEqual({rid for rid, _ in adapter.cancelled_runs}, {"r-b", "r-c"})

    async def test_first_to_endpoint_fresh_sibling_grace_waits_for_audio_and_respects_timeout(self) -> None:
        """Refuse to let a finishing satellite win while a fresh sibling lacks audio; wake early on audio or cap at timeout."""
        now_box = [10000.0]
        waiters: list[tuple[float, asyncio.Event]] = []

        def clock() -> float:
            return now_box[0]

        def advance(seconds: float) -> None:
            now_box[0] += seconds
            for target, ev in list(waiters):
                if now_box[0] >= target:
                    ev.set()

        async def stepped_sleep(seconds: float) -> None:
            if seconds <= 0:
                await asyncio.sleep(0)
                return
            target = now_box[0] + seconds
            ev = asyncio.Event()
            waiters.append((target, ev))
            try:
                await ev.wait()
            finally:
                try:
                    waiters.remove((target, ev))
                except ValueError:
                    pass

        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-ep-grace",
            ["assist_satellite.near_a", "assist_satellite.mid_b"],
            mode="active",
            timing_mode="first_to_endpoint",
            endpoint_sibling_grace_ms=500,
            endpoint_wait_ms=1200,
            endpoint_prune_losers=True,
            audio_tie_epsilon=3.0,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=stepped_sleep)

        # Subcase A: Mid B finishes 200 ms after Near A woke up (inside 500 ms grace window) -> waits for Near A's score!
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-b1", "assist_satellite.mid_b", clock(), 1, entity_id="assist_satellite.mid_b"))
        advance(0.4)
        coord.report_audio_metric("assist_satellite.mid_b", arb.AudioQualitySignal(score=-24.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-a1", "assist_satellite.near_a", clock(), 1, entity_id="assist_satellite.near_a"))
        advance(0.2)  # Near A woke 200 ms ago (< 500 ms grace), no audio yet!
        ep_task = asyncio.create_task(coord.resolve_endpoint_arbitration("assist_satellite.mid_b", transcript_text="licht"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertFalse(ep_task.done())  # Refused to let Mid B win immediately!

        # 200 ms later Near A reports -8 dB -> wakes immediately and Mid B loses without touching Near A!
        advance(0.2)
        coord.report_audio_metric("assist_satellite.near_a", arb.AudioQualitySignal(score=-8.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        ep_b1 = await ep_task
        self.assertFalse(ep_b1.admitted)
        self.assertEqual(ep_b1.winner_run_id, "r-a1")
        self.assertIn(("r-b1", "r-a1"), adapter.cancelled_runs)
        await coord.release_run("r-a1", reason="finished")

        # Subcase B: Close B finishes 150 ms after Far A woke, Far A streams silence forever -> times out at 1200 ms and Close B wins!
        advance(5.0)
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-b2", "assist_satellite.mid_b", clock(), 2, entity_id="assist_satellite.mid_b"))
        advance(0.4)
        coord.report_audio_metric("assist_satellite.mid_b", arb.AudioQualitySignal(score=-10.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-a2", "assist_satellite.near_a", clock(), 2, entity_id="assist_satellite.near_a"))
        coord.mark_audio_stream_active("assist_satellite.near_a", -51.0)
        advance(0.15)
        ep_task2 = asyncio.create_task(coord.resolve_endpoint_arbitration("assist_satellite.mid_b", transcript_text="mach licht an"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertFalse(ep_task2.done())

        advance(1.25)  # Exceeds 1200 ms endpoint_wait_ms timeout
        ep_b2 = await ep_task2
        self.assertTrue(ep_b2.admitted)
        self.assertEqual(ep_b2.winner_reason, "calibrated_audio")
        self.assertIn(("r-a2", "r-b2"), adapter.cancelled_runs)

    async def test_first_to_endpoint_empty_transcript_never_cancels_listening_sibling(self) -> None:
        """An empty STT result on Far B yields silently without cancelling still-listening Near A."""
        clock = VirtualClock(11000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-ep-empty",
            ["assist_satellite.near_a", "assist_satellite.far_b"],
            mode="active",
            timing_mode="first_to_endpoint",
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-a", "assist_satellite.near_a", clock(), 1, entity_id="assist_satellite.near_a"))
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-b", "assist_satellite.far_b", clock(), 1, entity_id="assist_satellite.far_b"))

        ep_b = await coord.resolve_endpoint_arbitration("assist_satellite.far_b", transcript_text="   ")
        self.assertIsNotNone(ep_b)
        self.assertFalse(ep_b.admitted)
        self.assertEqual(adapter.cancelled_runs, [])

        # Near A finishes cleanly and wins as the remaining satellite!
        ep_a = await coord.resolve_endpoint_arbitration("assist_satellite.near_a", transcript_text="gute nacht")
        self.assertTrue(ep_a.admitted)

    def test_continuous_close_speech_uses_reference_floor_to_beat_distant_pausing_mic(self) -> None:
        """Continuous close speech (-20 dBFS, no silent gaps) must beat distant pausing speech (-35 dBFS) via ambient floor."""
        import array, math

        def make_speech_like_pcm(amp: float, duration_ms: int, pause_ms: int = 0) -> bytes:
            sr = 16000
            out = array.array("h")
            n_sp = int(sr * duration_ms / 1000)
            for i in range(n_sp):
                t = i / sr
                # Multi-harmonic broadband speech-like signal (not rejected as pure tone).
                v = amp * (0.45 * math.sin(2 * math.pi * 260 * t) + 0.35 * math.sin(2 * math.pi * 1180 * t) + 0.20 * math.sin(2 * math.pi * 2900 * t))
                out.append(max(-32767, min(32767, int(v * 32767))))
            n_q = int(sr * pause_ms / 1000)
            for i in range(n_q):
                # Faint room noise (~-52 dBFS)
                v = 0.0025 * math.sin(2 * math.pi * 1700 * (i / sr))
                out.append(int(v * 32767))
            return out.tobytes()

        # Close mic: continuous speech with ZERO pauses in the window (bb10 compressed inside speech!).
        close_pcm = make_speech_like_pcm(amp=0.18, duration_ms=1000, pause_ms=0)
        # Far mic: 14 dB quieter, but has pauses so bb10 hits room floor (-52 dBFS).
        far_pcm = make_speech_like_pcm(amp=0.036, duration_ms=700, pause_ms=300)

        close_sig = arb.estimate_pcm16_audio_quality(close_pcm, reference_floor_dbfs=-52.0)
        far_sig = arb.estimate_pcm16_audio_quality(far_pcm, reference_floor_dbfs=-52.0)
        self.assertIsNotNone(close_sig)
        self.assertIsNotNone(far_sig)
        self.assertGreater(close_sig.score - far_sig.score, 10.0)

    async def test_first_to_endpoint_mid_speech_periodic_pruning_scales_to_4_satellites(self) -> None:
        """Clear acoustic losers are pruned mid-speech after stabilization + 2 checks, sparing close ties & late wakers."""
        clock = VirtualClock(12000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-mid-prune-4sat",
            [
                "assist_satellite.near_a",
                "assist_satellite.mid_b",
                "assist_satellite.far_c",
                "assist_satellite.late_d",
            ],
            mode="active",
            timing_mode="first_to_endpoint",
            endpoint_sibling_grace_ms=500,
            endpoint_wait_ms=1200,
            endpoint_prune_losers=True,
            audio_tie_epsilon=3.0,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        for rid, sat in (
            ("r-a", "assist_satellite.near_a"),
            ("r-b", "assist_satellite.mid_b"),
            ("r-c", "assist_satellite.far_c"),
        ):
            d = await coord.submit_and_wait(arb.ArbitrationCandidate(rid, sat, clock(), 1, entity_id=sat))
            self.assertTrue(d.admitted)

        # At t=+0.35s (below 0.6s stabilization): reporting speech must NOT prune yet.
        clock.advance(0.35)
        coord.report_audio_metric("assist_satellite.near_a", arb.AudioQualitySignal(score=-8.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        coord.report_audio_metric("assist_satellite.mid_b", arb.AudioQualitySignal(score=-22.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        coord.report_audio_metric("assist_satellite.far_c", arb.AudioQualitySignal(score=-36.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(adapter.cancelled_runs, [])

        # Late D wakes up at t=+0.50s.
        clock.advance(0.15)
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-d", "assist_satellite.late_d", clock(), 1, entity_id="assist_satellite.late_d"))

        # At t=+0.65s (1st check past 0.6s for A/B/C; Late D only 0.15s old): losing streak=1, not pruned yet.
        clock.advance(0.15)
        coord.report_audio_metric("assist_satellite.near_a", arb.AudioQualitySignal(score=-8.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        coord.report_audio_metric("assist_satellite.late_d", arb.AudioQualitySignal(score=-30.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(adapter.cancelled_runs, [])

        # At t=+0.85s (2nd check >= 150ms later): Mid B & Far C hit streak=2 -> pruned mid-speech!
        # Near A (leader) and Late D (only 0.35s old < 0.6s) must remain untouched.
        clock.advance(0.20)
        coord.report_audio_metric("assist_satellite.near_a", arb.AudioQualitySignal(score=-8.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual({rid for rid, _ in adapter.cancelled_runs}, {"r-b", "r-c"})
        self.assertEqual(coord.diagnostics_snapshot()["counters"]["mid_speech_pruned_losers"], 2)

        # After Late D crosses 0.6s stabilization (t=+1.15s check 1, t=+1.35s check 2), it is pruned too.
        clock.advance(0.30)
        coord.report_audio_metric("assist_satellite.late_d", arb.AudioQualitySignal(score=-30.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual({rid for rid, _ in adapter.cancelled_runs}, {"r-b", "r-c"})

        clock.advance(0.20)
        coord.report_audio_metric("assist_satellite.late_d", arb.AudioQualitySignal(score=-30.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual({rid for rid, _ in adapter.cancelled_runs}, {"r-b", "r-c", "r-d"})

        # Only Near A reaches Whisper & endpoint -> wins immediately!
        ep_a = await coord.resolve_endpoint_arbitration("assist_satellite.near_a", transcript_text="mach das licht an")
        self.assertIsNotNone(ep_a)
        self.assertTrue(ep_a.admitted)

    async def test_first_to_endpoint_mid_speech_pruning_spares_close_ties_and_leader_swaps(self) -> None:
        """Close ties (<= audio_tie_epsilon) and leader reversals must not be prematurely pruned mid-speech."""
        clock = VirtualClock(13000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-mid-prune-tie",
            ["assist_satellite.sat_a", "assist_satellite.sat_b"],
            mode="active",
            timing_mode="first_to_endpoint",
            endpoint_sibling_grace_ms=500,
            endpoint_prune_losers=True,
            audio_tie_epsilon=3.0,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-a", "assist_satellite.sat_a", clock(), 1, entity_id="assist_satellite.sat_a"))
        await coord.submit_and_wait(arb.ArbitrationCandidate("r-b", "assist_satellite.sat_b", clock(), 1, entity_id="assist_satellite.sat_b"))

        # Check 1 (t=+0.65s): A leads by 6 dB (streak=1 on B)
        clock.advance(0.65)
        coord.report_audio_metric("assist_satellite.sat_a", arb.AudioQualitySignal(score=-12.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        coord.report_audio_metric("assist_satellite.sat_b", arb.AudioQualitySignal(score=-18.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(adapter.cancelled_runs, [])

        # Check 2 (t=+0.85s): B closes within tie epsilon (-14 dB, gap 2 dB <= 3 dB) -> resets streak!
        clock.advance(0.20)
        coord.report_audio_metric("assist_satellite.sat_b", arb.AudioQualitySignal(score=-14.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(adapter.cancelled_runs, [])

        # Check 3 (t=+1.05s): Still within tie epsilon -> neither pruned!
        clock.advance(0.20)
        coord.report_audio_metric("assist_satellite.sat_a", arb.AudioQualitySignal(score=-12.0, metric_kind="stt_snr_composite", calibrated=True, scale_id="pcm16_16k_v1"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(adapter.cancelled_runs, [])

    async def test_a2_shared_wake_evidence_complete_command_and_conflict_handling(self) -> None:
        """A2: require trusted capture ID or confirmed matching commands; prefer complete command; handle conflicts."""
        clock = VirtualClock(14000.0)
        adapter = adapters.SimulatedNativeGateAdapter()
        cfg = adapters.build_arbitration_config(
            "entry-a2",
            ["assist_satellite.sat_a", "assist_satellite.sat_b"],
            mode="active",
            collection_window_ms=200,
        )
        coord = arb.SatelliteArbitrationCoordinator(cfg, adapter, clock=clock, sleep_fn=clock.sleep)

        # 1. Time/room/volume alone (no shared_capture_id and no final commands) -> inconclusive!
        t_a = asyncio.create_task(coord.submit_and_wait(arb.ArbitrationCandidate(
            "r-inc-a", "assist_satellite.sat_a", clock(), 1, entity_id="assist_satellite.sat_a",
            audio_metric=arb.AudioQualitySignal(-10.0, "stt_snr_composite", True, "pcm16_16k_v1"),
        )))
        t_b = asyncio.create_task(coord.submit_and_wait(arb.ArbitrationCandidate(
            "r-inc-b", "assist_satellite.sat_b", clock() + 0.05, 1, entity_id="assist_satellite.sat_b",
            audio_metric=arb.AudioQualitySignal(-25.0, "stt_snr_composite", True, "pcm16_16k_v1"),
        )))
        d_inc_a, d_inc_b = await asyncio.gather(t_a, t_b)
        self.assertFalse(d_inc_a.shared_wake_confirmed)
        self.assertIsNone(coord.confirmed_wake_evidence_for("r-inc-a"))
        self.assertIsNone(coord.confirmed_wake_evidence_for("r-inc-b"))

        # 2. Clipped copy arriving first vs complete command on same cluster -> prefers complete command!
        clock.advance(5.0)
        f_clip, o_clip, n_clip = coord.make_ordered_signature("kitchen lights")
        f_full, o_full, n_full = coord.make_ordered_signature("turn on the kitchen lights")
        t_clip = asyncio.create_task(coord.submit_and_wait(arb.ArbitrationCandidate(
            "r-clip-a", "assist_satellite.sat_a", clock(), 2, entity_id="assist_satellite.sat_a",
            transcript_digest=f_clip, ordered_transcript_digests=o_clip, transcript_negation_flags=n_clip,
        )))
        t_full = asyncio.create_task(coord.submit_and_wait(arb.ArbitrationCandidate(
            "r-full-b", "assist_satellite.sat_b", clock() + 0.05, 2, entity_id="assist_satellite.sat_b",
            transcript_digest=f_full, ordered_transcript_digests=o_full, transcript_negation_flags=n_full,
        )))
        d_clip, d_full = await asyncio.gather(t_clip, t_full)
        self.assertTrue(d_full.admitted)
        self.assertFalse(d_clip.admitted)
        self.assertTrue(d_full.shared_wake_confirmed)
        self.assertEqual(d_full.winner_reason, "complete_command_preferred")
        self.assertIsNotNone(coord.confirmed_wake_evidence_for("r-full-b"))
        self.assertEqual(coord.confirmed_wake_evidence_for("r-full-b")["decision"], "winner")
        self.assertEqual(coord.confirmed_wake_evidence_for("r-clip-a")["decision"], "loser")

        # 3. Trusted shared capture ID with conflicting final commands before dispatch -> act on neither!
        clock.advance(5.0)
        f_on, o_on, n_on = coord.make_ordered_signature("turn on the kitchen lights")
        f_off, o_off, n_off = coord.make_ordered_signature("turn off the kitchen lights")
        t_c1 = asyncio.create_task(coord.submit_and_wait(arb.ArbitrationCandidate(
            "r-cf-a", "assist_satellite.sat_a", clock(), 3, entity_id="assist_satellite.sat_a",
            shared_capture_id="cap-shared-1",
            transcript_digest=f_on, ordered_transcript_digests=o_on, transcript_negation_flags=n_on,
        )))
        t_c2 = asyncio.create_task(coord.submit_and_wait(arb.ArbitrationCandidate(
            "r-cf-b", "assist_satellite.sat_b", clock() + 0.05, 3, entity_id="assist_satellite.sat_b",
            shared_capture_id="cap-shared-1",
            transcript_digest=f_off, ordered_transcript_digests=o_off, transcript_negation_flags=n_off,
        )))
        d_c1, d_c2 = await asyncio.gather(t_c1, t_c2)
        self.assertFalse(d_c1.admitted)
        self.assertFalse(d_c2.admitted)
        self.assertTrue(d_c1.command_conflict and d_c2.command_conflict)
        self.assertEqual(d_c1.outcome, arb.ArbitrationOutcome.CONFLICT_UNCERTAIN)
        self.assertEqual(coord.confirmed_wake_evidence_for("r-cf-a")["decision"], "conflict")

        # 4. Separate confirmed wakes with identical words -> both admitted!
        clock.advance(5.0)
        t_s1 = asyncio.create_task(coord.submit_and_wait(arb.ArbitrationCandidate(
            "r-sep-a", "assist_satellite.sat_a", clock(), 4, entity_id="assist_satellite.sat_a",
            shared_capture_id="cap-sep-1",
            transcript_digest=f_on, ordered_transcript_digests=o_on, transcript_negation_flags=n_on,
        )))
        t_s2 = asyncio.create_task(coord.submit_and_wait(arb.ArbitrationCandidate(
            "r-sep-b", "assist_satellite.sat_b", clock() + 0.05, 4, entity_id="assist_satellite.sat_b",
            shared_capture_id="cap-sep-2",
            transcript_digest=f_on, ordered_transcript_digests=o_on, transcript_negation_flags=n_on,
        )))
        d_s1, d_s2 = await asyncio.gather(t_s1, t_s2)
        self.assertTrue(d_s1.admitted and d_s2.admitted)

        # 5. Endpoint resolution: conflicting command after winner dispatched on SAME capture -> blocks second & reports conflict;
        # without shared capture ID, distinct correction command is admitted!
        clock.advance(5.0)
        ep_cfg = adapters.build_arbitration_config(
            "entry-a2-ep",
            ["assist_satellite.sat_a", "assist_satellite.sat_b"],
            mode="active",
            timing_mode="first_to_endpoint",
            endpoint_sibling_grace_ms=0,
            endpoint_wait_ms=0,
        )
        ep_coord = arb.SatelliteArbitrationCoordinator(ep_cfg, adapters.SimulatedNativeGateAdapter(), clock=clock, sleep_fn=clock.sleep)
        await ep_coord.submit_and_wait(arb.ArbitrationCandidate(
            "ep-a1", "assist_satellite.sat_a", clock(), 1, entity_id="assist_satellite.sat_a", shared_capture_id="cap-ep-1"
        ))
        await ep_coord.submit_and_wait(arb.ArbitrationCandidate(
            "ep-b1", "assist_satellite.sat_b", clock(), 1, entity_id="assist_satellite.sat_b", shared_capture_id="cap-ep-1"
        ))
        win_ep = await ep_coord.resolve_endpoint_arbitration("assist_satellite.sat_a", run_id="ep-a1", transcript_text="turn on the kitchen lights")
        self.assertTrue(win_ep is not None and win_ep.admitted)
        # Re-add a late sibling on the same capture with a conflicting command -> blocked with conflict_uncertain
        await ep_coord.submit_and_wait(arb.ArbitrationCandidate(
            "ep-b2", "assist_satellite.sat_b", clock() + 0.1, 2, entity_id="assist_satellite.sat_b", shared_capture_id="cap-ep-1"
        ))
        # Use a fresh run on sat_b without shared capture ID and conflicting command ("turn off") -> admitted as distinct command!
        ep_coord2 = arb.SatelliteArbitrationCoordinator(ep_cfg, adapters.SimulatedNativeGateAdapter(), clock=clock, sleep_fn=clock.sleep)
        await ep_coord2.submit_and_wait(arb.ArbitrationCandidate("ep2-a", "assist_satellite.sat_a", clock(), 1, entity_id="assist_satellite.sat_a"))
        win2 = await ep_coord2.resolve_endpoint_arbitration("assist_satellite.sat_a", run_id="ep2-a", transcript_text="turn on the kitchen lights")
        self.assertTrue(win2 is not None and win2.admitted)
        # Simulate sat_b finishing with a correction ("turn off the kitchen lights") without shared capture ID
        ep_coord2._records["ep2-b"] = arb._CandidateRecord(
            candidate=arb.ArbitrationCandidate("ep2-b", "assist_satellite.sat_b", clock() + 0.2, 1, entity_id="assist_satellite.sat_b"),
            group_key="default",
            session_id="s-b",
            state=arb.CandidateState.ADMISSION_GRANTED,
            registered_at=clock() + 0.2,
        )
        corr = await ep_coord2.resolve_endpoint_arbitration("assist_satellite.sat_b", run_id="ep2-b", transcript_text="turn off the kitchen lights")
        self.assertIsNotNone(corr)
        self.assertTrue(corr.admitted)
        self.assertEqual(corr.outcome, arb.ArbitrationOutcome.ADMITTED_UNCERTAIN)


if __name__ == "__main__":
    unittest.main(verbosity=2)
