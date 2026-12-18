"""Shared v2 wire contract. Load once off the HA event loop."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DESCRIPTIONS = {
    "find_entities": "Discover exposed devices by spoken name, alias, room, domain, or filters. Call immediately when targets are unknown. Use query (never label) for names or aliases. Suggestions are not authorizations.",
    "get_states": "Read exact live HA states. Raw binary_sensor window/door state 'on' means open, 'off' means closed. Include timestamps unless compact.",
    "summarize_states": "Compute totals over all matches. Use aggregation='overview' for home status.",
    "get_history": "Query historical states or compare intervals in home time.",
    "control": "Act on or schedule one-time commands for exact targets or room devices. For conditional commands, resolve both trigger and action targets first, verify capabilities, then pass condition with trigger='on_crossing' or 'when_true'. Ask for protected confirmation, then resubmit the same plan only after user approval.",
    "manage_schedules": "List, inspect, cancel or reschedule pending one-time timed or conditional actions.",
    "undo": "Revert actions and linked timers, or capture, list, restore and discard snapshots.",
}
WRITES = {"control", "manage_schedules", "undo"}
HINTS = {
    "query": "Search by spoken entity name, friendly name, alias or approximate spelling.",
    "entity_id": "Exact Home Assistant entity ID, e.g. light.hue_go.",
    "entity_ids": "List of exact Home Assistant entity IDs.",
    "label": "Exact Home Assistant registry label ID. Never use for entity names or aliases.",
    "area": "Home Assistant room name, ID or alias.",
    "floor": "Home Assistant floor name, ID or alias.",
    "domain": "Entity type, e.g. light or binary_sensor.",
    "device_class": "Home Assistant device class, e.g. window, door, temperature.",
    "capability": "Required supported action, e.g. turn_on, set_temperature.",
    "exclude_groups": "Omit group entities and include only individual devices.",
    "include_capabilities": "Include supported actions, brightness/color capabilities, and parameter ranges.",
    "include_related": "Include related entities on the same device, group, area, or floor.",
    "exclude": "Subtract selector, e.g. {area:'Bedroom'}.",
    "scope": "current_area or explicit home.",
    "reference": "last_entity, last_selection, last_controlled, last_results, last_area, current_area, remaining_candidates.",
    "actions": "Batch of {target:{...}, action, params?}. Max 10, shared schedule or condition.",
    "action": "HA action, e.g. turn_on, turn_off, set_temperature, rainbow, stop_light_effect.",
    "params": "Extra action fields, e.g. temperature, position, volume_level, percentage, option.",
    "condition": "One-time trigger: {entity_id, state, trigger?} or {entity_id, above/below, unit, trigger?}, or {all/any:[...], trigger?}. Window/door open is state='on'. trigger='on_crossing' waits for the next transition even if already true; 'when_true' fires immediately if already true.",
    "execute_at": "Future ISO 8601 timestamp with UTC offset for one-time execution.",
    "delay_seconds": "Seconds to wait from now before one-time execution.",
    "for_seconds": "Continuous seconds condition must hold before firing.",
    "expires_in_seconds": "Seconds until an unmet conditional schedule expires (default 86400).",
    "off_after_seconds": "Seconds to hold after execution before automatic off/stop.",
    "transition": "Fade duration in seconds.",
    "cycle_seconds": "Rainbow cycle duration in seconds.",
    "relative_brightness_pct": "Signed change by 10/25/50 percent for a little/normal/much.",
    "brightness_pct": "Absolute target brightness percent (0-100).",
    "color_name": "Target light color name (CSS or German, e.g. blue, blau).",
    "target": "Selector for named snapshot.",
    "at": "ISO timestamp for state_at.",
    "compare_to": "Named period or previous_period.",
    "cursor": "Opaque next_cursor with unchanged filters.",
}


class Rejected(Exception):
    def __init__(self, code="not_found_or_unauthorized", next_action="do_not_retry", **details):
        super().__init__(code)
        self.result = dict(ok=False, error=code, next_action=next_action, **details)


def require(condition, code="invalid_arguments", **details):
    if not condition:
        raise Rejected(code, "correct_parameters", **details)


@lru_cache(maxsize=1)
def contract():
    from jsonschema import Draft202012Validator, FormatChecker

    schema = json.loads(Path(__file__).with_name("requests.schema.json").read_text("utf-8"))
    definitions = schema["$defs"]

    def resolve(node):
        return definitions[node["$ref"].split("/")[-1]] if "$ref" in node else node

    def fields(node):
        node = resolve(node)
        yield from node.get("properties", {}).items()
        for child in node.get("allOf", []) + node.get("oneOf", []):
            yield from fields(child)

    types = {"number": float, "integer": int, "array": list, "object": dict, "boolean": bool}
    specs = {}
    for name in DESCRIPTIONS:
        spec = {}
        for key, raw in fields(definitions[name]):
            prop = resolve(raw)
            kind = prop.get("type", "string")
            options = prop.get("enum", [])
            hint = HINTS.get(key, ", ".join(options) or key.replace("_", " "))
            if key == "query" and name != "find_entities":
                hint = "Exact entity name or alias; call find_entities first when unsure."
            if key == "operation":
                hint = (
                    "list, get, cancel, reschedule"
                    if name == "manage_schedules"
                    else "revert, capture, restore, discard, list"
                )
            spec[key] = (
                types.get(kind, str) if isinstance(kind, str) else object,
                key == "operation" or (name == "summarize_states" and key == "aggregation"),
                hint,
            )
        specs[name] = spec
    return Draft202012Validator(schema, format_checker=FormatChecker()), specs


def validate(name, args):
    try:
        # Reject NaN and infinity even inside untyped native service parameters.
        size = len(json.dumps(args, allow_nan=False).encode())
        require(size <= 65536)
        error = next(contract()[0].iter_errors({"name": name, "arguments": args}), None)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise Rejected("invalid_arguments", "correct_parameters") from None
    if error:
        while error.context:
            error = max(error.context, key=lambda e: len(e.absolute_path))
        raise Rejected(
            "invalid_arguments", "correct_parameters", field=".".join(map(str, error.absolute_path))
        )

    def ranges(node):
        if isinstance(node, dict):
            if "above" in node and "below" in node:
                require(node["above"] < node["below"], "invalid_numeric_range")
            for child in node.values():
                ranges(child)
        elif isinstance(node, list):
            for child in node:
                ranges(child)

    ranges(args)
