"""Smart Speech-to-Text entity backed by Local First AI Gateway's 4-stage audio pipeline."""
from __future__ import annotations

from collections.abc import AsyncIterable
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
from .entities import GatewayEntity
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


class GatewaySmartSttEntity(GatewayEntity, SpeechToTextEntity):
    """Stream 16 kHz PCM from Voice PE to Linux Gateway for 4-stage smart endpointing & STT."""

    def __init__(self, entry):
        super().__init__(entry.runtime_data.settings, entry, "smart_stt", "Smart STT")
        self._entry = entry
        self._last_result_meta: dict[str, object] = {}
        self._claimed_runs: set[str] = set()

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
        voice_run_id = None
        voice_session_id = None
        claim_token = None
        voice_bridge = getattr(self._entry.runtime_data, "voice_sessions", None)
        if voice_bridge is not None and isinstance(getattr(voice_bridge, "sessions", None), dict):
            # Multi-satellite safe selection (handles arbitration preemption where two satellites
            # briefly overlap in 'listening' phase):
            # 1. Exclude runs rejected/expired by arbitration or already claimed by an active STT stream.
            # 2. Prefer listening/wake_detected, then arbitration-accepted, then most recently started run.
            sessions = voice_bridge.sessions
            runs_map = getattr(voice_bridge, "runs", None)
            if not isinstance(runs_map, dict):
                runs_map = {}
            candidates = []
            for sat_id, sess_info in sessions.items():
                if not sess_info:
                    continue
                session_id = sess_info[0] if isinstance(sess_info, (tuple, list)) and len(sess_info) >= 1 and isinstance(sess_info[0], str) else None
                phase = sess_info[1] if isinstance(sess_info, (tuple, list)) and len(sess_info) >= 2 else None
                if phase not in ("listening", "wake_detected", "processing", "responding", None):
                    continue
                run_info = runs_map.get(sat_id) if isinstance(runs_map.get(sat_id), dict) else {}
                run_id = run_info.get("run_id") if isinstance(run_info.get("run_id"), str) and run_info.get("run_id") else None
                meta = run_info.get("meta") if isinstance(run_info.get("meta"), dict) else {}
                arb_outcome = meta.get("arbitrationOutcome")
                if arb_outcome in ("rejected", "expired"):
                    continue
                token = run_id or session_id or sat_id
                if token in self._claimed_runs:
                    continue
                marks = run_info.get("marks") if isinstance(run_info.get("marks"), dict) else {}
                recency = marks.get("listeningMonotonic") or run_info.get("monotonic_time") or 0.0
                is_listening = 1 if phase in ("listening", "wake_detected") else 0
                is_accepted = 1 if arb_outcome == "accepted" else 0
                candidates.append(((is_listening, is_accepted, float(recency)), sat_id, session_id, run_id, token))
            if candidates:
                candidates.sort(key=lambda item: item[0], reverse=True)
                _, chosen_entity, voice_session_id, voice_run_id, claim_token = candidates[0]
                # Hash satellite identity with entry_id to match VoiceSessionBridge / voice_runs.satellite privacy boundary.
                satellite = satellite_key(self._entry.entry_id, chosen_entity)
                self._claimed_runs.add(claim_token)

        total_timeout = max(5, max_listen + stt_timeout + 5)

        try:
            doc = await self.coordinator.api.stream_audio_stt(
                stream,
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

        self._last_result_meta = {
            "endpoint_reason": doc.get("endpointReason"),
            "listen_ms": doc.get("listenMs"),
            "endpoint_latency_ms": doc.get("endpointLatencyMs"),
            "smart_turn_ms": doc.get("smartTurnMs"),
            "speaker_gate_ms": doc.get("speakerGateMs"),
            "gpu_tse_used": doc.get("gpuTseUsed"),
            "gpu_tse_skip_reason": doc.get("gpuTseSkipReason"),
            "upstream_stt_ms": doc.get("upstreamSttMs"),
        }
        return SpeechResult(text, SpeechResultState.SUCCESS)


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([GatewaySmartSttEntity(entry)])
