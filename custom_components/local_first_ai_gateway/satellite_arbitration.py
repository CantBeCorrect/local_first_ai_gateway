"""HA-local cross-satellite arbitration coordinator (pure Python, no HA import required).

Enforces at-most-once admission per duplicate utterance cluster within a configured
acoustic overlap group, strictly before native intent execution or LLM dispatch.
All timing uses an injectable monotonic clock; no raw audio or transcripts are
retained or transmitted across the gateway boundary.
"""
from __future__ import annotations

import array
import asyncio
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
import hashlib
import hmac
import math
import os
import re
import sys
import time
from typing import Any, Awaitable, Callable, Protocol


_DISALLOWED_AUDIO_METRIC_KINDS = frozenset({"rssi", "wifi_rssi", "signal_strength", "dbm"})
_STOPWORDS = frozenset({"a", "an", "the", "please"})
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_ORDERED_TOKEN_RE = re.compile(
    r"[+-]?\d+(?:[.,]\d+)?|°[cf]|°|[%€$£]|[+-]|[^\W\d_]+(?:['\u2019][^\W\d_]+)*",
    re.UNICODE,
)
_NEGATION_TOKENS = frozenset({
    "no", "not", "never", "without", "dont", "don't", "doesn't", "doesnt", "didn't", "didnt",
    "won't", "wont", "wouldn't", "wouldnt", "can't", "cant", "cannot", "isn't", "isnt",
    "aren't", "arent", "shouldn't", "shouldnt", "couldn't", "couldnt", "stop", "cancel",
    "nein", "nicht", "nichts", "nie", "niemals", "kein", "keine", "keinen", "keiner", "keines",
    "keinem", "ohne", "stopp", "abbrechen",
})
_PCM16_FRAME_MS = 20
_PCM16_MIN_FRAMES = 12
_PCM16_NOISE_FLOOR_RMS = 0.001  # -60 dBFS floor clamp prevents silence clicks from faking high SNR
_PCM16_METRIC_KIND = "stt_snr_composite"
_PCM16_SCALE_ID = "pcm16_16k_v1"


class CandidateState(str, Enum):
    LISTENING_CANDIDATE = "listening_candidate"
    COLLECTING = "collecting"
    PROVISIONAL_WINNER = "provisional_winner"
    PROVISIONAL_LOSER = "provisional_loser"
    ADMISSION_GRANTED = "admission_granted"
    PROCESSING = "processing"
    RESPONDING = "responding"
    RELEASED = "released"
    EXPIRED = "expired"
    SUPPRESSED_DUPLICATE = "suppressed_duplicate"
    ABORTED = "aborted"


class ArbitrationOutcome(str, Enum):
    ADMITTED = "admitted"
    ADMITTED_UNCERTAIN = "admitted_uncertain"
    SUPPRESSED_DUPLICATE = "suppressed_duplicate"
    CONFLICT_UNCERTAIN = "conflict_uncertain"
    REJECTED_STALE = "rejected_stale"
    REJECTED_FAIL_CLOSED = "rejected_fail_closed"
    REJECTED_RATE_LIMITED = "rejected_rate_limited"
    BYPASSED_EXCLUDED = "bypassed_excluded"
    BYPASSED_UNCONFIGURED = "bypassed_unconfigured"
    OBSERVED_DRY_RUN = "observed_dry_run"
    ABORTED_BEFORE_GRANT = "aborted_before_grant"


DEFAULT_EXCLUDED_TRIGGERS = frozenset({"announcement", "direct_text", "timer", "push_to_talk"})


def normalize_phrase(text: str | None) -> str:
    """Normalize text locally for ephemeral matching; never retained."""
    if not text:
        return ""
    tokens = _TOKEN_RE.findall(text.casefold())
    return " ".join(tokens)


def tokenize_ordered_command(text: str | None) -> list[str]:
    """Ordered command tokenizer preserving negation, contractions, signs, decimals, units, and repetitions."""
    if not text:
        return []
    raw_lower = text.casefold().replace("\u2019", "'")
    tokens: list[str] = []
    for match in _ORDERED_TOKEN_RE.finditer(raw_lower):
        tok = match.group(0)
        if tok in ("+", "-"):
            start, end = match.span()
            if start > 0 and end < len(raw_lower) and raw_lower[start - 1].isalpha() and raw_lower[end].isalpha():
                continue
        tokens.append(tok)
    return tokens


def make_ordered_transcript_signature(
    text: str | None,
    ephemeral_key: bytes,
) -> tuple[str | None, tuple[str, ...], tuple[bool, ...]]:
    """Create ephemeral keyed ordered HMAC digests + negation flags. Never retains raw text."""
    tokens = tokenize_ordered_command(text)
    if not tokens:
        return None, (), ()
    full = hmac.new(ephemeral_key, ("u:" + "\x1f".join(tokens)).encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    ordered = tuple(
        hmac.new(ephemeral_key, f"t:{tok}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        for tok in tokens
    )
    neg_flags = tuple(tok in _NEGATION_TOKENS for tok in tokens)
    return full, ordered, neg_flags


def compare_ordered_transcript_signatures(
    a_full: str | None,
    a_tokens: tuple[str, ...],
    a_neg: tuple[bool, ...],
    b_full: str | None,
    b_tokens: tuple[str, ...],
    b_neg: tuple[bool, ...],
) -> str:
    """Compare two ephemeral ordered signatures: 'unknown', 'exact', 'clipped_a_shorter', 'clipped_b_shorter', or 'conflict'."""
    if not a_tokens or not b_tokens:
        if a_full and b_full:
            return "exact" if a_full == b_full else "conflict"
        return "unknown"
    if a_full and b_full and a_full == b_full:
        return "exact"
    if a_tokens == b_tokens:
        return "exact"
    if len(a_tokens) == len(b_tokens):
        return "conflict"
    if len(a_tokens) < len(b_tokens):
        shorter, longer, longer_neg = a_tokens, b_tokens, b_neg
        kind = "clipped_a_shorter"
    else:
        shorter, longer, longer_neg = b_tokens, a_tokens, a_neg
        kind = "clipped_b_shorter"
    if len(shorter) < 2:
        return "conflict"
    offset = len(longer) - len(shorter)
    if any(longer_neg[:offset]):
        return "conflict"
    if longer[offset:] == shorter:
        return kind
    return "conflict"


def make_transient_transcript_digests(
    text: str | None,
    ephemeral_key: bytes,
) -> tuple[str | None, frozenset[str]]:
    """Create ephemeral keyed HMAC digests for local-only duplicate confirmation.

    Returns (full_phrase_digest, token_digests). Raw text is discarded immediately.
    """
    normalized = normalize_phrase(text)
    if not normalized:
        return None, frozenset()
    full_digest = hmac.new(ephemeral_key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    tokens = [tok for tok in normalized.split(" ") if tok not in _STOPWORDS] or normalized.split(" ")
    token_digests = frozenset(
        hmac.new(ephemeral_key, f"tok:{tok}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        for tok in tokens
    )
    return full_digest, token_digests


def opaque_satellite_key(scope_id: str, satellite_key: str) -> str:
    """Bounded opaque SHA-256 satellite key for gateway telemetry (§4.3)."""
    return hashlib.sha256(f"{scope_id}:{satellite_key}".encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AudioQualitySignal:
    """Calibrated acoustic quality score. Missing audio must be None, never 0."""

    score: float
    metric_kind: str
    calibrated: bool = True
    scale_id: str = "default"

    def is_valid(self) -> bool:
        return (
            self.calibrated
            and bool(self.metric_kind)
            and self.metric_kind.casefold() not in _DISALLOWED_AUDIO_METRIC_KINDS
            and bool(self.scale_id)
            and math.isfinite(self.score)
        )


def estimate_pcm16_audio_quality(
    pcm_bytes: bytes | bytearray | memoryview,
    sample_rate: int = 16000,
    *,
    snr_weight: float = 1.25,
    snr_cap_db: float = 36.0,
    level_weight: float = 0.35,
    noise_floor_dbfs: float = -60.0,
    reference_floor_dbfs: float | None = None,
) -> AudioQualitySignal | None:
    """Estimate EQ-neutral acoustic voice proximity & SNR from raw 16-bit signed LE mono PCM.

    Splits audio into 20 ms frames, rejects narrowband tonal wake-word chimes and steady
    low-frequency hum (using the Cauchy-Schwarz spectral-spread ratio hf2 / hf1^2), then
    combines broadband speech-to-floor dynamic range (90th minus 10th percentile RMS,
    invariant to both static mic EQ curves and gain/AGC) with level_weight-scaled broadband
    speech loudness above the noise floor. Avoiding high-pass tilt penalties ensures warm
    close-talk microphones (e.g. Echo Show / VACA) are never penalized against high-pass
    DSP far-field microphones (e.g. Voice PE XMOS). Returns None when < 240 ms of PCM.
    """
    if sample_rate <= 0:
        return None
    raw_len = len(pcm_bytes) & ~1
    if raw_len < 2:
        return None
    samples_per_frame = max(1, (sample_rate * _PCM16_FRAME_MS) // 1000)
    n_frames = (raw_len // 2) // samples_per_frame
    if n_frames < _PCM16_MIN_FRAMES:
        return None

    samples = array.array("h")
    samples.frombytes(memoryview(pcm_bytes)[:raw_len])
    if sys.byteorder != "little":
        samples.byteswap()

    clamped_floor_dbfs = max(-96.0, min(-10.0, float(noise_floor_dbfs)))
    noise_floor_rms = 10.0 ** (clamped_floor_dbfs / 20.0)
    clamped_snr_weight = max(0.5, min(2.0, float(snr_weight)))
    clamped_snr_cap_db = max(12.0, min(48.0, float(snr_cap_db)))
    clamped_weight = max(0.0, min(1.0, float(level_weight)))
    floor_score = (0.5 + clamped_weight) * clamped_floor_dbfs

    inv_scale = 1.0 / 32768.0
    bb_rms: list[float] = []
    for i in range(n_frames):
        start = i * samples_per_frame
        end = start + samples_per_frame
        seg = samples[start:end]
        sq = 0.0
        d1_sq = 0.0
        d2_sq = 0.0
        prev1 = 0
        prev2 = 0
        for j, s in enumerate(seg):
            sq += s * s
            if j >= 1:
                d1 = s - prev1
                d1_sq += d1 * d1
            if j >= 2:
                d2 = s - 2 * prev1 + prev2
                d2_sq += d2 * d2
            prev2 = prev1
            prev1 = s
        r = math.sqrt(sq / samples_per_frame) * inv_scale
        if sq > 0.0:
            hf1 = d1_sq / sq
            hf2 = d2_sq / sq
            # Reject loud narrowband pure tones (satellite wake chimes, tonal hum):
            # for a single sinusoid hf2 / hf1^2 == 1.0, whereas broadband human speech > 2.5.
            if r > 0.015 and hf1 < 0.25 and hf2 < 2.2 * (hf1 * hf1 + 1e-9):
                continue
        bb_rms.append(r)

    if len(bb_rms) < 4:
        return AudioQualitySignal(
            score=round(floor_score, 2),
            metric_kind=_PCM16_METRIC_KIND,
            calibrated=True,
            scale_id=_PCM16_SCALE_ID,
        )

    bb_rms.sort()
    bb10 = _percentile(bb_rms, 0.10)
    bb75 = _percentile(bb_rms, 0.75)
    bb90 = _percentile(bb_rms, 0.90)
    if bb10 is None or bb75 is None or bb90 is None:
        return None

    if bb90 <= noise_floor_rms:
        return AudioQualitySignal(
            score=round(floor_score, 2),
            metric_kind=_PCM16_METRIC_KIND,
            calibrated=True,
            scale_id=_PCM16_SCALE_ID,
        )

    bb10_db = 20.0 * math.log10(max(bb10, noise_floor_rms))
    bb75_db = 20.0 * math.log10(max(bb75, noise_floor_rms))
    bb90_db = 20.0 * math.log10(max(bb90, noise_floor_rms))
    effective_floor_db = bb10_db
    if reference_floor_dbfs is not None and math.isfinite(reference_floor_dbfs):
        clamped_ref = max(clamped_floor_dbfs, min(-10.0, float(reference_floor_dbfs)))
        effective_floor_db = min(bb10_db, clamped_ref)
    snr_db = min(clamped_snr_cap_db, max(0.0, bb90_db - effective_floor_db))
    level_above_floor = max(0.0, bb75_db - clamped_floor_dbfs)
    score = round(floor_score + clamped_snr_weight * snr_db + clamped_weight * level_above_floor, 2)
    return AudioQualitySignal(
        score=score,
        metric_kind=_PCM16_METRIC_KIND,
        calibrated=True,
        scale_id=_PCM16_SCALE_ID,
    )


def estimate_pcm16_quiet_floor_dbfs(
    pcm_bytes: bytes | bytearray | memoryview,
    sample_rate: int = 16000,
    *,
    noise_floor_dbfs: float = -60.0,
) -> float | None:
    """Return the 10th-percentile broadband frame RMS (dBFS) for tracking a satellite's ambient noise floor."""
    if sample_rate <= 0:
        return None
    raw_len = len(pcm_bytes) & ~1
    if raw_len < 2:
        return None
    samples_per_frame = max(1, (sample_rate * _PCM16_FRAME_MS) // 1000)
    n_frames = (raw_len // 2) // samples_per_frame
    if n_frames < 4:
        return None
    samples = array.array("h")
    samples.frombytes(memoryview(pcm_bytes)[: n_frames * samples_per_frame * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    clamped_floor_dbfs = max(-96.0, min(-10.0, float(noise_floor_dbfs)))
    noise_floor_rms = 10.0 ** (clamped_floor_dbfs / 20.0)
    inv_scale = 1.0 / 32768.0
    bb_rms: list[float] = []
    for i in range(n_frames):
        seg = samples[i * samples_per_frame : (i + 1) * samples_per_frame]
        sq = sum(s * s for s in seg)
        bb_rms.append(math.sqrt(sq / samples_per_frame) * inv_scale)
    bb_rms.sort()
    bb10 = _percentile(bb_rms, 0.10)
    if bb10 is None:
        return None
    return round(20.0 * math.log10(max(bb10, noise_floor_rms)), 2)


@dataclass(frozen=True)
class PresenceSignal:
    """Optional fresh presence context (e.g. area/floor from Bermuda or HA entity)."""

    area_id: str | None = None
    floor_id: str | None = None
    observed_monotonic: float = 0.0
    source: str = "ha_presence"
    is_resident: bool = True
    is_instant_occupancy: bool = False


@dataclass(frozen=True)
class SatelliteConfig:
    """Per-satellite local configuration (never hardcoded)."""

    satellite_key: str
    group_key: str
    entity_id: str | None = None
    device_id: str | None = None
    area_id: str | None = None
    floor_id: str | None = None
    priority: int = 0
    presence_entity_id: str | None = None
    audio_scale_id: str | None = None
    display_name: str | None = None
    enabled: bool = True


@dataclass(frozen=True)
class OverlapGroupConfig:
    """Acoustic overlap group configuration."""

    group_key: str
    satellites: tuple[str, ...] = ()
    enabled: bool = True
    collection_window_ms: int | None = None


@dataclass(frozen=True)
class ArbitrationConfig:
    """Coordinator configuration with conservative engineering defaults."""

    enabled: bool = False
    dry_run: bool = True
    operator_disabled: bool = False
    collection_window_ms: int = 200
    recent_grant_ttl_seconds: float = 2.5
    wake_overlap_window_seconds: float = 0.35
    listening_overlap_window_seconds: float = 2.0
    presence_stale_seconds: float = 120.0
    fail_closed_gate_ttl_seconds: float = 5.0
    startup_guard_seconds: float = 2.0
    audio_tie_epsilon: float = 0.0
    audio_metric_wait_ms: int = 0
    timing_mode: str = "mid_speech"
    endpoint_sibling_grace_ms: int = 500
    endpoint_wait_ms: int = 1200
    endpoint_prune_losers: bool = True
    allow_pre_grant_promotion: bool = True
    early_finalize_when_all_members_seen: bool = True
    max_active_candidates: int = 128
    max_recent_grants: int = 256
    max_history: int = 200
    rate_limit_window_seconds: float = 1.0
    rate_limit_max_events: int = 20
    excluded_triggers: frozenset[str] = DEFAULT_EXCLUDED_TRIGGERS
    groups: dict[str, OverlapGroupConfig] = field(default_factory=dict)
    satellites: dict[str, SatelliteConfig] = field(default_factory=dict)
    entry_scope_id: str = "local"

    def __post_init__(self) -> None:
        if not 0 <= self.collection_window_ms <= 500:
            raise ValueError("collection_window_ms must be between 0 and 500")
        if self.recent_grant_ttl_seconds < 0:
            raise ValueError("recent_grant_ttl_seconds must be >= 0")
        if self.wake_overlap_window_seconds < 0:
            raise ValueError("wake_overlap_window_seconds must be >= 0")
        if self.listening_overlap_window_seconds < 0:
            raise ValueError("listening_overlap_window_seconds must be >= 0")
        if self.presence_stale_seconds < 0:
            raise ValueError("presence_stale_seconds must be >= 0")
        if self.fail_closed_gate_ttl_seconds < 0:
            raise ValueError("fail_closed_gate_ttl_seconds must be >= 0")
        if self.audio_tie_epsilon < 0:
            raise ValueError("audio_tie_epsilon must be >= 0")
        if not 0 <= self.audio_metric_wait_ms <= 5000:
            raise ValueError("audio_metric_wait_ms must be between 0 and 5000")
        if self.timing_mode not in ("mid_speech", "first_to_endpoint"):
            raise ValueError("timing_mode must be 'mid_speech' or 'first_to_endpoint'")
        if not 0 <= self.endpoint_sibling_grace_ms <= 3000:
            raise ValueError("endpoint_sibling_grace_ms must be between 0 and 3000")
        if not 0 <= self.endpoint_wait_ms <= 5000:
            raise ValueError("endpoint_wait_ms must be between 0 and 5000")


@dataclass(frozen=True)
class ArbitrationCandidate:
    """Immutable run registration request; run_id is strictly separate from conversation_id."""

    run_id: str
    satellite_key: str
    monotonic_arrival: float
    sequence: int
    trigger_type: str = "wake_word"
    entity_id: str | None = None
    device_id: str | None = None
    group_key: str | None = None
    generation: int | None = None
    conversation_id: str | None = None
    session_id: str | None = None
    profile: str | None = None
    wake_word_phrase: str | None = None
    onset_monotonic: float | None = None
    audio_metric: AudioQualitySignal | None = None
    presence_signal: PresenceSignal | None = None
    transcript_digest: str | None = None
    transcript_token_digests: frozenset[str] = frozenset()
    shared_capture_id: str | None = None
    ordered_transcript_digests: tuple[str, ...] = ()
    transcript_negation_flags: tuple[bool, ...] = ()
    explicit_independent: bool = False
    already_responding: bool = False
    observation_quality: str = "measured"

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("run_id must be non-empty")
        if not self.satellite_key:
            raise ValueError("satellite_key must be non-empty")
        if self.conversation_id and self.run_id == self.conversation_id:
            raise ValueError("run_id must be distinct from conversation_id")


@dataclass(frozen=True)
class VoiceRunEvent:
    """Conceptual HA-local immutable event matching shared contract §4.3."""

    satelliteKey: str
    sessionId: str
    phase: str
    quality: str
    runId: str | None = None
    sequence: int | None = None
    monotonicTime: float | None = None
    observedUtc: str | None = None
    profile: str | None = None
    arbitrationOutcome: str | None = None
    groupKey: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "satelliteKey": self.satelliteKey,
            "sessionId": self.sessionId,
            "runId": self.runId,
            "sequence": self.sequence,
            "phase": self.phase,
            "monotonicTime": self.monotonicTime,
            "observedUtc": self.observedUtc,
            "quality": self.quality,
            "profile": self.profile,
            "arbitrationOutcome": self.arbitrationOutcome,
            "groupKey": self.groupKey,
            "reason": self.reason,
        }


class VoiceRunEventSink(Protocol):
    def __call__(self, event: VoiceRunEvent) -> Any: ...


@dataclass(frozen=True)
class ArbitrationDecision:
    """Result of admission evaluation for a single candidate run."""

    run_id: str
    satellite_key: str
    group_key: str | None
    outcome: ArbitrationOutcome
    admitted: bool
    active_enforced: bool
    winner_run_id: str | None = None
    winner_satellite_key: str | None = None
    winner_reason: str | None = None
    audio_comparable: bool = False
    audio_skip_reason: str | None = None
    uncertainty_reason: str | None = None
    added_latency_ms: float = 0.0
    reason: str = ""
    cluster_id: str | None = None
    audio_score: float | None = None
    shared_wake_confirmed: bool = False
    command_conflict: bool = False
    wake_id: str | None = None
    evidence_basis: str = ""


@dataclass
class _CandidateRecord:
    candidate: ArbitrationCandidate
    group_key: str
    session_id: str
    state: CandidateState
    registered_at: float
    cluster_id: str | None = None
    decision: ArbitrationDecision | None = None
    pending_processing_at: float | None = None
    mid_speech_losing_checks: int = 0
    last_mid_speech_check_at: float = 0.0


@dataclass
class _OverlapCluster:
    cluster_id: str
    group_key: str
    created_at: float
    deadline: float
    earliest_onset: float
    candidate_ids: list[str] = field(default_factory=list)
    finalized: bool = False
    granted_run_id: str | None = None
    winner_reason: str | None = None
    audio_comparable: bool = False
    audio_skip_reason: str | None = None
    uncertainty_reason: str | None = None
    aborted: bool = False


@dataclass
class _RecentGrant:
    cluster_id: str
    group_key: str
    winner_run_id: str
    winner_satellite_key: str
    granted_at: float
    expires_at: float
    onset_monotonic: float
    wake_word_norm: str
    transcript_digest: str | None
    transcript_token_digests: frozenset[str]
    shared_capture_id: str | None = None
    ordered_transcript_digests: tuple[str, ...] = ()
    transcript_negation_flags: tuple[bool, ...] = ()
    winner_processing_started_at: float | None = None
    winner_finished_at: float | None = None


@dataclass(frozen=True)
class _RankingResult:
    ordered_run_ids: tuple[str, ...]
    winner_reason: str
    audio_comparable: bool
    audio_skip_reason: str | None


def _percentile(sorted_values: list[float], pct: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    idx = (len(sorted_values) - 1) * pct
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return sorted_values[lo]
    frac = idx - lo
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac


def _token_overlap_ratio(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return (len(a & b) / union) if union else 0.0


class SatelliteArbitrationCoordinator:
    """HA-local atomic arbitration coordinator.

    Independent of gateway availability and never compares raw text in gateway.
    """

    def __init__(
        self,
        config: ArbitrationConfig,
        adapter: Any,
        *,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        event_sink: VoiceRunEventSink | None = None,
        utc_now_fn: Callable[[], str] | None = None,
    ) -> None:
        self._config = config
        self._adapter = adapter
        self._clock = clock or time.monotonic
        self._sleep_fn = sleep_fn or asyncio.sleep
        self._event_sink = event_sink
        self._utc_now_fn = utc_now_fn or (lambda: datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        self._lock = asyncio.Lock()
        self._ephemeral_key = os.urandom(32)

        self._generation = 1
        self._started_at = self._clock()
        self._closed = False
        self._cluster_seq = 0
        self._last_sequence_by_sat: dict[str, int] = {}
        self._rate_buckets: dict[str, deque[float]] = {}
        self._startup_responding_sats: set[str] = set()

        self._records: dict[str, _CandidateRecord] = {}
        self._clusters: dict[str, _OverlapCluster] = {}
        self._recent_grants: deque[_RecentGrant] = deque()
        self._gate_degraded_until: dict[str, float] = {}
        self._gate_error_reasons: dict[str, str] = {}
        self._live_audio_by_sat: dict[str, tuple[float, AudioQualitySignal]] = {}
        self._active_audio_floor_by_sat: dict[str, tuple[float, float]] = {}
        self._state_changed_event: asyncio.Event = asyncio.Event()

        # Bounded diagnostics / counters (metadata only)
        self._history: deque[dict[str, Any]] = deque(maxlen=max(1, config.max_history))
        self._latency_samples_ms: deque[float] = deque(maxlen=max(1, config.max_history))
        self._counters: dict[str, int] = {
            "candidate_count": 0,
            "admitted_count": 0,
            "duplicate_suppressions": 0,
            "uncertain_admitted_count": 0,
            "uncertain_rejected_count": 0,
            "fail_closed_rejections": 0,
            "excluded_bypass_count": 0,
            "unconfigured_bypass_count": 0,
            "stale_rejections": 0,
            "rate_limited_count": 0,
            "dry_run_observations": 0,
            "simulated_suppressions": 0,
            "pre_grant_promotions": 0,
            "pre_intent_preemptions": 0,
            "post_grant_failures": 0,
            "gate_errors": 0,
            "sink_errors": 0,
            "deferred_processing_marks": 0,
            "followup_separations": 0,
            "audio_metric_reports": 0,
            "endpoint_resolutions": 0,
            "endpoint_pruned_losers": 0,
            "mid_speech_pruned_losers": 0,
        }
        self._winner_reasons: dict[str, int] = {}
        self._last_audio_status_by_group: dict[str, dict[str, Any]] = {}
        self._pending_tasks: set[asyncio.Task[Any]] = set()
        self._mid_speech_prune_scheduled: bool = False

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def active_enforcement_enabled(self) -> bool:
        caps = getattr(self._adapter, "capabilities", None)
        adapter_supported = bool(getattr(caps, "supported_active_arbitration", False))
        return (
            self._config.enabled
            and not self._config.dry_run
            and not self._config.operator_disabled
            and adapter_supported
        )

    def make_transient_digests(self, text: str | None) -> tuple[str | None, frozenset[str]]:
        """Create local ephemeral HMAC digests for normalized transcript matching."""
        return make_transient_transcript_digests(text, self._ephemeral_key)

    def make_ordered_signature(self, text: str | None) -> tuple[str | None, tuple[str, ...], tuple[bool, ...]]:
        """Create local ephemeral ordered HMAC signature + negation flags (no raw text retained)."""
        return make_ordered_transcript_signature(text, self._ephemeral_key)

    def confirmed_wake_evidence_for(self, run_id: str) -> dict[str, Any] | None:
        """Return trustworthy shared-wake handoff evidence ONLY when backed by a trusted capture ID
        or an active HA decision with a unique cluster, overlapping captures, winner and matching commands.

        Time, room and volume alone are inconclusive and return None.
        """
        rec = self._records.get(run_id)
        if rec is None or rec.decision is None:
            return None
        dec = rec.decision
        if not dec.wake_id or not (dec.shared_wake_confirmed or dec.command_conflict):
            return None
        if not dec.active_enforced:
            return None
        if dec.command_conflict:
            role = "conflict"
        elif dec.admitted and dec.winner_run_id == run_id:
            role = "winner"
        elif not dec.admitted:
            role = "loser"
        else:
            return None
        return {
            "wake_id": dec.wake_id,
            "decision": role,
            "winner_run_id": dec.winner_run_id,
            "winner_satellite_key": dec.winner_satellite_key,
            "evidence_basis": dec.evidence_basis,
        }

    def register_startup_states(self, states_by_satellite: dict[str, str]) -> None:
        """Record satellites already responding at startup/reload so they are not treated as wakes."""
        self._startup_responding_sats = {
            sat for sat, state in states_by_satellite.items() if state == "responding"
        }

    def observe_satellite_idle(self, satellite_key: str) -> None:
        """Clear startup guard and transient audio metric once a satellite returns to idle."""
        self._startup_responding_sats.discard(satellite_key)
        self._live_audio_by_sat.pop(satellite_key, None)
        self._active_audio_floor_by_sat.pop(satellite_key, None)

    def mark_audio_stream_active(self, satellite_key: str, floor_score: float = -51.0) -> bool:
        """Record that a satellite is actively streaming Smart STT PCM audio (even while still silent)."""
        if self._closed or not satellite_key:
            return False
        now = self._clock()
        self._active_audio_floor_by_sat[satellite_key] = (now, float(floor_score))
        self._refresh_active_listening_locked(satellite_key, now)
        return True

    def report_audio_metric(
        self,
        satellite_key: str,
        signal: AudioQualitySignal,
        *,
        run_id: str | None = None,
    ) -> bool:
        """Attach a live calibrated acoustic quality reading for an active satellite stream.

        Safe to call from Smart STT while PCM chunks arrive; immediately wakes any
        overlap wait in try_admit or submit_and_wait once all competing satellites report.
        """
        if self._closed or not satellite_key or signal is None or not signal.is_valid():
            return False
        now = self._clock()
        self._live_audio_by_sat[satellite_key] = (now, signal)
        self._counters["audio_metric_reports"] += 1

        target_rec: _CandidateRecord | None = None
        if run_id is not None:
            rec = self._records.get(run_id)
            if rec is not None and rec.state in (CandidateState.COLLECTING, CandidateState.ADMISSION_GRANTED):
                target_rec = rec
        if target_rec is None:
            for rec in reversed(list(self._records.values())):
                if (
                    rec.candidate.satellite_key == satellite_key
                    and rec.state in (CandidateState.COLLECTING, CandidateState.ADMISSION_GRANTED)
                ):
                    target_rec = rec
                    break
        if target_rec is not None:
            target_rec.candidate = replace(target_rec.candidate, audio_metric=signal)

        self._refresh_active_listening_locked(satellite_key, now)
        self._notify_waiters()
        if (
            self._config.timing_mode == "first_to_endpoint"
            and self._config.endpoint_prune_losers
            and self.active_enforcement_enabled
        ):
            self._schedule_mid_speech_prune()
        return True

    def _schedule_mid_speech_prune(self) -> None:
        if self._closed or self._mid_speech_prune_scheduled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._mid_speech_prune_scheduled = True
        task = loop.create_task(self._run_mid_speech_prune())
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    def _has_speech_above_floor_locked(self, rec: _CandidateRecord, sig: AudioQualitySignal, now: float) -> bool:
        floor_entry = self._active_audio_floor_by_sat.get(rec.candidate.satellite_key)
        if floor_entry is not None and (now - floor_entry[0]) <= 30.0:
            return sig.score > (floor_entry[1] + 6.0)
        if sig.metric_kind == _PCM16_METRIC_KIND:
            return sig.score > -45.0
        return True

    async def _run_mid_speech_prune(self) -> None:
        """Periodically prune clear acoustic losers during speech in first_to_endpoint mode.

        Scales to N overlapping satellites (2, 3, 4+) so losing satellites abort their STT stream
        before hitting Whisper GPU, while sparing freshly-woken siblings and close ties.
        """
        events_to_emit: list[VoiceRunEvent] = []
        cancels_to_run: list[tuple[ArbitrationCandidate, str, str | None]] = []

        async with self._lock:
            self._mid_speech_prune_scheduled = False
            if (
                self._closed
                or self._config.operator_disabled
                or self._config.timing_mode != "first_to_endpoint"
                or not self._config.endpoint_prune_losers
                or not self.active_enforcement_enabled
            ):
                return
            now = self._clock()
            self._prune_expired_locked(now)
            stabilize_s = max(0.6, self._config.endpoint_sibling_grace_ms / 1000.0)

            by_group: dict[str, list[_CandidateRecord]] = {}
            for rec in self._records.values():
                if (
                    rec.group_key
                    and rec.state == CandidateState.ADMISSION_GRANTED
                    and rec.pending_processing_at is None
                    and (now - rec.registered_at) <= 30.0
                ):
                    by_group.setdefault(rec.group_key, []).append(rec)

            for group_key, group_recs in by_group.items():
                if len(group_recs) < 2:
                    continue
                for rec in group_recs:
                    self._attach_live_audio_locked(rec, now)

                scored = [
                    rec for rec in group_recs
                    if rec.candidate.audio_metric is not None and rec.candidate.audio_metric.is_valid()
                ]
                if len(scored) < 2:
                    continue

                leader = max(scored, key=lambda r: r.candidate.audio_metric.score)  # type: ignore[union-attr]
                leader_sig = leader.candidate.audio_metric
                assert leader_sig is not None
                leader.mid_speech_losing_checks = 0
                leader.last_mid_speech_check_at = now

                if (now - leader.registered_at) < stabilize_s:
                    continue
                if not self._has_speech_above_floor_locked(leader, leader_sig, now):
                    continue

                for other in scored:
                    if other is leader:
                        continue
                    if other.candidate.satellite_key == leader.candidate.satellite_key:
                        continue
                    other_sig = other.candidate.audio_metric
                    if (
                        other_sig is None
                        or (other_sig.metric_kind, other_sig.scale_id)
                        != (leader_sig.metric_kind, leader_sig.scale_id)
                    ):
                        continue
                    if (now - other.registered_at) < stabilize_s:
                        continue
                    if (leader_sig.score - other_sig.score) > self._config.audio_tie_epsilon:
                        if other.last_mid_speech_check_at == 0.0 or (now - other.last_mid_speech_check_at) >= 0.15:
                            other.mid_speech_losing_checks += 1
                            other.last_mid_speech_check_at = now
                        if other.mid_speech_losing_checks >= 2:
                            self._counters["duplicate_suppressions"] += 1
                            self._counters["mid_speech_pruned_losers"] += 1
                            other.state = CandidateState.SUPPRESSED_DUPLICATE
                            self._finalize_record_decision_locked(
                                other,
                                outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                                admitted=False,
                                winner_run_id=leader.candidate.run_id,
                                winner_satellite_key=leader.candidate.satellite_key,
                                winner_reason="calibrated_audio",
                                audio_comparable=True,
                                audio_skip_reason=None,
                                reason="suppressed_duplicate:mid_speech_pruned_loser:calibrated_audio",
                                now=now,
                                events_out=events_to_emit,
                                phase="suppressed",
                            )
                            cancels_to_run.append((other.candidate, group_key, leader.candidate.run_id))
                    else:
                        other.mid_speech_losing_checks = 0
                        other.last_mid_speech_check_at = now

            if cancels_to_run:
                self._notify_waiters()

        for cand, grp, win_id in cancels_to_run:
            if hasattr(self._adapter, "cancel_run"):
                try:
                    await self._adapter.cancel_run(cand, grp, winner_run_id=win_id)
                except Exception as exc:
                    async with self._lock:
                        self._record_gate_error_locked(grp, f"cancel_error:{type(exc).__name__}", self._clock())
        await self._emit_events(events_to_emit)

    def refresh_active_listening(self, satellite_key: str) -> bool:
        """Keep an active-listening grant alive while the satellite is verified still listening."""
        if self._closed or not satellite_key:
            return False
        return self._refresh_active_listening_locked(satellite_key, self._clock())

    def _refresh_active_listening_locked(self, satellite_key: str, now: float) -> bool:
        refreshed = False
        for grant in reversed(self._recent_grants):
            if grant.winner_satellite_key != satellite_key:
                continue
            if grant.winner_finished_at is not None or grant.winner_processing_started_at is not None:
                continue
            if (now - grant.granted_at) > 30.0:
                continue
            winner_rec = self._records.get(grant.winner_run_id)
            if (
                winner_rec is None
                or winner_rec.state != CandidateState.ADMISSION_GRANTED
                or winner_rec.pending_processing_at is not None
            ):
                continue
            grant.expires_at = max(grant.expires_at, now + self._config.recent_grant_ttl_seconds)
            refreshed = True
            break
        return refreshed

    def _notify_waiters(self) -> None:
        ev = self._state_changed_event
        self._state_changed_event = asyncio.Event()
        ev.set()

    async def _wait_for_change_or_timeout(self, ev: asyncio.Event, timeout: float) -> None:
        if timeout <= 0 or ev.is_set():
            return
        sleep_task = asyncio.create_task(self._sleep_fn(timeout))
        event_task = asyncio.create_task(ev.wait())
        try:
            done, pending = await asyncio.wait(
                {sleep_task, event_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                if not task.cancelled():
                    task.result()
        except BaseException:
            sleep_task.cancel()
            event_task.cancel()
            raise

    async def reconfigure(self, new_config: ArbitrationConfig) -> int:
        """Apply updated config for new sessions; existing grants cannot be replayed."""
        async with self._lock:
            self._config = new_config
            self._generation += 1
            self._started_at = self._clock()
            self._ephemeral_key = os.urandom(32)
            return self._generation

    async def unload(self) -> None:
        """Cancel pending tasks/timers and clear bounded transient state."""
        async with self._lock:
            self._closed = True
            self._generation += 1
            for task in list(self._pending_tasks):
                task.cancel()
            self._pending_tasks.clear()
            self._records.clear()
            self._clusters.clear()
            self._recent_grants.clear()
            self._gate_degraded_until.clear()
            self._gate_error_reasons.clear()
            self._rate_buckets.clear()
            self._live_audio_by_sat.clear()
            self._active_audio_floor_by_sat.clear()
            self._notify_waiters()

    async def submit_and_wait(self, candidate: ArbitrationCandidate) -> ArbitrationDecision:
        """Register a candidate, wait up to the bounded collection window if needed, and try_admit."""
        candidate = await self._wait_for_late_overlap_audio(candidate)
        initial = await self.register_candidate(candidate)
        if initial is not None:
            return initial
        return await self.try_admit(candidate.run_id, wait_for_window=True)

    async def _wait_for_late_overlap_audio(self, candidate: ArbitrationCandidate) -> ArbitrationCandidate:
        """Wait bounded time for live acoustic metrics when a late satellite overlaps a listening winner.

        Single-satellite turns and already-processing winners return immediately with zero delay.
        """
        if self._config.timing_mode == "first_to_endpoint" or self._config.audio_metric_wait_ms <= 0:
            return candidate
        async with self._lock:
            now = self._clock()
            self._prune_expired_locked(now)
            if (
                self._closed
                or (candidate.generation is not None and candidate.generation != self._generation)
                or candidate.explicit_independent
                or candidate.trigger_type in self._config.excluded_triggers
                or self._config.operator_disabled
                or (not self._config.enabled and not self._config.dry_run)
            ):
                return candidate
            group_key = self._resolve_group_key_locked(candidate)
            if group_key is None:
                return candidate
            grant = self._find_preemptable_grant_locked(candidate, group_key, now)
            if grant is None:
                return candidate
            wait_s = self._config.audio_metric_wait_ms / 1000.0
            deadline = now + wait_s
            if self._is_active_listening_grant_locked(grant, now):
                # Keep the active-listening grant alive across our own bounded speech wait so it
                # cannot expire mid-wait before register_candidate compares the two satellites.
                grant.expires_at = max(grant.expires_at, deadline + 0.25)
            elif grant.expires_at > now + 0.01:
                deadline = min(deadline, grant.expires_at - 0.01)

        while True:
            async with self._lock:
                if self._closed:
                    return candidate
                now = self._clock()
                winner_rec = self._records.get(grant.winner_run_id)
                if (
                    grant.winner_finished_at is not None
                    or grant.winner_processing_started_at is not None
                    or winner_rec is None
                    or winner_rec.state != CandidateState.ADMISSION_GRANTED
                    or winner_rec.pending_processing_at is not None
                ):
                    return candidate

                cand_onset = candidate.onset_monotonic if candidate.onset_monotonic is not None else candidate.monotonic_arrival
                if candidate.audio_metric is None:
                    live_cand = self._get_fresh_live_audio_locked(candidate.satellite_key, now, cand_onset)
                    if live_cand is not None:
                        candidate = replace(candidate, audio_metric=live_cand)

                w_cand = winner_rec.candidate
                w_onset = w_cand.onset_monotonic if w_cand.onset_monotonic is not None else w_cand.monotonic_arrival
                live_winner = self._get_fresh_live_audio_locked(w_cand.satellite_key, now, w_onset)
                if live_winner is not None and (w_cand.audio_metric is None or live_winner != w_cand.audio_metric):
                    winner_rec.candidate = replace(w_cand, audio_metric=live_winner)

                c_sig = candidate.audio_metric
                w_sig = winner_rec.candidate.audio_metric
                if c_sig is not None and not c_sig.is_valid():
                    return candidate
                if w_sig is not None and not w_sig.is_valid():
                    return candidate
                if c_sig is not None and w_sig is not None:
                    return candidate

                remaining = deadline - now
                if remaining <= 0:
                    return candidate
                ev = self._state_changed_event
            await self._wait_for_change_or_timeout(ev, remaining)

    async def register_candidate(self, candidate: ArbitrationCandidate) -> ArbitrationDecision | None:
        """Register a candidate run.

        Returns an immediate ArbitrationDecision if bypassed, rejected, or already resolved
        as a late duplicate; returns None when the candidate joined a collecting cluster
        and should call try_admit().
        """
        events_to_emit: list[VoiceRunEvent] = []
        decision: ArbitrationDecision | None = None
        suppress_notify: tuple[ArbitrationCandidate, ArbitrationDecision, str, float] | None = None

        async with self._lock:
            now = self._clock()
            self._prune_expired_locked(now)

            if self._closed:
                decision = self._record_immediate_decision_locked(
                    candidate,
                    group_key=candidate.group_key,
                    outcome=ArbitrationOutcome.REJECTED_STALE,
                    admitted=False,
                    reason="coordinator_unloaded",
                    events_out=events_to_emit,
                    now=now,
                )
            elif candidate.generation is not None and candidate.generation != self._generation:
                self._counters["stale_rejections"] += 1
                decision = self._record_immediate_decision_locked(
                    candidate,
                    group_key=candidate.group_key,
                    outcome=ArbitrationOutcome.REJECTED_STALE,
                    admitted=False,
                    reason="stale_generation",
                    events_out=events_to_emit,
                    now=now,
                )
            elif candidate.already_responding or (
                candidate.satellite_key in self._startup_responding_sats
                and (now - self._started_at) <= self._config.startup_guard_seconds
            ):
                # Startup / reload guard: do not reinterpret already-responding satellites as new wakes.
                self._counters["stale_rejections"] += 1
                decision = self._record_immediate_decision_locked(
                    candidate,
                    group_key=candidate.group_key,
                    outcome=ArbitrationOutcome.REJECTED_STALE,
                    admitted=False,
                    reason="startup_already_responding",
                    events_out=events_to_emit,
                    now=now,
                )
            elif candidate.run_id in self._records:
                existing = self._records[candidate.run_id]
                if existing.decision is not None:
                    decision = existing.decision
                else:
                    self._counters["stale_rejections"] += 1
                    decision = self._record_immediate_decision_locked(
                        candidate,
                        group_key=existing.group_key,
                        outcome=ArbitrationOutcome.REJECTED_STALE,
                        admitted=False,
                        reason="duplicate_run_id",
                        events_out=events_to_emit,
                        now=now,
                    )
            else:
                last_seq = self._last_sequence_by_sat.get(candidate.satellite_key)
                if last_seq is not None and candidate.sequence <= last_seq:
                    self._counters["stale_rejections"] += 1
                    decision = self._record_immediate_decision_locked(
                        candidate,
                        group_key=candidate.group_key,
                        outcome=ArbitrationOutcome.REJECTED_STALE,
                        admitted=False,
                        reason="stale_sequence",
                        events_out=events_to_emit,
                        now=now,
                    )
                else:
                    # Rate limit check per satellite.
                    bucket = self._rate_buckets.setdefault(candidate.satellite_key, deque())
                    while bucket and (now - bucket[0]) > self._config.rate_limit_window_seconds:
                        bucket.popleft()
                    if len(bucket) >= self._config.rate_limit_max_events:
                        self._counters["rate_limited_count"] += 1
                        decision = self._record_immediate_decision_locked(
                            candidate,
                            group_key=candidate.group_key,
                            outcome=ArbitrationOutcome.REJECTED_RATE_LIMITED,
                            admitted=False,
                            reason="rate_limited",
                            events_out=events_to_emit,
                            now=now,
                        )
                    else:
                        bucket.append(now)
                        self._last_sequence_by_sat[candidate.satellite_key] = candidate.sequence

                        # Exclusions: announcements, direct text, timers, push-to-talk, explicit independent.
                        if candidate.explicit_independent or candidate.trigger_type in self._config.excluded_triggers:
                            self._counters["excluded_bypass_count"] += 1
                            decision = self._record_immediate_decision_locked(
                                candidate,
                                group_key=candidate.group_key,
                                outcome=ArbitrationOutcome.BYPASSED_EXCLUDED,
                                admitted=True,
                                reason=(
                                    f"excluded_trigger:{candidate.trigger_type}"
                                    if not candidate.explicit_independent
                                    else "explicit_independent"
                                ),
                                events_out=events_to_emit,
                                now=now,
                            )
                        else:
                            # Resolve group & check configured status.
                            group_key = self._resolve_group_key_locked(candidate)
                            if (
                                self._config.operator_disabled
                                or (not self._config.enabled and not self._config.dry_run)
                                or group_key is None
                            ):
                                self._counters["unconfigured_bypass_count"] += 1
                                reason = (
                                    "operator_disabled"
                                    if self._config.operator_disabled
                                    else (
                                        "arbitration_disabled"
                                        if not self._config.enabled and not self._config.dry_run
                                        else "unconfigured_device"
                                    )
                                )
                                decision = self._record_immediate_decision_locked(
                                    candidate,
                                    group_key=group_key,
                                    outcome=ArbitrationOutcome.BYPASSED_UNCONFIGURED,
                                    admitted=True,
                                    reason=reason,
                                    events_out=events_to_emit,
                                    now=now,
                                )
                            else:
                                self._counters["candidate_count"] += 1
                                self._evict_oldest_candidates_if_needed_locked()

                                if candidate.audio_metric is None:
                                    cand_onset = (
                                        candidate.onset_monotonic
                                        if candidate.onset_monotonic is not None
                                        else candidate.monotonic_arrival
                                    )
                                    live_sig = self._get_fresh_live_audio_locked(
                                        candidate.satellite_key, now, cand_onset
                                    )
                                    if live_sig is not None:
                                        candidate = replace(candidate, audio_metric=live_sig)

                                late_match = None
                                if self._config.timing_mode == "first_to_endpoint":
                                    # In first_to_endpoint mode, all woken satellites in the group listen concurrently
                                    # until the first satellite finishes speaking (unless a winner is ALREADY processing).
                                    proc_grant = self._find_processing_grant_locked(candidate, group_key, now)
                                    if proc_grant is not None:
                                        if self.active_enforcement_enabled:
                                            self._counters["duplicate_suppressions"] += 1
                                            decision = self._record_immediate_decision_locked(
                                                candidate,
                                                group_key=group_key,
                                                outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                                                admitted=False,
                                                winner_run_id=proc_grant.winner_run_id,
                                                winner_satellite_key=proc_grant.winner_satellite_key,
                                                winner_reason="recent_grant_guard",
                                                reason="late_duplicate:winner_already_processing",
                                                events_out=events_to_emit,
                                                now=now,
                                                cluster_id=proc_grant.cluster_id,
                                            )
                                            suppress_notify = (candidate, decision, group_key, now)
                                        else:
                                            self._counters["dry_run_observations"] += 1
                                            self._counters["simulated_suppressions"] += 1
                                            decision = self._record_immediate_decision_locked(
                                                candidate,
                                                group_key=group_key,
                                                outcome=ArbitrationOutcome.OBSERVED_DRY_RUN,
                                                admitted=True,
                                                winner_run_id=proc_grant.winner_run_id,
                                                winner_satellite_key=proc_grant.winner_satellite_key,
                                                winner_reason="recent_grant_guard",
                                                reason="dry_run_would_suppress_late_duplicate:winner_already_processing",
                                                events_out=events_to_emit,
                                                now=now,
                                                cluster_id=proc_grant.cluster_id,
                                            )
                                    else:
                                        session_id = candidate.session_id or f"arb-{candidate.run_id}"
                                        record = _CandidateRecord(
                                            candidate=candidate,
                                            group_key=group_key,
                                            session_id=session_id,
                                            state=CandidateState.ADMISSION_GRANTED,
                                            registered_at=now,
                                            cluster_id=None,
                                        )
                                        self._records[candidate.run_id] = record
                                        self._counters["admitted_count"] += 1
                                        decision = ArbitrationDecision(
                                            run_id=candidate.run_id,
                                            satellite_key=candidate.satellite_key,
                                            group_key=group_key,
                                            outcome=ArbitrationOutcome.ADMITTED if self.active_enforcement_enabled else ArbitrationOutcome.OBSERVED_DRY_RUN,
                                            admitted=True,
                                            active_enforced=self.active_enforcement_enabled,
                                            winner_run_id=candidate.run_id,
                                            winner_satellite_key=candidate.satellite_key,
                                            winner_reason="listening_first_to_endpoint",
                                            reason="admitted:listening_first_to_endpoint",
                                        )
                                        record.decision = decision
                                        self._notify_waiters()
                                        events_to_emit.append(
                                            self._build_event(
                                                candidate=candidate,
                                                session_id=session_id,
                                                group_key=group_key,
                                                phase="listening",
                                                outcome=decision.outcome.value,
                                                reason="listening_first_to_endpoint",
                                                now=now,
                                            )
                                        )
                                else:
                                    late_match = self._match_recent_grant_locked(candidate, group_key, now)
                                if late_match is not None:
                                    grant, match_kind, uncertainty, match_audio_comp, match_audio_skip = late_match
                                    if match_kind == "duplicate":
                                        if self.active_enforcement_enabled:
                                            if self._is_gate_degraded_locked(group_key, now):
                                                self._counters["fail_closed_rejections"] += 1
                                                decision = self._record_immediate_decision_locked(
                                                    candidate,
                                                    group_key=group_key,
                                                    outcome=ArbitrationOutcome.REJECTED_FAIL_CLOSED,
                                                    admitted=False,
                                                    reason="protected_gate_degraded_late_duplicate",
                                                    events_out=events_to_emit,
                                                    now=now,
                                                    cluster_id=grant.cluster_id,
                                                )
                                            else:
                                                self._counters["duplicate_suppressions"] += 1
                                                decision = self._record_immediate_decision_locked(
                                                    candidate,
                                                    group_key=group_key,
                                                    outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                                                    admitted=False,
                                                    winner_run_id=grant.winner_run_id,
                                                    winner_satellite_key=grant.winner_satellite_key,
                                                    winner_reason="recent_grant_guard",
                                                    audio_comparable=match_audio_comp,
                                                    audio_skip_reason=match_audio_skip,
                                                    reason=f"late_duplicate:{uncertainty}",
                                                    events_out=events_to_emit,
                                                    now=now,
                                                    cluster_id=grant.cluster_id,
                                                )
                                                suppress_notify = (candidate, decision, group_key, now)
                                        else:
                                            self._counters["dry_run_observations"] += 1
                                            self._counters["simulated_suppressions"] += 1
                                            decision = self._record_immediate_decision_locked(
                                                candidate,
                                                group_key=group_key,
                                                outcome=ArbitrationOutcome.OBSERVED_DRY_RUN,
                                                admitted=True,
                                                winner_run_id=grant.winner_run_id,
                                                winner_satellite_key=grant.winner_satellite_key,
                                                winner_reason="recent_grant_guard",
                                                audio_comparable=match_audio_comp,
                                                audio_skip_reason=match_audio_skip,
                                                reason=f"dry_run_would_suppress_late_duplicate:{uncertainty}",
                                                events_out=events_to_emit,
                                                now=now,
                                                cluster_id=grant.cluster_id,
                                            )
                                    elif match_kind == "preempt_listening_winner":
                                        if self.active_enforcement_enabled:
                                            if self._is_gate_degraded_locked(group_key, now):
                                                self._counters["fail_closed_rejections"] += 1
                                                decision = self._record_immediate_decision_locked(
                                                    candidate,
                                                    group_key=group_key,
                                                    outcome=ArbitrationOutcome.REJECTED_FAIL_CLOSED,
                                                    admitted=False,
                                                    reason="protected_gate_degraded_preempt",
                                                    events_out=events_to_emit,
                                                    now=now,
                                                    cluster_id=grant.cluster_id,
                                                )
                                            else:
                                                prev_winner_rec = self._records.get(grant.winner_run_id)
                                                self._counters["admitted_count"] += 1
                                                self._counters["pre_intent_preemptions"] += 1
                                                self._winner_reasons[uncertainty] = self._winner_reasons.get(uncertainty, 0) + 1
                                                decision = self._record_immediate_decision_locked(
                                                    candidate,
                                                    group_key=group_key,
                                                    outcome=ArbitrationOutcome.ADMITTED,
                                                    admitted=True,
                                                    winner_run_id=candidate.run_id,
                                                    winner_satellite_key=candidate.satellite_key,
                                                    winner_reason=uncertainty,
                                                    audio_comparable=match_audio_comp,
                                                    audio_skip_reason=match_audio_skip,
                                                    reason=f"preempted_listening_winner:{uncertainty}",
                                                    events_out=events_to_emit,
                                                    now=now,
                                                    cluster_id=grant.cluster_id,
                                                )
                                                if prev_winner_rec is not None:
                                                    self._counters["duplicate_suppressions"] += 1
                                                    prev_winner_rec.state = CandidateState.SUPPRESSED_DUPLICATE
                                                    prev_loser_decision = self._finalize_record_decision_locked(
                                                        prev_winner_rec,
                                                        outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                                                        admitted=False,
                                                        winner_run_id=candidate.run_id,
                                                        winner_satellite_key=candidate.satellite_key,
                                                        winner_reason=uncertainty,
                                                        audio_comparable=match_audio_comp,
                                                        audio_skip_reason=match_audio_skip,
                                                        reason=f"preempted_while_listening:{uncertainty}",
                                                        now=now,
                                                        events_out=events_to_emit,
                                                        phase="suppressed",
                                                    )
                                                    suppress_notify = (prev_winner_rec.candidate, prev_loser_decision, group_key, now)
                                                cand_onset = candidate.onset_monotonic if candidate.onset_monotonic is not None else candidate.monotonic_arrival
                                                grant.winner_run_id = candidate.run_id
                                                grant.winner_satellite_key = candidate.satellite_key
                                                grant.granted_at = now
                                                grant.expires_at = now + self._config.recent_grant_ttl_seconds
                                                grant.onset_monotonic = cand_onset
                                                grant.wake_word_norm = normalize_phrase(candidate.wake_word_phrase)
                                                grant.transcript_digest = candidate.transcript_digest
                                                grant.transcript_token_digests = candidate.transcript_token_digests
                                                grant.winner_processing_started_at = None
                                                grant.winner_finished_at = None
                                        else:
                                            self._counters["dry_run_observations"] += 1
                                            self._counters["simulated_suppressions"] += 1
                                            decision = self._record_immediate_decision_locked(
                                                candidate,
                                                group_key=group_key,
                                                outcome=ArbitrationOutcome.OBSERVED_DRY_RUN,
                                                admitted=True,
                                                winner_run_id=candidate.run_id,
                                                winner_satellite_key=candidate.satellite_key,
                                                winner_reason=uncertainty,
                                                audio_comparable=match_audio_comp,
                                                audio_skip_reason=match_audio_skip,
                                                reason=f"dry_run_would_preempt_listening_winner:{uncertainty}",
                                                events_out=events_to_emit,
                                                now=now,
                                                cluster_id=grant.cluster_id,
                                            )
                                    elif match_kind == "uncertain_independent":
                                        self._counters["admitted_count"] += 1
                                        self._counters["uncertain_admitted_count"] += 1
                                        decision = self._record_immediate_decision_locked(
                                            candidate,
                                            group_key=group_key,
                                            outcome=ArbitrationOutcome.ADMITTED_UNCERTAIN,
                                            admitted=True,
                                            winner_run_id=candidate.run_id,
                                            winner_satellite_key=candidate.satellite_key,
                                            winner_reason="uncertain_independent_preserved",
                                            uncertainty_reason=uncertainty,
                                            reason=f"uncertain_independent:{uncertainty}",
                                            events_out=events_to_emit,
                                            now=now,
                                        )

                                if decision is None:
                                    session_id = candidate.session_id or f"arb-{candidate.run_id}"
                                    cluster = self._find_or_create_cluster_locked(candidate, group_key, now)
                                    record = _CandidateRecord(
                                        candidate=candidate,
                                        group_key=group_key,
                                        session_id=session_id,
                                        state=CandidateState.COLLECTING,
                                        registered_at=now,
                                        cluster_id=cluster.cluster_id,
                                    )
                                    self._records[candidate.run_id] = record
                                    cluster.candidate_ids.append(candidate.run_id)
                                    self._notify_waiters()
                                    events_to_emit.append(
                                        self._build_event(
                                            candidate=candidate,
                                            session_id=session_id,
                                            group_key=group_key,
                                            phase="listening",
                                            outcome=None,
                                            reason="candidate_registered",
                                            now=now,
                                        )
                                    )

        if suppress_notify is not None:
            await self._notify_adapter_suppressed(*suppress_notify)
        await self._emit_events(events_to_emit)
        return decision

    async def try_admit(self, run_id: str, *, wait_for_window: bool = False) -> ArbitrationDecision:
        """Atomically evaluate and grant admission at most once per duplicate cluster."""
        if wait_for_window:
            while True:
                async with self._lock:
                    if self._closed:
                        break
                    rec = self._records.get(run_id)
                    if rec is None or rec.decision is not None or rec.cluster_id is None:
                        break
                    cluster = self._clusters.get(rec.cluster_id)
                    if cluster is None or cluster.finalized or cluster.aborted:
                        break
                    now = self._clock()
                    ev = self._state_changed_event
                    all_seen = self._all_group_members_seen_locked(cluster)
                    remaining = 0.0 if all_seen else (cluster.deadline - now)
                    if remaining <= 0:
                        audio_remaining = self._cluster_audio_wait_remaining_locked(cluster, now)
                        if audio_remaining <= 0:
                            break
                        remaining = audio_remaining
                await self._wait_for_change_or_timeout(ev, remaining)

        events_to_emit: list[VoiceRunEvent] = []
        decision: ArbitrationDecision
        async with self._lock:
            now = self._clock()
            self._prune_expired_locked(now)
            rec = self._records.get(run_id)
            if rec is None:
                decision = ArbitrationDecision(
                    run_id=run_id,
                    satellite_key="unknown",
                    group_key=None,
                    outcome=ArbitrationOutcome.REJECTED_STALE,
                    admitted=False,
                    active_enforced=self.active_enforcement_enabled,
                    reason="unknown_or_expired_run",
                )
            elif rec.decision is not None:
                decision = rec.decision
            elif self._closed:
                decision = self._finalize_record_decision_locked(
                    rec,
                    outcome=ArbitrationOutcome.REJECTED_STALE,
                    admitted=False,
                    reason="coordinator_unloaded",
                    now=now,
                    events_out=events_to_emit,
                    phase="aborted",
                )
            else:
                cluster = self._clusters.get(rec.cluster_id or "")
                if cluster is None or cluster.aborted:
                    decision = self._finalize_record_decision_locked(
                        rec,
                        outcome=ArbitrationOutcome.ABORTED_BEFORE_GRANT,
                        admitted=False,
                        reason="cluster_aborted",
                        now=now,
                        events_out=events_to_emit,
                        phase="aborted",
                    )
                else:
                    if not cluster.finalized:
                        await self._finalize_cluster_locked(cluster, now, events_out=events_to_emit)
                    assert rec.decision is not None
                    decision = rec.decision
        await self._emit_events(events_to_emit)
        return decision

    async def resolve_endpoint_arbitration(
        self,
        satellite_key: str,
        *,
        run_id: str | None = None,
        transcript_text: str | None = None,
    ) -> ArbitrationDecision | None:
        """Pre-intent arbitration gate for 'first_to_endpoint' mode.

        Called when a satellite finishes STT (right before HA starts intent/LLM/TTS):
        - In 'mid_speech' mode: immediate no-op (returns None).
        - If a sibling just woke up within endpoint_sibling_grace_ms with no audio score yet,
          waits up to endpoint_wait_ms for that sibling to report live SNR (exiting early once
          it reports or if another sibling already beats this satellite).
        - If this satellite ranks #1: admits immediately (0 ms straggler wait) and cancels all
          other listening satellites in the group.
        - If a still-listening sibling beats this satellite: suppresses this satellite without
          touching the leader, and (when endpoint_prune_losers is True) immediately cancels
          other clear acoustic losers (margin > audio_tie_epsilon) that already have valid audio.
        """
        if self._config.timing_mode != "first_to_endpoint":
            return None

        events_to_emit: list[VoiceRunEvent] = []
        cancels_to_run: list[tuple[ArbitrationCandidate, str, str | None]] = []
        admit_candidate: tuple[ArbitrationCandidate, str] | None = None
        decision: ArbitrationDecision | None = None

        async with self._lock:
            now = self._clock()
            self._prune_expired_locked(now)
            if (
                self._closed
                or self._config.operator_disabled
                or (not self._config.enabled and not self._config.dry_run)
            ):
                return None

            rec = self._find_active_record_for_endpoint_locked(satellite_key, run_id)
            if rec is None:
                return None
            if rec.state == CandidateState.SUPPRESSED_DUPLICATE and rec.decision is not None:
                return rec.decision
            if rec.state in (CandidateState.PROCESSING, CandidateState.RESPONDING):
                return rec.decision

            group_key = rec.group_key
            if group_key is None:
                return rec.decision

            # Refresh this satellite's live audio metric and attach ephemeral ordered transcript signature.
            self._attach_live_audio_locked(rec, now)
            if transcript_text is not None and transcript_text.strip():
                t_full, t_ordered, t_neg = self.make_ordered_signature(transcript_text)
                t_legacy_full, t_legacy_toks = self.make_transient_digests(transcript_text)
                rec.candidate = replace(
                    rec.candidate,
                    transcript_digest=t_full or t_legacy_full,
                    transcript_token_digests=t_legacy_toks,
                    ordered_transcript_digests=t_ordered,
                    transcript_negation_flags=t_neg,
                )

            # If a sibling already won & started processing, check ordered command & shared-wake evidence.
            proc_grant = self._find_processing_grant_locked(rec.candidate, group_key, now)
            if proc_grant is not None:
                same_capture = bool(
                    rec.candidate.shared_capture_id
                    and proc_grant.shared_capture_id
                    and rec.candidate.shared_capture_id == proc_grant.shared_capture_id
                )
                cmd_cmp = compare_ordered_transcript_signatures(
                    proc_grant.transcript_digest,
                    proc_grant.ordered_transcript_digests,
                    proc_grant.transcript_negation_flags,
                    rec.candidate.transcript_digest,
                    rec.candidate.ordered_transcript_digests,
                    rec.candidate.transcript_negation_flags,
                )
                # If both final commands exist and conflict:
                if cmd_cmp == "conflict":
                    if same_capture:
                        # One confirmed wake, conflicting commands after dispatch started:
                        # retain winner's outcome, block second action, report uncertainty.
                        wake_id = rec.candidate.shared_capture_id or proc_grant.cluster_id
                        rec.state = CandidateState.SUPPRESSED_DUPLICATE
                        decision = self._finalize_record_decision_locked(
                            rec,
                            outcome=ArbitrationOutcome.CONFLICT_UNCERTAIN if self.active_enforcement_enabled else ArbitrationOutcome.OBSERVED_DRY_RUN,
                            admitted=not self.active_enforcement_enabled,
                            winner_run_id=proc_grant.winner_run_id,
                            winner_satellite_key=proc_grant.winner_satellite_key,
                            winner_reason="conflicting_command_after_dispatch",
                            reason="conflicting_command_after_dispatch",
                            now=now,
                            events_out=events_to_emit,
                            phase="suppressed" if self.active_enforcement_enabled else "observed",
                            shared_wake_confirmed=True,
                            command_conflict=True,
                            wake_id=wake_id,
                            evidence_basis="shared_capture_id_conflict",
                        )
                        self._notify_waiters()
                    else:
                        # No shared capture ID and distinct/conflicting final command (e.g. a correction
                        # like "turn off" after "turn on"): admit independently instead of dropping!
                        self._counters["admitted_count"] += 1
                        self._counters["uncertain_admitted_count"] += 1
                        rec.state = CandidateState.PROCESSING
                        decision = self._finalize_record_decision_locked(
                            rec,
                            outcome=ArbitrationOutcome.ADMITTED_UNCERTAIN,
                            admitted=True,
                            winner_run_id=rec.candidate.run_id,
                            winner_satellite_key=rec.candidate.satellite_key,
                            winner_reason="distinct_final_command",
                            uncertainty_reason="distinct_command_without_shared_capture",
                            reason="admitted_uncertain:distinct_final_command",
                            now=now,
                            events_out=events_to_emit,
                            phase="processing",
                            shared_wake_confirmed=False,
                            command_conflict=False,
                            wake_id=None,
                            evidence_basis="inconclusive_distinct_command",
                        )
                        self._notify_waiters()
                else:
                    confirmed_wake = bool(same_capture or cmd_cmp in ("exact", "clipped_a_shorter", "clipped_b_shorter"))
                    wake_id = (rec.candidate.shared_capture_id or proc_grant.cluster_id) if confirmed_wake else None
                    ev_basis = (
                        "shared_capture_id"
                        if same_capture
                        else ("confirmed_cluster_matching_command" if confirmed_wake else "inconclusive_no_command_match")
                    )
                    if self.active_enforcement_enabled:
                        self._counters["duplicate_suppressions"] += 1
                        rec.state = CandidateState.SUPPRESSED_DUPLICATE
                        decision = self._finalize_record_decision_locked(
                            rec,
                            outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                            admitted=False,
                            winner_run_id=proc_grant.winner_run_id,
                            winner_satellite_key=proc_grant.winner_satellite_key,
                            winner_reason="recent_grant_guard",
                            reason="late_duplicate:winner_already_processing",
                            now=now,
                            events_out=events_to_emit,
                            phase="suppressed",
                            shared_wake_confirmed=confirmed_wake,
                            wake_id=wake_id,
                            evidence_basis=ev_basis,
                        )
                        cancels_to_run.append((rec.candidate, group_key, proc_grant.winner_run_id))
                    else:
                        self._counters["dry_run_observations"] += 1
                        self._counters["simulated_suppressions"] += 1
                        decision = self._finalize_record_decision_locked(
                            rec,
                            outcome=ArbitrationOutcome.OBSERVED_DRY_RUN,
                            admitted=True,
                            winner_run_id=proc_grant.winner_run_id,
                            winner_satellite_key=proc_grant.winner_satellite_key,
                            winner_reason="recent_grant_guard",
                            reason="dry_run_would_suppress_late_duplicate:winner_already_processing",
                            now=now,
                            events_out=events_to_emit,
                            phase="observed",
                            shared_wake_confirmed=False,
                            wake_id=None,
                            evidence_basis="dry_run",
                        )
                    self._notify_waiters()

            # Empty/whitespace transcript must never cancel or beat a sibling that is still listening.
            if decision is None and transcript_text is not None and not transcript_text.strip():
                siblings_now = self._active_endpoint_siblings_locked(rec, group_key, now)
                if siblings_now:
                    rec.state = CandidateState.RELEASED
                    decision = ArbitrationDecision(
                        run_id=rec.candidate.run_id,
                        satellite_key=rec.candidate.satellite_key,
                        group_key=group_key,
                        outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE if self.active_enforcement_enabled else ArbitrationOutcome.OBSERVED_DRY_RUN,
                        admitted=not self.active_enforcement_enabled,
                        active_enforced=self.active_enforcement_enabled,
                        winner_reason="endpoint_empty_transcript",
                        reason="suppressed_duplicate:endpoint_empty_transcript",
                    )
                    rec.decision = decision
                    self._notify_waiters()

            # Decide whether to wait for freshly-woken siblings (< endpoint_sibling_grace_ms) missing audio.
            wait_started = now
            wait_deadline = now + (self._config.endpoint_wait_ms / 1000.0)
            grace_s = self._config.endpoint_sibling_grace_ms / 1000.0

        if decision is None and self._config.endpoint_wait_ms > 0 and grace_s > 0:
            while True:
                async with self._lock:
                    if self._closed:
                        return None
                    now = self._clock()
                    rec_live = self._records.get(rec.candidate.run_id)
                    if rec_live is None or rec_live.state == CandidateState.SUPPRESSED_DUPLICATE:
                        return rec_live.decision if rec_live is not None else None
                    if self._find_processing_grant_locked(rec_live.candidate, group_key, now) is not None:
                        break
                    self._attach_live_audio_locked(rec_live, now)
                    siblings = self._active_endpoint_siblings_locked(rec_live, group_key, now)
                    for sib in siblings:
                        self._attach_live_audio_locked(sib, now)
                    # If another sibling ALREADY clearly beats us on valid audio, no need to wait!
                    my_sig = rec_live.candidate.audio_metric
                    if my_sig is not None and my_sig.is_valid():
                        already_beaten = False
                        for sib in siblings:
                            s_sig = sib.candidate.audio_metric
                            if (
                                s_sig is not None
                                and s_sig.is_valid()
                                and (s_sig.metric_kind, s_sig.scale_id) == (my_sig.metric_kind, my_sig.scale_id)
                                and (s_sig.score - my_sig.score) > self._config.audio_tie_epsilon
                            ):
                                already_beaten = True
                                break
                        if already_beaten:
                            break
                    # Check if any freshly-woken sibling (woke within grace_s of wait_started) still lacks audio.
                    fresh_missing = False
                    for sib in siblings:
                        if sib.candidate.audio_metric is not None:
                            continue
                        sib_onset = (
                            sib.candidate.onset_monotonic
                            if sib.candidate.onset_monotonic is not None
                            else sib.candidate.monotonic_arrival
                        )
                        if (wait_started - sib_onset) <= grace_s:
                            fresh_missing = True
                            break
                    if not fresh_missing:
                        break
                    remaining = wait_deadline - now
                    if remaining <= 0:
                        break
                    ev = self._state_changed_event
                await self._wait_for_change_or_timeout(ev, remaining)

        if decision is None:
            async with self._lock:
                now = self._clock()
                self._prune_expired_locked(now)
                if self._closed:
                    return None
                rec = self._records.get(rec.candidate.run_id)
                if rec is None:
                    return None
                if rec.state == CandidateState.SUPPRESSED_DUPLICATE and rec.decision is not None:
                    return rec.decision
                if rec.state in (CandidateState.PROCESSING, CandidateState.RESPONDING):
                    return rec.decision

                self._counters["endpoint_resolutions"] += 1
                self._attach_live_audio_locked(rec, now)

                proc_grant = self._find_processing_grant_locked(rec.candidate, group_key, now)
                if proc_grant is not None:
                    if self.active_enforcement_enabled:
                        self._counters["duplicate_suppressions"] += 1
                        rec.state = CandidateState.SUPPRESSED_DUPLICATE
                        decision = self._finalize_record_decision_locked(
                            rec,
                            outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                            admitted=False,
                            winner_run_id=proc_grant.winner_run_id,
                            winner_satellite_key=proc_grant.winner_satellite_key,
                            winner_reason="recent_grant_guard",
                            reason="late_duplicate:winner_already_processing",
                            now=now,
                            events_out=events_to_emit,
                            phase="suppressed",
                        )
                        cancels_to_run.append((rec.candidate, group_key, proc_grant.winner_run_id))
                    else:
                        self._counters["dry_run_observations"] += 1
                        self._counters["simulated_suppressions"] += 1
                        decision = self._finalize_record_decision_locked(
                            rec,
                            outcome=ArbitrationOutcome.OBSERVED_DRY_RUN,
                            admitted=True,
                            winner_run_id=proc_grant.winner_run_id,
                            winner_satellite_key=proc_grant.winner_satellite_key,
                            winner_reason="recent_grant_guard",
                            reason="dry_run_would_suppress_late_duplicate:winner_already_processing",
                            now=now,
                            events_out=events_to_emit,
                            phase="observed",
                        )
                    self._notify_waiters()
                else:
                    siblings = self._active_endpoint_siblings_locked(rec, group_key, now)
                    for sib in siblings:
                        self._attach_live_audio_locked(sib, now)

                    # Do not let a brand-new sibling with no audio score yet (spared from pruning)
                    # poison audio comparability among satellites that already have valid audio scores.
                    rec_has_audio = rec.candidate.audio_metric is not None and rec.candidate.audio_metric.is_valid()
                    audio_ready_siblings = [
                        sib
                        for sib in siblings
                        if (sib.candidate.audio_metric is not None and sib.candidate.audio_metric.is_valid())
                        or (
                            sib.candidate.satellite_key in self._active_audio_floor_by_sat
                            and (now - self._active_audio_floor_by_sat[sib.candidate.satellite_key][0]) <= 30.0
                        )
                    ]
                    if rec_has_audio and audio_ready_siblings:
                        cohort = [rec, *audio_ready_siblings]
                    else:
                        cohort = [rec, *siblings]
                    ranking = self._rank_candidates_locked(cohort, now)
                    # If rec won among audio-ready siblings AND there are still non-audio siblings
                    # (e.g. non-Smart-STT devices), verify against the full cohort before declaring win.
                    if (
                        self._records[ranking.ordered_run_ids[0]] is rec
                        and len(cohort) < (1 + len(siblings))
                    ):
                        full_ranking = self._rank_candidates_locked([rec, *siblings], now)
                        if not ranking.audio_comparable:
                            ranking = full_ranking
                    self._last_audio_status_by_group[group_key] = {
                        "audio_comparable": ranking.audio_comparable,
                        "audio_skip_reason": ranking.audio_skip_reason,
                        "observed_monotonic": now,
                    }
                    leader_rec = self._records[ranking.ordered_run_ids[0]]

                    if leader_rec is rec:
                        # This finishing satellite IS #1 -> admit immediately (0 ms straggler wait) and cancel all losers!
                        self._winner_reasons[ranking.winner_reason] = self._winner_reasons.get(ranking.winner_reason, 0) + 1
                        if self.active_enforcement_enabled:
                            rec.state = CandidateState.PROCESSING
                            decision = self._finalize_record_decision_locked(
                                rec,
                                outcome=ArbitrationOutcome.ADMITTED,
                                admitted=True,
                                winner_run_id=rec.candidate.run_id,
                                winner_satellite_key=rec.candidate.satellite_key,
                                winner_reason=ranking.winner_reason,
                                audio_comparable=ranking.audio_comparable,
                                audio_skip_reason=ranking.audio_skip_reason,
                                reason=f"admitted:endpoint_winner:{ranking.winner_reason}",
                                now=now,
                                events_out=events_to_emit,
                                phase="processing",
                            )
                            admit_candidate = (rec.candidate, group_key)
                            w_onset = (
                                rec.candidate.onset_monotonic
                                if rec.candidate.onset_monotonic is not None
                                else rec.candidate.monotonic_arrival
                            )
                            self._recent_grants.append(
                                _RecentGrant(
                                    cluster_id=f"ep-{rec.candidate.run_id}",
                                    group_key=group_key,
                                    winner_run_id=rec.candidate.run_id,
                                    winner_satellite_key=rec.candidate.satellite_key,
                                    granted_at=now,
                                    expires_at=now + self._config.recent_grant_ttl_seconds,
                                    onset_monotonic=w_onset,
                                    wake_word_norm=normalize_phrase(rec.candidate.wake_word_phrase),
                                    transcript_digest=rec.candidate.transcript_digest,
                                    transcript_token_digests=rec.candidate.transcript_token_digests,
                                    shared_capture_id=rec.candidate.shared_capture_id,
                                    ordered_transcript_digests=rec.candidate.ordered_transcript_digests,
                                    transcript_negation_flags=rec.candidate.transcript_negation_flags,
                                    winner_processing_started_at=now,
                                )
                            )
                            while len(self._recent_grants) > max(1, self._config.max_recent_grants):
                                self._recent_grants.popleft()

                            for sib in siblings:
                                self._counters["duplicate_suppressions"] += 1
                                sib.state = CandidateState.SUPPRESSED_DUPLICATE
                                self._finalize_record_decision_locked(
                                    sib,
                                    outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                                    admitted=False,
                                    winner_run_id=rec.candidate.run_id,
                                    winner_satellite_key=rec.candidate.satellite_key,
                                    winner_reason=ranking.winner_reason,
                                    audio_comparable=ranking.audio_comparable,
                                    audio_skip_reason=ranking.audio_skip_reason,
                                    reason=f"suppressed_duplicate:endpoint_lost:{ranking.winner_reason}",
                                    now=now,
                                    events_out=events_to_emit,
                                    phase="suppressed",
                                )
                                cancels_to_run.append((sib.candidate, group_key, rec.candidate.run_id))
                        else:
                            self._counters["dry_run_observations"] += 1
                            decision = self._finalize_record_decision_locked(
                                rec,
                                outcome=ArbitrationOutcome.OBSERVED_DRY_RUN,
                                admitted=True,
                                winner_run_id=rec.candidate.run_id,
                                winner_satellite_key=rec.candidate.satellite_key,
                                winner_reason=ranking.winner_reason,
                                audio_comparable=ranking.audio_comparable,
                                audio_skip_reason=ranking.audio_skip_reason,
                                reason=f"dry_run_would_win:endpoint:{ranking.winner_reason}",
                                now=now,
                                events_out=events_to_emit,
                                phase="observed",
                            )
                            for _sib in siblings:
                                self._counters["simulated_suppressions"] += 1
                    else:
                        # A still-listening satellite (leader_rec) beats this finishing satellite!
                        # Suppress this finishing satellite without touching leader_rec, and prune clear acoustic losers.
                        if self.active_enforcement_enabled:
                            self._counters["duplicate_suppressions"] += 1
                            rec.state = CandidateState.SUPPRESSED_DUPLICATE
                            decision = self._finalize_record_decision_locked(
                                rec,
                                outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                                admitted=False,
                                winner_run_id=leader_rec.candidate.run_id,
                                winner_satellite_key=leader_rec.candidate.satellite_key,
                                winner_reason=ranking.winner_reason,
                                audio_comparable=ranking.audio_comparable,
                                audio_skip_reason=ranking.audio_skip_reason,
                                reason=f"suppressed_duplicate:endpoint_lost_to_listening_leader:{ranking.winner_reason}",
                                now=now,
                                events_out=events_to_emit,
                                phase="suppressed",
                            )
                            cancels_to_run.append((rec.candidate, group_key, leader_rec.candidate.run_id))

                            if self._config.endpoint_prune_losers:
                                leader_sig = leader_rec.candidate.audio_metric
                                if leader_sig is not None and leader_sig.is_valid():
                                    for other in siblings:
                                        if other is leader_rec or other is rec:
                                            continue
                                        other_sig = other.candidate.audio_metric
                                        # Spare siblings with no audio score yet (e.g. just woke up).
                                        if (
                                            other_sig is None
                                            or not other_sig.is_valid()
                                            or (other_sig.metric_kind, other_sig.scale_id)
                                            != (leader_sig.metric_kind, leader_sig.scale_id)
                                        ):
                                            continue
                                        if (leader_sig.score - other_sig.score) > self._config.audio_tie_epsilon:
                                            self._counters["duplicate_suppressions"] += 1
                                            self._counters["endpoint_pruned_losers"] += 1
                                            other.state = CandidateState.SUPPRESSED_DUPLICATE
                                            self._finalize_record_decision_locked(
                                                other,
                                                outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                                                admitted=False,
                                                winner_run_id=leader_rec.candidate.run_id,
                                                winner_satellite_key=leader_rec.candidate.satellite_key,
                                                winner_reason="calibrated_audio",
                                                audio_comparable=True,
                                                audio_skip_reason=None,
                                                reason="suppressed_duplicate:pruned_clear_loser_against_leader:calibrated_audio",
                                                now=now,
                                                events_out=events_to_emit,
                                                phase="suppressed",
                                            )
                                            cancels_to_run.append((other.candidate, group_key, leader_rec.candidate.run_id))
                        else:
                            self._counters["dry_run_observations"] += 1
                            self._counters["simulated_suppressions"] += 1
                            decision = self._finalize_record_decision_locked(
                                rec,
                                outcome=ArbitrationOutcome.OBSERVED_DRY_RUN,
                                admitted=True,
                                winner_run_id=leader_rec.candidate.run_id,
                                winner_satellite_key=leader_rec.candidate.satellite_key,
                                winner_reason=ranking.winner_reason,
                                audio_comparable=ranking.audio_comparable,
                                audio_skip_reason=ranking.audio_skip_reason,
                                reason=f"dry_run_would_suppress:endpoint_lost_to_listening_leader:{ranking.winner_reason}",
                                now=now,
                                events_out=events_to_emit,
                                phase="observed",
                            )
                    self._notify_waiters()

        if admit_candidate is not None and hasattr(self._adapter, "admit_run"):
            try:
                await self._adapter.admit_run(*admit_candidate)
            except Exception as exc:
                async with self._lock:
                    self._record_gate_error_locked(admit_candidate[1], f"admit_error:{type(exc).__name__}", self._clock())
        for cand, grp, win_id in cancels_to_run:
            if hasattr(self._adapter, "cancel_run"):
                try:
                    await self._adapter.cancel_run(cand, grp, winner_run_id=win_id)
                except Exception as exc:
                    async with self._lock:
                        self._record_gate_error_locked(grp, f"cancel_error:{type(exc).__name__}", self._clock())
        await self._emit_events(events_to_emit)
        return decision

    def _attach_live_audio_locked(self, rec: _CandidateRecord, now: float) -> None:
        c = rec.candidate
        onset = c.onset_monotonic if c.onset_monotonic is not None else c.monotonic_arrival
        live = self._get_fresh_live_audio_locked(c.satellite_key, now, onset)
        if live is not None and (c.audio_metric is None or live != c.audio_metric):
            rec.candidate = replace(c, audio_metric=live)

    def _find_active_record_for_endpoint_locked(
        self,
        satellite_key: str,
        run_id: str | None,
    ) -> _CandidateRecord | None:
        if run_id is not None:
            return self._records.get(run_id)
        for rec in reversed(list(self._records.values())):
            if rec.candidate.satellite_key == satellite_key and rec.state in (
                CandidateState.ADMISSION_GRANTED,
                CandidateState.COLLECTING,
                CandidateState.SUPPRESSED_DUPLICATE,
            ):
                return rec
        return None

    def _presence_rank_for(
        self,
        satellite_key: str,
        ps: PresenceSignal | None,
        now: float,
    ) -> int:
        sat_cfg = self._config.satellites.get(satellite_key)
        if ps is None or sat_cfg is None:
            return 0
        age = now - ps.observed_monotonic
        if age < 0 or age > self._config.presence_stale_seconds:
            return 0
        if ps.area_id and sat_cfg.area_id and ps.area_id == sat_cfg.area_id:
            return 3 if ps.is_instant_occupancy else 2
        if ps.floor_id and sat_cfg.floor_id and ps.floor_id == sat_cfg.floor_id:
            return 1
        return 0

    def _is_delayed_present_wake_after_non_present_grant_locked(
        self,
        candidate: ArbitrationCandidate,
        grant: _RecentGrant,
        now: float,
    ) -> bool:
        if candidate.trigger_type != "wake_word" or candidate.presence_signal is None:
            return False
        cand_onset = candidate.onset_monotonic if candidate.onset_monotonic is not None else candidate.monotonic_arrival
        if abs(cand_onset - grant.onset_monotonic) <= self._config.wake_overlap_window_seconds:
            return False
        return (
            self._presence_rank_for(candidate.satellite_key, candidate.presence_signal, now) >= 2
            and self._presence_rank_for(grant.winner_satellite_key, candidate.presence_signal, now) < 2
        )

    def _find_processing_grant_locked(
        self,
        candidate: ArbitrationCandidate,
        group_key: str,
        now: float,
    ) -> _RecentGrant | None:
        for grant in reversed(self._recent_grants):
            if grant.group_key != group_key:
                continue
            if grant.winner_satellite_key == candidate.satellite_key:
                continue
            if grant.winner_processing_started_at is None:
                continue
            if self._is_delayed_present_wake_after_non_present_grant_locked(candidate, grant, now):
                continue
            if grant.winner_finished_at is None and (now - grant.granted_at) <= 30.0:
                return grant
            if now <= grant.expires_at:
                return grant
        return None

    def _active_endpoint_siblings_locked(
        self,
        rec: _CandidateRecord,
        group_key: str,
        now: float,
    ) -> list[_CandidateRecord]:
        siblings: list[_CandidateRecord] = []
        for other in self._records.values():
            if other is rec or other.group_key != group_key:
                continue
            if other.candidate.satellite_key == rec.candidate.satellite_key:
                continue
            if other.state not in (CandidateState.ADMISSION_GRANTED, CandidateState.COLLECTING):
                continue
            if (now - other.registered_at) > 30.0:
                continue
            siblings.append(other)
        return siblings

    async def abort_candidate(self, run_id: str, reason: str = "aborted") -> bool:
        """Abort a candidate BEFORE admission grant (enabling runner-up promotion if valid).

        If admission was already granted, returns False and does NOT revoke or promote a loser.
        """
        events_to_emit: list[VoiceRunEvent] = []
        promoted = False
        async with self._lock:
            now = self._clock()
            rec = self._records.get(run_id)
            if rec is None:
                return False
            if rec.state in (CandidateState.ADMISSION_GRANTED, CandidateState.PROCESSING, CandidateState.RESPONDING, CandidateState.RELEASED):
                return False
            cluster = self._clusters.get(rec.cluster_id or "")
            if cluster is not None and cluster.finalized:
                return False
            rec.state = CandidateState.ABORTED
            rec.decision = ArbitrationDecision(
                run_id=run_id,
                satellite_key=rec.candidate.satellite_key,
                group_key=rec.group_key,
                outcome=ArbitrationOutcome.ABORTED_BEFORE_GRANT,
                admitted=False,
                active_enforced=self.active_enforcement_enabled,
                reason=reason,
                cluster_id=rec.cluster_id,
            )
            if cluster is not None and run_id in cluster.candidate_ids:
                cluster.candidate_ids.remove(run_id)
                if cluster.candidate_ids:
                    self._counters["pre_grant_promotions"] += 1
                    promoted = True
            self._notify_waiters()
            events_to_emit.append(
                self._build_event(
                    candidate=rec.candidate,
                    session_id=rec.session_id,
                    group_key=rec.group_key,
                    phase="aborted",
                    outcome=ArbitrationOutcome.ABORTED_BEFORE_GRANT.value,
                    reason=reason,
                    now=now,
                )
            )
        await self._emit_events(events_to_emit)
        return promoted

    async def mark_processing(self, run_id: str) -> bool:
        """Transition an admitted winner into PROCESSING (intent-start); locks out preemption.

        If called while the candidate is still in COLLECTING, records the processing onset so
        admission immediately promotes into PROCESSING and never allows stale preemption.
        """
        events_to_emit: list[VoiceRunEvent] = []
        async with self._lock:
            now = self._clock()
            rec = self._records.get(run_id)
            if rec is None:
                return False
            if rec.state == CandidateState.COLLECTING:
                rec.pending_processing_at = now
                self._counters["deferred_processing_marks"] += 1
                self._notify_waiters()
                return True
            if rec.state != CandidateState.ADMISSION_GRANTED:
                return False
            rec.state = CandidateState.PROCESSING
            for grant in self._recent_grants:
                if grant.winner_run_id == run_id and grant.winner_processing_started_at is None:
                    grant.winner_processing_started_at = now
            self._notify_waiters()
            events_to_emit.append(
                self._build_event(
                    candidate=rec.candidate,
                    session_id=rec.session_id,
                    group_key=rec.group_key,
                    phase="processing",
                    outcome=ArbitrationOutcome.ADMITTED.value,
                    reason="intent_started",
                    now=now,
                )
            )
        await self._emit_events(events_to_emit)
        return True

    async def mark_responding(self, run_id: str) -> bool:
        """Transition an admitted winner into RESPONDING state."""
        events_to_emit: list[VoiceRunEvent] = []
        async with self._lock:
            now = self._clock()
            rec = self._records.get(run_id)
            if rec is None or rec.state not in (CandidateState.ADMISSION_GRANTED, CandidateState.PROCESSING):
                return False
            rec.state = CandidateState.RESPONDING
            for grant in self._recent_grants:
                if grant.winner_run_id == run_id and grant.winner_processing_started_at is None:
                    grant.winner_processing_started_at = now
            self._notify_waiters()
            events_to_emit.append(
                self._build_event(
                    candidate=rec.candidate,
                    session_id=rec.session_id,
                    group_key=rec.group_key,
                    phase="responding",
                    outcome=ArbitrationOutcome.ADMITTED.value,
                    reason="playback_started",
                    now=now,
                )
            )
        await self._emit_events(events_to_emit)
        return True

    async def mark_failed_after_grant(self, run_id: str, reason: str = "execution_failed") -> None:
        """Record failure after admission grant; never promotes or replays a loser."""
        events_to_emit: list[VoiceRunEvent] = []
        async with self._lock:
            now = self._clock()
            rec = self._records.get(run_id)
            if rec is None:
                return
            self._counters["post_grant_failures"] += 1
            rec.state = CandidateState.RELEASED
            events_to_emit.append(
                self._build_event(
                    candidate=rec.candidate,
                    session_id=rec.session_id,
                    group_key=rec.group_key,
                    phase="aborted",
                    outcome=rec.decision.outcome.value if rec.decision else None,
                    reason=f"post_grant_failure_no_replay:{reason}",
                    now=now,
                )
            )
        await self._emit_events(events_to_emit)

    async def release_run(self, run_id: str, reason: str = "completed") -> None:
        """Release a run in finally-style cleanup. Safe & idempotent."""
        events_to_emit: list[VoiceRunEvent] = []
        async with self._lock:
            now = self._clock()
            rec = self._records.get(run_id)
            if rec is None:
                return
            if rec.state not in (CandidateState.RELEASED, CandidateState.EXPIRED, CandidateState.SUPPRESSED_DUPLICATE):
                rec.state = CandidateState.RELEASED
                events_to_emit.append(
                    self._build_event(
                        candidate=rec.candidate,
                        session_id=rec.session_id,
                        group_key=rec.group_key,
                        phase="idle",
                        outcome=rec.decision.outcome.value if rec.decision else None,
                        reason=reason,
                        now=now,
                    )
                )
            for grant in self._recent_grants:
                if grant.winner_run_id == run_id and grant.winner_finished_at is None:
                    grant.winner_finished_at = now
            self._live_audio_by_sat.pop(rec.candidate.satellite_key, None)
            self._notify_waiters()
        await self._emit_events(events_to_emit)

    async def record_gate_error(self, group_key: str, reason: str) -> None:
        """Explicitly mark a protected group gate degraded (fail-closed for competing runs)."""
        async with self._lock:
            now = self._clock()
            self._counters["gate_errors"] += 1
            self._gate_degraded_until[group_key] = now + self._config.fail_closed_gate_ttl_seconds
            self._gate_error_reasons[group_key] = reason

    def performance_snapshot(self) -> list[dict[str, Any]]:
        """Compare losing candidates with their actual winner in the bounded decision buffer."""
        pairs = {}
        decisions = {row["run_id"]: row for row in self._history}
        for row in self._history:
            winner, other = row["winner_satellite_key"], row["satellite_key"]
            if not winner or winner == other or row["outcome"] not in ("suppressed_duplicate", "observed_dry_run"):
                continue
            left, right = sorted((winner, other))
            dry = row["outcome"] == "observed_dry_run"
            key = left, right, dry
            pair = pairs.setdefault(key, dict(left=left, right=right, observed=dry,
                shared=0, leftWins=0, rightWins=0, comparable=0, reasons={}))
            pair["shared"] += 1
            pair["leftWins" if winner == left else "rightWins"] += 1
            pair["comparable"] += int(bool(row["audio_comparable"]))
            reason = row["winner_reason"] or "unknown"
            pair["reasons"][reason] = pair["reasons"].get(reason, 0) + 1
            selected = decisions.get(row["winner_run_id"])
            latest = dict(winner=winner, reason=reason, waitMs=row["added_latency_ms"],
                          skip=row["audio_skip_reason"])
            if selected and selected["satellite_key"] == winner:
                latest["winnerArrivalDeltaMs"] = round(
                    (selected["arrival"] - row["arrival"]) * 1000, 1)
                # Compare only calibrated, compatible measurements. A missing
                # score is not a silent microphone or a zero-valued reading.
                if (row["audio_comparable"] and selected["audio_kind"] == row["audio_kind"]
                        and selected["audio_score"] is not None and row["audio_score"] is not None):
                    latest.update(kind=row["audio_kind"], winnerScore=selected["audio_score"],
                                  otherScore=row["audio_score"])
            pair["latest"] = latest
        return sorted(pairs.values(), key=lambda p: -p["shared"])

    def diagnostics_snapshot(self) -> dict[str, Any]:
        """Return safe metadata-only diagnostics (never raw transcripts, audio, or secrets)."""
        sorted_lat = sorted(self._latency_samples_ms)
        caps = getattr(self._adapter, "capabilities", None)
        cap_dict = (
            {
                "observed_only": getattr(caps, "observed_only", True),
                "supported_active_arbitration": getattr(caps, "supported_active_arbitration", False),
                "pre_intent_gate": getattr(caps, "pre_intent_gate", False),
                "early_cancel": getattr(caps, "early_cancel", False),
                "silent_loser": getattr(caps, "silent_loser", False),
                "comparable_audio_metrics": getattr(caps, "comparable_audio_metrics", False),
                "playback_metrics": getattr(caps, "playback_metrics", False),
                "native_intents_preserved": getattr(caps, "native_intents_preserved", True),
            }
            if caps is not None
            else {}
        )
        now = self._clock()
        return {
            "enabled": self._config.enabled,
            "dry_run": self._config.dry_run,
            "operator_disabled": self._config.operator_disabled,
            "active_enforcement_enabled": self.active_enforcement_enabled,
            "generation": self._generation,
            "closed": self._closed,
            "adapter_name": getattr(self._adapter, "name", type(self._adapter).__name__),
            "adapter_capabilities": cap_dict,
            "collection_window_ms": self._config.collection_window_ms,
            "audio_tie_epsilon": self._config.audio_tie_epsilon,
            "audio_metric_wait_ms": self._config.audio_metric_wait_ms,
            "recent_grant_ttl_seconds": self._config.recent_grant_ttl_seconds,
            "active_candidate_count": len(self._records),
            "active_cluster_count": len(self._clusters),
            "recent_grant_count": len(self._recent_grants),
            "groups": {
                gkey: {
                    "enabled": grp.enabled,
                    "member_count": len(grp.satellites),
                    "gate_degraded": self._is_gate_degraded_locked(gkey, now),
                    "gate_error_reason": self._gate_error_reasons.get(gkey) if self._is_gate_degraded_locked(gkey, now) else None,
                }
                for gkey, grp in self._config.groups.items()
            },
            "audio_comparability": dict(self._last_audio_status_by_group),
            "counters": dict(self._counters),
            "winner_reasons": dict(self._winner_reasons),
            "added_latency_ms": {
                "count": len(sorted_lat),
                "p50": round(_percentile(sorted_lat, 0.50), 3) if sorted_lat else None,
                "p95": round(_percentile(sorted_lat, 0.95), 3) if sorted_lat else None,
                "max": round(sorted_lat[-1], 3) if sorted_lat else None,
            },
            "recent_decisions": list(self._history),
        }

    # --- Internal locked helpers ---

    def _resolve_group_key_locked(self, candidate: ArbitrationCandidate) -> str | None:
        sat_cfg = self._config.satellites.get(candidate.satellite_key)
        group_key = candidate.group_key or (sat_cfg.group_key if sat_cfg is not None else None)
        if not group_key:
            return None
        grp = self._config.groups.get(group_key)
        if grp is None or not grp.enabled:
            return None
        if sat_cfg is not None and not sat_cfg.enabled:
            return None
        if grp.satellites and candidate.satellite_key not in grp.satellites:
            return None
        return group_key

    def _is_gate_degraded_locked(self, group_key: str, now: float) -> bool:
        until = self._gate_degraded_until.get(group_key)
        if until is None:
            return False
        if now >= until:
            self._gate_degraded_until.pop(group_key, None)
            self._gate_error_reasons.pop(group_key, None)
            return False
        return True

    def _all_group_members_seen_locked(self, cluster: _OverlapCluster) -> bool:
        if not self._config.early_finalize_when_all_members_seen:
            return False
        grp = self._config.groups.get(cluster.group_key)
        if grp is None or not grp.satellites:
            return False
        enabled_members = {
            s
            for s in grp.satellites
            if (s not in self._config.satellites or self._config.satellites[s].enabled)
        }
        if not enabled_members:
            return False
        seen_sats = {
            self._records[rid].candidate.satellite_key
            for rid in cluster.candidate_ids
            if rid in self._records
        }
        return enabled_members <= seen_sats

    def _find_or_create_cluster_locked(
        self,
        candidate: ArbitrationCandidate,
        group_key: str,
        now: float,
    ) -> _OverlapCluster:
        grp = self._config.groups[group_key]
        window_ms = grp.collection_window_ms if grp.collection_window_ms is not None else self._config.collection_window_ms
        window_s = window_ms / 1000.0
        cand_onset = candidate.onset_monotonic if candidate.onset_monotonic is not None else candidate.monotonic_arrival

        # Join existing non-finalized collecting cluster in the same group within collection window.
        for cluster in self._clusters.values():
            if cluster.group_key != group_key or cluster.finalized or cluster.aborted:
                continue
            if now <= cluster.deadline and abs(cand_onset - cluster.earliest_onset) <= max(window_s, self._config.wake_overlap_window_seconds):
                if cand_onset < cluster.earliest_onset:
                    cluster.earliest_onset = cand_onset
                return cluster

        self._cluster_seq += 1
        cluster_id = f"cl-{self._generation}-{self._cluster_seq}"
        cluster = _OverlapCluster(
            cluster_id=cluster_id,
            group_key=group_key,
            created_at=now,
            deadline=now + window_s,
            earliest_onset=cand_onset,
        )
        self._clusters[cluster_id] = cluster
        return cluster

    def _get_fresh_live_audio_locked(
        self,
        satellite_key: str,
        now: float,
        onset_monotonic: float | None = None,
    ) -> AudioQualitySignal | None:
        item = self._live_audio_by_sat.get(satellite_key)
        if item is None:
            return None
        observed_at, sig = item
        max_age = max(
            3.0,
            self._config.listening_overlap_window_seconds + 2.0,
            (self._config.audio_metric_wait_ms / 1000.0) + 2.0,
        )
        if (now - observed_at) > max_age:
            self._live_audio_by_sat.pop(satellite_key, None)
            return None
        if onset_monotonic is not None and observed_at < (onset_monotonic - 0.5):
            return None
        return sig if sig.is_valid() else None

    def _cluster_audio_wait_remaining_locked(self, cluster: _OverlapCluster, now: float) -> float:
        if self._config.audio_metric_wait_ms <= 0:
            return 0.0
        active = [
            self._records[rid]
            for rid in cluster.candidate_ids
            if rid in self._records and self._records[rid].state != CandidateState.ABORTED
        ]
        if len(active) < 2:
            return 0.0
        if any(rec.pending_processing_at is not None for rec in active):
            return 0.0
        all_ready = True
        for rec in active:
            if rec.candidate.audio_metric is None:
                c = rec.candidate
                onset = c.onset_monotonic if c.onset_monotonic is not None else c.monotonic_arrival
                live = self._get_fresh_live_audio_locked(c.satellite_key, now, onset)
                if live is not None:
                    rec.candidate = replace(c, audio_metric=live)
            sig = rec.candidate.audio_metric
            if sig is None:
                all_ready = False
            elif not sig.is_valid():
                return 0.0
        if all_ready:
            return 0.0
        latest_reg = max(rec.registered_at for rec in active)
        deadline = latest_reg + (self._config.audio_metric_wait_ms / 1000.0)
        return max(0.0, deadline - now)

    def _is_active_listening_grant_locked(self, grant: _RecentGrant, now: float) -> bool:
        """True while the granted winner is still actively in listening and freshly alive.

        Kept alive beyond recent_grant_ttl_seconds by live audio heartbeats (report_audio_metric)
        or HA observer state verification (refresh_active_listening), bounded by a 30 s safety cap.
        """
        if grant.winner_finished_at is not None or grant.winner_processing_started_at is not None:
            return False
        if now > grant.expires_at or (now - grant.granted_at) > 30.0:
            return False
        winner_rec = self._records.get(grant.winner_run_id)
        return (
            winner_rec is not None
            and winner_rec.state == CandidateState.ADMISSION_GRANTED
            and winner_rec.pending_processing_at is None
        )

    def _find_preemptable_grant_locked(
        self,
        candidate: ArbitrationCandidate,
        group_key: str,
        now: float,
    ) -> _RecentGrant | None:
        cand_onset = candidate.onset_monotonic if candidate.onset_monotonic is not None else candidate.monotonic_arrival
        cand_wake = normalize_phrase(candidate.wake_word_phrase)
        for grant in reversed(self._recent_grants):
            active_listening = self._is_active_listening_grant_locked(grant, now)
            if grant.group_key != group_key or (not active_listening and now > grant.expires_at):
                continue
            if candidate.trigger_type in ("followup", "barge_in") and (
                candidate.satellite_key == grant.winner_satellite_key
                or (cand_onset - grant.onset_monotonic) > self._config.wake_overlap_window_seconds
            ):
                return None
            if cand_wake and grant.wake_word_norm and cand_wake != grant.wake_word_norm:
                return None
            if candidate.satellite_key == grant.winner_satellite_key:
                continue
            if not active_listening:
                continue
            onset_delta = abs(cand_onset - grant.onset_monotonic)
            if onset_delta <= self._config.wake_overlap_window_seconds:
                if candidate.transcript_token_digests and grant.transcript_token_digests:
                    overlap = _token_overlap_ratio(candidate.transcript_token_digests, grant.transcript_token_digests)
                    if overlap == 0.0 and candidate.transcript_digest != grant.transcript_digest:
                        return None
                return grant
            if candidate.transcript_digest and grant.transcript_digest:
                return None
            # An active-listening winner in the same overlap group (including open continuous-conversation
            # follow-up listening > 2 s) must always be arbitrated against a newly waking sibling satellite.
            return grant
        return None

    def _match_recent_grant_locked(
        self,
        candidate: ArbitrationCandidate,
        group_key: str,
        now: float,
    ) -> tuple[_RecentGrant, str, str, bool, str | None] | None:
        cand_onset = candidate.onset_monotonic if candidate.onset_monotonic is not None else candidate.monotonic_arrival
        cand_wake = normalize_phrase(candidate.wake_word_phrase)

        for grant in reversed(self._recent_grants):
            active_listening = self._is_active_listening_grant_locked(grant, now)
            if grant.group_key != group_key or (not active_listening and now > grant.expires_at):
                continue

            # Explicit follow-up / barge-in on the same satellite (or after wake window) starts a new turn.
            if candidate.trigger_type in ("followup", "barge_in") and (
                candidate.satellite_key == grant.winner_satellite_key
                or (cand_onset - grant.onset_monotonic) > self._config.wake_overlap_window_seconds
            ):
                self._counters["followup_separations"] += 1
                return None

            onset_delta = abs(cand_onset - grant.onset_monotonic)

            # Different non-empty wake word phrases indicate independent utterances.
            if cand_wake and grant.wake_word_norm and cand_wake != grant.wake_word_norm:
                return grant, "uncertain_independent", "distinct_wake_word_phrase", False, None

            # Same wake overlap window -> strong duplicate match (or pre-intent preemption if winner still listening).
            if onset_delta <= self._config.wake_overlap_window_seconds:
                if candidate.transcript_token_digests and grant.transcript_token_digests:
                    overlap = _token_overlap_ratio(candidate.transcript_token_digests, grant.transcript_token_digests)
                    if overlap == 0.0 and candidate.transcript_digest != grant.transcript_digest:
                        return grant, "uncertain_independent", "same_window_zero_token_overlap", False, None
                preempt_reason, a_comp, a_skip = self._check_listening_preemption_locked(grant, candidate, group_key, now)
                if preempt_reason is not None:
                    return grant, "preempt_listening_winner", preempt_reason, a_comp, a_skip
                return grant, "duplicate", "same_wake_overlap_window", a_comp, a_skip

            # Delayed candidate within recent_grant_ttl_seconds (> wake_overlap_window_seconds):
            # Only treat as duplicate when ephemeral local transcript digest confirms same utterance,
            # NOT as a blanket time suppression for repeated intentional commands.
            if candidate.transcript_digest and grant.transcript_digest:
                if candidate.transcript_digest == grant.transcript_digest:
                    # If same satellite issued a brand-new wake word after winner finished, allow intentional repeat!
                    if (
                        candidate.satellite_key == grant.winner_satellite_key
                        and candidate.trigger_type == "wake_word"
                        and grant.winner_finished_at is not None
                        and cand_onset >= grant.winner_finished_at
                    ):
                        return None
                    # If different satellite (or delayed STT before/during execution) with matching digest -> late duplicate!
                    if candidate.satellite_key != grant.winner_satellite_key or candidate.trigger_type == "stt":
                        return grant, "duplicate", "late_transcript_digest_match", False, None
                else:
                    overlap = _token_overlap_ratio(candidate.transcript_token_digests, grant.transcript_token_digests)
                    if overlap >= 0.40 and candidate.satellite_key != grant.winner_satellite_key:
                        return grant, "duplicate", "late_token_overlap_match", False, None
                    return grant, "uncertain_independent", "distinct_late_transcript", False, None

            # Active-listening overlap across satellites (handles both server-side wake-word verification lag
            # and continuous-conversation follow-up listening where Satellite A stays open > 2.5 s before
            # Satellite B wakes on the same utterance).
            if (
                candidate.satellite_key != grant.winner_satellite_key
                and grant.winner_finished_at is None
                and (active_listening or onset_delta <= self._config.listening_overlap_window_seconds)
            ):
                if grant.winner_processing_started_at is not None:
                    if self._is_delayed_present_wake_after_non_present_grant_locked(candidate, grant, now):
                        return grant, "uncertain_independent", "present_satellite_after_non_present_processing", False, None
                    return grant, "duplicate", "winner_already_processing", False, None
                preempt_reason, a_comp, a_skip = self._check_listening_preemption_locked(grant, candidate, group_key, now)
                if preempt_reason is not None:
                    return grant, "preempt_listening_winner", preempt_reason, a_comp, a_skip
                return grant, "duplicate", "active_listening_overlap", a_comp, a_skip

            # Borderline delayed arrival with no transcript digest on a different satellite:
            # Uncertain whether late duplicate or independent simultaneous speaker -> prefer not suppressing.
            if candidate.satellite_key != grant.winner_satellite_key:
                return grant, "uncertain_independent", "ambiguous_delayed_arrival_no_transcript", False, None

        return None

    def _check_listening_preemption_locked(
        self,
        grant: _RecentGrant,
        candidate: ArbitrationCandidate,
        group_key: str,
        now: float,
    ) -> tuple[str | None, bool, str | None]:
        """Return (winner_reason, audio_comparable, audio_skip_reason) for late-listening preemption.

        Strictly forbidden once the existing winner has started processing/responding or finished.
        """
        if (
            candidate.satellite_key == grant.winner_satellite_key
            or grant.winner_finished_at is not None
            or grant.winner_processing_started_at is not None
        ):
            return None, False, None
        winner_rec = self._records.get(grant.winner_run_id)
        if (
            winner_rec is None
            or winner_rec.state != CandidateState.ADMISSION_GRANTED
            or winner_rec.pending_processing_at is not None
        ):
            return None, False, None

        # Attach freshest live audio metric to winner_rec if available.
        w_cand = winner_rec.candidate
        w_onset = w_cand.onset_monotonic if w_cand.onset_monotonic is not None else w_cand.monotonic_arrival
        live_w = self._get_fresh_live_audio_locked(w_cand.satellite_key, now, w_onset)
        if live_w is not None and (w_cand.audio_metric is None or live_w != w_cand.audio_metric):
            winner_rec.candidate = replace(w_cand, audio_metric=live_w)

        # Evaluate both satellites with the freshest live presence reading if the late candidate carries one.
        winner_eval_rec = winner_rec
        if candidate.presence_signal is not None:
            w_ps = winner_rec.candidate.presence_signal
            if (
                w_ps is None
                or candidate.presence_signal.observed_monotonic >= w_ps.observed_monotonic
                or (candidate.presence_signal.is_instant_occupancy and not w_ps.is_instant_occupancy)
            ):
                updated_cand = replace(winner_rec.candidate, presence_signal=candidate.presence_signal)
                winner_eval_rec = _CandidateRecord(
                    candidate=updated_cand,
                    group_key=winner_rec.group_key,
                    session_id=winner_rec.session_id,
                    state=winner_rec.state,
                    registered_at=winner_rec.registered_at,
                    cluster_id=winner_rec.cluster_id,
                )
        temp_rec = _CandidateRecord(
            candidate=candidate,
            group_key=group_key,
            session_id=candidate.session_id or f"arb-{candidate.run_id}",
            state=CandidateState.COLLECTING,
            registered_at=now,
            cluster_id=grant.cluster_id,
        )
        ranking = self._rank_candidates_locked([winner_eval_rec, temp_rec], now)
        self._last_audio_status_by_group[group_key] = {
            "audio_comparable": ranking.audio_comparable,
            "audio_skip_reason": ranking.audio_skip_reason,
            "observed_monotonic": now,
        }
        if ranking.ordered_run_ids and ranking.ordered_run_ids[0] == candidate.run_id:
            return ranking.winner_reason, ranking.audio_comparable, ranking.audio_skip_reason
        return None, ranking.audio_comparable, ranking.audio_skip_reason

    async def _finalize_cluster_locked(
        self,
        cluster: _OverlapCluster,
        now: float,
        *,
        events_out: list[VoiceRunEvent],
    ) -> None:
        cluster.finalized = True
        records = [self._records[rid] for rid in cluster.candidate_ids if rid in self._records and self._records[rid].state != CandidateState.ABORTED]
        if not records:
            cluster.aborted = True
            return

        # Check for confirmed shared capture ID vs conflicting final commands before dispatch.
        capture_ids = {r.candidate.shared_capture_id for r in records if r.candidate.shared_capture_id}
        has_shared_capture = len(records) >= 2 and len(capture_ids) == 1 and all(r.candidate.shared_capture_id for r in records)
        has_distinct_captures = len(capture_ids) >= 2

        if has_distinct_captures:
            for rec in records:
                self._counters["admitted_count"] += 1
                self._finalize_record_decision_locked(
                    rec,
                    outcome=ArbitrationOutcome.ADMITTED if self.active_enforcement_enabled else ArbitrationOutcome.OBSERVED_DRY_RUN,
                    admitted=True,
                    winner_run_id=rec.candidate.run_id,
                    winner_satellite_key=rec.candidate.satellite_key,
                    winner_reason="distinct_shared_capture_ids",
                    reason="admitted:distinct_shared_capture_ids",
                    now=now,
                    events_out=events_out,
                    phase="admitted" if self.active_enforcement_enabled else "observed",
                    shared_wake_confirmed=False,
                    wake_id=rec.candidate.shared_capture_id,
                    evidence_basis="distinct_shared_capture_ids",
                )
            return

        # Compare ordered final command signatures when all cluster members supply them.
        with_ordered = [r for r in records if r.candidate.ordered_transcript_digests]
        all_have_ordered = len(records) >= 2 and len(with_ordered) == len(records)
        commands_match = False
        commands_conflict = False
        complete_preferred: _CandidateRecord | None = None
        if all_have_ordered:
            base = records[0]
            all_compatible = True
            longest = base
            for other in records[1:]:
                cmp_res = compare_ordered_transcript_signatures(
                    base.candidate.transcript_digest,
                    base.candidate.ordered_transcript_digests,
                    base.candidate.transcript_negation_flags,
                    other.candidate.transcript_digest,
                    other.candidate.ordered_transcript_digests,
                    other.candidate.transcript_negation_flags,
                )
                if cmp_res == "conflict":
                    all_compatible = False
                    commands_conflict = True
                    break
                if len(other.candidate.ordered_transcript_digests) > len(longest.candidate.ordered_transcript_digests):
                    longest = other
            if all_compatible:
                commands_match = True
                if any(
                    len(r.candidate.ordered_transcript_digests) < len(longest.candidate.ordered_transcript_digests)
                    for r in records
                ):
                    complete_preferred = longest

        # One confirmed wake with conflicting final commands known before dispatch:
        # ask once and act on neither.
        if has_shared_capture and commands_conflict and self.active_enforcement_enabled:
            shared_id = next(iter(capture_ids))
            for rec in records:
                rec.state = CandidateState.SUPPRESSED_DUPLICATE
                self._finalize_record_decision_locked(
                    rec,
                    outcome=ArbitrationOutcome.CONFLICT_UNCERTAIN,
                    admitted=False,
                    winner_reason="conflicting_commands_pre_dispatch",
                    reason="conflicting_commands_pre_dispatch",
                    now=now,
                    events_out=events_out,
                    phase="suppressed",
                    shared_wake_confirmed=True,
                    command_conflict=True,
                    wake_id=shared_id,
                    evidence_basis="shared_capture_id_conflict",
                )
            return

        # Without a shared capture ID, conflicting final commands (e.g. "turn on" vs "turn off")
        # are independent commands — admit both rather than silently dropping either!
        if not has_shared_capture and commands_conflict:
            for rec in records:
                self._counters["admitted_count"] += 1
                self._counters["uncertain_admitted_count"] += 1
                self._finalize_record_decision_locked(
                    rec,
                    outcome=ArbitrationOutcome.ADMITTED_UNCERTAIN,
                    admitted=True,
                    winner_run_id=rec.candidate.run_id,
                    winner_satellite_key=rec.candidate.satellite_key,
                    winner_reason="distinct_ordered_commands",
                    uncertainty_reason="distinct_ordered_commands",
                    reason="uncertain_independent:distinct_ordered_commands",
                    now=now,
                    events_out=events_out,
                    phase="admitted",
                    shared_wake_confirmed=False,
                    wake_id=None,
                    evidence_basis="inconclusive_distinct_commands",
                )
            return

        # Check for credible independent simultaneous utterances within the same cluster:
        # 1) Distinct non-empty wake word phrases, OR
        # 2) Both have transcript token digests with 0.0 token overlap.
        independent_pair = self._detect_independent_cluster_candidates(records)
        if independent_pair is not None:
            for rec in records:
                self._counters["admitted_count"] += 1
                self._counters["uncertain_admitted_count"] += 1
                self._finalize_record_decision_locked(
                    rec,
                    outcome=ArbitrationOutcome.ADMITTED_UNCERTAIN,
                    admitted=True,
                    winner_run_id=rec.candidate.run_id,
                    winner_satellite_key=rec.candidate.satellite_key,
                    winner_reason="uncertain_independent_simultaneous",
                    uncertainty_reason=independent_pair,
                    reason=f"uncertain_independent:{independent_pair}",
                    now=now,
                    events_out=events_out,
                    phase="admitted",
                )
            return

        # Protected active gate degraded -> fail closed for competing runs (never admit both).
        if self.active_enforcement_enabled and len(records) > 1 and self._is_gate_degraded_locked(cluster.group_key, now):
            for rec in records:
                self._counters["fail_closed_rejections"] += 1
                self._finalize_record_decision_locked(
                    rec,
                    outcome=ArbitrationOutcome.REJECTED_FAIL_CLOSED,
                    admitted=False,
                    reason=f"protected_gate_degraded:{self._gate_error_reasons.get(cluster.group_key, 'unknown')}",
                    now=now,
                    events_out=events_out,
                    phase="aborted",
                )
            return

        ranking = self._rank_candidates_locked(records, now)
        cluster.audio_comparable = ranking.audio_comparable
        cluster.audio_skip_reason = ranking.audio_skip_reason
        cluster.winner_reason = ranking.winner_reason
        self._last_audio_status_by_group[cluster.group_key] = {
            "audio_comparable": ranking.audio_comparable,
            "audio_skip_reason": ranking.audio_skip_reason,
            "observed_monotonic": now,
        }

        if complete_preferred is not None:
            winner_rec = complete_preferred
            loser_recs = [r for r in records if r is not complete_preferred]
            cluster.winner_reason = "complete_command_preferred"
        else:
            winner_rec = self._records[ranking.ordered_run_ids[0]]
            loser_recs = [self._records[rid] for rid in ranking.ordered_run_ids[1:]]

        # Trustworthy shared-wake confirmation requires EITHER a trusted shared capture ID
        # OR an active HA decision with a unique cluster, overlapping captures, a winner, and matching commands.
        # Time, room and volume alone are inconclusive!
        cluster_confirmed_wake = bool(
            self.active_enforcement_enabled
            and len(records) >= 2
            and (has_shared_capture or commands_match)
        )
        cluster_wake_id = (
            next(iter(capture_ids))
            if has_shared_capture
            else (cluster.cluster_id if cluster_confirmed_wake else None)
        )
        cluster_evidence_basis = (
            "shared_capture_id"
            if has_shared_capture
            else ("confirmed_cluster_matching_command" if cluster_confirmed_wake else "inconclusive_time_room_volume_only")
        )

        if not self.active_enforcement_enabled:
            # Dry-run observer mode: never cancels, never claims active protection.
            self._winner_reasons[ranking.winner_reason] = self._winner_reasons.get(ranking.winner_reason, 0) + 1
            for idx, rec in enumerate([winner_rec, *loser_recs]):
                self._counters["dry_run_observations"] += 1
                if idx > 0:
                    self._counters["simulated_suppressions"] += 1
                role = "dry_run_would_win" if idx == 0 else "dry_run_would_suppress"
                self._finalize_record_decision_locked(
                    rec,
                    outcome=ArbitrationOutcome.OBSERVED_DRY_RUN,
                    admitted=True,
                    winner_run_id=winner_rec.candidate.run_id,
                    winner_satellite_key=winner_rec.candidate.satellite_key,
                    winner_reason=ranking.winner_reason,
                    audio_comparable=ranking.audio_comparable,
                    audio_skip_reason=ranking.audio_skip_reason,
                    reason=f"{role}:{ranking.winner_reason}",
                    now=now,
                    events_out=events_out,
                    phase="observed",
                )
            return

        # Active enforcement via verified supported adapter:
        # Execute adapter pre-intent admission & loser cancellation under fail-closed protection.
        try:
            if hasattr(self._adapter, "admit_run"):
                ok = await self._adapter.admit_run(winner_rec.candidate, winner_rec.group_key)
                if not ok:
                    raise RuntimeError("adapter_admit_returned_false")
            for loser in loser_recs:
                if hasattr(self._adapter, "cancel_run"):
                    await self._adapter.cancel_run(
                        loser.candidate,
                        loser.group_key,
                        winner_run_id=winner_rec.candidate.run_id,
                    )
        except Exception as exc:
            self._counters["gate_errors"] += 1
            self._gate_degraded_until[cluster.group_key] = now + self._config.fail_closed_gate_ttl_seconds
            self._gate_error_reasons[cluster.group_key] = type(exc).__name__
            if len(records) > 1:
                for rec in records:
                    self._counters["fail_closed_rejections"] += 1
                    self._finalize_record_decision_locked(
                        rec,
                        outcome=ArbitrationOutcome.REJECTED_FAIL_CLOSED,
                        admitted=False,
                        reason=f"gate_error_fail_closed:{type(exc).__name__}",
                        now=now,
                        events_out=events_out,
                        phase="aborted",
                    )
                return
            # Single non-competing run: still fail closed if adapter explicitly errored during grant.
            self._counters["fail_closed_rejections"] += 1
            self._finalize_record_decision_locked(
                winner_rec,
                outcome=ArbitrationOutcome.REJECTED_FAIL_CLOSED,
                admitted=False,
                reason=f"gate_error_fail_closed:{type(exc).__name__}",
                now=now,
                events_out=events_out,
                phase="aborted",
            )
            return

        # Commit atomic grant once.
        cluster.granted_run_id = winner_rec.candidate.run_id
        self._counters["admitted_count"] += 1
        eff_winner_reason = cluster.winner_reason or ranking.winner_reason
        self._winner_reasons[eff_winner_reason] = self._winner_reasons.get(eff_winner_reason, 0) + 1
        already_processing = winner_rec.pending_processing_at is not None
        winner_rec.state = CandidateState.PROCESSING if already_processing else CandidateState.ADMISSION_GRANTED
        self._finalize_record_decision_locked(
            winner_rec,
            outcome=ArbitrationOutcome.ADMITTED,
            admitted=True,
            winner_run_id=winner_rec.candidate.run_id,
            winner_satellite_key=winner_rec.candidate.satellite_key,
            winner_reason=eff_winner_reason,
            audio_comparable=ranking.audio_comparable,
            audio_skip_reason=ranking.audio_skip_reason,
            reason=f"admitted:{eff_winner_reason}",
            now=now,
            events_out=events_out,
            phase="processing" if already_processing else "admitted",
            shared_wake_confirmed=cluster_confirmed_wake,
            wake_id=cluster_wake_id,
            evidence_basis=cluster_evidence_basis,
        )

        for loser in loser_recs:
            self._counters["duplicate_suppressions"] += 1
            loser.state = CandidateState.SUPPRESSED_DUPLICATE
            self._finalize_record_decision_locked(
                loser,
                outcome=ArbitrationOutcome.SUPPRESSED_DUPLICATE,
                admitted=False,
                winner_run_id=winner_rec.candidate.run_id,
                winner_satellite_key=winner_rec.candidate.satellite_key,
                winner_reason=eff_winner_reason,
                audio_comparable=ranking.audio_comparable,
                audio_skip_reason=ranking.audio_skip_reason,
                reason=f"suppressed_duplicate:{eff_winner_reason}",
                now=now,
                events_out=events_out,
                phase="suppressed",
                shared_wake_confirmed=cluster_confirmed_wake,
                wake_id=cluster_wake_id,
                evidence_basis=cluster_evidence_basis,
            )

        # Record bounded recent grant for late duplicate guard.
        w_cand = winner_rec.candidate
        w_onset = w_cand.onset_monotonic if w_cand.onset_monotonic is not None else w_cand.monotonic_arrival
        self._recent_grants.append(
            _RecentGrant(
                cluster_id=cluster.cluster_id,
                group_key=cluster.group_key,
                winner_run_id=w_cand.run_id,
                winner_satellite_key=w_cand.satellite_key,
                granted_at=now,
                expires_at=now + self._config.recent_grant_ttl_seconds,
                onset_monotonic=w_onset,
                wake_word_norm=normalize_phrase(w_cand.wake_word_phrase),
                transcript_digest=w_cand.transcript_digest,
                transcript_token_digests=w_cand.transcript_token_digests,
                shared_capture_id=w_cand.shared_capture_id,
                ordered_transcript_digests=w_cand.ordered_transcript_digests,
                transcript_negation_flags=w_cand.transcript_negation_flags,
                winner_processing_started_at=winner_rec.pending_processing_at,
            )
        )
        while len(self._recent_grants) > max(1, self._config.max_recent_grants):
            self._recent_grants.popleft()

    def _detect_independent_cluster_candidates(self, records: list[_CandidateRecord]) -> str | None:
        if len(records) < 2:
            return None
        wakes = {normalize_phrase(r.candidate.wake_word_phrase) for r in records if normalize_phrase(r.candidate.wake_word_phrase)}
        if len(wakes) >= 2:
            return "distinct_wake_word_phrases"
        with_tokens = [r for r in records if r.candidate.transcript_token_digests]
        if len(with_tokens) == len(records):
            first = with_tokens[0].candidate.transcript_token_digests
            for other in with_tokens[1:]:
                if (
                    _token_overlap_ratio(first, other.candidate.transcript_token_digests) == 0.0
                    and with_tokens[0].candidate.transcript_digest != other.candidate.transcript_digest
                ):
                    return "distinct_simultaneous_transcripts"
        return None

    def _rank_candidates_locked(self, records: list[_CandidateRecord], now: float) -> _RankingResult:
        if len(records) == 1:
            rec = records[0]
            a_sig = rec.candidate.audio_metric
            a_comp = bool(a_sig is not None and a_sig.is_valid())
            skip = None if a_comp else ("disallowed_metric_kind_rssi" if a_sig and a_sig.metric_kind.casefold() in _DISALLOWED_AUDIO_METRIC_KINDS else "single_candidate")
            return _RankingResult(
                ordered_run_ids=(rec.candidate.run_id,),
                winner_reason="single_candidate",
                audio_comparable=a_comp,
                audio_skip_reason=skip,
            )

        # Step 1: Check if calibrated audio quality is comparable across ALL candidates.
        # If at least one candidate has a valid Smart STT score and another candidate is missing
        # audio ONLY because its active Smart STT stream has heard pure silence so far, synthesize
        # its quiet-floor score so short utterances (< min_quiet_ms) win cleanly on Tier 1 audio.
        audio_comparable = True
        audio_skip_reason: str | None = None
        ref_kind_scale: tuple[str, str] | None = None
        for rec in records:
            sig = rec.candidate.audio_metric
            if sig is not None and sig.is_valid() and sig.metric_kind.casefold() not in _DISALLOWED_AUDIO_METRIC_KINDS:
                ref_kind_scale = (sig.metric_kind, sig.scale_id)
                break

        effective_audio_by_run: dict[str, AudioQualitySignal] = {}
        ref_kind_scale_check: tuple[str, str] | None = None
        for rec in records:
            sig = rec.candidate.audio_metric
            if sig is None and ref_kind_scale is not None:
                floor_entry = self._active_audio_floor_by_sat.get(rec.candidate.satellite_key)
                if floor_entry is not None and (now - floor_entry[0]) <= 30.0:
                    sig = AudioQualitySignal(
                        score=round(floor_entry[1], 2),
                        metric_kind=ref_kind_scale[0],
                        calibrated=True,
                        scale_id=ref_kind_scale[1],
                    )
            if sig is None:
                audio_comparable = False
                audio_skip_reason = "missing_audio_signal"
                break
            if sig.metric_kind.casefold() in _DISALLOWED_AUDIO_METRIC_KINDS:
                audio_comparable = False
                audio_skip_reason = "disallowed_metric_kind_rssi"
                break
            if not sig.is_valid():
                audio_comparable = False
                audio_skip_reason = "uncalibrated_or_invalid_audio"
                break
            pair = (sig.metric_kind, sig.scale_id)
            if ref_kind_scale_check is None:
                ref_kind_scale_check = pair
            elif pair != ref_kind_scale_check:
                audio_comparable = False
                audio_skip_reason = "mismatched_audio_scale_or_kind"
                break
            effective_audio_by_run[rec.candidate.run_id] = sig

        def presence_rank(rec: _CandidateRecord) -> int:
            return self._presence_rank_for(rec.candidate.satellite_key, rec.candidate.presence_signal, now)

        def priority_of(rec: _CandidateRecord) -> int:
            sat_cfg = self._config.satellites.get(rec.candidate.satellite_key)
            return sat_cfg.priority if sat_cfg is not None else 0

        def onset_of(rec: _CandidateRecord) -> float:
            c = rec.candidate
            return c.onset_monotonic if c.onset_monotonic is not None else c.monotonic_arrival

        max_audio_score: float | None = None
        if audio_comparable:
            max_audio_score = max(
                effective_audio_by_run[rec.candidate.run_id].score
                for rec in records
                if rec.candidate.run_id in effective_audio_by_run
            )

        def sort_key(rec: _CandidateRecord) -> tuple[Any, ...]:
            eff_sig = effective_audio_by_run.get(rec.candidate.run_id)
            if audio_comparable and eff_sig is not None and max_audio_score is not None:
                gap = max_audio_score - eff_sig.score
                if gap <= self._config.audio_tie_epsilon:
                    audio_tier = 0
                    audio_key = 0.0
                else:
                    audio_tier = 1
                    audio_key = -eff_sig.score
            else:
                audio_tier = 0
                audio_key = 0.0
            return (
                audio_tier,
                audio_key,
                -presence_rank(rec),
                -priority_of(rec),
                onset_of(rec),
                rec.candidate.satellite_key,
                rec.candidate.run_id,
            )

        ordered = sorted(records, key=sort_key)
        winner, runner_up = ordered[0], ordered[1]

        # Determine human-readable winner_reason by comparing winner vs runner_up at each tier.
        w_eff = effective_audio_by_run.get(winner.candidate.run_id)
        r_eff = effective_audio_by_run.get(runner_up.candidate.run_id)
        if audio_comparable and w_eff and r_eff:
            if (w_eff.score - r_eff.score) > self._config.audio_tie_epsilon:
                reason = "calibrated_audio"
                return _RankingResult(tuple(r.candidate.run_id for r in ordered), reason, audio_comparable, audio_skip_reason)

        w_pres, r_pres = presence_rank(winner), presence_rank(runner_up)
        if w_pres != r_pres:
            reason = (
                "instant_occupancy_area"
                if w_pres == 3
                else ("fresh_presence_area" if w_pres == 2 else "fresh_presence_floor")
            )
        elif priority_of(winner) != priority_of(runner_up):
            reason = "configured_priority"
        elif onset_of(winner) != onset_of(runner_up):
            reason = "earliest_arrival"
        else:
            reason = "stable_id_fallback"

        return _RankingResult(tuple(r.candidate.run_id for r in ordered), reason, audio_comparable, audio_skip_reason)

    async def _notify_adapter_suppressed(
        self,
        candidate: ArbitrationCandidate,
        decision: ArbitrationDecision,
        group_key: str,
        now: float,
    ) -> None:
        if not hasattr(self._adapter, "cancel_run"):
            return
        try:
            await self._adapter.cancel_run(candidate, group_key, winner_run_id=decision.winner_run_id)
        except Exception as exc:
            async with self._lock:
                self._counters["gate_errors"] += 1
                self._gate_degraded_until[group_key] = now + self._config.fail_closed_gate_ttl_seconds
                self._gate_error_reasons[group_key] = type(exc).__name__

    def _record_immediate_decision_locked(
        self,
        candidate: ArbitrationCandidate,
        *,
        group_key: str | None,
        outcome: ArbitrationOutcome,
        admitted: bool,
        reason: str,
        events_out: list[VoiceRunEvent],
        now: float,
        winner_run_id: str | None = None,
        winner_satellite_key: str | None = None,
        winner_reason: str | None = None,
        audio_comparable: bool = False,
        audio_skip_reason: str | None = None,
        uncertainty_reason: str | None = None,
        cluster_id: str | None = None,
    ) -> ArbitrationDecision:
        session_id = candidate.session_id or f"arb-{candidate.run_id}"
        rec = _CandidateRecord(
            candidate=candidate,
            group_key=group_key or "",
            session_id=session_id,
            state=CandidateState.ADMISSION_GRANTED if admitted else CandidateState.SUPPRESSED_DUPLICATE,
            registered_at=now,
            cluster_id=cluster_id,
        )
        self._records[candidate.run_id] = rec
        self._evict_oldest_candidates_if_needed_locked()
        phase = "admitted" if admitted else ("suppressed" if outcome == ArbitrationOutcome.SUPPRESSED_DUPLICATE else "aborted")
        return self._finalize_record_decision_locked(
            rec,
            outcome=outcome,
            admitted=admitted,
            winner_run_id=winner_run_id,
            winner_satellite_key=winner_satellite_key,
            winner_reason=winner_reason,
            audio_comparable=audio_comparable,
            audio_skip_reason=audio_skip_reason,
            uncertainty_reason=uncertainty_reason,
            reason=reason,
            now=now,
            events_out=events_out,
            phase=phase,
        )

    def _finalize_record_decision_locked(
        self,
        rec: _CandidateRecord,
        *,
        outcome: ArbitrationOutcome,
        admitted: bool,
        reason: str,
        now: float,
        events_out: list[VoiceRunEvent],
        phase: str,
        winner_run_id: str | None = None,
        winner_satellite_key: str | None = None,
        winner_reason: str | None = None,
        audio_comparable: bool = False,
        audio_skip_reason: str | None = None,
        uncertainty_reason: str | None = None,
        shared_wake_confirmed: bool = False,
        command_conflict: bool = False,
        wake_id: str | None = None,
        evidence_basis: str = "",
    ) -> ArbitrationDecision:
        added_ms = max(0.0, (now - rec.registered_at) * 1000.0)
        self._latency_samples_ms.append(added_ms)
        cand_sig = rec.candidate.audio_metric
        audio_score = cand_sig.score if (cand_sig is not None and cand_sig.is_valid()) else None
        decision = ArbitrationDecision(
            run_id=rec.candidate.run_id,
            satellite_key=rec.candidate.satellite_key,
            group_key=rec.group_key or None,
            outcome=outcome,
            admitted=admitted,
            active_enforced=self.active_enforcement_enabled,
            winner_run_id=winner_run_id,
            winner_satellite_key=winner_satellite_key,
            winner_reason=winner_reason,
            audio_comparable=audio_comparable,
            audio_skip_reason=audio_skip_reason,
            uncertainty_reason=uncertainty_reason,
            added_latency_ms=round(added_ms, 3),
            reason=reason,
            cluster_id=rec.cluster_id,
            audio_score=audio_score,
            shared_wake_confirmed=shared_wake_confirmed,
            command_conflict=command_conflict,
            wake_id=wake_id,
            evidence_basis=evidence_basis,
        )
        rec.decision = decision
        if outcome == ArbitrationOutcome.REJECTED_STALE:
            rec.state = CandidateState.ABORTED
        elif outcome == ArbitrationOutcome.REJECTED_FAIL_CLOSED:
            rec.state = CandidateState.ABORTED

        self._history.append(
            {
                "run_id": decision.run_id,
                "satellite_key": decision.satellite_key,
                "group_key": decision.group_key,
                "outcome": decision.outcome.value,
                "admitted": decision.admitted,
                "active_enforced": decision.active_enforced,
                "winner_reason": decision.winner_reason,
                "winner_run_id": decision.winner_run_id,
                "winner_satellite_key": decision.winner_satellite_key,
                "arrival": rec.candidate.monotonic_arrival,
                "audio_kind": cand_sig.metric_kind if audio_score is not None else None,
                "audio_comparable": decision.audio_comparable,
                "audio_skip_reason": decision.audio_skip_reason,
                "audio_score": decision.audio_score,
                "uncertainty_reason": decision.uncertainty_reason,
                "added_latency_ms": decision.added_latency_ms,
                "monotonic_time": now,
                "reason": decision.reason,
            }
        )
        events_out.append(
            self._build_event(
                candidate=rec.candidate,
                session_id=rec.session_id,
                group_key=rec.group_key or None,
                phase=phase,
                outcome=outcome.value,
                reason=reason,
                now=now,
            )
        )
        return decision

    def _build_event(
        self,
        *,
        candidate: ArbitrationCandidate,
        session_id: str,
        group_key: str | None,
        phase: str,
        outcome: str | None,
        reason: str | None,
        now: float,
    ) -> VoiceRunEvent:
        quality = candidate.observation_quality if candidate.observation_quality in ("measured", "estimated", "unavailable") else "unavailable"
        return VoiceRunEvent(
            satelliteKey=opaque_satellite_key(self._config.entry_scope_id, candidate.satellite_key),
            sessionId=session_id,
            runId=candidate.run_id,
            sequence=candidate.sequence,
            phase=phase,
            monotonicTime=now,
            observedUtc=self._utc_now_fn(),
            quality=quality,
            profile=candidate.profile,
            arbitrationOutcome=outcome,
            groupKey=group_key,
            reason=reason,
        )

    async def _emit_events(self, events: list[VoiceRunEvent]) -> None:
        if not events or self._event_sink is None:
            return
        for ev in events:
            try:
                res = self._event_sink(ev)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                async with self._lock:
                    self._counters["sink_errors"] += 1

    def _evict_oldest_candidates_if_needed_locked(self) -> None:
        cap = max(1, self._config.max_active_candidates)
        while len(self._records) >= cap:
            oldest_id = next(iter(self._records))
            self._records.pop(oldest_id, None)

    def _prune_expired_locked(self, now: float) -> None:
        if self._recent_grants:
            kept = deque(
                g
                for g in self._recent_grants
                if now <= g.expires_at or self._is_active_listening_grant_locked(g, now)
            )
            self._recent_grants = kept
        grant_ttl = max(1.0, self._config.recent_grant_ttl_seconds * 2.0)
        expired_clusters = [
            cid for cid, cl in self._clusters.items() if cl.finalized and (now - cl.created_at) > grant_ttl
        ]
        for cid in expired_clusters:
            self._clusters.pop(cid, None)
        stale_records = [
            rid
            for rid, rec in self._records.items()
            if rec.state in (CandidateState.RELEASED, CandidateState.EXPIRED, CandidateState.SUPPRESSED_DUPLICATE, CandidateState.ABORTED)
            and (now - rec.registered_at) > grant_ttl
        ]
        for rid in stale_records:
            self._records.pop(rid, None)
