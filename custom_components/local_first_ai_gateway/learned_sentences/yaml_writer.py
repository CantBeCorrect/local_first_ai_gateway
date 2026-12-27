"""Managed Home Assistant custom_sentences YAML renderer, hassil validator, and atomic writer."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any

from .generalizer import ENGLISH_COLORS, GERMAN_COLORS
from .models import ApprovedRule, Recommendation
from .safety import is_safe_language_code

INTENT_TYPE = "LocalFirstGatewayLearnedAction"
MANAGED_FILENAME = "local_first_ai_gateway_learned.yaml"


def _q(value: str) -> str:
    """Safely double-quote a scalar string for valid YAML 1.2 without external dependencies."""
    return json.dumps(value, ensure_ascii=False)


def _referenced_lists(rules: list[ApprovedRule | Recommendation]) -> set[str]:
    lists: set[str] = set()
    for rule in rules:
        for sentence in rule.sentences:
            for list_name in (
                "lfag_pct",
                "lfag_temp",
                "lfag_color_en",
                "lfag_color_de",
                "lfag_dur_amount",
                "lfag_dur_unit_en",
                "lfag_dur_unit_de",
            ):
                if "{" + list_name + ":" in sentence:
                    lists.add(list_name)
    return lists


def build_intents_dict(
    language: str,
    rules: list[ApprovedRule | Recommendation],
    *,
    temp_min: int = 10,
    temp_max: int = 32,
) -> dict[str, Any]:
    """Build the Python dict matching Home Assistant custom_sentences YAML structure."""
    if not is_safe_language_code(language):
        raise ValueError(f"Unsafe language code: {language!r}")
    enabled_rules = [
        r for r in rules
        if r.language == language and getattr(r, "enabled", True) and r.sentences
    ]
    data_entries: list[dict[str, Any]] = []
    for rule in enabled_rules:
        rid = getattr(rule, "rule_id", None) or getattr(rule, "id")
        data_entries.append({
            "sentences": list(rule.sentences),
            "slots": {"rule_id": rid},
        })

    lists_block: dict[str, Any] = {}
    used = _referenced_lists(enabled_rules)
    if "lfag_pct" in used:
        lists_block["lfag_pct"] = {"range": {"type": "percentage", "from": 0, "to": 100}}
    if "lfag_temp" in used:
        lists_block["lfag_temp"] = {
            "range": {"type": "temperature", "from": int(temp_min), "to": int(temp_max), "step": 1, "fractions": "halves"}
        }
    if "lfag_color_en" in used:
        lists_block["lfag_color_en"] = {
            "values": [{"in": spoken, "out": canon} for spoken, canon in sorted(ENGLISH_COLORS.items())]
        }
    if "lfag_color_de" in used:
        lists_block["lfag_color_de"] = {
            "values": [{"in": spoken, "out": canon} for spoken, canon in sorted(GERMAN_COLORS.items())]
        }
    if "lfag_dur_amount" in used:
        lists_block["lfag_dur_amount"] = {"range": {"type": "number", "from": 1, "to": 1440}}
    if "lfag_dur_unit_en" in used:
        lists_block["lfag_dur_unit_en"] = {
            "values": [
                {"in": "second[s]", "out": 1},
                {"in": "minute[s]", "out": 60},
                {"in": "hour[s]", "out": 3600},
            ]
        }
    if "lfag_dur_unit_de" in used:
        lists_block["lfag_dur_unit_de"] = {
            "values": [
                {"in": "sekunde[n]", "out": 1},
                {"in": "minute[n]", "out": 60},
                {"in": "stunde[n]", "out": 3600},
            ]
        }

    doc: dict[str, Any] = {"language": language}
    if lists_block:
        doc["lists"] = lists_block
    doc["intents"] = {INTENT_TYPE: {"data": data_entries}}
    return doc


def render_yaml(
    language: str,
    rules: list[ApprovedRule | Recommendation],
    *,
    header: bool = True,
    temp_min: int = 10,
    temp_max: int = 32,
) -> str:
    """Render deterministic, human-readable Home Assistant custom_sentences YAML."""
    doc = build_intents_dict(language, rules, temp_min=temp_min, temp_max=temp_max)
    entries = doc["intents"][INTENT_TYPE]["data"]
    if not entries:
        return ""

    lines: list[str] = []
    if header:
        lines.append("# Managed by Local First AI Gateway — do not edit manually.")
        lines.append("# Updated automatically when learned sentences are approved, paused, or removed.")
    lines.append(f"language: {_q(doc['language'])}")

    if "lists" in doc:
        lines.append("")
        lines.append("lists:")
        for list_name, spec in doc["lists"].items():
            lines.append(f"  {list_name}:")
            if "range" in spec:
                lines.append("    range:")
                for k, v in spec["range"].items():
                    rendered = _q(v) if isinstance(v, str) else str(v)
                    lines.append(f"      {k}: {rendered}")
            elif "values" in spec:
                lines.append("    values:")
                for item in spec["values"]:
                    lines.append(f"      - in: {_q(str(item['in']))}")
                    out_val = item["out"]
                    out_str = _q(out_val) if isinstance(out_val, str) else str(out_val)
                    lines.append(f"        out: {out_str}")

    lines.append("")
    lines.append("intents:")
    lines.append(f"  {INTENT_TYPE}:")
    lines.append("    data:")
    for entry in entries:
        lines.append("      - sentences:")
        for sentence in entry["sentences"]:
            lines.append(f"          - {_q(sentence)}")
        lines.append("        slots:")
        lines.append(f"          rule_id: {_q(str(entry['slots']['rule_id']))}")

    return "\n".join(lines) + "\n"


def validate_with_hassil(
    language: str,
    rules: list[ApprovedRule | Recommendation],
    *,
    sample_checks: list[tuple[str, str]] | None = None,
    temp_min: int = 10,
    temp_max: int = 32,
) -> tuple[bool, str | None]:
    """Parse generated intents with hassil (if installed) and verify sample round-trips.

    sample_checks is an optional list of (sample_utterance, expected_rule_id).
    """
    try:
        from hassil import Intents, recognize_best
    except ImportError:
        return True, None

    try:
        doc = build_intents_dict(language, rules, temp_min=temp_min, temp_max=temp_max)
        if not doc["intents"][INTENT_TYPE]["data"]:
            return True, None
        intents = Intents.from_dict(doc)
    except Exception as exc:  # noqa: BLE001
        return False, f"hassil_parse_error:{exc}"

    for phrase, expected_id in sample_checks or ():
        try:
            recognized = recognize_best(phrase, intents, language=language)
        except Exception as exc:  # noqa: BLE001
            return False, f"hassil_match_error:{exc}"
        if recognized is None or recognized.intent.name != INTENT_TYPE:
            return False, f"sample_did_not_match:{phrase}"
        matched_id = recognized.entities.get("rule_id")
        if matched_id is None or str(matched_id.value) != expected_id:
            return False, f"sample_matched_wrong_rule:{phrase}"

    return True, None


def detect_builtin_collisions(language: str, sample_utterances: list[str]) -> list[str]:
    """Return warning strings if sample utterances already match built-in HA intents."""
    try:
        from hassil import Intents, recognize_best
        from home_assistant_intents import get_intents
    except ImportError:
        return []

    try:
        builtin_raw = get_intents(language)
        if not builtin_raw:
            return []
        builtin_intents = Intents.from_dict(builtin_raw)
    except Exception:  # noqa: BLE001
        return []

    warnings: list[str] = []
    for phrase in sample_utterances[:3]:
        try:
            rec = recognize_best(phrase, builtin_intents, language=language)
        except Exception:  # noqa: BLE001
            continue
        if rec is not None and rec.intent is not None:
            msg = f"overlaps_builtin:{rec.intent.name}"
            if msg not in warnings:
                warnings.append(msg)
    return warnings


def test_utterance_match(
    language: str,
    rules: list[ApprovedRule],
    utterance: str,
    *,
    temp_min: int = 10,
    temp_max: int = 32,
) -> dict[str, Any]:
    """Dry-run match an utterance against active rules using hassil (or exact fallback)."""
    enabled = [r for r in rules if r.language == language and r.enabled and r.sentences]
    if not enabled:
        return {"matched": False, "reason": "no_active_rules"}

    try:
        from hassil import Intents, recognize_best
    except ImportError:
        # Pure-Python exact fallback when hassil is unavailable in lightweight unit-test environments.
        norm = utterance.strip().casefold()
        for rule in enabled:
            for s in rule.sentences:
                stripped = s.replace("[please] ", "").replace("[bitte] ", "").strip().casefold()
                if norm == stripped or norm == f"please {stripped}" or norm == f"bitte {stripped}":
                    return {
                        "matched": True,
                        "rule_id": rule.rule_id,
                        "slots": {},
                        "display_pattern": rule.display_pattern,
                    }
        return {"matched": False, "reason": "no_match"}

    try:
        doc = build_intents_dict(language, enabled, temp_min=temp_min, temp_max=temp_max)
        intents = Intents.from_dict(doc)
        recognized = recognize_best(utterance, intents, language=language)
    except Exception as exc:  # noqa: BLE001
        return {"matched": False, "reason": f"match_error:{exc}"}

    if recognized is None or recognized.intent.name != INTENT_TYPE:
        return {"matched": False, "reason": "no_match"}

    slots = {k: v.value for k, v in recognized.entities.items() if k != "rule_id"}
    rid = str(recognized.entities["rule_id"].value) if "rule_id" in recognized.entities else None
    rule = next((r for r in enabled if r.rule_id == rid), None)
    return {
        "matched": bool(rule),
        "rule_id": rid,
        "slots": slots,
        "display_pattern": rule.display_pattern if rule else "",
    }


def custom_sentence_path(config_dir: str | Path, language: str) -> Path:
    if not is_safe_language_code(language):
        raise ValueError(f"Unsafe language code: {language!r}")
    return Path(config_dir) / "custom_sentences" / language / MANAGED_FILENAME


def write_managed_yaml_sync(config_dir: str | Path, language: str, content: str) -> tuple[str, bool]:
    """Atomically write or remove the managed custom_sentences file for one language.

    Returns (path_str, changed).
    """
    target = custom_sentence_path(config_dir, language)
    if not content.strip():
        if target.exists():
            target.unlink()
            return str(target), True
        return str(target), False

    if target.exists():
        try:
            if target.read_text(encoding="utf-8") == content:
                return str(target), False
        except OSError:
            pass

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".lfag_learned_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return str(target), True


def remove_all_managed_yaml_sync(config_dir: str | Path) -> list[str]:
    """Remove all integration-managed custom_sentences files across languages."""
    root = Path(config_dir) / "custom_sentences"
    removed_langs: list[str] = []
    if not root.is_dir():
        return removed_langs
    for child in root.iterdir():
        if not child.is_dir() or not is_safe_language_code(child.name):
            continue
        target = child / MANAGED_FILENAME
        if target.is_file():
            try:
                target.unlink()
                removed_langs.append(child.name)
            except OSError:
                pass
    return removed_langs
