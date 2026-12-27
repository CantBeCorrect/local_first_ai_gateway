"""Deterministic entity alias extraction, strict ambiguity checks, and safe HA registry apply/undo."""
from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

from ..dynamic_entities.index import EntityRecord, IndexSnapshot
from ..dynamic_entities.resolver import Policy, inherited_policies
from ..dynamic_entities.scope import ScopePolicy
from .models import AliasRecommendation, AppliedAlias, LearnedRuntimeConfig, ObservationRecord, canonical_digest
from .safety import BLOCKED_SHORTCUT_DOMAINS, normalize_language

# Generic device nouns that must never become an alias for a single entity.
_GENERIC_ALIAS_STOPWORDS = frozenset({
    "light", "lights", "lamp", "lamps", "switch", "switches", "fan", "fans",
    "cover", "covers", "blind", "blinds", "thermostat", "heater", "heating",
    "tv", "television", "speaker", "music", "media", "device", "devices",
    "everything", "all", "room", "house", "home",
    "licht", "lichter", "lampe", "lampen", "schalter", "ventilator", "lüfter",
    "rollo", "rollos", "rollladen", "jalousie", "heizung", "thermostat",
    "fernseher", "lautsprecher", "musik", "gerät", "geräte", "alles", "raum", "zimmer",
})

_EN_ALIAS_PATTERNS = (
    re.compile(r"^(?:turn|switch)\s+(?:on|off)\s+(?:the\s+)?(.+?)(?:\s+(?:to|at|in|for|over)\s+.+)?$", re.IGNORECASE),
    re.compile(r"^(?:turn|switch)\s+(?:the\s+)?(.+?)\s+(?:on|off)(?:\s+(?:in|for|over)\s+.+)?$", re.IGNORECASE),
    re.compile(r"^(?:dim|brighten|set|change|toggle|open|close|start|stop|pause|play|mute|unmute)\s+(?:the\s+)?(.+?)(?:\s+(?:to|at|by|in|for|over)\s+.+)?$", re.IGNORECASE),
)

_DE_ALIAS_PATTERNS = (
    re.compile(r"^(?:schalte|mach|mache|stell|stelle)\s+(?:das|die|den|dem)?\s*(.+?)\s+(?:an|ein|aus)(?:\s+(?:in|für|fuer|über|ueber)\s+.+)?$", re.IGNORECASE),
    re.compile(r"^(?:dimme|dimm|stell|stelle|setze|ändere|aendere|öffne|oeffne|schließe|schliesse|starte|stoppe|pausiere)\s+(?:das|die|den|dem)?\s*(.+?)(?:\s+(?:auf|um|zu|in|für|fuer|über|ueber)\s+.+)?$", re.IGNORECASE),
)

_LEAD_ARTICLE_RE = re.compile(r"^(?:the|a|an|my|das|die|den|dem|ein|eine|einen|mein|meine|meinen)\s+", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")


def _norm_key(text: str) -> str:
    return _SPACE_RE.sub(" ", (text or "").strip().casefold())


def check_alias_candidate(
    alias: str,
    entity_id: str,
    snapshot: IndexSnapshot | None,
    scope_policy: ScopePolicy,
    *,
    max_alias_length: int = 40,
    is_exposed=None,
) -> tuple[str | None, str | None]:
    """Validate an alias strictly against live exposed entities and safety policies.

    Returns (cleaned_alias, None) on success or (None, error_reason) on rejection.
    """
    cleaned = _SPACE_RE.sub(" ", (alias or "").strip(" .,:;!?\"'`"))
    if not (2 <= len(cleaned) <= max_alias_length):
        return None, "invalid_alias_length"
    if not re.search(r"[^\W\d_]", cleaned):
        return None, "alias_missing_letters"
    key = _norm_key(cleaned)
    if key in _GENERIC_ALIAS_STOPWORDS:
        return None, "generic_alias_blocked"
    if snapshot is None:
        return None, "index_unavailable"

    target: EntityRecord | None = snapshot.records_by_id.get(entity_id)
    if target is None:
        return None, "entity_not_found"
    if is_exposed is not None and not is_exposed(target):
        return None, "entity_not_exposed"
    if target.domain in BLOCKED_SHORTCUT_DOMAINS:
        return None, f"blocked_domain:{target.domain}"

    policies = inherited_policies(snapshot, scope_policy.config.protection_labels)
    if policies.get(target.entity_id, Policy.NORMAL) >= Policy.PROTECTED:
        return None, "protected_entity"
    if scope_policy.is_private_entity(
        target.entity_id,
        registry_id=target.registry_id,
        unique_id=target.unique_id,
        labels=target.labels,
    ):
        return None, "private_entity"
    if target.entity_id in scope_policy.config.quarantined_entity_ids:
        return None, "quarantined_entity"

    own_names = {_norm_key(target.name)} | {_norm_key(a) for a in target.aliases}
    if key in own_names:
        return None, "entity_already_has_name_or_alias"

    # Reject ambiguity against every other visible/exposed entity name, alias, or area.
    for rec in snapshot.sorted_records:
        if rec.entity_id == target.entity_id:
            continue
        if is_exposed is not None and not is_exposed(rec):
            continue
        other_names = {_norm_key(rec.name)} | {_norm_key(a) for a in rec.aliases}
        if rec.area_name:
            other_names.add(_norm_key(rec.area_name))
        for aa in rec.area_aliases:
            other_names.add(_norm_key(aa))
        if key in other_names:
            return None, f"ambiguous_with:{rec.entity_id}"

    return cleaned, None


def extract_spoken_noun_phrase(normalized_utterance: str, language: str) -> str | None:
    """Extract the spoken device noun phrase from a standard EN/DE command utterance."""
    lang = normalize_language(language)
    patterns = _DE_ALIAS_PATTERNS if lang == "de" else _EN_ALIAS_PATTERNS
    for pat in patterns:
        m = pat.match(normalized_utterance)
        if not m:
            continue
        candidate = _LEAD_ARTICLE_RE.sub("", m.group(1).strip()).strip(" .,:;!?")
        candidate = _SPACE_RE.sub(" ", candidate)
        if candidate and len(candidate.split()) <= 5:
            return candidate
    return None


def build_deterministic_alias_recommendations(
    observations: list[ObservationRecord],
    snapshot: IndexSnapshot | None,
    scope_policy: ScopePolicy,
    applied_aliases: list[AppliedAlias],
    dismissed_active_ids: set[str],
    never_again_ids: set[str],
    config: LearnedRuntimeConfig,
    *,
    is_exposed=None,
) -> list[AliasRecommendation]:
    """Detect repeated missing entity aliases deterministically (zero LLM cost)."""
    if not config.allow_aliases or snapshot is None:
        return []

    applied_keys = {(a.entity_id, _norm_key(a.alias)) for a in applied_aliases}
    grouped: dict[tuple[str, str, str], list[ObservationRecord]] = defaultdict(list)

    for obs in observations:
        if obs.conflict_count > 0 or obs.count <= 0 or len(obs.steps) != 1:
            continue
        step = obs.steps[0]
        noun = extract_spoken_noun_phrase(obs.normalized, obs.language)
        if not noun:
            continue
        cleaned, err = check_alias_candidate(
            noun,
            step.entity_id,
            snapshot,
            scope_policy,
            max_alias_length=config.max_alias_length,
            is_exposed=is_exposed,
        )
        if err or not cleaned:
            continue
        if (step.entity_id, _norm_key(cleaned)) in applied_keys:
            continue
        grouped[(obs.language, step.entity_id, _norm_key(cleaned))].append(obs)

    results: list[AliasRecommendation] = []
    # Reject any alias noun that was mapped to multiple distinct entities across observations.
    entities_per_alias: dict[tuple[str, str], set[str]] = defaultdict(set)
    for lang, eid, alias_key in grouped:
        entities_per_alias[(lang, alias_key)].add(eid)

    for (lang, eid, alias_key), obs_list in grouped.items():
        if len(entities_per_alias[(lang, alias_key)]) > 1:
            continue
        total_obs = sum(o.count for o in obs_list)
        if total_obs < config.min_observations:
            continue
        rec = snapshot.records_by_id.get(eid)
        if rec is None:
            continue
        # Pick the most recent surface form of the noun.
        latest = max(obs_list, key=lambda o: o.last_seen)
        alias_text = extract_spoken_noun_phrase(latest.normalized, lang) or alias_key
        cleaned, err = check_alias_candidate(
            alias_text,
            eid,
            snapshot,
            scope_policy,
            max_alias_length=config.max_alias_length,
            is_exposed=is_exposed,
        )
        if err or not cleaned:
            continue
        aid = "ali_" + canonical_digest({"eid": eid, "alias": _norm_key(cleaned)}, length=12)
        if aid in dismissed_active_ids or aid in never_again_ids:
            continue
        samples: list[str] = []
        for o in sorted(obs_list, key=lambda x: x.last_seen, reverse=True):
            for u in o.sample_utterances:
                if u not in samples and len(samples) < 5:
                    samples.append(u)
        results.append(
            AliasRecommendation(
                id=aid,
                entity_id=eid,
                entity_name=rec.name,
                alias=cleaned,
                language=lang,
                observations=total_obs,
                sample_utterances=samples,
                source="deterministic",
                reason=f"Spoken phrase referred to {rec.name} as “{cleaned}”. Adding a native HA alias unlocks all built-in Assist commands for it.",
                last_seen=latest.last_seen,
            )
        )

    results.sort(key=lambda r: (-r.observations, -r.last_seen, r.id))
    return results


async def apply_ha_entity_alias(hass: Any, entity_id: str, alias: str) -> list[str]:
    """Safely add a spoken alias in Home Assistant's entity registry while preserving original name.

    Returns the previous list of text aliases for audit/undo.
    """
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is None:
        raise ValueError(f"Entity {entity_id} not found in registry.")

    raw_aliases = set(getattr(entry, "aliases", ()) or ())
    # Preserve every existing entry (including COMPUTED_NAME / None sentinel if present).
    prior_text = sorted(str(a) for a in raw_aliases if isinstance(a, str))
    updated_aliases = set(raw_aliases) | {alias}
    if hasattr(er, "COMPUTED_NAME") and not any(a == er.COMPUTED_NAME for a in updated_aliases):
        # Preserve original name matching whenever HA uses the COMPUTED_NAME sentinel.
        if not raw_aliases or any(a is None for a in raw_aliases):
            updated_aliases.add(er.COMPUTED_NAME)
    registry.async_update_entity(entity_id, aliases=updated_aliases)
    after = registry.async_get(entity_id)
    after_aliases = set(getattr(after, "aliases", ()) or ()) if after is not None else set()
    if alias not in after_aliases:
        raise ValueError("Home Assistant did not confirm the entity alias update.")
    return prior_text


async def remove_ha_entity_alias(hass: Any, entity_id: str, alias: str) -> bool:
    """Safely remove one previously applied alias from Home Assistant's entity registry."""
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is None:
        return False
    raw_aliases = set(getattr(entry, "aliases", ()) or ())
    key = _norm_key(alias)
    keep = {a for a in raw_aliases if not (isinstance(a, str) and _norm_key(a) == key)}
    if keep == raw_aliases:
        return False
    registry.async_update_entity(entity_id, aliases=keep)
    return True
