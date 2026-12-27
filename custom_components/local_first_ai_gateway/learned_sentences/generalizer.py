"""Exact-phrase clustering and deterministic EN/DE parameterized template generalizer."""
from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

from ..dynamic_entities.actions import _GERMAN_LIGHT_COLORS
from .models import ApprovedRule, LearnedActionStep, ObservationRecord, Recommendation, canonical_digest
from .safety import MIN_CONTENT_WORDS, normalize_language

PERCENT_PARAMS = frozenset({"brightness_pct", "percentage", "position", "tilt_position"})
DURATION_PARAMS = frozenset({"delay_seconds", "off_after_seconds", "transition", "cycle_seconds"})
TEMPERATURE_PARAM = "temperature"
VOLUME_PARAM = "volume_level"
COLOR_PARAM = "color_name"

SUPPORTED_TEMPLATE_PARAMS = (
    PERCENT_PARAMS | DURATION_PARAMS | {TEMPERATURE_PARAM, VOLUME_PARAM, COLOR_PARAM}
)

# Curated English color vocabulary supported by HA light color_name.
ENGLISH_COLORS: dict[str, str] = {
    "red": "red",
    "dark red": "darkred",
    "crimson": "crimson",
    "orange": "orange",
    "yellow": "yellow",
    "gold": "gold",
    "green": "green",
    "dark green": "darkgreen",
    "light green": "lightgreen",
    "lime": "lime",
    "cyan": "cyan",
    "turquoise": "turquoise",
    "teal": "teal",
    "blue": "blue",
    "light blue": "lightblue",
    "dark blue": "darkblue",
    "sky blue": "skyblue",
    "indigo": "indigo",
    "purple": "purple",
    "violet": "violet",
    "magenta": "magenta",
    "pink": "pink",
    "white": "white",
    "warm white": "antiquewhite",
    "cool white": "aliceblue",
    "cold white": "aliceblue",
    "daylight": "white",
}

# German spoken color tokens -> canonical HA color_name (aligned with actions._GERMAN_LIGHT_COLORS).
GERMAN_COLORS: dict[str, str] = {
    "rot": "red",
    "dunkelrot": "darkred",
    "hellrot": "lightcoral",
    "orange": "orange",
    "gelb": "yellow",
    "hellgelb": "lightyellow",
    "gold": "gold",
    "gruen": "green",
    "grün": "green",
    "hellgruen": "lightgreen",
    "hellgrün": "lightgreen",
    "dunkelgruen": "darkgreen",
    "dunkelgrün": "darkgreen",
    "blau": "blue",
    "hellblau": "lightblue",
    "dunkelblau": "darkblue",
    "himmelblau": "skyblue",
    "tuerkis": "turquoise",
    "türkis": "turquoise",
    "cyan": "cyan",
    "violett": "violet",
    "lila": "purple",
    "rosa": "pink",
    "pink": "pink",
    "weiss": "white",
    "weiß": "white",
    "warmweiss": "antiquewhite",
    "warmweiß": "antiquewhite",
    "warm weiss": "antiquewhite",
    "warm weiß": "antiquewhite",
    "kaltweiss": "aliceblue",
    "kaltweiß": "aliceblue",
    "kalt weiss": "aliceblue",
    "kalt weiß": "aliceblue",
    "tageslicht": "white",
    "neutralweiss": "white",
    "neutralweiß": "white",
}

# Spoken number words (0..100 common values) for deterministic span alignment when STT outputs words.
_EN_NUM_WORDS: dict[str, int] = {
    "zero": 0, "one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "fifteen": 15, "twenty": 20, "twenty five": 25, "twenty-five": 25, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "seventy five": 75,
    "seventy-five": 75, "eighty": 80, "ninety": 90, "hundred": 100, "one hundred": 100,
}
_DE_NUM_WORDS: dict[str, int] = {
    "null": 0, "eins": 1, "ein": 1, "eine": 1, "einer": 1, "einem": 1, "zwei": 2, "drei": 3,
    "vier": 4, "fünf": 5, "fuenf": 5, "sechs": 6, "sieben": 7, "acht": 8, "neun": 9,
    "zehn": 10, "elf": 11, "zwölf": 12, "zwoelf": 12, "fünfzehn": 15, "fuenfzehn": 15,
    "zwanzig": 20, "fünfundzwanzig": 25, "dreißig": 30, "dreissig": 30, "vierzig": 40,
    "fünfzig": 50, "fuenfzig": 50, "sechzig": 60, "siebzig": 70, "fünfundsiebzig": 75,
    "achtzig": 80, "neunzig": 90, "hundert": 100, "einhundert": 100,
}

_DURATION_UNITS: dict[str, list[tuple[str, int]]] = {
    "en": [
        ("seconds", 1), ("second", 1), ("secs", 1), ("sec", 1),
        ("minutes", 60), ("minute", 60), ("mins", 60), ("min", 60),
        ("hours", 3600), ("hour", 3600), ("hrs", 3600), ("hr", 3600),
    ],
    "de": [
        ("sekunden", 1), ("sekunde", 1), ("sek", 1),
        ("minuten", 60), ("minute", 60), ("min", 60),
        ("stunden", 3600), ("stunde", 3600), ("std", 3600),
    ],
}

_POLITENESS_WRAPPER: dict[str, str] = {
    "en": "[please] ",
    "de": "[bitte] ",
}


def color_map_for_language(language: str) -> dict[str, str]:
    lang = normalize_language(language)
    if lang == "de":
        merged = dict(_GERMAN_LIGHT_COLORS)
        merged.update(GERMAN_COLORS)
        return merged
    return dict(ENGLISH_COLORS)


def _politeness_sentence(core: str, language: str) -> str:
    prefix = _POLITENESS_WRAPPER.get(normalize_language(language), "")
    return f"{prefix}{core}" if prefix else core


def _percent_suffix_pattern(language: str) -> str:
    lang = normalize_language(language)
    if lang == "de":
        return "([ ]%| prozent)"
    return "([ ]%| percent)"


def _find_unique_span(text: str, pattern: str) -> tuple[int, int] | None:
    matches = list(re.finditer(pattern, text, flags=re.IGNORECASE))
    if len(matches) != 1:
        return None
    return matches[0].start(), matches[0].end()


def _match_percent_span(text: str, expected_int: int, language: str) -> tuple[tuple[int, int], bool] | None:
    """Locate an exact percentage token (e.g. '30%', '30 percent', 'thirty percent').

    Returns ((start, end), had_percent_unit) or None.
    """
    lang = normalize_language(language)
    unit_word = "prozent" if lang == "de" else "percent"
    num_words = _DE_NUM_WORDS if lang == "de" else _EN_NUM_WORDS
    word_forms = [w for w, v in num_words.items() if v == expected_int and w not in ("a", "an", "ein", "eine")]

    # First try explicit unit patterns (number + % or percent/prozent).
    digit_with_unit = rf"(?<!\w){expected_int}(?:\s*%(?!\w)|\s+{unit_word}\b)"
    span = _find_unique_span(text, digit_with_unit)
    if span is not None:
        return span, True
    for word in word_forms:
        word_with_unit = rf"(?<!\w){re.escape(word)}\s+{unit_word}\b"
        span = _find_unique_span(text, word_with_unit)
        if span is not None:
            return span, True

    # Fallback: bare integer token (e.g., "dim desk lamp to 30").
    bare_digit = rf"(?<!\w){expected_int}(?!\w)"
    span = _find_unique_span(text, bare_digit)
    if span is not None:
        return span, False
    for word in word_forms:
        bare_word = rf"(?<!\w){re.escape(word)}(?!\w)"
        span = _find_unique_span(text, bare_word)
        if span is not None:
            return span, False
    return None


def _match_temperature_span(text: str, expected: float, *, temp_min: int = 10, temp_max: int = 32) -> tuple[int, int] | None:
    """Locate an exact temperature value (integer or .5 / ,5) in text."""
    if not (float(temp_min) <= expected <= float(temp_max)):
        return None
    if abs(expected - round(expected)) < 1e-6:
        val_str = str(int(round(expected)))
        pattern = rf"(?<!\w){val_str}(?:[.,]0)?(?!\w)"
        return _find_unique_span(text, pattern)
    # Half-degree support (e.g., 21.5 or 21,5).
    if abs((expected * 2) - round(expected * 2)) < 1e-6:
        whole = int(expected)
        pattern = rf"(?<!\w){whole}(?:[.,]5|\s+(?:point|komma)\s+(?:5|five|fünf|fuenf))(?!\w)"
        return _find_unique_span(text, pattern)
    return None


def _match_color_span(text: str, expected_color: str, language: str) -> tuple[int, int] | None:
    """Locate a spoken color token matching expected canonical HA color_name."""
    cmap = color_map_for_language(language)
    expected_norm = expected_color.strip().casefold()
    candidates = sorted(
        (spoken for spoken, canon in cmap.items() if canon.casefold() == expected_norm),
        key=len,
        reverse=True,
    )
    for spoken in candidates:
        pattern = rf"(?<!\w){re.escape(spoken)}(?!\w)"
        span = _find_unique_span(text, pattern)
        if span is not None:
            return span
    return None


def _match_duration_span(text: str, expected_seconds: float, language: str) -> tuple[int, int] | None:
    """Locate '<number> <unit>' whose product equals expected_seconds."""
    if expected_seconds <= 0 or expected_seconds > 86400:
        return None
    lang = normalize_language(language)
    units = _DURATION_UNITS.get(lang, _DURATION_UNITS["en"])
    num_words = _DE_NUM_WORDS if lang == "de" else _EN_NUM_WORDS

    for unit_word, mult in units:
        if expected_seconds % mult != 0:
            continue
        amount = int(round(expected_seconds / mult))
        if not (1 <= amount <= 1440):
            continue
        # Match digit form first.
        span = _find_unique_span(text, rf"(?<!\w){amount}\s+{re.escape(unit_word)}(?!\w)")
        if span is not None:
            return span
        # Match word form (e.g. "five minutes", "fünf minuten", "an hour").
        for word, val in num_words.items():
            if val != amount:
                continue
            span = _find_unique_span(text, rf"(?<!\w){re.escape(word)}\s+{re.escape(unit_word)}(?!\w)")
            if span is not None:
                return span
    return None


def _extract_slot_substitution(
    obs: ObservationRecord,
    varying_keys: list[tuple[int, str]],
    *,
    min_static_words: int = MIN_CONTENT_WORDS,
    temp_min: int = 10,
    temp_max: int = 32,
) -> tuple[str, str, list[dict[str, Any]], dict[tuple[int, str], dict[str, Any]], tuple[Any, ...]] | None:
    """Attempt to replace every varying parameter value in obs.normalized with typed hassil slots.

    Returns (hassil_core, display_core, slot_defs, step_bindings, value_tuple) or None.
    """
    text = obs.normalized
    lang = normalize_language(obs.language)
    replacements: list[tuple[int, int, str, str, dict[str, Any], tuple[int, str], dict[str, Any], Any]] = []

    for step_idx, param_key in varying_keys:
        step = obs.steps[step_idx]
        raw_val = step.params.get(param_key)
        slot_suffix = f"_{step_idx}" if len(obs.steps) > 1 else ""

        if param_key in PERCENT_PARAMS:
            if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
                return None
            int_val = int(round(float(raw_val)))
            if not (0 <= int_val <= 100):
                return None
            matched = _match_percent_span(text, int_val, lang)
            if matched is None:
                return None
            (start, end), had_unit = matched
            slot_name = f"{param_key}{slot_suffix}"
            hassil_tok = f"{{lfag_pct:{slot_name}}}" + (_percent_suffix_pattern(lang) if had_unit else "")
            disp_tok = f"{{{param_key}}}" + ("%" if had_unit else "")
            slot_def = {"name": slot_name, "type": "percentage", "list": "lfag_pct", "param": param_key, "step_index": step_idx}
            binding = {"kind": "percentage", "slot": slot_name}
            replacements.append((start, end, hassil_tok, disp_tok, slot_def, (step_idx, param_key), binding, int_val))

        elif param_key == VOLUME_PARAM:
            if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
                return None
            pct_val = int(round(float(raw_val) * 100.0))
            if not (0 <= pct_val <= 100):
                return None
            matched = _match_percent_span(text, pct_val, lang)
            if matched is None:
                return None
            (start, end), had_unit = matched
            slot_name = f"volume_pct{slot_suffix}"
            hassil_tok = f"{{lfag_pct:{slot_name}}}" + (_percent_suffix_pattern(lang) if had_unit else "")
            disp_tok = "{volume_pct}" + ("%" if had_unit else "")
            slot_def = {"name": slot_name, "type": "volume_pct", "list": "lfag_pct", "param": VOLUME_PARAM, "step_index": step_idx}
            binding = {"kind": "volume_pct", "slot": slot_name}
            replacements.append((start, end, hassil_tok, disp_tok, slot_def, (step_idx, param_key), binding, pct_val))

        elif param_key == TEMPERATURE_PARAM:
            if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
                return None
            float_val = float(raw_val)
            span = _match_temperature_span(text, float_val, temp_min=temp_min, temp_max=temp_max)
            if span is None:
                return None
            start, end = span
            slot_name = f"temperature{slot_suffix}"
            hassil_tok = f"{{lfag_temp:{slot_name}}}"
            disp_tok = "{temperature}"
            slot_def = {"name": slot_name, "type": "temperature", "list": "lfag_temp", "param": TEMPERATURE_PARAM, "step_index": step_idx}
            binding = {"kind": "temperature", "slot": slot_name}
            replacements.append((start, end, hassil_tok, disp_tok, slot_def, (step_idx, param_key), binding, float_val))

        elif param_key == COLOR_PARAM:
            if not isinstance(raw_val, str) or not raw_val.strip():
                return None
            span = _match_color_span(text, raw_val, lang)
            if span is None:
                return None
            start, end = span
            list_name = "lfag_color_de" if lang == "de" else "lfag_color_en"
            slot_name = f"color_name{slot_suffix}"
            hassil_tok = f"{{{list_name}:{slot_name}}}"
            disp_tok = "{color}"
            slot_def = {"name": slot_name, "type": "color_name", "list": list_name, "param": COLOR_PARAM, "step_index": step_idx}
            binding = {"kind": "color_name", "slot": slot_name}
            replacements.append((start, end, hassil_tok, disp_tok, slot_def, (step_idx, param_key), binding, raw_val.casefold()))

        elif param_key in DURATION_PARAMS:
            if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
                return None
            span = _match_duration_span(text, float(raw_val), lang)
            if span is None:
                return None
            start, end = span
            unit_list = "lfag_dur_unit_de" if lang == "de" else "lfag_dur_unit_en"
            amt_slot = f"{param_key}_amount{slot_suffix}"
            unit_slot = f"{param_key}_unit{slot_suffix}"
            hassil_tok = f"{{lfag_dur_amount:{amt_slot}}} {{{unit_list}:{unit_slot}}}"
            disp_tok = f"{{{param_key}}}"
            slot_def = {
                "name": f"{param_key}{slot_suffix}",
                "type": "duration",
                "amount_slot": amt_slot,
                "unit_slot": unit_slot,
                "list": unit_list,
                "param": param_key,
                "step_index": step_idx,
            }
            binding = {"kind": "duration", "amount_slot": amt_slot, "unit_slot": unit_slot}
            replacements.append((start, end, hassil_tok, disp_tok, slot_def, (step_idx, param_key), binding, int(round(float(raw_val)))))
        else:
            return None

    # Ensure spans do not overlap.
    replacements.sort(key=lambda r: r[0])
    for prev, cur in zip(replacements, replacements[1:]):
        if prev[1] > cur[0]:
            return None

    # Build hassil and display skeletons + check static word count.
    hassil_parts: list[str] = []
    disp_parts: list[str] = []
    static_parts: list[str] = []
    cursor = 0
    for start, end, h_tok, d_tok, *_ in replacements:
        segment = text[cursor:start]
        hassil_parts.append(segment)
        disp_parts.append(segment)
        static_parts.append(segment)
        hassil_parts.append(h_tok)
        disp_parts.append(d_tok)
        cursor = end
    tail = text[cursor:]
    hassil_parts.append(tail)
    disp_parts.append(tail)
    static_parts.append(tail)

    static_words = [w for seg in static_parts for w in seg.split() if any(ch.isalnum() for ch in w)]
    if len(static_words) < min_static_words:
        return None

    hassil_core = re.sub(r"\s+", " ", "".join(hassil_parts)).strip()
    disp_core = re.sub(r"\s+", " ", "".join(disp_parts)).strip()
    slot_defs = [r[4] for r in replacements]
    step_bindings = {r[5]: r[6] for r in replacements}
    value_tuple = tuple(r[7] for r in replacements)
    return hassil_core, disp_core, slot_defs, step_bindings, value_tuple


def build_recommendations(
    observations: list[ObservationRecord],
    approved_rules: list[ApprovedRule],
    dismissed_ids: set[str],
    *,
    min_observations: int = 2,
    allow_parameterized: bool = True,
    allow_scenes_scripts: bool = True,
    min_content_words: int = MIN_CONTENT_WORDS,
    temp_min: int = 10,
    temp_max: int = 32,
) -> list[Recommendation]:
    """Compute pending exact and parameterized template recommendations from observations."""
    min_obs = max(1, int(min_observations))
    active_source_ids = {r.source_id for r in approved_rules}
    active_sentences = {
        (r.language, s.casefold().strip())
        for r in approved_rules
        for s in r.sentences
    }

    # Filter to conflict-free, non-empty observations whose domains remain permitted.
    eligible: list[ObservationRecord] = []
    for obs in observations:
        if obs.conflict_count > 0 or obs.count <= 0 or not obs.steps:
            continue
        if not allow_scenes_scripts and any(s.domain in ("scene", "script") for s in obs.steps):
            continue
        eligible.append(obs)

    recommendations: list[Recommendation] = []
    subsumed_obs_ids: set[str] = set()

    # 1. Try deterministic parameterized template generalization first.
    if allow_parameterized:
        by_skeleton: dict[str, list[ObservationRecord]] = defaultdict(list)
        for obs in eligible:
            skel_key = canonical_digest({
                "lang": obs.language,
                "steps": [s.canonical_skeleton_key() for s in obs.steps],
            })
            by_skeleton[skel_key].append(obs)

        for group in by_skeleton.values():
            if len(group) < 2:
                continue
            # Find parameter keys that vary across the group vs remain constant.
            step_count = len(group[0].steps)
            varying: list[tuple[int, str]] = []
            unsupported_variation = False
            for idx in range(step_count):
                param_keys = sorted(group[0].steps[idx].params.keys())
                for pkey in param_keys:
                    vals = {repr(o.steps[idx].params.get(pkey)) for o in group}
                    if len(vals) > 1:
                        if pkey not in SUPPORTED_TEMPLATE_PARAMS:
                            unsupported_variation = True
                            break
                        varying.append((idx, pkey))
                if unsupported_variation:
                    break
            if unsupported_variation or not varying or len(varying) > 2:
                continue

            # Group by extracted hassil template skeleton.
            by_template: dict[tuple[str, str], list[tuple[ObservationRecord, str, list[dict[str, Any]], dict[tuple[int, str], dict[str, Any]], tuple[Any, ...]]]] = defaultdict(list)
            for obs in group:
                extracted = _extract_slot_substitution(
                    obs,
                    varying,
                    min_static_words=min_content_words,
                    temp_min=temp_min,
                    temp_max=temp_max,
                )
                if extracted is None:
                    continue
                hassil_core, disp_core, slot_defs, bindings, val_tuple = extracted
                by_template[(obs.language, hassil_core)].append((obs, disp_core, slot_defs, bindings, val_tuple))

            for (lang, hassil_core), members in by_template.items():
                distinct_values = {m[4] for m in members}
                total_obs_count = sum(m[0].count for m in members)
                if len(distinct_values) < 2 or total_obs_count < min_obs:
                    continue

                sentence = _politeness_sentence(hassil_core, lang)
                if (lang, sentence.casefold().strip()) in active_sentences:
                    subsumed_obs_ids.update(m[0].obs_id for m in members)
                    continue

                rep_obs, disp_core, slot_defs, bindings, _ = members[0]
                template_steps: list[LearnedActionStep] = []
                for idx, base_step in enumerate(rep_obs.steps):
                    fixed_params = {
                        k: v for k, v in base_step.params.items() if (idx, k) not in bindings
                    }
                    step_slot_bindings = {
                        k: dict(bindings[(idx, k)])
                        for k in base_step.params
                        if (idx, k) in bindings
                    }
                    template_steps.append(
                        LearnedActionStep(
                            entity_id=base_step.entity_id,
                            entity_identity=base_step.entity_identity,
                            entity_name=base_step.entity_name,
                            domain=base_step.domain,
                            action=base_step.action,
                            params=fixed_params,
                            slot_bindings=step_slot_bindings,
                            explicit=base_step.explicit,
                        )
                    )

                rec_id = "tpl_" + canonical_digest({
                    "lang": lang,
                    "sentence": sentence,
                    "steps": [s.to_dict() for s in template_steps],
                }, length=12)
                subsumed_obs_ids.update(m[0].obs_id for m in members)
                if rec_id in active_source_ids or rec_id in dismissed_ids:
                    continue

                samples: list[str] = []
                cautions: list[str] = []
                for m in sorted(members, key=lambda item: item[0].last_seen, reverse=True):
                    for u in m[0].sample_utterances:
                        if u not in samples and len(samples) < 6:
                            samples.append(u)
                    for c in m[0].cautions:
                        if c not in cautions:
                            cautions.append(c)

                recommendations.append(
                    Recommendation(
                        id=rec_id,
                        kind="template",
                        language=lang,
                        sentences=[sentence],
                        display_pattern=disp_core,
                        slots=slot_defs,
                        steps=template_steps,
                        observations=total_obs_count,
                        sample_utterances=samples,
                        cautions=cautions,
                        last_seen=max(m[0].last_seen for m in members),
                        source_obs_ids=[m[0].obs_id for m in members],
                    )
                )

    # 2. Exact-phrase recommendations for remaining observations meeting min_observations.
    for obs in eligible:
        if obs.obs_id in subsumed_obs_ids or obs.count < min_obs:
            continue
        sentence = _politeness_sentence(obs.normalized, obs.language)
        if (obs.language, sentence.casefold().strip()) in active_sentences:
            continue
        rec_id = "phr_" + canonical_digest({
            "lang": obs.language,
            "sentence": sentence,
            "sig": obs.action_signature,
        }, length=12)
        if rec_id in active_source_ids or rec_id in dismissed_ids:
            continue
        recommendations.append(
            Recommendation(
                id=rec_id,
                kind="exact",
                language=obs.language,
                sentences=[sentence],
                display_pattern=obs.normalized,
                slots=[],
                steps=[LearnedActionStep.from_dict(s.to_dict()) for s in obs.steps],
                observations=obs.count,
                sample_utterances=list(obs.sample_utterances),
                cautions=list(obs.cautions),
                last_seen=obs.last_seen,
                source_obs_ids=[obs.obs_id],
            )
        )

    recommendations.sort(key=lambda r: (-r.observations, -r.last_seen, r.id))
    return recommendations
