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

SUPPORTED_LANGUAGES = [
    "af", "ar", "bg", "ca", "cs", "da", "de", "el", "en", "es", "et", "fi",
    "fr", "he", "hi", "hr", "hu", "id", "it", "ja", "ko", "lt", "lv", "ms",
    "nb", "nl", "no", "pl", "pt", "ro", "ru", "sk", "sl", "sr", "sv", "th",
    "tr", "uk", "vi", "zh",
]


def default_wyoming_endpoint(hass) -> str:
    """Derive tcp://<ha-host>:10300 for the Home Assistant faster-whisper add-on."""
    cfg = getattr(hass, "config", None)
    for attr in ("internal_url", "external_url"):
        raw = getattr(cfg, attr, None)
        if isinstance(raw, str) and raw.strip():
            host = urlsplit(raw.strip()).hostname
            if host:
                return f"tcp://{host}:10300"
    api_cfg = getattr(cfg, "api", None)
    local_ip = getattr(api_cfg, "local_ip", None)
    if isinstance(local_ip, str) and local_ip.strip():
        return f"tcp://{local_ip.strip()}:10300"
    return "tcp://127.0.0.1:10300"


class GatewaySmartSttEntity(GatewayEntity, SpeechToTextEntity):
    """Stream 16 kHz PCM from Voice PE to Linux Gateway for 4-stage smart endpointing & STT."""

    def __init__(self, entry):
        super().__init__(entry.runtime_data.settings, entry, "smart_stt", "Smart STT")
        self._entry = entry
        self._last_result_meta: dict[str, object] = {}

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
        voice_bridge = getattr(self._entry.runtime_data, "voice_sessions", None)
        if voice_bridge is not None and isinstance(getattr(voice_bridge, "sessions", None), dict):
            # Best-effort correlation with the currently listening satellite session.
            for sat_id, sess_info in voice_bridge.sessions.items():
                if sess_info:
                    satellite = sat_id
                    break

        total_timeout = max(5, max_listen + stt_timeout + 5)

        try:
            doc = await self.coordinator.api.stream_audio_stt(
                stream,
                language=language or None,
                sample_rate=sample_rate,
                satellite_entity=satellite,
                upstream_stt_endpoint=upstream_stt,
                timeout=total_timeout,
            )
        except GatewayError:
            return SpeechResult(None, SpeechResultState.ERROR)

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
