"""Opt-in local/deferred LLM Advisor: proposes aliases, variant merges, and naming/STT tips.

Design rule (strictly enforced): the LLM ONLY proposes. Every proposal is validated by
deterministic code (safety.py, aliases.py, hassil) before being shown to the administrator,
and nothing is ever applied without one-click confirmation. All advisor requests use
local-only deferred inference (allow_cloud=False) so household data never leaves the LAN.
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..dynamic_entities.index import IndexSnapshot
from ..dynamic_entities.resolver import Policy, inherited_policies
from ..dynamic_entities.scope import ScopePolicy
from .aliases import check_alias_candidate
from .models import (
    AdvisorTip,
    AliasRecommendation,
    ApprovedRule,
    LearnedRuntimeConfig,
    ObservationRecord,
    Recommendation,
    canonical_digest,
)
from .safety import BLOCKED_SHORTCUT_DOMAINS, check_utterance_safety, normalize_language

ADVISOR_SYSTEM_PROMPT = """You help improve Home Assistant's local Assist voice recognition so fewer requests need an LLM.

You receive JSON with:
- "observations": recent voice phrases that fell back to the LLM and the verified Home Assistant actions they ran.
- "entities": safe, exposed Home Assistant entities with their names, areas, and current aliases.
- "existing_recommendations": pending sentence shortcuts already detected.
- "blocked": previously rejected items you must NOT suggest again.

Propose ONLY high-confidence improvements as strict JSON matching this exact schema (no markdown commentary outside the JSON):
{
  "aliases": [
    {
      "entity_id": "light.example",
      "alias": "short noun phrase literally present in the spoken phrase",
      "phrase": "exact spoken phrase from observations",
      "reason": "one short sentence"
    }
  ],
  "variant_merges": [
    {
      "recommendation_id": "existing pending recommendation id",
      "extra_phrases": ["up to 3 short natural plain-word phrasing variants without wildcards"],
      "reason": "one short sentence"
    }
  ],
  "tips": [
    {
      "title": "short actionable title",
      "detail": "1-2 sentences describing a naming conflict or STT transcription friction",
      "phrase": "optional example phrase from observations"
    }
  ]
}

Rules:
1. Prefer "aliases" whenever a single entity was missed only because the user called it by another name.
2. Every alias MUST literally appear inside the cited spoken phrase, contain only the noun phrase (no verbs), and use an entity_id from "entities".
3. Never invent new device actions, targets, wildcards, or templates.
4. Keep lists empty if no high-confidence improvement exists."""

_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def build_advisor_payload(
    observations: list[ObservationRecord],
    pending_recs: list[Recommendation],
    approved_rules: list[ApprovedRule],
    never_again: dict[str, dict[str, Any]],
    snapshot: IndexSnapshot | None,
    scope_policy: ScopePolicy,
    config: LearnedRuntimeConfig,
    *,
    now: float,
    is_exposed=None,
) -> dict[str, Any]:
    """Construct the strictly redacted local-only JSON input for the Advisor LLM."""
    cutoff = now - config.advisor_lookback_days * 86400
    recent = [
        o for o in observations
        if o.conflict_count == 0 and o.count > 0 and o.steps and o.last_seen >= cutoff
    ]
    recent.sort(key=lambda o: (-o.count, -o.last_seen))
    recent = recent[: config.advisor_max_phrases]

    obs_rows = [
        {
            "obs_id": o.obs_id,
            "language": o.language,
            "phrase": o.sample_utterances[-1] if o.sample_utterances else o.normalized,
            "count": o.count,
            "actions": [
                {"entity_id": s.entity_id, "entity_name": s.entity_name, "action": s.action, "params": s.params}
                for s in o.steps
            ],
        }
        for o in recent
    ]

    entity_rows: list[dict[str, Any]] = []
    if snapshot is not None:
        policies = inherited_policies(snapshot, scope_policy.config.protection_labels)
        referenced_eids = {s.entity_id for o in recent for s in o.steps}
        for rec in snapshot.sorted_records:
            if rec.entity_id not in referenced_eids:
                continue
            if is_exposed is not None and not is_exposed(rec):
                continue
            if rec.domain in BLOCKED_SHORTCUT_DOMAINS:
                continue
            if policies.get(rec.entity_id, Policy.NORMAL) >= Policy.PROTECTED:
                continue
            if scope_policy.is_private_entity(
                rec.entity_id,
                registry_id=rec.registry_id,
                unique_id=rec.unique_id,
                labels=rec.labels,
            ):
                continue
            entity_rows.append({
                "entity_id": rec.entity_id,
                "name": rec.name,
                "area": rec.area_name,
                "aliases": list(rec.aliases),
            })

    rec_rows = [
        {
            "recommendation_id": r.id,
            "language": r.language,
            "kind": r.kind,
            "pattern": r.display_pattern,
            "samples": r.sample_utterances[:3],
        }
        for r in pending_recs[:20]
    ]

    blocked_rows = [
        {"id": k, "pattern": v.get("display_pattern", ""), "kind": v.get("kind", "")}
        for k, v in list(never_again.items())[:30]
    ]

    return {
        "observations": obs_rows,
        "entities": entity_rows,
        "existing_recommendations": rec_rows,
        "already_approved_count": len(approved_rules),
        "blocked": blocked_rows,
    }


def parse_advisor_json(raw_text: str) -> dict[str, Any]:
    """Extract and parse the JSON object returned by the local Advisor model."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("empty_advisor_response")
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    else:
        first = text.find("{")
        last = text.rfind("}")
        if first != -1 and last > first:
            text = text[first : last + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("advisor_response_not_object")
    return parsed


def validate_advisor_output(
    parsed: dict[str, Any],
    observations: list[ObservationRecord],
    pending_recs: list[Recommendation],
    snapshot: IndexSnapshot | None,
    scope_policy: ScopePolicy,
    config: LearnedRuntimeConfig,
    *,
    dismissed_active_ids: set[str],
    never_again_ids: set[str],
    applied_alias_keys: set[tuple[str, str]],
    now: float,
    is_exposed=None,
) -> tuple[list[AliasRecommendation], dict[str, list[str]], list[AdvisorTip], list[str]]:
    """Deterministically validate every LLM advisor proposal.

    Returns (accepted_aliases, accepted_extra_variants_by_rec_id, accepted_tips, rejected_reasons).
    """
    accepted_aliases: list[AliasRecommendation] = []
    accepted_variants: dict[str, list[str]] = {}
    accepted_tips: list[AdvisorTip] = []
    rejected: list[str] = []

    obs_phrases = {
        u.casefold(): o
        for o in observations
        for u in ([*o.sample_utterances, o.normalized])
        if u
    }
    pending_by_id = {r.id: r for r in pending_recs}

    # 1. Validate proposed aliases
    seen_alias_ids: set[str] = set()
    for item in (parsed.get("aliases") or ())[:15]:
        if not isinstance(item, dict):
            continue
        eid = str(item.get("entity_id") or "").strip()
        raw_alias = str(item.get("alias") or "").strip()
        phrase = str(item.get("phrase") or "").strip()
        reason = str(item.get("reason") or "").strip()[:180]

        if not phrase or phrase.casefold() not in obs_phrases:
            rejected.append(f"alias {raw_alias!r}: cited phrase not in observations")
            continue
        obs = obs_phrases[phrase.casefold()]
        if not any(s.entity_id == eid for s in obs.steps):
            rejected.append(f"alias {raw_alias!r}: entity {eid} was not controlled by cited phrase")
            continue
        if raw_alias.casefold() not in phrase.casefold():
            rejected.append(f"alias {raw_alias!r}: alias does not literally appear in cited phrase")
            continue

        cleaned, err = check_alias_candidate(
            raw_alias,
            eid,
            snapshot,
            scope_policy,
            max_alias_length=config.max_alias_length,
            is_exposed=is_exposed,
        )
        if err or not cleaned:
            rejected.append(f"alias {raw_alias!r} -> {eid}: {err}")
            continue
        alias_key = (eid, cleaned.casefold())
        if alias_key in applied_alias_keys:
            rejected.append(f"alias {cleaned!r} -> {eid}: already applied")
            continue
        aid = "ali_" + canonical_digest({"eid": eid, "alias": cleaned.casefold()}, length=12)
        if aid in seen_alias_ids or aid in dismissed_active_ids or aid in never_again_ids:
            continue
        seen_alias_ids.add(aid)
        rec_obj = snapshot.records_by_id.get(eid) if snapshot else None
        accepted_aliases.append(
            AliasRecommendation(
                id=aid,
                entity_id=eid,
                entity_name=rec_obj.name if rec_obj else eid,
                alias=cleaned,
                language=obs.language,
                observations=obs.count,
                sample_utterances=[phrase],
                source="advisor_llm",
                reason=reason or f"Suggested by local Advisor from “{phrase}”.",
                last_seen=obs.last_seen,
            )
        )

    # 2. Validate extra phrasing variants for existing exact recommendations
    for item in (parsed.get("variant_merges") or ())[:10]:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("recommendation_id") or "").strip()
        rec = pending_by_id.get(rid)
        if rec is None or rec.kind != "exact":
            rejected.append(f"variant {rid!r}: unknown or non-exact recommendation")
            continue
        lang = normalize_language(rec.language)
        valid_variants: list[str] = []
        for raw_v in (item.get("extra_phrases") or ())[:3]:
            if not isinstance(raw_v, str):
                continue
            ok, err, norm_v, _ = check_utterance_safety(
                raw_v,
                lang,
                min_chars=config.min_utterance_chars,
                max_chars=config.max_utterance_chars,
                min_words=config.min_content_words,
            )
            if not ok:
                rejected.append(f"variant {raw_v!r}: {err}")
                continue
            if norm_v != rec.display_pattern and norm_v not in valid_variants:
                valid_variants.append(norm_v)
        if valid_variants:
            accepted_variants[rid] = valid_variants

    # 3. Validate read-only tips
    seen_tips: set[str] = set()
    for item in (parsed.get("tips") or ())[: max(0, config.advisor_max_tips)]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:100]
        detail = str(item.get("detail") or "").strip()[:280]
        phrase = str(item.get("phrase") or "").strip()[:140]
        if not title or not detail:
            continue
        tid = "tip_" + canonical_digest({"t": title.casefold(), "p": phrase.casefold()}, length=12)
        if tid in seen_tips or tid in dismissed_active_ids or tid in never_again_ids:
            continue
        seen_tips.add(tid)
        accepted_tips.append(
            AdvisorTip(
                id=tid,
                title=title,
                detail=detail,
                phrase=phrase,
                created_at=now,
            )
        )

    return accepted_aliases, accepted_variants, accepted_tips, rejected
