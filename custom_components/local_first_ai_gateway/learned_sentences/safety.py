"""Strict fail-closed safety, normalization, and eligibility checks for learned sentences."""
from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from ..dynamic_entities.actions import ALLOWED_ACTIONS, NON_IDEMPOTENT_ACTIONS, SENSITIVE_DOMAINS, SIDE_EFFECT_DOMAINS
from ..dynamic_entities.index import EntityRecord, IndexSnapshot
from ..dynamic_entities.resolver import Policy, identity, inherited_policies
from ..dynamic_entities.scope import ScopePolicy
from .models import LearnedActionStep

LANGUAGE_CODE_RE = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")
SAFE_HASSIL_FORBIDDEN_RE = re.compile(r"[{}<>\[\]()|\r\n\t`\\]")
OUTER_PUNCT_RE = re.compile(r"^[\s.,!?;:\"'`~-]+|[\s.,!?;:\"'`~-]+$")
SPACE_RE = re.compile(r"\s+")
PERCENT_SPACE_RE = re.compile(r"(\d)\s*%")

MAX_UTTERANCE_CHARS = 140
MIN_UTTERANCE_CHARS = 6
MIN_CONTENT_WORDS = 2
MAX_STEPS_PER_RULE = 5

# Discovery tools are allowed in the same turn (skipping discovery + control is a primary win).
ALLOWED_DISCOVERY_TOOLS = frozenset({"search_entities", "find_entities", "get_area_entities"})
CONTROL_TOOLS = frozenset({"control", "control_entities"})
DISQUALIFYING_TOOLS = frozenset({
    "get_entity_states",
    "get_states",
    "get_entity_history",
    "get_history",
    "get_todo_items",
    "get_calendar_events",
    "get_weather_forecast",
    "search_web",
    "undo",
    "manage_schedules",
})

# Domains blocked even if listed in ALLOWED_ACTIONS because their mutations are not safe repeatable shortcuts.
BLOCKED_SHORTCUT_DOMAINS = frozenset({
    *SENSITIVE_DOMAINS,
    "todo",
    "counter",
    "button",
    "input_button",
    "text",
    "input_text",
    "timer",
    "datetime",
    "input_datetime",
    "date",
    "time",
})

# Actions that carry non-idempotent caution badges (allowed with explicit user approval).
CAUTION_NON_IDEMPOTENT_ACTIONS = frozenset({
    "toggle",
    "media_play_pause",
    "media_next_track",
    "media_previous_track",
    "volume_up",
    "volume_down",
    "increase_speed",
    "decrease_speed",
})

# Conditional / absolute-wall-clock parameters that cannot safely be replayed verbatim.
DISALLOWED_CONTROL_ARGS = frozenset({
    "condition",
    "execute_at",
    "for_seconds",
    "expires_in_seconds",
    "reference",
    "operation",
})

_POLITENESS_PREFIX_RE = {
    "en": re.compile(r"^(?:please|could you(?: please)?|can you(?: please)?|would you(?: please)?)\s+", re.IGNORECASE),
    "de": re.compile(r"^(?:bitte|kannst du(?: bitte)?|könntest du(?: bitte)?|würdest du(?: bitte)?)\s+", re.IGNORECASE),
}
_POLITENESS_SUFFIX_RE = {
    "en": re.compile(r"\s+please$", re.IGNORECASE),
    "de": re.compile(r"\s+bitte$", re.IGNORECASE),
}

_QUESTION_LEAD_RE = re.compile(
    r"^(?:what|which|how|is|are|was|were|when|where|who|why|do|does|did|tell me|check|"
    r"welche[rsmn]?|wie|wann|wo|wer|warum|wieso|ist|sind|war|waren|hast|hat|sag mir|prüf(?:e)?)\b",
    re.IGNORECASE,
)

# Pronouns / follow-up words that imply hidden conversational context.
_ANAPHORA_RE = re.compile(
    r"\b(?:it|them|that|those|this one|that one|again|undo|revert|back to before|"
    r"es|ihm|ihn|ihr|das da|nochmal|noch mal|wieder|rückgängig|zurücksetzen)\b",
    re.IGNORECASE,
)

# Deictic room words that depend on which room satellite heard the command.
_DEICTIC_ROOM_RE = re.compile(
    r"\b(?:here|in here|this room|in this room|"
    r"hier|hier drin|hier drinnen|in diesem raum|dieses zimmer|in diesem zimmer)\b",
    re.IGNORECASE,
)

# Multi-clause markers hinting at a compound question/request.
_QUESTION_CLAUSE_RE = re.compile(
    r"\b(?:and tell me|and check|and what|and how|und sag mir|und prüf|und wie|und was)\b",
    re.IGNORECASE,
)


def normalize_language(raw: str | None, fallback: str = "en") -> str:
    """Normalize a Home Assistant language tag to a safe custom_sentences directory name."""
    candidate = (raw or "").strip().replace("_", "-")
    if not candidate:
        return fallback
    primary = candidate.split("-", 1)[0].lower()
    if len(primary) == 2 and primary.isalpha():
        return primary
    return fallback


def is_safe_language_code(lang: str) -> bool:
    return bool(lang and LANGUAGE_CODE_RE.match(lang))


def normalize_utterance(raw: str, language: str = "en") -> tuple[str, bool]:
    """Normalize raw user speech for grouping; returns (canonical_text, politeness_stripped)."""
    text = SPACE_RE.sub(" ", (raw or "").strip())
    text = OUTER_PUNCT_RE.sub("", text)
    text = PERCENT_SPACE_RE.sub(r"\1%", text)
    lowered = text.casefold()
    politeness = False
    lang = normalize_language(language)
    for regex in (_POLITENESS_PREFIX_RE.get(lang), _POLITENESS_SUFFIX_RE.get(lang)):
        if regex is None:
            continue
        new_text = regex.sub("", lowered).strip()
        if new_text != lowered:
            politeness = True
            lowered = new_text
    lowered = OUTER_PUNCT_RE.sub("", SPACE_RE.sub(" ", lowered))
    return lowered, politeness


def check_utterance_safety(
    raw: str,
    language: str = "en",
    *,
    min_chars: int = MIN_UTTERANCE_CHARS,
    max_chars: int = MAX_UTTERANCE_CHARS,
    min_words: int = MIN_CONTENT_WORDS,
) -> tuple[bool, str | None, str, bool]:
    """Validate whether an utterance is safe to learn.

    Returns (ok, rejection_reason, normalized_text, politeness_stripped).
    """
    if not isinstance(raw, str) or not raw.strip():
        return False, "empty_utterance", "", False
    stripped = raw.strip()
    if len(stripped) > max_chars:
        return False, "utterance_too_long", "", False
    if "?" in stripped:
        return False, "question_utterance", "", False
    if SAFE_HASSIL_FORBIDDEN_RE.search(stripped):
        return False, "unsafe_syntax_characters", "", False

    normalized, politeness = normalize_utterance(stripped, language)
    if len(normalized) < min_chars:
        return False, "utterance_too_short", normalized, politeness

    words = [w for w in normalized.split() if any(ch.isalnum() for ch in w)]
    if len(words) < min_words:
        return False, "too_few_words", normalized, politeness

    if _QUESTION_LEAD_RE.search(normalized) or _QUESTION_CLAUSE_RE.search(normalized):
        return False, "question_utterance", normalized, politeness

    if _ANAPHORA_RE.search(normalized):
        return False, "context_dependent_pronoun", normalized, politeness

    if _DEICTIC_ROOM_RE.search(normalized):
        return False, "deictic_room_reference", normalized, politeness

    return True, None, normalized, politeness


def check_turn_tools_safety(tool_names: list[str] | tuple[str, ...]) -> tuple[bool, str | None]:
    """Verify that the turn only ran control (and optional discovery) tools."""
    has_control = False
    for name in tool_names:
        if name in CONTROL_TOOLS:
            has_control = True
        elif name in ALLOWED_DISCOVERY_TOOLS:
            continue
        elif name in DISQUALIFYING_TOOLS:
            return False, f"disqualifying_tool:{name}"
        else:
            return False, f"unknown_tool:{name}"
    if not has_control:
        return False, "no_control_tool"
    return True, None


def extract_verified_steps(
    tool_name: str,
    tool_args: Mapping[str, Any],
    result: Mapping[str, Any],
    snapshot: IndexSnapshot | None,
    scope_policy: ScopePolicy,
    *,
    allow_scenes_scripts: bool = True,
    max_steps: int = MAX_STEPS_PER_RULE,
) -> tuple[list[LearnedActionStep] | None, list[str], str | None]:
    """Extract safe, verified LearnedActionStep list from a single control tool execution.

    Returns (steps_or_none, cautions, rejection_reason).
    """
    if tool_name not in CONTROL_TOOLS:
        return None, [], "not_control_tool"
    if not result.get("ok"):
        return None, [], "result_not_ok"
    if any(result.get(k) for k in ("truncated", "error", "replayed", "skipped", "next_action")):
        return None, [], "result_incomplete_or_replayed"

    counts = result.get("counts")
    if isinstance(counts, Mapping):
        if any(int(counts.get(k) or 0) > 0 for k in ("failed", "unknown", "skipped")):
            return None, [], "partial_or_failed_result"

    top_status = str(result.get("status") or "completed")
    if top_status not in ("completed", "scheduled", "running"):
        return None, [], f"unsupported_status:{top_status}"

    if any(k in tool_args for k in DISALLOWED_CONTROL_ARGS):
        return None, [], "disallowed_control_argument"

    if snapshot is None:
        return None, [], "index_unavailable"

    policies = inherited_policies(snapshot, scope_policy.config.protection_labels)
    rows = result.get("results")
    if not isinstance(rows, (list, tuple)) or not rows:
        return None, [], "missing_result_rows"
    if len(rows) > max_steps:
        return None, [], "too_many_targets"
    expected_eids = tool_args.get("entity_ids")
    if isinstance(expected_eids, (list, tuple)):
        unique_expected = {str(e).strip() for e in expected_eids if str(e).strip()}
        if unique_expected and len(rows) < len(unique_expected):
            return None, [], "partial_result_rows"
    if isinstance(counts, Mapping) and int(counts.get("planned") or 0) > len(rows):
        return None, [], "partial_result_rows"

    # Build a lookup of requested actions/params when v2 `actions` list is used.
    action_items = tool_args.get("actions") if isinstance(tool_args.get("actions"), list) else None
    top_action = tool_args.get("action")
    top_params = dict(tool_args.get("params") or {}) if isinstance(tool_args.get("params"), Mapping) else {}
    # v2 puts light/timing fields directly at top level too.
    for key in (
        "brightness_pct",
        "relative_brightness_pct",
        "color_name",
        "transition",
        "cycle_seconds",
        "delay_seconds",
        "off_after_seconds",
    ):
        if key in tool_args and key not in top_params:
            top_params[key] = tool_args[key]

    steps: list[LearnedActionStep] = []
    cautions: list[str] = []

    for row in rows:
        if not isinstance(row, Mapping):
            return None, [], "invalid_result_row"
        eid = str(row.get("entity_id") or "").strip()
        if not eid:
            return None, [], "missing_entity_id"

        rec: EntityRecord | None = snapshot.records_by_id.get(eid)
        if rec is None:
            return None, [], f"unknown_entity:{eid}"

        domain = rec.domain
        if domain in BLOCKED_SHORTCUT_DOMAINS or domain not in ALLOWED_ACTIONS:
            return None, [], f"blocked_domain:{domain}"

        if domain in SIDE_EFFECT_DOMAINS and not allow_scenes_scripts:
            return None, [], f"scenes_scripts_disabled:{domain}"

        # Protection label check (inherited across groups/devices).
        pol = policies.get(eid, Policy.NORMAL)
        if pol >= Policy.PROTECTED:
            return None, [], f"protected_entity:{pol.name.lower()}"

        # Private / quarantined fail-closed exclusion.
        if scope_policy.is_private_entity(
            rec.entity_id,
            registry_id=rec.registry_id,
            unique_id=rec.unique_id,
            labels=rec.labels,
        ):
            return None, [], "private_entity"
        if rec.entity_id in scope_policy.config.quarantined_entity_ids:
            return None, [], "quarantined_entity"

        # Determine exact action & params for this row.
        row_action = str(row.get("action") or top_action or "").strip()
        row_params = dict(top_params)
        if action_items and len(action_items) == len(rows):
            idx = len(steps)
            item = action_items[idx]
            if isinstance(item, Mapping):
                row_action = str(item.get("action") or row_action).strip()
                item_params = dict(item.get("params") or {}) if isinstance(item.get("params"), Mapping) else {}
                for key in ("brightness_pct", "relative_brightness_pct", "color_name", "transition", "cycle_seconds"):
                    if key in item and key not in item_params:
                        item_params[key] = item[key]
                for key in ("delay_seconds", "off_after_seconds"):
                    if key in tool_args and key not in item_params:
                        item_params[key] = tool_args[key]
                row_params = item_params
        elif action_items and len(action_items) == 1 and isinstance(action_items[0], Mapping):
            item = action_items[0]
            row_action = str(item.get("action") or row_action).strip()
            item_params = dict(item.get("params") or {}) if isinstance(item.get("params"), Mapping) else {}
            for key in ("brightness_pct", "relative_brightness_pct", "color_name", "transition", "cycle_seconds"):
                if key in item and key not in item_params:
                    item_params[key] = item[key]
            for key in ("delay_seconds", "off_after_seconds"):
                if key in tool_args and key not in item_params:
                    item_params[key] = tool_args[key]
            row_params = item_params

        if not row_action or row_action not in ALLOWED_ACTIONS.get(domain, ()):
            return None, [], f"disallowed_action:{domain}.{row_action}"
        if row_action == "cancel_scheduled":
            return None, [], "disallowed_action:cancel_scheduled"
        if row_action in NON_IDEMPOTENT_ACTIONS and row_action not in CAUTION_NON_IDEMPOTENT_ACTIONS:
            return None, [], f"non_idempotent_blocked:{row_action}"

        # Verification gate: immediate controls must be explicitly service_accepted AND state_verified.
        row_status = str(row.get("status") or top_status)
        if row_status not in ("completed", "scheduled", "running"):
            return None, [], f"row_status_not_verified:{row_status}"
        if row.get("service_accepted") is not True:
            return None, [], "service_not_accepted"
        if row_status == "completed" and domain not in SIDE_EFFECT_DOMAINS:
            if row.get("state_verified") is not True:
                return None, [], "state_not_verified"

        if domain in SIDE_EFFECT_DOMAINS and "side_effect_domain" not in cautions:
            cautions.append("side_effect_domain")
        if row_action in CAUTION_NON_IDEMPOTENT_ACTIONS and "non_idempotent" not in cautions:
            cautions.append("non_idempotent")
        if rec.is_group and "group_target" not in cautions:
            cautions.append("group_target")

        steps.append(
            LearnedActionStep(
                entity_id=rec.entity_id,
                entity_identity=identity(rec),
                entity_name=rec.name,
                domain=domain,
                action=row_action,
                params=_clean_step_params(row_params),
                explicit=True,
            )
        )

    if len(steps) > 1 and "multi_action" not in cautions:
        cautions.append("multi_action")
    return steps, cautions, None


def _clean_step_params(params: Mapping[str, Any]) -> dict[str, Any]:
    """Retain only JSON-serializable primitive/list parameter values in canonical form."""
    cleaned: dict[str, Any] = {}
    for key in sorted(params.keys()):
        val = params[key]
        if val is None:
            continue
        if isinstance(val, bool):
            cleaned[key] = val
        elif isinstance(val, int):
            cleaned[key] = val
        elif isinstance(val, float):
            # Normalize integral floats (e.g. 30.0 -> 30) unless it's volume_level.
            if key != "volume_level" and val.is_integer():
                cleaned[key] = int(val)
            else:
                cleaned[key] = round(val, 4)
        elif isinstance(val, str):
            cleaned[key] = val.strip()
        elif isinstance(val, (list, tuple)) and all(isinstance(x, (int, float, str)) for x in val):
            cleaned[key] = list(val)
    return cleaned


def validate_step_live(
    step: LearnedActionStep,
    snapshot: IndexSnapshot | None,
    scope_policy: ScopePolicy,
    *,
    is_visible,
    can_control,
    allow_scenes_scripts: bool = True,
) -> tuple[bool, str | None]:
    """Re-validate a stored step against live HA entity identity, exposure, permissions, and protection labels."""
    if snapshot is None:
        return False, "index_unavailable"
    rec = snapshot.records_by_id.get(step.entity_id)
    if rec is None:
        return False, "entity_missing"
    if step.entity_identity and identity(rec) != step.entity_identity:
        return False, "entity_identity_changed"
    if rec.domain != step.domain:
        return False, "entity_domain_changed"
    if rec.domain in BLOCKED_SHORTCUT_DOMAINS or rec.domain not in ALLOWED_ACTIONS:
        return False, "domain_blocked"
    if rec.domain in SIDE_EFFECT_DOMAINS and not allow_scenes_scripts:
        return False, "scenes_scripts_disabled"
    if step.action not in ALLOWED_ACTIONS.get(rec.domain, ()):
        return False, "action_blocked"
    policies = inherited_policies(snapshot, scope_policy.config.protection_labels)
    pol = policies.get(rec.entity_id, Policy.NORMAL)
    if pol >= Policy.PROTECTED:
        return False, f"entity_policy:{pol.name.lower()}"
    if scope_policy.is_private_entity(
        rec.entity_id,
        registry_id=rec.registry_id,
        unique_id=rec.unique_id,
        labels=rec.labels,
    ):
        return False, "entity_became_private"
    if rec.entity_id in scope_policy.config.quarantined_entity_ids:
        return False, "entity_quarantined"
    if not is_visible(rec):
        return False, "entity_not_exposed_or_visible"
    if not can_control(rec):
        return False, "control_permission_denied"
    return True, None
