"""Tests for non-verbal audio/visual voice progress cues."""
from __future__ import annotations

import asyncio
import importlib.util
import io
from pathlib import Path
import sys
import types
import unittest
import wave

ROOT = Path(__file__).resolve().parents[2]
PKG_DIR = ROOT / "custom_components" / "local_first_ai_gateway"


def _load_package_modules():
    pkg_name = "local_first_ai_gateway_cue_test"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(PKG_DIR)]
        sys.modules[pkg_name] = pkg
    loaded = {}
    for mod_name in ("const", "voice_progress_cue"):
        full = f"{pkg_name}.{mod_name}"
        if full not in sys.modules:
            spec = importlib.util.spec_from_file_location(full, PKG_DIR / f"{mod_name}.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[full] = mod
            spec.loader.exec_module(mod)
        loaded[mod_name] = sys.modules[full]
    return loaded["const"], loaded["voice_progress_cue"]


const_mod, cue_mod = _load_package_modules()


class FakeBus:
    def __init__(self):
        self.events = []

    def async_fire(self, event_type, data):
        self.events.append((event_type, dict(data)))


class FakeHass:
    def __init__(self):
        self.bus = FakeBus()
        self.data = {}


class VoiceProgressCueTests(unittest.IsolatedAsyncioTestCase):
    def test_synthesize_all_sounds_produce_valid_wav(self):
        for sound in const_mod.VOICE_PROGRESS_CUE_SOUNDS:
            if sound == "none":
                with self.assertRaises(ValueError):
                    cue_mod.synthesize_cue_wav(sound)
                continue
            raw = cue_mod.synthesize_cue_wav(sound)
            self.assertTrue(raw.startswith(b"RIFF"), sound)
            with wave.open(io.BytesIO(raw), "rb") as wav:
                self.assertEqual(wav.getnchannels(), 1)
                self.assertEqual(wav.getsampwidth(), 2)
                self.assertEqual(wav.getframerate(), 16000)
                self.assertGreater(wav.getnframes(), 1000)
        with self.assertRaises(ValueError):
            cue_mod.synthesize_cue_wav("unknown_sound")

    async def test_fast_turn_cancels_before_threshold(self):
        hass = FakeHass()
        played = []

        async def fake_play(_hass, sat, sound):
            played.append((sat, sound))
            return True

        mgr = cue_mod.VoiceProgressCueManager(hass, threshold_ms=80, sound="chime", play_audio=fake_play)
        mgr.observe_state("assist_satellite.echo_spot", "processing")
        await asyncio.sleep(0.02)
        mgr.observe_state("assist_satellite.echo_spot", "responding")
        await asyncio.sleep(0.10)
        self.assertEqual(played, [])
        self.assertEqual(hass.bus.events, [])
        self.assertEqual(mgr.active_satellites, set())
        mgr.close()

    async def test_slow_turn_triggers_visual_and_audio_then_clears(self):
        hass = FakeHass()
        played = []
        notified = 0

        async def fake_play(_hass, sat, sound):
            played.append((sat, sound))
            return True

        def on_change():
            nonlocal notified
            notified += 1

        mgr = cue_mod.VoiceProgressCueManager(hass, threshold_ms=30, sound="marimba", play_audio=fake_play)
        mgr.add_listener(on_change)
        mgr.observe_state("assist_satellite.echo_spot", "processing")
        await asyncio.sleep(0.07)

        self.assertEqual(mgr.active_satellites, {"assist_satellite.echo_spot"})
        self.assertEqual(played, [("assist_satellite.echo_spot", "marimba")])
        self.assertEqual(len(hass.bus.events), 1)
        self.assertEqual(hass.bus.events[0][0], cue_mod.EVENT_VOICE_PROGRESS_CUE)
        self.assertEqual(hass.bus.events[0][1]["state"], "started")
        self.assertEqual(hass.bus.events[0][1]["sound"], "marimba")

        mgr.observe_state("assist_satellite.echo_spot", "responding")
        self.assertEqual(mgr.active_satellites, set())
        self.assertEqual(len(hass.bus.events), 2)
        self.assertEqual(hass.bus.events[1][1]["state"], "stopped")
        self.assertGreaterEqual(notified, 2)
        mgr.close()

    async def test_sound_none_emits_visual_cue_without_audio(self):
        hass = FakeHass()
        played = []

        async def fake_play(_hass, sat, sound):
            played.append((sat, sound))
            return True

        mgr = cue_mod.VoiceProgressCueManager(hass, threshold_ms=25, sound="none", play_audio=fake_play)
        mgr.observe_state("assist_satellite.echo_spot", "processing")
        await asyncio.sleep(0.06)

        self.assertEqual(mgr.active_satellites, {"assist_satellite.echo_spot"})
        self.assertEqual(played, [])
        self.assertEqual(hass.bus.events[0][1]["state"], "started")
        mgr.close()

    async def test_threshold_zero_disables_cue_and_reconfigure_clears_active(self):
        hass = FakeHass()
        played = []

        async def fake_play(_hass, sat, sound):
            played.append((sat, sound))
            return True

        mgr = cue_mod.VoiceProgressCueManager(hass, threshold_ms=0, sound="chime", play_audio=fake_play)
        mgr.observe_state("assist_satellite.echo_spot", "processing")
        await asyncio.sleep(0.04)
        self.assertEqual(mgr.active_satellites, set())
        self.assertEqual(played, [])

        mgr.reconfigure(threshold_ms=25, sound="sonar", satellites=["assist_satellite.echo_spot"])
        mgr.observe_state("assist_satellite.other", "processing")
        mgr.observe_state("assist_satellite.echo_spot", "processing")
        await asyncio.sleep(0.06)
        self.assertEqual(mgr.active_satellites, {"assist_satellite.echo_spot"})
        self.assertEqual(played, [("assist_satellite.echo_spot", "sonar")])

        mgr.reconfigure(threshold_ms=0, sound="sonar", satellites=["assist_satellite.echo_spot"])
        self.assertEqual(mgr.active_satellites, set())
        self.assertEqual(hass.bus.events[-1][1]["state"], "stopped")
        mgr.close()

    async def test_tts_started_suppresses_pending_progress_cue(self):
        hass = FakeHass()
        played = []

        async def fake_play(_hass, sat, sound):
            played.append((sat, sound))
            return True

        mgr = cue_mod.VoiceProgressCueManager(hass, threshold_ms=80, sound="soft_pulse", play_audio=fake_play)
        mgr.observe_state("assist_satellite.office", "processing")
        await asyncio.sleep(0.02)
        mgr.observe_tts_started()
        await asyncio.sleep(0.10)

        self.assertEqual(played, [])
        self.assertEqual(mgr.active_satellites, set())
        snap = mgr.diagnostics_snapshot()
        self.assertEqual(snap["suppressed_count"], 1)
        self.assertEqual(snap["recent_events"][-1]["state"], "suppressed_tts_started")
        mgr.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
