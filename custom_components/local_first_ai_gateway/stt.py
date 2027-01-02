"""Smart Speech-to-Text entity backed by Local First AI Gateway's 4-stage audio pipeline."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterable
from dataclasses import replace
import time
from urllib.parse import urlsplit

from homeassistant.components.stt import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechMetadata,
    SpeechResult,
    SpeechResultState,
    SpeechToTextEntity,
)

from .api import GatewayError
from .const import (
    CONF_AUDIO_CLOUD_STT_WHEN_ASLEEP,
    CONF_ARBITRATION_AUDIO_ENABLED,
    CONF_ARBITRATION_AUDIO_LEVEL_WEIGHT_PERCENT,
    CONF_ARBITRATION_AUDIO_MIN_QUIET_MS,
    CONF_ARBITRATION_AUDIO_MIN_SPEECH_MS,
    CONF_ARBITRATION_AUDIO_MONITOR_MAX_MS,
    CONF_ARBITRATION_AUDIO_NOISE_FLOOR_DBFS,
    CONF_ARBITRATION_AUDIO_SNR_CAP_DB,
    CONF_ARBITRATION_AUDIO_SNR_WEIGHT_PERCENT,
    DEFAULT_AUDIO_CLOUD_STT_WHEN_ASLEEP,
    DEFAULT_ARBITRATION_AUDIO_ENABLED,
    DEFAULT_ARBITRATION_AUDIO_LEVEL_WEIGHT_PERCENT,
    DEFAULT_ARBITRATION_AUDIO_MIN_QUIET_MS,
    DEFAULT_ARBITRATION_AUDIO_MIN_SPEECH_MS,
    DEFAULT_ARBITRATION_AUDIO_MONITOR_MAX_MS,
    DEFAULT_ARBITRATION_AUDIO_NOISE_FLOOR_DBFS,
    DEFAULT_ARBITRATION_AUDIO_SNR_CAP_DB,
    DEFAULT_ARBITRATION_AUDIO_SNR_WEIGHT_PERCENT,
)
from .entities import GatewayEntity
from .satellite_arbitration import estimate_pcm16_audio_quality, estimate_pcm16_quiet_floor_dbfs
from .voice_sessions import satellite_key

SUPPORTED_LANGUAGES = [
    "af", "ar", "bg", "ca", "cs", "da", "de", "el", "en", "es", "et", "fi",
    "fr", "he", "hi", "hr", "hu", "id", "it", "ja", "ko", "lt", "lv", "ms",
    "nb", "nl", "no", "pl", "pt", "ro", "ru", "sk", "sl", "sr", "sv", "th",
    "tr", "uk", "vi", "zh",
]


def default_wyoming_endpoint(hass) -> str:
    """Derive tcp://<ha-host>:10300 for the Home Assistant faster-whisper add-on."""
    # Modern HA stores UI-configured URLs in the network helper (not always in hass.config.internal_url).
    try:
        from homeassistant.helpers.network import get_url
        for allow_external in (False, True):
            try:
                raw = get_url(hass, allow_internal=True, allow_external=allow_external, prefer_external=False)
                if isinstance(raw, str) and raw.strip():
                    host = urlsplit(raw.strip()).hostname
                    if host and host not in ("127.0.0.1", "localhost", "::1"):
                        return f"tcp://{host}:10300"
            except Exception:
                continue
    except Exception:
        pass

    cfg = getattr(hass, "config", None)
    for attr in ("internal_url", "external_url"):
        raw = getattr(cfg, attr, None)
        if isinstance(raw, str) and raw.strip():
            host = urlsplit(raw.strip()).hostname
            if host and host not in ("127.0.0.1", "localhost", "::1"):
                return f"tcp://{host}:10300"
    api_cfg = getattr(cfg, "api", None)
    local_ip = getattr(api_cfg, "local_ip", None)
    if isinstance(local_ip, str) and local_ip.strip() and local_ip.strip() not in ("127.0.0.1", "localhost", "::1"):
        return f"tcp://{local_ip.strip()}:10300"
    return "tcp://127.0.0.1:10300"


def _resolve_unique_stream_binding(hass, voice_bridge, claimed_runs: set[str], metadata=None):
    """Bind an audio stream to a unique HA pipeline run when available; leave unassigned if ambiguous.

    Never uses a recency guess to cancel a pipeline, select a room, or associate a winner.
    Returns (chosen_entity, voice_session_id, voice_run_id, claim_token, timed_run).
    """
    if voice_bridge is None or not isinstance(getattr(voice_bridge, "sessions", None), dict):
        return None, None, None, None, None

    sessions = voice_bridge.sessions
    runs_map = getattr(voice_bridge, "runs", None)
    if not isinstance(runs_map, dict):
        runs_map = {}

    def _entry_for(sat_id: str):
        sess_info = sessions.get(sat_id)
        session_id = (
            sess_info[0]
            if isinstance(sess_info, (tuple, list)) and len(sess_info) >= 1 and isinstance(sess_info[0], str)
            else None
        )
        phase = sess_info[1] if isinstance(sess_info, (tuple, list)) and len(sess_info) >= 2 else None
        run_info = runs_map.get(sat_id) if isinstance(runs_map.get(sat_id), dict) else {}
        run_id = run_info.get("run_id") if isinstance(run_info.get("run_id"), str) and run_info.get("run_id") else None
        meta = run_info.get("meta") if isinstance(run_info.get("meta"), dict) else {}
        token = run_id or session_id or sat_id
        timed = (
            run_info
            if (
                run_id
                and session_id
                and getattr(voice_bridge, "extended_events", False)
                and run_info.get("session") == session_id
            )
            else None
        )
        return sat_id, session_id, run_id, token, timed, phase, meta

    # 1. Authoritative HA task binding: AssistSatelliteEntity._pipeline_task is the exact running asyncio.Task.
    try:
        current_task = asyncio.current_task()
    except RuntimeError:
        current_task = None
    data = getattr(hass, "data", None) if hass is not None else None
    if current_task is not None and isinstance(data, dict):
        entity_components = data.get("entity_components")
        comp = entity_components.get("assist_satellite") if isinstance(entity_components, dict) else data.get("assist_satellite")
        get_entity = getattr(comp, "get_entity", None)
        if callable(get_entity):
            task_matches = []
            for sat_id in sessions:
                ent = get_entity(sat_id)
                if ent is not None and getattr(ent, "_pipeline_task", None) is current_task:
                    task_matches.append(sat_id)
            if len(task_matches) == 1:
                sat_id, session_id, run_id, token, timed, _phase, meta = _entry_for(task_matches[0])
                if meta.get("arbitrationOutcome") not in ("rejected", "expired") and token not in claimed_runs:
                    return sat_id, session_id, run_id, token, timed
                return None, None, None, None, None
            if len(task_matches) > 1:
                return None, None, None, None, None

    # 2. Explicit satellite/entity identifier on metadata when provided by an adapter/harness.
    explicit_sat = getattr(metadata, "satellite_id", None) or getattr(metadata, "entity_id", None)
    if isinstance(explicit_sat, str) and explicit_sat in sessions:
        sat_id, session_id, run_id, token, timed, _phase, meta = _entry_for(explicit_sat)
        if meta.get("arbitrationOutcome") not in ("rejected", "expired") and token not in claimed_runs:
            return sat_id, session_id, run_id, token, timed
        return None, None, None, None, None

    # 3. Unique active HA assist_pipeline STT run when available.
    if isinstance(data, dict) and data.get("assist_pipeline") is not None:
        ap = data["assist_pipeline"]
        pipelines = getattr(getattr(ap, "pipeline_runs", None), "_pipeline_runs", None)
        if isinstance(pipelines, dict):
            active_sats = []
            for runs_by_key in pipelines.values():
                if not isinstance(runs_by_key, dict):
                    continue
                for run in runs_by_key.values():
                    sat_id = getattr(run, "satellite_id", None)
                    if (
                        not sat_id
                        or sat_id not in sessions
                        or not getattr(run, "_started", False)
                        or getattr(run, "_ended", False)
                    ):
                        continue
                    _s, _sid, _rid, tok, _t, _p, meta = _entry_for(sat_id)
                    if meta.get("arbitrationOutcome") in ("rejected", "expired") or tok in claimed_runs:
                        continue
                    if sat_id not in active_sats:
                        active_sats.append(sat_id)
            if len(active_sats) == 1:
                sat_id, session_id, run_id, token, timed, _phase, _meta = _entry_for(active_sats[0])
                return sat_id, session_id, run_id, token, timed
            if len(active_sats) > 1:
                return None, None, None, None, None

    # 4. Fallback to voice_bridge.sessions ONLY when unambiguous (exactly 1 eligible candidate).
    listening_candidates = []
    other_candidates = []
    for sat_id in sessions:
        s_id, session_id, run_id, token, timed, phase, meta = _entry_for(sat_id)
        if phase not in ("listening", "wake_detected", "processing", "responding", None):
            continue
        if meta.get("arbitrationOutcome") in ("rejected", "expired"):
            continue
        if token in claimed_runs:
            continue
        item = (s_id, session_id, run_id, token, timed)
        if phase in ("listening", "wake_detected"):
            listening_candidates.append(item)
        else:
            other_candidates.append(item)

    if len(listening_candidates) == 1:
        return listening_candidates[0]
    if len(listening_candidates) > 1:
        # Multiple satellites listening simultaneously without unique HA pipeline binding:
        # fail closed as unassigned instead of guessing by recency.
        return None, None, None, None, None
    if len(other_candidates) == 1:
        return other_candidates[0]
    return None, None, None, None, None


def _get_ha_cloud_stt_entity(hass):
    """Return the Home Assistant Cloud / Link STT entity if loaded and available."""
    if hass is None:
        return None
    entity_id = "stt.home_assistant_cloud"
    states = getattr(hass, "states", None)
    if states is not None and hasattr(states, "get"):
        st = states.get(entity_id)
        if st is not None and getattr(st, "state", None) == "unavailable":
            return None
    try:
        from homeassistant.components.stt import async_get_speech_to_text_entity
        ent = async_get_speech_to_text_entity(hass, entity_id)
        if ent is not None:
            return ent
    except Exception:
        pass
    data = getattr(hass, "data", None)
    if isinstance(data, dict):
        entity_components = data.get("entity_components")
        comp = entity_components.get("stt") if isinstance(entity_components, dict) else data.get("stt")
        get_entity = getattr(comp, "get_entity", None)
        if callable(get_entity):
            return get_entity(entity_id)
    return None


def _is_desktop_asleep(coordinator_data: dict | None) -> bool:
    """Return True when gateway telemetry indicates the desktop PC is asleep."""
    if not isinstance(coordinator_data, dict):
        return False
    status = coordinator_data.get("status")
    if not isinstance(status, dict):
        return False
    power = status.get("power") if isinstance(status.get("power"), dict) else {}
    audio = status.get("audio") if isinstance(status.get("audio"), dict) else {}
    if power.get("agentConfigured") is True and power.get("agentOnline") is False:
        return True
    if audio.get("desktopSttReady") is False and status.get("ollamaReachable") is False:
        return True
    return False


class GatewaySmartSttEntity(GatewayEntity, SpeechToTextEntity):
    """Stream 16 kHz PCM from Voice PE to Linux Gateway for 4-stage smart endpointing & STT."""

    def __init__(self, entry):
        super().__init__(entry.runtime_data.settings, entry, "smart_stt", "Smart STT")
        self._entry = entry
        self._last_result_meta: dict[str, object] = {}
        self._claimed_runs: set[str] = set()
        self._ambient_floor_by_sat: dict[str, tuple[float, float]] = {}

    @property
    def supported_languages(self) -> list[str]:
        return SUPPORTED_LANGUAGES

    @property
    def supported_formats(self) -> list[AudioFormats]:
        return [AudioFormats.WAV]

    @property
    def supported_codecs(self) -> list[AudioCodecs]:
        return [AudioCodecs.PCM]

    @property
    def supported_bit_rates(self) -> list[AudioBitRates]:
        return [AudioBitRates.BITRATE_16]

    @property
    def supported_sample_rates(self) -> list[AudioSampleRates]:
        return [AudioSampleRates.SAMPLERATE_16000]

    @property
    def supported_channels(self) -> list[AudioChannels]:
        return [AudioChannels.CHANNEL_MONO]

    @property
    def extra_state_attributes(self):
        return self._last_result_meta or None

    async def async_process_audio_stream(
        self,
        metadata: SpeechMetadata,
        stream: AsyncIterable[bytes],
    ) -> SpeechResult:
        settings = (self.coordinator.data or {}).get("settings", {})
        max_listen = int(settings.get("audioMaxListenSeconds", 15))
        stt_timeout = int(settings.get("audioUpstreamSttTimeoutSeconds", 10))
        configured_endpoint = str(settings.get("audioUpstreamSttEndpoint") or "").strip()
        upstream_stt = configured_endpoint or default_wyoming_endpoint(self.hass)

        sample_rate = int(getattr(metadata.sample_rate, "value", metadata.sample_rate) or 16000)
        language = (metadata.language or "").strip()
        if "-" in language:
            language = language.split("-", 1)[0]

        satellite = None
        chosen_entity = None
        voice_run_id = None
        voice_session_id = None
        claim_token = None
        timed_run = None
        voice_bridge = getattr(self._entry.runtime_data, "voice_sessions", None)
        chosen_entity, voice_session_id, voice_run_id, claim_token, timed_run = _resolve_unique_stream_binding(
            self.hass, voice_bridge, self._claimed_runs, metadata
        )
        if chosen_entity is not None:
            # Hash satellite identity with entry_id to match VoiceSessionBridge / voice_runs.satellite privacy boundary.
            satellite = satellite_key(self._entry.entry_id, chosen_entity)
            if claim_token is not None:
                self._claimed_runs.add(claim_token)

        total_timeout = max(5, max_listen + stt_timeout + 5)

        entry_options = getattr(self._entry, "options", None) or {}
        audio_arb_enabled = bool(
            entry_options.get(CONF_ARBITRATION_AUDIO_ENABLED, DEFAULT_ARBITRATION_AUDIO_ENABLED)
        )
        snr_weight = max(
            0.5,
            min(
                2.0,
                int(
                    entry_options.get(
                        CONF_ARBITRATION_AUDIO_SNR_WEIGHT_PERCENT,
                        DEFAULT_ARBITRATION_AUDIO_SNR_WEIGHT_PERCENT,
                    )
                )
                / 100.0,
            ),
        )
        snr_cap_db = float(
            max(
                12,
                min(
                    48,
                    int(
                        entry_options.get(
                            CONF_ARBITRATION_AUDIO_SNR_CAP_DB,
                            DEFAULT_ARBITRATION_AUDIO_SNR_CAP_DB,
                        )
                    ),
                ),
            )
        )
        level_weight = max(
            0.0,
            min(
                1.0,
                int(
                    entry_options.get(
                        CONF_ARBITRATION_AUDIO_LEVEL_WEIGHT_PERCENT,
                        DEFAULT_ARBITRATION_AUDIO_LEVEL_WEIGHT_PERCENT,
                    )
                )
                / 100.0,
            ),
        )
        min_speech_ms = max(
            240,
            min(
                1000,
                int(
                    entry_options.get(
                        CONF_ARBITRATION_AUDIO_MIN_SPEECH_MS,
                        DEFAULT_ARBITRATION_AUDIO_MIN_SPEECH_MS,
                    )
                ),
            ),
        )
        min_quiet_ms = max(
            min_speech_ms,
            min(
                4000,
                int(
                    entry_options.get(
                        CONF_ARBITRATION_AUDIO_MIN_QUIET_MS,
                        DEFAULT_ARBITRATION_AUDIO_MIN_QUIET_MS,
                    )
                ),
            ),
        )
        monitor_max_ms = max(
            min_speech_ms,
            min(
                3000,
                int(
                    entry_options.get(
                        CONF_ARBITRATION_AUDIO_MONITOR_MAX_MS,
                        DEFAULT_ARBITRATION_AUDIO_MONITOR_MAX_MS,
                    )
                ),
            ),
        )
        noise_floor_dbfs = max(
            -80,
            min(
                -30,
                int(
                    entry_options.get(
                        CONF_ARBITRATION_AUDIO_NOISE_FLOOR_DBFS,
                        DEFAULT_ARBITRATION_AUDIO_NOISE_FLOOR_DBFS,
                    )
                ),
            ),
        )
        # Dynamic speech-vs-silence score threshold (+6 dB above pure-silence floor; -45.0 at defaults).
        floor_score = round((0.5 + level_weight) * noise_floor_dbfs, 2)
        quiet_score_threshold = round(floor_score + 6.0, 2)

        arbitration = getattr(self._entry.runtime_data, "arbitration", None)
        report_audio = (
            getattr(arbitration, "report_audio_metric", None)
            if audio_arb_enabled and chosen_entity and arbitration is not None
            else None
        )
        mark_stream_active = (
            getattr(arbitration, "mark_audio_stream_active", None)
            if audio_arb_enabled and chosen_entity and arbitration is not None
            else None
        )
        bytes_per_sec = max(1, sample_rate * 2)
        min_speech_bytes = int(bytes_per_sec * (min_speech_ms / 1000.0))
        min_quiet_bytes = int(bytes_per_sec * (min_quiet_ms / 1000.0))
        step_bytes = max(1, int(bytes_per_sec * 0.16))
        max_monitor_bytes = int(bytes_per_sec * (monitor_max_ms / 1000.0))
        audio_score_state: dict[str, float | None] = {"score": None}

        def _normalize_audio_signal(sig):
            # Clamp sub-threshold ambient room silence to floor_score so silence-vs-silence comparisons
            # tie cleanly at 0 dB and fall through to Bermuda room presence instead of letting a louder
            # background fridge/room floor preempt a quieter satellite before speech even begins.
            if sig.score <= quiet_score_threshold and sig.score != floor_score:
                return replace(sig, score=floor_score)
            return sig

        async def _monitored_stream():
            buf = bytearray()
            total_bytes = 0
            next_eval = min_speech_bytes
            reported_score: float | None = None
            peak_speech_sig = None
            stream_marked = False
            stream_started = time.monotonic()
            last_report_mono = stream_started
            # Track the quietest broadband floor seen for this satellite so continuous close speech
            # (with no silence gaps inside the rolling window) never compresses bb90 - bb10!
            turn_floor_db: float | None = None
            if chosen_entity:
                cached_floor = self._ambient_floor_by_sat.get(chosen_entity)
                if cached_floor is not None and (stream_started - cached_floor[0]) <= 600.0:
                    turn_floor_db = cached_floor[1]

            def _eval_with_floor(window_bytes: bytearray):
                nonlocal turn_floor_db
                cur_floor = estimate_pcm16_quiet_floor_dbfs(
                    window_bytes,
                    sample_rate=sample_rate,
                    noise_floor_dbfs=noise_floor_dbfs,
                )
                now_f = time.monotonic()
                if cur_floor is not None:
                    if turn_floor_db is None or cur_floor < turn_floor_db:
                        turn_floor_db = cur_floor
                    # Update cross-turn baseline whenever this window contains quiet room frames
                    # (below -38 dBFS) so rising ambient noise (e.g. TV turned on) also refreshes cleanly.
                    if chosen_entity and cur_floor <= -38.0:
                        prev = self._ambient_floor_by_sat.get(chosen_entity)
                        if prev is None or (now_f - prev[0]) > 600.0:
                            self._ambient_floor_by_sat[chosen_entity] = (now_f, cur_floor)
                        else:
                            smoothed = round(0.7 * prev[1] + 0.3 * cur_floor, 2)
                            self._ambient_floor_by_sat[chosen_entity] = (now_f, smoothed)
                return estimate_pcm16_audio_quality(
                    window_bytes,
                    sample_rate=sample_rate,
                    snr_weight=snr_weight,
                    snr_cap_db=snr_cap_db,
                    level_weight=level_weight,
                    noise_floor_dbfs=noise_floor_dbfs,
                    reference_floor_dbfs=turn_floor_db,
                )

            async for chunk in stream:
                if chunk:
                    yield chunk
                    if not stream_marked and callable(mark_stream_active):
                        stream_marked = True
                        try:
                            mark_stream_active(chosen_entity, floor_score)
                        except Exception:
                            pass
                    total_bytes += len(chunk)
                    buf.extend(chunk)
                    if len(buf) > max_monitor_bytes:
                        del buf[: len(buf) - max_monitor_bytes]
                    if total_bytes >= next_eval and len(buf) >= min_speech_bytes:
                        sig = _eval_with_floor(buf)
                        if sig is not None:
                            is_speech = sig.score > quiet_score_threshold
                            if is_speech and (peak_speech_sig is None or sig.score > peak_speech_sig.score):
                                peak_speech_sig = sig
                            # Preserve the utterance's peak speech SNR across trailing Smart Turn silence
                            # so endpoint pauses never downgrade a clear close speaker to room silence.
                            eff_sig = peak_speech_sig if peak_speech_sig is not None else _normalize_audio_signal(sig)
                            now_mono = time.monotonic()
                            elapsed_ms = (now_mono - stream_started) * 1000.0
                            should_report = False
                            if reported_score is None:
                                # Report immediately on real speech (> quiet_score_threshold).
                                # For room silence, require BOTH min_quiet_bytes AND min_quiet_ms of real
                                # wall-clock time so a 20 ms pre-buffered post-wake silence burst never
                                # locks in a premature silence comparison before speech starts.
                                if is_speech or (total_bytes >= min_quiet_bytes and elapsed_ms >= min_quiet_ms):
                                    should_report = True
                            elif abs(eff_sig.score - reported_score) >= 0.5 or (
                                now_mono - last_report_mono
                            ) >= (0.25 if elapsed_ms <= 2500.0 else 1.0):
                                # Refresh frequently during early speech so periodic mid-speech loser pruning
                                # converges within ~0.8 s, and keep the live metric alive on long listening.
                                should_report = True
                            if should_report:
                                reported_score = eff_sig.score
                                last_report_mono = now_mono
                                audio_score_state["score"] = eff_sig.score
                                if callable(report_audio):
                                    try:
                                        report_audio(chosen_entity, eff_sig)
                                    except Exception:
                                        pass
                        next_eval = total_bytes + step_bytes
            # Short utterance ended before min_speech_bytes/min_quiet_bytes threshold.
            if reported_score is None and buf:
                sig = _eval_with_floor(buf)
                if sig is not None:
                    eff_sig = peak_speech_sig if peak_speech_sig is not None else _normalize_audio_signal(sig)
                    audio_score_state["score"] = eff_sig.score
                    if callable(report_audio):
                        try:
                            report_audio(chosen_entity, eff_sig)
                        except Exception:
                            pass

        source = _monitored_stream() if audio_arb_enabled else stream
        # Map the gateway's PCM frame position to HA's monotonic clock. Keep
        # only chunk boundaries and delivery times, never raw samples.
        boundaries = deque(maxlen=8192)

        async def timed_stream():
            position = 0
            async for chunk in source:
                boundaries.append((position, position + len(chunk), time.monotonic()))
                position += len(chunk)
                yield chunk

        outbound_stream = timed_stream() if timed_run is not None else source

        cloud_stt_when_asleep = bool(
            entry_options.get(CONF_AUDIO_CLOUD_STT_WHEN_ASLEEP, DEFAULT_AUDIO_CLOUD_STT_WHEN_ASLEEP)
        )
        cloud_stt_entity = (
            _get_ha_cloud_stt_entity(self.hass)
            if cloud_stt_when_asleep and _is_desktop_asleep(self.coordinator.data)
            else None
        )

        if cloud_stt_entity is not None:
            timing_marks: dict[str, float | None] = {"first": None, "last": None}

            async def _cloud_timed_stream():
                async for chunk in outbound_stream:
                    now_m = time.monotonic()
                    if timing_marks["first"] is None:
                        timing_marks["first"] = now_m
                    timing_marks["last"] = now_m
                    yield chunk

            started_mono = time.monotonic()
            try:
                cloud_res = await cloud_stt_entity.async_process_audio_stream(metadata, _cloud_timed_stream())
            except Exception:
                return SpeechResult(None, SpeechResultState.ERROR)
            finally:
                if claim_token is not None:
                    self._claimed_runs.discard(claim_token)
            done_mono = time.monotonic()
            first_m = timing_marks["first"] or started_mono
            last_m = timing_marks["last"] or done_mono
            listen_ms = round(max(0.0, (last_m - first_m) * 1000.0), 2)
            stt_ms = round(max(0.0, (done_mono - last_m) * 1000.0), 2)
            text = getattr(cloud_res, "text", None)
            state_ok = getattr(cloud_res, "result", None) == SpeechResultState.SUCCESS
            if not state_ok or not isinstance(text, str):
                return SpeechResult(None, SpeechResultState.ERROR)

            # Report external cloud STT turn to gateway telemetry so it appears clearly in History.
            report_fn = getattr(self.coordinator.api, "report_external_stt", None)
            if callable(report_fn):
                async def _report():
                    try:
                        await report_fn(
                            stt_backend="home_assistant_link",
                            endpoint_reason="ha_cloud_fallback",
                            listen_ms=listen_ms,
                            upstream_stt_ms=stt_ms,
                            gpu_tse_skip_reason="pc_asleep",
                            satellite_entity=satellite,
                            voice_run_id=voice_run_id,
                            voice_session_id=voice_session_id,
                        )
                    except Exception:
                        pass

                create_task = getattr(self.hass, "async_create_task", None)
                if callable(create_task):
                    create_task(_report())
                else:
                    asyncio.create_task(_report())

            doc = {
                "text": text,
                "endpointReason": "ha_cloud_fallback",
                "listenMs": listen_ms,
                "endpointLatencyMs": 0,
                "gpuTseUsed": False,
                "gpuTseSkipReason": "pc_asleep",
                "upstreamSttMs": stt_ms,
                "sttBackend": "home_assistant_link",
            }
        else:
            try:
                doc = await self.coordinator.api.stream_audio_stt(
                    outbound_stream,
                    language=language or None,
                    sample_rate=sample_rate,
                    satellite_entity=satellite,
                    voice_run_id=voice_run_id,
                    voice_session_id=voice_session_id,
                    upstream_stt_endpoint=upstream_stt,
                    timeout=total_timeout,
                )
            except GatewayError:
                return SpeechResult(None, SpeechResultState.ERROR)
            finally:
                if claim_token is not None:
                    self._claimed_runs.discard(claim_token)

        text = doc.get("text")
        if not isinstance(text, str):
            return SpeechResult(None, SpeechResultState.ERROR)

        # In first_to_endpoint arbitration mode, gate right before HA starts intent/LLM/TTS.
        # Only runs when this stream was unambiguously bound to a unique satellite.
        resolve_endpoint = (
            getattr(arbitration, "resolve_endpoint_arbitration", None)
            if chosen_entity and arbitration is not None
            else None
        )
        if callable(resolve_endpoint):
            try:
                ep_decision = await resolve_endpoint(chosen_entity, transcript_text=text)
            except Exception:
                ep_decision = None
            if (
                ep_decision is not None
                and voice_bridge is not None
                and hasattr(voice_bridge, "async_register_arbitration_decision")
                and getattr(ep_decision, "wake_id", None)
                and (getattr(ep_decision, "shared_wake_confirmed", False) or getattr(ep_decision, "command_conflict", False))
            ):
                role = (
                    "conflict"
                    if getattr(ep_decision, "command_conflict", False)
                    else ("winner" if ep_decision.admitted else "loser")
                )
                try:
                    await voice_bridge.async_register_arbitration_decision(
                        chosen_entity,
                        wake_id=ep_decision.wake_id,
                        decision=role,
                        arb_run_id=ep_decision.run_id,
                        winner_entity=ep_decision.winner_satellite_key,
                        winner_run_id=ep_decision.winner_run_id,
                    )
                except Exception:
                    pass
            if (
                ep_decision is not None
                and not ep_decision.admitted
                and not getattr(ep_decision, "command_conflict", False)
                and getattr(arbitration, "active_enforcement_enabled", False)
            ):
                # Adapter already emitted duplicate_wake_up_detected; cancel this pipeline silently.
                raise asyncio.CancelledError()

        offset = doc.get("lastSpeechOffsetMs")
        if (timed_run is not None and type(offset) in (float, int) and 0 < offset <= 60_000
                and voice_bridge.runs.get(chosen_entity) is timed_run
                and timed_run.get("run_id") == voice_run_id and timed_run.get("session") == voice_session_id):
            frame_end = offset * sample_rate * 2 / 1000
            for start, end, delivered in reversed(boundaries):
                if start < frame_end <= end:
                    mark = delivered - (end - frame_end) / (sample_rate * 2)
                    if mark >= timed_run["marks"].get("listeningMonotonic", 0):
                        timed_run["marks"].setdefault("lastSpeechMonotonic", mark)
                    break

        self._last_result_meta = {
            "endpoint_reason": doc.get("endpointReason"),
            "listen_ms": doc.get("listenMs"),
            "endpoint_latency_ms": doc.get("endpointLatencyMs"),
            "smart_turn_ms": doc.get("smartTurnMs"),
            "smart_turn_probability": doc.get("smartTurnProbability"),
            "smart_turn_evaluations": doc.get("smartTurnEvaluations"),
            "speaker_gate_ms": doc.get("speakerGateMs"),
            "voxlock_used": doc.get("gpuTseUsed"),
            "voxlock_skip_reason": doc.get("gpuTseSkipReason"),
            "upstream_stt_ms": doc.get("upstreamSttMs"),
            "stt_backend": doc.get("sttBackend"),
            "audio_snr_score": audio_score_state["score"],
        }
        return SpeechResult(text, SpeechResultState.SUCCESS)


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([GatewaySmartSttEntity(entry)])
