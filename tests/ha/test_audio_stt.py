"""Home Assistant Smart STT entity and audio configuration entity tests."""
import asyncio
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
PREFIX = "custom_components.local_first_ai_gateway"


async def validate_smart_stt_and_audio_entities():
    from homeassistant.components.stt import (
        AudioBitRates,
        AudioChannels,
        AudioCodecs,
        AudioFormats,
        AudioSampleRates,
        SpeechMetadata,
        SpeechResultState,
    )

    api_mod = importlib.import_module(PREFIX + ".api")
    entities_mod = importlib.import_module(PREFIX + ".entities")
    stt_mod = importlib.import_module(PREFIX + ".stt")
    sensor_mod = importlib.import_module(PREFIX + ".sensor")
    binary_mod = importlib.import_module(PREFIX + ".binary_sensor")
    button_mod = importlib.import_module(PREFIX + ".button")

    adapter = importlib.import_module(PREFIX + ".dynamic_entities.ha_adapter")
    state = SimpleNamespace(state="off", attributes={})
    fake = SimpleNamespace(states=SimpleNamespace(get=lambda _: state),
                           services=SimpleNamespace(async_call=AsyncMock()))
    marks = {}
    token = adapter._action_marks.set(marks)
    try:
        executor = adapter.HaActionExecutor(fake)
        outcome = await executor.execute("light.one", "light", "turn_on", {}, user_id=None)
        assert not outcome.state_verified and not marks
        state = SimpleNamespace(state="on", attributes={})
        assert outcome.recheck()[0] and marks["deviceActionMonotonic"] > 0
        marks.clear()
        outcome = await executor.execute("light.one", "light", "turn_on", {}, user_id=None)
        assert outcome.state_verified and not marks  # Already on
    finally:
        adapter._action_marks.reset(token)

    selection = {"desktopReady": True, "desktopAttempted": True, "desktopElapsedMs": 410.5,
                 "reason": "desktop_within_grace", "graceMs": 500, "wyomingElapsedMs": 100, "backupHeldMs": 310.5}
    row = {"audioSttSelection": {**selection, "transcript": "private"}}
    client = SimpleNamespace(request=AsyncMock(return_value={"requests": [{"playback": row}], "runs": [row]}))
    history = await api_mod.GatewayApi.history(client)
    runs = await api_mod.GatewayApi.voice_runs(client)
    assert history["requests"][0]["playback"]["audioSttSelection"] == selection
    assert runs["runs"][0]["audioSttSelection"] == selection

    # 1. Verify all audio SETTINGS exist with expected kinds, ranges, and choices.
    audio_settings = {s.key: s for s in entities_mod.SETTINGS if s.key.startswith("audio_")}
    expected_keys = {
        "audio_pipeline_enabled",
        "audio_silero_vad_enabled",
        "audio_smart_turn_enabled",
        "audio_smart_turn_desktop_enabled",
        "audio_speaker_gate_enabled",
        "audio_voxlock_enabled",
        "audio_desktop_stt_enabled",
        "audio_desktop_stt_gpu_enabled",
        "audio_desktop_stt_model",
        "audio_desktop_stt_grace_ms",
        "audio_desktop_stt_timeout_ms",
        "audio_desktop_stt_min_free_vram_mib",
        "audio_max_listen_seconds",
        "audio_silero_threshold_percent",
        "audio_silero_min_silence_ms",
        "audio_silero_min_speech_ms",
        "audio_silero_min_speech_rms_dbfs",
        "audio_smart_turn_threshold_percent",
        "audio_smart_turn_max_wait_ms",
        "audio_smart_turn_trailing_silence_ms",
        "audio_smart_turn_recheck_interval_ms",
        "audio_smart_turn_timeout_ms",
        "audio_speaker_gate_threshold_percent",
        "audio_speaker_gate_anchor_ms",
        "audio_speaker_gate_mismatch_ms",
        "audio_speaker_gate_timeout_ms",
        "audio_voxlock_chunk_ms", "audio_early_stt_enabled", "audio_early_stt_reuse",
        "audio_voxlock_timeout_ms",
        "audio_legacy_sidecar_min_free_vram_mib",
        "audio_upstream_stt_timeout_seconds",
        "audio_speaker_anchor_mode",
        "audio_upstream_stt_endpoint",
        "audio_clip_retention_enabled",
        "audio_clip_retention_days",
        "audio_clip_max_count",
        "audio_clip_queue_capacity",
        "audio_clip_queue_mib",
        "audio_clip_max_seconds",
        "audio_local_stt_engine",
        "audio_local_parakeet_threads",
        "audio_smart_turn_cold_boost_turns",
        "audio_smart_turn_cold_boost_ms",
    }
    assert set(audio_settings) == expected_keys, set(audio_settings) ^ expected_keys
    batch = audio_settings["audio_voxlock_chunk_ms"]
    assert (batch.minimum, batch.maximum, batch.step) == (50, 250, 10)
    assert audio_settings["audio_speaker_anchor_mode"].choices == ("onset_only", "enrolled_preferred", "enrolled_only")
    assert audio_settings["audio_desktop_stt_model"].choices == ("large-v3-turbo-q5_0", "medium-q5_0", "small-q5_1", "parakeet-tdt-0.6b-v3", "canary-1b-v2")
    assert (audio_settings["audio_desktop_stt_grace_ms"].minimum, audio_settings["audio_desktop_stt_grace_ms"].maximum, audio_settings["audio_desktop_stt_grace_ms"].step) == (0, 5000, 100)
    assert (audio_settings["audio_desktop_stt_timeout_ms"].minimum, audio_settings["audio_desktop_stt_timeout_ms"].maximum, audio_settings["audio_desktop_stt_timeout_ms"].step) == (500, 10000, 100)
    assert (audio_settings["audio_desktop_stt_min_free_vram_mib"].minimum, audio_settings["audio_desktop_stt_min_free_vram_mib"].maximum, audio_settings["audio_desktop_stt_min_free_vram_mib"].step) == (512, 16384, 256)
    assert (audio_settings["audio_max_listen_seconds"].minimum, audio_settings["audio_max_listen_seconds"].maximum) == (3, 60)
    assert (audio_settings["audio_legacy_sidecar_min_free_vram_mib"].minimum, audio_settings["audio_legacy_sidecar_min_free_vram_mib"].maximum) == (512, 16384)
    assert (audio_settings["audio_clip_queue_capacity"].minimum, audio_settings["audio_clip_queue_capacity"].maximum) == (1, 64)
    assert (audio_settings["audio_clip_queue_mib"].minimum, audio_settings["audio_clip_queue_mib"].maximum) == (1, 128)
    assert (audio_settings["audio_clip_retention_days"].minimum, audio_settings["audio_clip_retention_days"].maximum) == (1, 365)
    assert (audio_settings["audio_clip_max_count"].minimum, audio_settings["audio_clip_max_count"].maximum) == (10, 5000)
    assert (audio_settings["audio_clip_max_seconds"].minimum, audio_settings["audio_clip_max_seconds"].maximum) == (5, 120)

    # 2. Spin up mock gateway HTTP server for /gateway/audio/stt/stream, /gateway/manage/audio/models/download, and /gateway/status.
    received_headers = {}
    received_audio = bytearray()
    download_called = False

    async def handle_stream(request):
        assert request.headers.get("Authorization") == "Bearer test-token-12345678901234567890123456"
        received_headers.update(dict(request.headers))
        async for chunk in request.content.iter_any():
            received_audio.extend(chunk)
        return web.json_response({
            "text": "schalte das licht im wohnzimmer an",
            "endpointReason": "smart_turn",
            "listenMs": 1420.5,
            "endpointLatencyMs": 365.0,
            "lastSpeechOffsetMs": 320,
            "smartTurnMs": 21.3,
            "speakerGateMs": 17.8,
            "gpuTseUsed": False,
            "gpuTseSkipReason": "llm_not_resident",
            "upstreamSttMs": 124.0,
        })

    async def handle_download(request):
        nonlocal download_called
        assert request.headers.get("Authorization") == "Bearer test-token-12345678901234567890123456"
        download_called = True
        return web.json_response({"models": [], "status": {"modelsReady": 3, "modelsTotal": 3}})

    async def handle_status(request):
        return web.json_response({
            "ollamaReachable": True,
            "audio": {
                "pipelineEnabled": True,
                "gpuTseActive": True,
                "gpuTseSkipReason": None,
                "lastEndpointReason": "speaker_change",
                "lastEndpointLatencyMs": 412.0,
                "desktopSttReady": True,
                "lastSttBackend": "desktop_gpu",
                "lastSmartTurnBackend": "desktop_cpu",
                "modelsReady": 3,
                "modelsTotal": 3,
            },
        })

    app = web.Application()
    app.router.add_post("/gateway/audio/stt/stream", handle_stream)
    app.router.add_post("/gateway/manage/audio/models/download", handle_download)
    app.router.add_get("/gateway/status", handle_status)

    async def handle_audio_clip(request):
        assert request.headers.get("Authorization") == "Bearer test-token-12345678901234567890123456"
        variant = request.match_info["variant"]
        if variant == "unprocessed":
            # Minimal valid FLAC marker + STREAMINFO header (42 bytes)
            flac = b"fLaC\x80\x00\x00\x22" + (b"\x00" * 34) + b"\xff\xf8\x00\x00"
            return web.Response(body=flac, content_type="audio/flac")
        # Legacy WAV fallback test
        wav = b"RIFF\x28\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\x3e\x00\x00\x00\x7d\x00\x00\x02\x00\x10\x00data\x04\x00\x00\x00\x05\x06\x07\x08"
        return web.Response(body=wav, content_type="audio/wav")

    app.router.add_get("/gateway/manage/history/{rid}/audio/{variant}", handle_audio_clip)

    async with TestServer(app) as server, ClientSession() as session:
        api = api_mod.GatewayApi(session, str(server.make_url("/")), "test-token-12345678901234567890123456")

        # Test status audio parsing
        st = await api.status()
        assert st["audio"]["gpuTseActive"] is True
        assert st["audio"]["lastEndpointReason"] == "speaker_change"
        assert st["audio"]["lastEndpointLatencyMs"] == 412.0

        # Test audio_download_models button action
        await api.manage_action("audio_download_models")
        assert download_called is True

        # Test GatewaySmartSttEntity registration & audio streaming
        settings_coord = SimpleNamespace(
            api=api,
            data={"settings": {"audioMaxListenSeconds": 15, "audioUpstreamSttTimeoutSeconds": 10, "audioUpstreamSttEndpoint": ""}},
            last_update_success=True,
            async_request_refresh=AsyncMock(),
        )
        status_coord = SimpleNamespace(api=api, data=st, last_update_success=True, async_request_refresh=AsyncMock())
        queue_coord = SimpleNamespace(api=api, data={"queue": 0, "queueLimit": 16, "active": False, "activeRequest": None, "waiting": [], "cloudActive": 0, "cloudRequests": [], "localModelReady": True, "warmupStage": "idle"}, last_update_success=True)
        voice_sessions = SimpleNamespace(
            extended_events=True,
            sessions={
                "assist_satellite.loser": ("sess-0", "listening"),
                "assist_satellite.study": ("sess-1", "listening"),
            },
            runs={
                "assist_satellite.loser": {
                    "run_id": "run-loser-0",
                    "marks": {"listeningMonotonic": 100.0},
                    "meta": {"arbitrationOutcome": "rejected"},
                },
                "assist_satellite.study": {
                    "run_id": "run-xyz-1",
                    "session": "sess-1",
                    "marks": {"listeningMonotonic": 100.5},
                    "meta": {"arbitrationOutcome": "accepted"},
                },
            },
        )
        reported_audio = []
        mock_arbitration = SimpleNamespace(
            report_audio_metric=lambda sat, sig: reported_audio.append((sat, sig)) or True,
        )
        entry = SimpleNamespace(
            entry_id="entry-audio",
            options={},
            runtime_data=SimpleNamespace(
                settings=settings_coord,
                status=status_coord,
                queue=queue_coord,
                voice_sessions=voice_sessions,
                arbitration=mock_arbitration,
                progress_cue=None,
            ),
        )

        stt_entities = []
        await stt_mod.async_setup_entry(None, entry, stt_entities.extend)
        assert len(stt_entities) == 1
        entity = stt_entities[0]
        entity.hass = SimpleNamespace(config=SimpleNamespace(internal_url="http://192.168.1.50:8123", external_url=None, api=None))

        assert entity.unique_id == "entry-audio_smart_stt"
        assert entity.name == "Smart STT"
        assert AudioFormats.WAV in entity.supported_formats
        assert AudioCodecs.PCM in entity.supported_codecs
        assert AudioSampleRates.SAMPLERATE_16000 in entity.supported_sample_rates
        assert AudioBitRates.BITRATE_16 in entity.supported_bit_rates
        assert AudioChannels.CHANNEL_MONO in entity.supported_channels
        assert "de" in entity.supported_languages and "en" in entity.supported_languages

        async def pcm_gen():
            import array
            import math

            samples = array.array("h")
            sr = 16000
            for i in range(int(0.48 * sr)):
                amp = 0.004 if (i % 2560) < 960 else 0.25
                val = amp * (
                    0.45 * math.sin(2.0 * math.pi * 280.0 * i / sr)
                    + 0.30 * math.sin(2.0 * math.pi * 1100.0 * i / sr)
                    + 0.25 * math.sin(2.0 * math.pi * 2900.0 * i / sr)
                )
                samples.append(int(val * 32767.0))
            if sys.byteorder != "little":
                samples.byteswap()
            raw = samples.tobytes()
            for off in range(0, len(raw), 3200):
                yield raw[off : off + 3200]

        meta = SpeechMetadata(
            language="de-DE",
            format=AudioFormats.WAV,
            codec=AudioCodecs.PCM,
            bit_rate=AudioBitRates.BITRATE_16,
            sample_rate=AudioSampleRates.SAMPLERATE_16000,
            channel=AudioChannels.CHANNEL_MONO,
        )
        result = await entity.async_process_audio_stream(meta, pcm_gen())
        assert result.result is SpeechResultState.SUCCESS
        assert result.text == "schalte das licht im wohnzimmer an"
        assert voice_sessions.runs["assist_satellite.study"]["marks"]["lastSpeechMonotonic"] > 100.5
        assert "lastSpeechMonotonic" not in voice_sessions.runs["assist_satellite.loser"]["marks"]
        from custom_components.local_first_ai_gateway.voice_sessions import satellite_key
        assert received_headers["X-Audio-Language"] == "de"
        assert received_headers["X-Audio-Sample-Rate"] == "16000"
        assert received_headers["X-Satellite-Entity"] == satellite_key("entry-audio", "assist_satellite.study")
        assert received_headers["X-Voice-Run-Id"] == "run-xyz-1"
        assert received_headers["X-Voice-Session-Id"] == "sess-1"
        assert received_headers["X-Audio-Upstream-Stt"] == "tcp://192.168.1.50:10300"
        assert len(received_audio) == int(0.48 * 16000) * 2
        assert entity.extra_state_attributes["endpoint_reason"] == "smart_turn"
        assert reported_audio, "Expected Smart STT to report live AudioQualitySignal to arbitration"
        assert reported_audio[0][0] == "assist_satellite.study"
        assert reported_audio[0][1].metric_kind == "stt_snr_composite"
        assert reported_audio[0][1].is_valid()
        assert reported_audio[0][1].score > -30.0
        assert entity.extra_state_attributes["audio_snr_score"] == reported_audio[-1][1].score

        # Verify arbitration_audio_enabled=False disables live SNR reporting
        reported_audio.clear()
        entry.options["arbitration_audio_enabled"] = False
        result_off = await entity.async_process_audio_stream(meta, pcm_gen())
        assert result_off.result is SpeechResultState.SUCCESS
        assert not reported_audio
        assert entity.extra_state_attributes["audio_snr_score"] is None
        entry.options.clear()

        # Verify GatewayApi.history_audio FLAC and legacy WAV retrieval
        clip_raw = await api.history_audio("11111111-1111-1111-1111-111111111111", "unprocessed")
        assert clip_raw["variant"] == "unprocessed" and clip_raw["contentType"] == "audio/flac" and clip_raw["bytes"] == 46
        clip_proc = await api.history_audio("11111111-1111-1111-1111-111111111111", "processed")
        assert clip_proc["variant"] == "processed" and clip_proc["contentType"] == "audio/wav" and clip_proc["audioBase64"] != clip_raw["audioBase64"]

        # Verify diagnostic sensors, binary_sensor, and button
        sensors = []
        await sensor_mod.async_setup_entry(None, entry, sensors.extend)
        by_uid = {e.unique_id: e for e in sensors}
        assert by_uid["entry-audio_audio_last_endpoint_reason"].native_value == "speaker_change"
        assert by_uid["entry-audio_audio_last_endpoint_latency_ms"].native_value == 412.0
        assert by_uid["entry-audio_audio_last_stt_backend"].native_value == "desktop_gpu"
        assert by_uid["entry-audio_audio_last_smart_turn_backend"].native_value == "desktop_cpu"

        binaries = []
        await binary_mod.async_setup_entry(None, entry, binaries.extend)
        b_uid = {e.unique_id: e for e in binaries}
        assert b_uid["entry-audio_audio_gpu_tse_active"].is_on is True
        assert b_uid["entry-audio_audio_gpu_tse_active"].name == "Audio VoxLock active"
        for key in ("audio_voxlock_enabled", "audio_voxlock_timeout_ms"):
            setting = entities_mod.SettingEntity(entry, audio_settings[key])
            assert setting.unique_id == "entry-audio_" + key.replace("voxlock", "gpu_tse")
            assert "VoxLock" in setting.name
        assert b_uid["entry-audio_audio_desktop_stt_ready"].is_on is True

        buttons = []
        await button_mod.async_setup_entry(None, entry, buttons.extend)
        btn_uid = {e.unique_id: e for e in buttons}
        assert "entry-audio_audio_download_models" in btn_uid
        assert btn_uid["entry-audio_audio_download_models"].available is True

        # 3. A2 Smart STT binding: ambiguous multi-satellite listening stays unassigned (no recency guess),
        # while HA _pipeline_task binding resolves concurrent reverse-order streams deterministically.
        ambig_bridge = SimpleNamespace(
            extended_events=True,
            sessions={
                "assist_satellite.kitchen": ("sess-k", "listening"),
                "assist_satellite.living": ("sess-l", "listening"),
            },
            runs={
                "assist_satellite.kitchen": {"run_id": "run-k", "session": "sess-k", "marks": {"listeningMonotonic": 100.0}, "meta": {}},
                "assist_satellite.living": {"run_id": "run-l", "session": "sess-l", "marks": {"listeningMonotonic": 100.5}, "meta": {}},
            },
        )
        # No _pipeline_task match -> ambiguous -> MUST stay unassigned!
        bound = stt_mod._resolve_unique_stream_binding(SimpleNamespace(data={}), ambig_bridge, set())
        assert bound == (None, None, None, None, None), f"Recency guess must not bind ambiguous streams: {bound}"

        # Reverse-order concurrent tasks with HA _pipeline_task -> each binds to its exact satellite!
        sat_entities = {}
        comp = SimpleNamespace(get_entity=lambda eid: sat_entities.get(eid))
        task_hass = SimpleNamespace(data={"entity_components": {"assist_satellite": comp}})
        results_by_sat = {}

        async def _stream_for(expected_sat, delay):
            sat_entities[expected_sat] = SimpleNamespace(_pipeline_task=asyncio.current_task())
            await asyncio.sleep(delay)
            chosen, sess_id, run_id, _tok, _timed = stt_mod._resolve_unique_stream_binding(task_hass, ambig_bridge, set())
            results_by_sat[expected_sat] = (chosen, sess_id, run_id)

        # Kitchen started earlier (100.0) but its stream arrives AFTER living (reverse order!)
        await asyncio.gather(
            _stream_for("assist_satellite.kitchen", 0.03),
            _stream_for("assist_satellite.living", 0.0),
        )
        assert results_by_sat["assist_satellite.kitchen"] == ("assist_satellite.kitchen", "sess-k", "run-k")
        assert results_by_sat["assist_satellite.living"] == ("assist_satellite.living", "sess-l", "run-l")


asyncio.run(validate_smart_stt_and_audio_entities())
print("Home Assistant Smart STT and audio configuration/diagnostic entity tests passed.")
