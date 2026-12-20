"""Shared v2 wire contract. Load once off the HA event loop."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class ArrayOf:
    """Hashable marker for arrays whose items have a specific schema type."""

    item: Any

DESCRIPTIONS = {
    "find_entities": "Discover exposed devices by spoken name, alias, room, or domain. Call immediately when targets are unknown. Use query (never label) for names/aliases. Suggestions are not authorizations.",
    "get_states": "Read live states (window/door 'on'=open, 'off'=closed).",
    "summarize_states": "Compute totals over matching entities (aggregation='overview' for home status).",
    "get_history": (
        "Past states in home time. Never combine period, hours, start (+ optional end), or at. "
        "For 'when last switched on today' use aggregation='last_occurrence', state='on', period='today' without start."
    ),
    "control": "Execute or schedule one-time commands. For single target pass entity_id, action, and light params at top level (omit actions[]). For conditional commands pass condition with trigger='on_crossing' or 'when_true'.",
    "manage_schedules": "List, inspect, cancel, or reschedule pending one-time schedules.",
    "undo": "Revert actions/timers, or capture, list, restore, and discard snapshots.",
}
WRITES = {"control", "manage_schedules", "undo"}
HINTS = {
    "query": "Search by spoken entity name, friendly name, alias or approximate spelling.",
    "entity_id": "Exact Home Assistant entity ID, e.g. light.hue_go.",
    "entity_ids": "List of exact entity IDs.",
    "label": "Exact Home Assistant registry label ID. Never use for entity names or aliases.",
    "area": "Home Assistant room name, ID or alias (omit if scope is set).",
    "floor": "Floor name, ID or alias (omit if scope is set).",
    "domain": "Entity type, e.g. light or binary_sensor.",
    "device_class": "Device class, e.g. window, door, temperature.",
    "capability": "Required action, e.g. turn_on, set_temperature.",
    "exclude_groups": "Individual devices only (omit groups).",
    "include_capabilities": "Include supported actions and parameter ranges.",
    "include_related": "Include related device/area/group entities.",
    "exclude": "Subtract selector, e.g. {area:'Bedroom'}.",
    "scope": "current_area or home (do not combine with area/floor).",
    "reference": "last_entity, last_selection, last_controlled, last_results, last_area, current_area, remaining_candidates.",
    "actions": "Multi-target batch only: [{target:{...}, action, params?}]. Omit for single target.",
    "action": "HA action, e.g. turn_on, turn_off, set_temperature, rainbow, stop_light_effect.",
    "params": "Extra action fields (not delay_seconds/off_after_seconds): temperature, position, volume_level, percentage, option.",
    "condition": "Trigger object: {entity_id, state (open='on'/closed='off') or above/below+unit, trigger='on_crossing'|'when_true', occurrence=N, after=ISO} (or all/any). Put trigger sensor entity_id and state INSIDE condition, never at top level.",
    "execute_at": "Future ISO 8601 timestamp with UTC offset (or earliest watch time with condition).",
    "delay_seconds": "Top-level wait seconds before execution (not fade duration).",
    "for_seconds": "Seconds condition must hold continuously.",
    "expires_in_seconds": "Seconds until unmet conditional schedule expires (default 86400).",
    "off_after_seconds": "Top-level seconds to hold before automatic off/stop.",
    "transition": "Fade duration in seconds ('over/innerhalb X s').",
    "cycle_seconds": "Rainbow cycle duration in seconds.",
    "relative_brightness_pct": "Signed change (+/-10, 25, 50).",
    "brightness_pct": "Target brightness percent (0-100).",
    "color_name": "Standard CSS or basic German light color name (e.g. red, green, blue, gold, white, rot, grün, blau, weiß).",
    "target": "Selector for named snapshot.",
    "start": "ISO time for a custom interval only. Omit with period or hours.",
    "end": "ISO time, requires start.",
    "at": "ISO time, required only for state_at. Omit all other time fields.",
    "compare_to": "Named period or previous_period.",
    "cursor": "next_cursor with unchanged filters.",
}
_COMPACT_SHARED_HINTS = {
    "query": "Entity name/alias.",
    "entity_id": "Exact entity ID.",
    "entity_ids": "Exact entity IDs.",
    "label": "Registry label ID (never name).",
    "area": "Room (not with scope).",
    "floor": "Floor (not with scope).",
    "domain": "Domain, e.g. light.",
    "device_class": "Device class.",
    "capability": "Supported action.",
    "exclude_groups": "Omit groups.",
    "exclude": "Subtract selector.",
    "scope": "current_area or home.",
    "reference": "Session reference.",
    "cursor": "next_cursor.",
}
CONDITION_FIELDS = {
    "entity_id": (str, False, "Trigger sensor entity ID, e.g. binary_sensor.door_entrance_contact."),
    "state": (str, False, "Target state (window/door open='on', closed='off')."),
    "above": (float, False, "Numeric lower bound (requires unit)."),
    "below": (float, False, "Numeric upper bound (requires unit)."),
    "unit": (str, False, "Exact unit_of_measurement for above/below."),
    "all": (ArrayOf(dict), False, "All predicates must hold."),
    "any": (ArrayOf(dict), False, "Any predicate must hold."),
    "trigger": (("on_crossing", "when_true"), False, "'on_crossing' (wait for next change) or 'when_true' (fire if already true)."),
    "occurrence": (int, False, "Count from now (1-20). Next=1, übernächstes Mal=2, drittes Mal insgesamt=3. Never add previous schedules."),
    "after": (str, False, "Future ISO 8601 timestamp with UTC offset; ignore crossings before this time."),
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

    def _extract_string_enum(node):
        node = resolve(node)
        if "enum" in node and isinstance(node["enum"], list) and node["enum"] and all(
            isinstance(o, str) for o in node["enum"]
        ):
            return tuple(node["enum"])
        if "const" in node and isinstance(node["const"], str):
            return (node["const"],)
        if "anyOf" in node:
            values = []
            for branch in node["anyOf"]:
                opts = _extract_string_enum(branch)
                if not opts:
                    return ()
                values.extend(opts)
            return tuple(dict.fromkeys(values))
        return ()

    def _is_object_schema(node):
        node = resolve(node)
        if node.get("type") == "object" or "properties" in node:
            return True
        return any(_is_object_schema(c) for c in node.get("allOf", ()) + node.get("oneOf", ()))

    types = {"number": float, "integer": int, "array": list, "object": dict, "boolean": bool}
    specs = {}
    for name in DESCRIPTIONS:
        spec = {}
        compact = name not in ("find_entities", "control")
        for key, raw in fields(definitions[name]):
            prop = resolve(raw)
            kind = prop.get("type", "string")
            options = _extract_string_enum(prop)
            if compact and key in _COMPACT_SHARED_HINTS:
                hint = _COMPACT_SHARED_HINTS[key]
            else:
                hint = HINTS.get(key, ", ".join(options) or key.replace("_", " "))
            if key == "state" and name == "get_history":
                hint = "Required for duration, optional for count, transitions or last_occurrence."
            if key == "query" and name == "control":
                hint = "Exact entity name or alias; call find_entities first when unsure."
            if key == "operation":
                op_choices = (
                    ("list", "get", "cancel", "reschedule")
                    if name == "manage_schedules"
                    else ("revert", "capture", "restore", "discard", "list")
                )
                hint = ", ".join(op_choices)
                field_type: Any = op_choices
            elif name == "control" and key == "condition":
                field_type = CONDITION_FIELDS
            elif options:
                field_type = options
            elif kind == "array" and "items" in prop and _is_object_schema(prop["items"]):
                field_type = ArrayOf(dict)
            else:
                field_type = types.get(kind, str) if isinstance(kind, str) else object
            spec[key] = (
                field_type,
                key == "operation" or (name == "summarize_states" and key == "aggregation"),
                hint,
            )
        specs[name] = spec
    return Draft202012Validator(schema, format_checker=FormatChecker()), specs


@lru_cache(maxsize=1)
def _tool_validators():
    # The envelope uses distinct name constants. Other branches can blame
    # a valid argument (e.g. summarize_states has a different aggregation).
    root = contract()[0]
    return {
        branch["properties"]["name"]["const"]: root.evolve(schema={**branch, "$defs": root.schema["$defs"]})
        for branch in root.schema["oneOf"]
    }


def _diagnose_argument_error(name: str, args: dict) -> tuple[str | None, str | None]:
    """Return a concise field + corrective hint for common schema combination mistakes."""
    if not isinstance(args, dict):
        return None, None
    if "scope" in args and ("area" in args or "floor" in args):
        return "scope", "Do not combine scope with area or floor; pass either scope or area/floor."
    if name == "get_history":
        if "period" in args and args.keys() & {"start", "end", "hours"}:
            field = next(k for k in ("start", "end", "hours") if k in args)
            hint = "For a calendar period keep period and omit start, end and hours."
            if args.get("aggregation") == "state_at":
                hint += " For the last change use last_occurrence. state_at requires at alone."
            return field, hint
        if "at" in args or args.get("aggregation") == "state_at":
            if ("at" not in args or args.get("aggregation") != "state_at"
                    or args.keys() & {"start", "end", "period", "hours", "compare_to", "compare_start", "compare_end"}):
                return "at", "Use aggregation='state_at' with at and no interval or comparison."
        if "hours" in args and "start" in args:
            return "start", "Use hours alone or start with optional end."
        if "end" in args and "start" not in args:
            return "end", "Provide start with end."
        if args.get("aggregation") == "duration" and "state" not in args:
            return "state", "Provide the state to time, e.g. state='on'."
        if args.keys() & {"compare_start", "compare_end"} and (
            "compare_to" in args or not {"compare_start", "compare_end"} <= args.keys()
        ):
            return "compare_start", "Use compare_to alone or both compare_start and compare_end."
    cond = args.get("condition")
    if name == "control" and isinstance(cond, dict):
        if not (cond.keys() & {"entity_id", "all", "any"}):
            if "actions" in args and (args.keys() & {"entity_id", "domain", "state"}):
                return (
                    "condition",
                    "Put trigger sensor entity_id and state (or above/below+unit) INSIDE condition (e.g. condition={entity_id:'binary_sensor.door_contact', state:'on', trigger:'on_crossing', occurrence:2}), and omit top-level entity_id/domain/state when using actions[].",
                )
            return (
                "condition",
                "condition requires entity_id plus state (window/door open='on', closed='off') or above/below+unit, or all[]/any[] predicates (e.g. condition={entity_id:'binary_sensor.door_contact', state:'on', trigger:'on_crossing', occurrence:2}).",
            )
        if "entity_id" in cond:
            has_state = "state" in cond
            has_bound = "above" in cond or "below" in cond
            if has_state and (has_bound or "unit" in cond):
                return "condition", "Do not combine condition.state with above, below, or unit."
            if not has_state and not has_bound:
                return "condition", "condition.entity_id requires either state (window/door open='on', closed='off') or above/below with unit."
            if has_bound and "unit" not in cond:
                return "condition.unit", "Numeric condition (above/below) requires unit (exact unit_of_measurement)."
    if name == "control" and "actions" in args:
        clashing = args.keys() & {
            "entity_id", "entity_ids", "query", "reference", "action",
            "area", "floor", "scope", "domain", "device_class", "label", "params", "state",
        }
        if clashing:
            return (
                "actions",
                "Do not combine top-level target/reference/action with actions[]; for a single target pass entity_id, action, and light params at top level without actions[].",
            )
        raw_actions = args.get("actions")
        if isinstance(raw_actions, list):
            for idx, item in enumerate(raw_actions):
                if not isinstance(item, dict):
                    return f"actions.{idx}", "Each actions[] item must be an object: {target:{...}, action, params?}."
                if "target" not in item:
                    if item.keys() & {"entity_id", "entity_ids", "query", "reference", "area", "floor", "scope", "domain"}:
                        return (
                            f"actions.{idx}.target",
                            "Put target selectors (entity_id, area, domain, etc.) inside target:{...} on each actions[] item.",
                        )
                    return f"actions.{idx}.target", "Each actions[] item requires target:{...} and action."
                if not item.get("action"):
                    return f"actions.{idx}.action", "Each actions[] item requires action."
    if name == "control" and "actions" not in args:
        target_keys = {
            "entity_id", "entity_ids", "query", "reference",
            "area", "floor", "scope", "domain", "device_class", "label",
        }
        if not (args.keys() & target_keys):
            return (
                "entity_id",
                "Missing target device(s): pass entity_id, entity_ids, area (+ domain), scope, reference, or actions[].",
            )
    selectors = [k for k in ("entity_id", "entity_ids", "query", "reference") if k in args]
    if len(selectors) > 1:
        return selectors[0], "Pass only one of entity_id, entity_ids, query, or reference."
    if "execute_at" in args and "delay_seconds" in args:
        return "delay_seconds", "Pass either execute_at or delay_seconds, not both."
    if "delay_seconds" in args and "condition" in args:
        return "delay_seconds", "Do not combine delay_seconds with condition; pass after (ISO timestamp) inside condition to start watching after a time."
    if isinstance(cond, dict):
        if "execute_at" in args and "after" in cond:
            return "execute_at", "Pass either condition.after or execute_at, not both."
        occ = cond.get("occurrence")
        if isinstance(occ, int) and not isinstance(occ, bool) and occ > 1 and cond.get("trigger") == "when_true":
            return "condition.occurrence", "occurrence > 1 requires trigger='on_crossing'."
    return None, None


def validate(name, args):
    try:
        # Reject NaN and infinity even inside untyped native service parameters.
        size = len(json.dumps(args, allow_nan=False).encode())
        require(size <= 65536)
        validator = _tool_validators().get(name, contract()[0])
        error = next(validator.iter_errors({"name": name, "arguments": args}), None)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise Rejected("invalid_arguments", "correct_parameters") from None
    if error:
        diag_field, diag_hint = _diagnose_argument_error(name, args)
        while error.context:
            arg_errors = [e for e in error.context if list(e.absolute_path)[:1] == ["arguments"]]
            pool = arg_errors or error.context
            error = max(pool, key=lambda e: len(e.absolute_path))
        path_parts = [str(p) for p in error.absolute_path]
        if path_parts[:1] == ["arguments"] and len(path_parts) > 1:
            path_parts = path_parts[1:]
        field = diag_field or (".".join(path_parts) if path_parts and path_parts != ["name"] else "arguments")
        details = {"field": field}
        if not diag_hint and error.validator == "enum" and isinstance(error.validator_value, list):
            choices = [str(v) for v in error.validator_value]
            if choices:
                diag_hint = "Choose one of " + ", ".join(choices) + "."
        elif (
            not diag_hint
            and error.validator in ("additionalProperties", "unevaluatedProperties")
            and isinstance(error.instance, dict)
        ):
            allowed_props = (
                set(contract()[1].get(name, {}).keys())
                if field == "arguments"
                else set((error.schema.get("properties") or {}).keys())
            )
            extras = sorted(set(error.instance.keys()) - allowed_props) if allowed_props else []
            if extras:
                diag_hint = "Unsupported argument(s): " + ", ".join(extras[:4]) + "."
        if diag_hint:
            details["hint"] = diag_hint
        raise Rejected("invalid_arguments", "correct_parameters", **details)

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
