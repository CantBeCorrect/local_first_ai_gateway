"""Serializable data models and runtime configuration for learned Home Assistant Assist sentences."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import json
from typing import Any


def canonical_digest(payload: Any, *, length: int = 16) -> str:
    """Stable short hex digest for action signatures and rule identifiers."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:length]


def _clamp_int(raw: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(raw, bool):
        return default
    try:
        return max(lo, min(hi, int(raw)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class LearnedRuntimeConfig:
    """All runtime tuning parameters for learned sentences, backed by HA integration entities."""

    enabled: bool = True
    min_observations: int = 2
    allow_scenes_scripts: bool = True
    allow_parameterized: bool = True
    allow_aliases: bool = True
    max_alias_length: int = 40
    dismiss_snooze_days: int = 14
    observation_retention_days: int = 60
    max_observations: int = 500
    max_approved_rules: int = 100
    max_steps_per_rule: int = 5
    min_content_words: int = 2
    min_utterance_chars: int = 6
    max_utterance_chars: int = 140
    turn_commit_delay_ms: int = 1500
    temp_min: int = 10
    temp_max: int = 32
    advisor_enabled: bool = False
    advisor_hour: int = 4
    advisor_lookback_days: int = 14
    advisor_max_phrases: int = 40
    advisor_max_tips: int = 3
    advisor_wait_seconds: int = 14400
    advisor_wake_at_deadline: bool = False

    @classmethod
    def from_options(cls, options: Mapping[str, Any] | None) -> "LearnedRuntimeConfig":
        raw = options or {}
        t_min = _clamp_int(raw.get("learned_sentences_temp_min", 10), 10, 0, 25)
        t_max = _clamp_int(raw.get("learned_sentences_temp_max", 32), 32, 20, 45)
        if t_max <= t_min:
            t_max = min(45, t_min + 5)
        min_chars = _clamp_int(raw.get("learned_sentences_min_utterance_chars", 6), 6, 3, 40)
        max_chars = _clamp_int(raw.get("learned_sentences_max_utterance_chars", 140), 140, 40, 300)
        if max_chars <= min_chars:
            max_chars = max(40, min_chars + 20)
        return cls(
            enabled=bool(raw.get("learned_sentences_enabled", True)),
            min_observations=_clamp_int(raw.get("learned_sentences_min_observations", 2), 2, 1, 10),
            allow_scenes_scripts=bool(raw.get("learned_sentences_allow_scenes_scripts", True)),
            allow_parameterized=bool(raw.get("learned_sentences_allow_parameterized", True)),
            allow_aliases=bool(raw.get("learned_sentences_allow_aliases", True)),
            max_alias_length=_clamp_int(raw.get("learned_sentences_max_alias_length", 40), 40, 10, 80),
            dismiss_snooze_days=_clamp_int(raw.get("learned_sentences_dismiss_snooze_days", 14), 14, 1, 365),
            observation_retention_days=_clamp_int(raw.get("learned_sentences_observation_retention_days", 60), 60, 1, 365),
            max_observations=_clamp_int(raw.get("learned_sentences_max_observations", 500), 500, 50, 2000),
            max_approved_rules=_clamp_int(raw.get("learned_sentences_max_approved_rules", 100), 100, 10, 500),
            max_steps_per_rule=_clamp_int(raw.get("learned_sentences_max_steps_per_rule", 5), 5, 1, 20),
            min_content_words=_clamp_int(raw.get("learned_sentences_min_content_words", 2), 2, 1, 6),
            min_utterance_chars=min_chars,
            max_utterance_chars=max_chars,
            turn_commit_delay_ms=_clamp_int(raw.get("learned_sentences_turn_commit_delay_ms", 1500), 1500, 250, 10000),
            temp_min=t_min,
            temp_max=t_max,
            advisor_enabled=bool(raw.get("learned_sentences_advisor_enabled", False)),
            advisor_hour=_clamp_int(raw.get("learned_sentences_advisor_hour", 4), 4, -1, 23),
            advisor_lookback_days=_clamp_int(raw.get("learned_sentences_advisor_lookback_days", 14), 14, 1, 90),
            advisor_max_phrases=_clamp_int(raw.get("learned_sentences_advisor_max_phrases", 40), 40, 5, 100),
            advisor_max_tips=_clamp_int(raw.get("learned_sentences_advisor_max_tips", 3), 3, 0, 10),
            advisor_wait_seconds=_clamp_int(raw.get("learned_sentences_advisor_wait_seconds", 14400), 14400, 300, 86400),
            advisor_wake_at_deadline=bool(raw.get("learned_sentences_advisor_wake_at_deadline", False)),
        )


@dataclass(slots=True)
class LearnedActionStep:
    """Single resolved, verified device action in a learned shortcut."""

    entity_id: str
    entity_identity: str
    entity_name: str
    domain: str
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    slot_bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    explicit: bool = True

    def canonical_exact_key(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_identity": self.entity_identity,
            "domain": self.domain,
            "action": self.action,
            "params": self.params,
        }

    def canonical_skeleton_key(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_identity": self.entity_identity,
            "domain": self.domain,
            "action": self.action,
            "param_keys": sorted(self.params.keys()),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_identity": self.entity_identity,
            "entity_name": self.entity_name,
            "domain": self.domain,
            "action": self.action,
            "params": dict(self.params),
            "slot_bindings": {k: dict(v) for k, v in self.slot_bindings.items()},
            "explicit": bool(self.explicit),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "LearnedActionStep":
        return cls(
            entity_id=str(raw["entity_id"]),
            entity_identity=str(raw.get("entity_identity", "")),
            entity_name=str(raw.get("entity_name", raw["entity_id"])),
            domain=str(raw["domain"]),
            action=str(raw["action"]),
            params=dict(raw.get("params") or {}),
            slot_bindings={str(k): dict(v) for k, v in (raw.get("slot_bindings") or {}).items()},
            explicit=bool(raw.get("explicit", True)),
        )


@dataclass(slots=True)
class ObservationRecord:
    """Aggregated history for one normalized spoken phrase in a language."""

    obs_id: str
    language: str
    normalized: str
    politeness_seen: bool = False
    sample_utterances: list[str] = field(default_factory=list)
    action_signature: str = ""
    steps: list[LearnedActionStep] = field(default_factory=list)
    count: int = 0
    conflict_count: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0
    cautions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "obs_id": self.obs_id,
            "language": self.language,
            "normalized": self.normalized,
            "politeness_seen": self.politeness_seen,
            "sample_utterances": list(self.sample_utterances),
            "action_signature": self.action_signature,
            "steps": [s.to_dict() for s in self.steps],
            "count": self.count,
            "conflict_count": self.conflict_count,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "cautions": list(self.cautions),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ObservationRecord":
        return cls(
            obs_id=str(raw["obs_id"]),
            language=str(raw["language"]),
            normalized=str(raw["normalized"]),
            politeness_seen=bool(raw.get("politeness_seen", False)),
            sample_utterances=[str(s) for s in (raw.get("sample_utterances") or ())][:5],
            action_signature=str(raw.get("action_signature", "")),
            steps=[LearnedActionStep.from_dict(s) for s in (raw.get("steps") or ())],
            count=int(raw.get("count", 0)),
            conflict_count=int(raw.get("conflict_count", 0)),
            first_seen=float(raw.get("first_seen", 0.0)),
            last_seen=float(raw.get("last_seen", 0.0)),
            cautions=[str(c) for c in (raw.get("cautions") or ())],
        )


@dataclass(slots=True)
class Recommendation:
    """Candidate sentence shortcut ready for one-click administrator review."""

    id: str
    kind: str  # "exact" | "template"
    language: str
    sentences: list[str]
    display_pattern: str
    slots: list[dict[str, Any]]
    steps: list[LearnedActionStep]
    observations: int
    sample_utterances: list[str]
    cautions: list[str] = field(default_factory=list)
    collision_warnings: list[str] = field(default_factory=list)
    yaml_preview: str = ""
    last_seen: float = 0.0
    source_obs_ids: list[str] = field(default_factory=list)
    advisor_variants: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "language": self.language,
            "sentences": list(self.sentences),
            "display_pattern": self.display_pattern,
            "slots": [dict(s) for s in self.slots],
            "steps": [s.to_dict() for s in self.steps],
            "observations": self.observations,
            "sample_utterances": list(self.sample_utterances),
            "cautions": list(self.cautions),
            "collision_warnings": list(self.collision_warnings),
            "yaml_preview": self.yaml_preview,
            "last_seen": self.last_seen,
            "source_obs_ids": list(self.source_obs_ids),
            "advisor_variants": list(self.advisor_variants),
        }


@dataclass(slots=True)
class AliasRecommendation:
    """Candidate native Home Assistant entity alias ready for one-click approval."""

    id: str
    entity_id: str
    entity_name: str
    alias: str
    language: str
    observations: int
    sample_utterances: list[str] = field(default_factory=list)
    source: str = "deterministic"  # "deterministic" | "advisor_llm"
    reason: str = ""
    last_seen: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "alias",
            "entity_id": self.entity_id,
            "entity_name": self.entity_name,
            "alias": self.alias,
            "language": self.language,
            "observations": self.observations,
            "sample_utterances": list(self.sample_utterances),
            "source": self.source,
            "reason": self.reason,
            "last_seen": self.last_seen,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AliasRecommendation":
        return cls(
            id=str(raw["id"]),
            entity_id=str(raw["entity_id"]),
            entity_name=str(raw.get("entity_name", raw["entity_id"])),
            alias=str(raw["alias"]),
            language=str(raw.get("language", "en")),
            observations=int(raw.get("observations", 1)),
            sample_utterances=[str(s) for s in (raw.get("sample_utterances") or ())][:5],
            source=str(raw.get("source", "advisor_llm")),
            reason=str(raw.get("reason", "")),
            last_seen=float(raw.get("last_seen", 0.0)),
        )


@dataclass(slots=True)
class AppliedAlias:
    """Auditable record of a native HA entity alias applied via one-click approval (supports Undo)."""

    id: str
    entity_id: str
    entity_name: str
    alias: str
    applied_at: float = 0.0
    source: str = "deterministic"
    prior_aliases: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "entity_id": self.entity_id,
            "entity_name": self.entity_name,
            "alias": self.alias,
            "applied_at": self.applied_at,
            "source": self.source,
            "prior_aliases": list(self.prior_aliases),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AppliedAlias":
        return cls(
            id=str(raw["id"]),
            entity_id=str(raw["entity_id"]),
            entity_name=str(raw.get("entity_name", raw["entity_id"])),
            alias=str(raw["alias"]),
            applied_at=float(raw.get("applied_at", 0.0)),
            source=str(raw.get("source", "deterministic")),
            prior_aliases=[str(a) for a in (raw.get("prior_aliases") or ())],
        )


@dataclass(slots=True)
class AdvisorTip:
    """Read-only naming or transcription advice proposed by the local Advisor LLM."""

    id: str
    title: str
    detail: str
    phrase: str = ""
    created_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "tip",
            "title": self.title,
            "detail": self.detail,
            "phrase": self.phrase,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AdvisorTip":
        return cls(
            id=str(raw["id"]),
            title=str(raw["title"]),
            detail=str(raw["detail"]),
            phrase=str(raw.get("phrase", "")),
            created_at=float(raw.get("created_at", 0.0)),
        )


@dataclass(slots=True)
class ApprovedRule:
    """Administrator-approved Home Assistant custom sentence shortcut."""

    rule_id: str
    source_id: str
    kind: str  # "exact" | "template"
    language: str
    sentences: list[str]
    display_pattern: str
    slots: list[dict[str, Any]]
    steps: list[LearnedActionStep]
    cautions: list[str] = field(default_factory=list)
    enabled: bool = True
    approved_at: float = 0.0
    hit_count: int = 0
    last_hit_at: float | None = None
    stale_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "source_id": self.source_id,
            "kind": self.kind,
            "language": self.language,
            "sentences": list(self.sentences),
            "display_pattern": self.display_pattern,
            "slots": [dict(s) for s in self.slots],
            "steps": [s.to_dict() for s in self.steps],
            "cautions": list(self.cautions),
            "enabled": bool(self.enabled),
            "approved_at": self.approved_at,
            "hit_count": self.hit_count,
            "last_hit_at": self.last_hit_at,
            "stale_reason": self.stale_reason,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ApprovedRule":
        return cls(
            rule_id=str(raw["rule_id"]),
            source_id=str(raw.get("source_id", raw["rule_id"])),
            kind=str(raw.get("kind", "exact")),
            language=str(raw["language"]),
            sentences=[str(s) for s in (raw.get("sentences") or ())],
            display_pattern=str(raw.get("display_pattern", "")),
            slots=[dict(s) for s in (raw.get("slots") or ())],
            steps=[LearnedActionStep.from_dict(s) for s in (raw.get("steps") or ())],
            cautions=[str(c) for c in (raw.get("cautions") or ())],
            enabled=bool(raw.get("enabled", True)),
            approved_at=float(raw.get("approved_at", 0.0)),
            hit_count=int(raw.get("hit_count", 0)),
            last_hit_at=float(raw["last_hit_at"]) if raw.get("last_hit_at") is not None else None,
            stale_reason=str(raw["stale_reason"]) if raw.get("stale_reason") else None,
        )
