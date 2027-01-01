"""Shared v2 wire contract. Load once off the HA event loop."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from typing import Any


@dataclass(frozen=True, slots=True)
class ArrayOf:
    """Hashable marker for arrays whose items have a specific schema type."""

    item: Any

DESCRIPTIONS = {
    "find_entities": "Discover exposed devices by spoken name, alias, room, or domain. Call immediately when targets are unknown (call in parallel for multiple devices/rooms in one turn). Use query (never label) for names/aliases. Suggestions are not authorizations.",
    "get_states": "Read live states (window/door 'on'=open, 'off'=closed).",
    "summarize_states": "Compute totals over matching entities (aggregation='overview' for home status).",
    "get_history": (
        "Past states in home time. Never combine period, hours, start (+ optional end), or at. "
        "For 'when last switched on today' use aggregation='last_occurrence', state='on', period='today' without start."
    ),
    "control": "Execute or schedule one-time commands. For single target pass entity_id, action, and light params at top level (omit actions[]). For multiple distinct actions (especially under one condition), batch them in actions:[{target:{...}, action, params?}]. For conditional commands pass condition with trigger='on_crossing' or 'when_true'.",
    "manage_schedules": "List, inspect, cancel, or reschedule pending one-time schedules.",
    "undo": "Revert actions/timers, or capture, list, restore, and discard snapshots.",
}
WRITES = {"control", "manage_schedules", "undo"}
TOOL_HELP_TOPICS = (
    "control_advanced",
    "filters",
    "history",
    "summarize",
    "schedules",
    "undo",
)
COMPACT_DESCRIPTIONS = {
    "find_entities": "Discover exposed devices by spoken name/alias, room, or domain. Use query (never label) for names.",
    "get_states": "Read live entity states (window/door 'on'=open, 'off'=closed).",
    "summarize_states": "Compute totals/aggregates over matching entities. Call get_tool_help(topic='summarize') for filters/grouping.",
    "get_history": "Read past states/statistics. Call get_tool_help(topic='history') for time windows, aggregations, and comparisons.",
    "control": "Control devices or set simple timers. Call get_tool_help(topic='control_advanced') for conditions, actions[] batches, fades, or exclusions.",
    "manage_schedules": "List, inspect, cancel, or reschedule pending schedules. Call get_tool_help(topic='schedules') for reschedule fields.",
    "undo": "Revert recent actions or manage snapshots. Call get_tool_help(topic='undo') for capture/restore fields.",
    "get_tool_help": "Get parameters, rules, and examples for advanced tool features (conditions, batches, filters, history, summaries, schedules, undo).",
}
_TOOL_HELP_ALIASES = {
    "control": "control_advanced",
    "control_advanced": "control_advanced",
    "condition": "control_advanced",
    "conditions": "control_advanced",
    "conditional": "control_advanced",
    "timing": "control_advanced",
    "timer": "control_advanced",
    "timers": "control_advanced",
    "batch": "control_advanced",
    "actions": "control_advanced",
    "light": "control_advanced",
    "lights": "control_advanced",
    "filters": "filters",
    "filter": "filters",
    "find_entities": "filters",
    "get_states": "filters",
    "selector": "filters",
    "selectors": "filters",
    "reference": "filters",
    "references": "filters",
    "exclude": "filters",
    "scope": "filters",
    "paging": "filters",
    "history": "history",
    "get_history": "history",
    "summarize": "summarize",
    "summarize_states": "summarize",
    "summary": "summarize",
    "overview": "summarize",
    "schedules": "schedules",
    "schedule": "schedules",
    "manage_schedules": "schedules",
    "reschedule": "schedules",
    "undo": "undo",
    "revert": "undo",
    "snapshot": "undo",
    "snapshots": "undo",
}
_TOOL_HELP_DOCS: dict[str, dict[str, Any]] = {
    "control_advanced": {
        "tool": "control",
        "summary": "Advanced control: conditional triggers, multi-action batches, exact timestamps, fades, exclusions, and session references.",
        "fields": {
            "condition": "Trigger object: {entity_id, state (window/door open='on', closed='off') OR above/below+unit, trigger:'on_crossing'|'when_true', occurrence:1..20, after:ISO} or {all:[...]} / {any:[...]}. Put trigger sensor entity_id and state INSIDE condition, never at top level. occurrence: 1=next/nächstes Mal, 2=übernächstes Mal, 3=drittes Mal (requires trigger='on_crossing' when >1).",
            "for_seconds": "Top-level seconds condition must hold continuously (requires condition).",
            "expires_in_seconds": "Top-level seconds until unmet conditional schedule expires (default 86400; requires condition).",
            "actions": "Multi-action batch (1-10): [{target:{entity_id|area+domain|...}, action, params?, brightness_pct?, relative_brightness_pct?, color_name?, transition?, cycle_seconds?}]. Omit top-level target/action when using actions[]. Top-level timing/condition applies to the whole batch.",
            "execute_at": "Future ISO 8601 timestamp with UTC offset (do not combine with delay_seconds or condition.after).",
            "delay_seconds": "Top-level wait seconds before execution (do not combine with execute_at or condition).",
            "off_after_seconds": "Top-level seconds to hold before automatic off/stop.",
            "transition": "Fade duration in seconds ('over/innerhalb X s').",
            "cycle_seconds": "Rainbow color cycle duration in seconds.",
            "scope": "'current_area' or 'home' (omit area/floor; use 'home' ONLY for explicit whole-home/all-rooms requests).",
            "floor": "Floor name/ID/alias (omit if scope is set).",
            "query": "Exact entity name/alias (call find_entities first when unsure).",
            "reference": "last_entity, last_selection, last_controlled, last_results, last_area, current_area, remaining_candidates.",
            "exclude": "Subtract selector, e.g. {area:'Bedroom'} or {entity_id:'light.desk'}.",
            "exclude_groups": "Boolean; individual devices only.",
            "state/attribute/attribute_value/above/below/unit": "Optional live-state target filters.",
        },
        "rules": [
            "Resolve targets first; confirm only ok=true calls. Recurring rules require HA automations.",
            "Pass only one of entity_id, entity_ids, query, or reference.",
            "Do not combine delay_seconds with condition; use condition.after (ISO) or execute_at.",
        ],
        "examples": [
            {"entity_id": "light.hall", "action": "turn_off", "condition": {"entity_id": "binary_sensor.door_contact", "state": "on", "trigger": "on_crossing", "occurrence": 2}},
            {"actions": [{"target": {"area": "Office", "domain": "light"}, "action": "turn_off"}, {"target": {"entity_id": "fan.air"}, "action": "turn_on"}], "condition": {"entity_id": "binary_sensor.window", "state": "off", "trigger": "on_crossing"}},
            {"domain": "light", "scope": "home", "exclude": {"area": "Bedroom"}, "action": "turn_off"},
        ],
    },
    "filters": {
        "tools": ["find_entities", "get_states", "summarize_states", "get_history", "control"],
        "summary": "Shared entity selectors, live-state filters, sorting, and pagination.",
        "fields": {
            "entity_id / entity_ids / query / reference": "Pass at most one. reference: last_entity, last_selection, last_controlled, last_results, last_area, current_area, remaining_candidates.",
            "area / floor / scope": "Location filters. scope='current_area'|'home' cannot be combined with area or floor.",
            "domain / device_class / label / capability": "Type filters. label is an exact HA registry label ID (never a device name).",
            "exclude / exclude_groups": "exclude:{area|domain|entity_id|...} subtracts matches; exclude_groups:true omits groups.",
            "state / attribute / attribute_value / above / below / unit": "Live filters on get_states, summarize_states, control. attribute_value requires attribute.",
            "find_entities extras": "include_related (bool), include_capabilities (bool), limit (1-20), cursor (next_cursor with unchanged filters).",
            "get_states extras": "compact (bool), include_capabilities (bool), sort_by (state|value|name|area|entity_id|last_changed|last_updated), order (asc|desc), limit (1-20), cursor.",
        },
    },
    "history": {
        "tool": "get_history",
        "summary": "Bounded past states and statistics in home time.",
        "fields": {
            "anchor (required)": "At least one of entity_id, entity_ids, query, reference, area, floor, scope, domain, device_class, label.",
            "time window (pick at most one)": "period (today|yesterday|this_week|last_week|this_month|last_month) OR hours (rolling) OR start (+ optional end, ISO) OR at (ISO, ONLY with aggregation='state_at'). Never combine them.",
            "aggregation": "summary (min/max/mean), delta (meters), transitions, count, duration (optional state; omitting returns per-state durations for discrete states), last_occurrence (optional state), state_at (requires at alone).",
            "state / attribute / source": "state is optional for duration, count, transitions, and last_occurrence. source: auto|recorder|statistics.",
            "comparison": "compare_to (named period or 'previous_period') OR both compare_start and compare_end (ISO). Never combine with at.",
        },
        "examples": [
            {"entity_id": "binary_sensor.front_door", "aggregation": "last_occurrence", "state": "on", "period": "today"},
            {"entity_id": "sensor.energy_today", "aggregation": "delta", "period": "today", "compare_to": "yesterday"},
            {"entity_id": "sensor.living_temp", "aggregation": "state_at", "at": "2026-12-01T08:00:00+01:00"},
        ],
    },
    "summarize": {
        "tool": "summarize_states",
        "summary": "Compute totals, averages, extremes, or a whole-home overview across matching entities.",
        "fields": {
            "aggregation (required)": "count, min, max, average, sum, or overview (home status).",
            "group_by": "area, domain, or state.",
            "sort_by / order": "sort_by: area, count, or value; order: asc or desc.",
            "filters": "Accepts all selector and live filters (area, floor, scope, domain, device_class, state, attribute, above, below, unit, exclude, exclude_groups, reference, limit, cursor).",
        },
        "examples": [
            {"aggregation": "count", "domain": "light", "state": "on", "group_by": "area"},
            {"aggregation": "average", "domain": "sensor", "device_class": "temperature", "unit": "°C"},
            {"aggregation": "overview"},
        ],
    },
    "schedules": {
        "tool": "manage_schedules",
        "summary": "List, inspect, cancel, or reschedule pending one-time schedules.",
        "operations": {
            "list": "{operation:'list', limit?, cursor?}",
            "get": "{operation:'get', job_id}",
            "cancel": "{operation:'cancel', job_id}",
            "reschedule": "{operation:'reschedule', job_id, delay_seconds OR execute_at (ISO with UTC offset)}",
        },
        "examples": [
            {"operation": "list"},
            {"operation": "reschedule", "job_id": "job_123", "delay_seconds": 600},
        ],
    },
    "undo": {
        "tool": "undo",
        "summary": "Revert recent control actions/timers, or capture, list, restore, and discard named snapshots.",
        "operations": {
            "revert": "{operation:'revert', steps?:1..5} OR {operation:'revert', record_id}",
            "capture": "{operation:'capture', name, target:{area|domain|entity_id|...}}",
            "list": "{operation:'list', limit?, cursor?}",
            "restore": "{operation:'restore', snapshot_id}",
            "discard": "{operation:'discard', snapshot_id}",
        },
        "examples": [
            {"operation": "revert", "steps": 1},
            {"operation": "capture", "name": "Movie", "target": {"area": "Living Room", "domain": "light"}},
        ],
    },
}


def tool_help(args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return compact on-demand documentation for advanced v2 tool features."""
    raw = args if isinstance(args, dict) else {}
    raw_topic = raw.get("topic") or raw.get("tool") or raw.get("name") or raw.get("category")
    if isinstance(raw_topic, str):
        key = raw_topic.strip().casefold().replace("-", "_").replace(" ", "_")
        resolved = _TOOL_HELP_ALIASES.get(key)
        if resolved is None:
            for alias, target in _TOOL_HELP_ALIASES.items():
                if alias in key or key in alias:
                    resolved = target
                    break
        if resolved is not None:
            return {"ok": True, "topic": resolved, **_TOOL_HELP_DOCS[resolved]}
    return {
        "ok": True,
        "available_topics": list(TOOL_HELP_TOPICS),
        "topics": {k: v["summary"] for k, v in _TOOL_HELP_DOCS.items()},
        "hint": "Call get_tool_help(topic=...) with one of available_topics for exact fields and examples.",
    }


@lru_cache(maxsize=1)
def compact_specs() -> dict[str, dict[str, tuple[Any, bool, str]]]:
    """Return slim v2 tool parameter specs for extended_compact mode (full schema stays valid via passthrough)."""
    return {
        "find_entities": {
            "query": (str, False, "Entity name or alias."),
            "area": (str, False, "Room name or ID."),
            "domain": (str, False, "Domain, e.g. light, sensor."),
            "limit": (int, False, "Max results (1-20)."),
        },
        "get_states": {
            "entity_id": (str, False, "Exact entity ID."),
            "entity_ids": (list, False, "Exact entity IDs."),
            "area": (str, False, "Room name or ID."),
            "domain": (str, False, "Domain, e.g. light, binary_sensor."),
            "device_class": (str, False, "Device class, e.g. window, temperature."),
            "state": (str, False, "State filter, e.g. on, off."),
        },
        "summarize_states": {
            "aggregation": (("count", "min", "max", "average", "sum", "overview"), True, "Aggregate type."),
            "area": (str, False, "Room filter."),
            "domain": (str, False, "Domain filter."),
            "device_class": (str, False, "Device class, e.g. temperature, window."),
            "state": (str, False, "State filter."),
            "group_by": (("area", "domain", "state"), False, "Grouping key."),
        },
        "get_history": {
            "entity_id": (str, False, "Exact entity ID."),
            "period": (("today", "yesterday", "this_week", "last_week", "this_month", "last_month"), False, "Named period."),
            "hours": (float, False, "Lookback hours."),
            "aggregation": (("summary", "delta", "transitions", "count", "duration", "last_occurrence", "state_at"), False, "History aggregation."),
            "state": (str, False, "Optional state to time/count/match, e.g. on, off."),
            "at": (str, False, "ISO timestamp (only with aggregation='state_at')."),
        },
        "control": {
            "entity_id": (str, False, "Exact entity ID."),
            "entity_ids": (list, False, "Exact entity IDs."),
            "area": (str, False, "Room name or ID."),
            "scope": (("current_area", "home"), False, "Scope ('home' ONLY for whole-home requests)."),
            "reference": (str, False, "Prior target, e.g. last_entity, last_controlled."),
            "domain": (str, False, "Domain, e.g. light."),
            "action": (str, False, "HA action, e.g. turn_on, turn_off, toggle."),
            "brightness_pct": (float, False, "Absolute brightness 0-100."),
            "relative_brightness_pct": (float, False, "Relative brightness +/-%."),
            "color_name": (str, False, "CSS or German color name."),
            "transition": (float, False, "Fade duration in seconds."),
            "delay_seconds": (float, False, "Wait seconds before execution."),
            "off_after_seconds": (float, False, "Auto-off seconds after execution."),
            "condition": (dict, False, "Conditional trigger (see get_tool_help(topic='control_advanced'))."),
            "actions": (ArrayOf(dict), False, "Multi-action batch (see get_tool_help(topic='control_advanced'))."),
            "params": (dict, False, "Extra action fields, e.g. color_temp_kelvin, temperature, position."),
        },
        "manage_schedules": {
            "operation": (("list", "get", "cancel", "reschedule"), True, "Schedule operation."),
            "job_id": (str, False, "Schedule job ID."),
            "delay_seconds": (float, False, "New delay in seconds (for reschedule)."),
            "execute_at": (str, False, "New ISO timestamp with UTC offset (for reschedule)."),
        },
        "undo": {
            "operation": (("revert", "capture", "restore", "discard", "list"), True, "Undo/snapshot operation."),
            "steps": (int, False, "Actions to revert (1-5)."),
            "snapshot_id": (str, False, "Snapshot ID (for restore/discard)."),
            "name": (str, False, "Snapshot name (for capture)."),
            "target": (dict, False, "Snapshot target selector (for capture)."),
        },
        "get_tool_help": {
            "topic": (TOOL_HELP_TOPICS, True, "Advanced feature topic."),
        },
    }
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
    "scope": "current_area or home (do not combine with area/floor; use 'home' ONLY when the user explicitly asks for the whole home/all rooms, never for a single device).",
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
                hint = "Optional for duration (omitting returns per-state durations), count, transitions or last_occurrence."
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
        anchor_keys = {
            "entity_id", "entity_ids", "query", "reference",
            "area", "floor", "scope", "domain", "device_class", "label",
        }
        if not (args.keys() & anchor_keys):
            return "entity_id", "get_history requires a target selector (entity_id, query, area, domain, or device_class)."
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
        if args.keys() & {"compare_start", "compare_end"} and (
            "compare_to" in args or not {"compare_start", "compare_end"} <= args.keys()
        ):
            return "compare_start", "Use compare_to alone or both compare_start and compare_end."
    if name == "summarize_states" and not args.get("aggregation"):
        return "aggregation", "Provide aggregation: count, min, max, average, sum, or overview."
    if name == "manage_schedules":
        op = args.get("operation")
        if not op:
            return "operation", "Provide operation: list, get, cancel, or reschedule."
        if op in ("get", "cancel", "reschedule") and not args.get("job_id"):
            return "job_id", f"manage_schedules(operation='{op}') requires job_id. Call operation='list' first to find job_id."
        if op == "reschedule" and not (args.keys() & {"delay_seconds", "execute_at"}):
            return "delay_seconds", "manage_schedules(operation='reschedule') requires job_id plus either delay_seconds or execute_at (ISO)."
    if name == "undo":
        op = args.get("operation")
        if not op:
            return "operation", "Provide operation: revert, capture, restore, discard, or list."
        if op == "capture":
            if not args.get("name"):
                return "name", "undo(operation='capture') requires name and target:{...}."
            if not isinstance(args.get("target"), dict) or not args.get("target"):
                return "target", "undo(operation='capture') requires target:{area|domain|entity_id|...} and name."
        if op in ("restore", "discard") and not args.get("snapshot_id"):
            return "snapshot_id", f"undo(operation='{op}') requires snapshot_id. Call undo(operation='list') first to find snapshot_id."
        if op == "revert" and "steps" in args and "record_id" in args:
            return "steps", "Pass either steps or record_id for undo(operation='revert'), not both."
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
        if not args.get("action"):
            return (
                "action",
                "Missing required action (e.g. action='turn_on', 'turn_off', 'toggle'). "
                "To adjust light brightness, color, or color_temp_kelvin, pass action='turn_on'.",
            )
    selectors = [k for k in ("entity_id", "entity_ids", "query", "reference") if k in args]
    if len(selectors) > 1:
        return selectors[0], "Pass only one of entity_id, entity_ids, query, or reference."
    if "execute_at" in args and "delay_seconds" in args:
        return "delay_seconds", "Pass either execute_at or delay_seconds, not both."
    if "delay_seconds" in args and "condition" in args:
        return "delay_seconds", "Do not combine delay_seconds with condition; pass after (ISO timestamp) inside condition to start watching after a time."
    if name == "control" and (args.keys() & {"for_seconds", "expires_in_seconds"}) and "condition" not in args:
        field = "for_seconds" if "for_seconds" in args else "expires_in_seconds"
        return field, f"{field} requires condition:{{entity_id, state|above/below+unit, trigger?}}."
    if isinstance(cond, dict):
        if "execute_at" in args and "after" in cond:
            return "execute_at", "Pass either condition.after or execute_at, not both."
        occ = cond.get("occurrence")
        if isinstance(occ, int) and not isinstance(occ, bool) and occ > 1 and cond.get("trigger") == "when_true":
            return "condition.occurrence", "occurrence > 1 requires trigger='on_crossing'."
    return None, None


_SELECTOR_KEYS = frozenset({
    "entity_id", "entity_ids", "query", "reference",
    "area", "floor", "scope", "domain", "device_class", "label",
    "exclude", "exclude_groups",
})
_EXTRA_PARAM_KEYS = frozenset({
    "color_temp_kelvin", "temperature", "position", "volume_level",
    "percentage", "option", "rgb_color", "hs_color", "xy_color",
    "effect", "hvac_mode", "preset_mode", "fan_mode", "swing_mode",
    "tilt_position", "is_volume_muted", "duration",
})
_TOP_LEVEL_LIGHT_KEYS = frozenset({
    "brightness_pct", "relative_brightness_pct", "color_name",
    "transition", "cycle_seconds",
})
_TOP_LEVEL_TIMING_KEYS = frozenset({
    "delay_seconds", "off_after_seconds", "execute_at",
    "for_seconds", "expires_in_seconds",
})
_ENTITY_ID_LIKE_RE = None
_HISTORY_PERIODS = frozenset({"today", "yesterday", "this_week", "last_week", "this_month", "last_month"})
_HISTORY_AGGREGATIONS = frozenset({"summary", "delta", "transitions", "count", "duration", "last_occurrence", "state_at"})
_INT_FIELDS = frozenset({
    "occurrence", "color_temp_kelvin", "position", "percentage", "limit", "steps",
})
_FLOAT_FIELDS = frozenset({
    "delay_seconds", "for_seconds", "expires_in_seconds", "off_after_seconds",
    "brightness_pct", "relative_brightness_pct", "transition", "cycle_seconds",
    "temperature", "volume_level", "hours", "above", "below",
})
_BOOL_FIELDS = frozenset({"exclude_groups", "include_related", "include_capabilities", "compact"})
_LOWER_ENUM_FIELDS = frozenset({
    "order", "scope", "trigger", "period", "aggregation",
    "group_by", "sort_by", "source", "operation", "reference",
})
_ISO_FIELDS = frozenset({"execute_at", "after", "start", "end", "at", "compare_start", "compare_end"})
_JSON_CONTAINER_FIELDS = frozenset({"condition", "actions", "params", "target", "exclude", "entity_ids"})
_REQUIRED_TEXT_FIELDS = frozenset({"action", "operation", "aggregation"})
_KNOWN_HA_DOMAINS = frozenset({
    "light", "switch", "cover", "climate", "media_player", "fan",
    "vacuum", "scene", "script", "input_boolean", "lock", "humidifier",
    "water_heater", "valve", "siren", "button", "number", "select",
})
_SECONDS_FIELDS = frozenset({
    "delay_seconds", "for_seconds", "expires_in_seconds", "off_after_seconds",
    "transition", "cycle_seconds",
})
_PERCENT_FIELDS = frozenset({"brightness_pct", "relative_brightness_pct", "percentage", "position"})
_DURATION_STR_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|sek|sekunde|sekunden|m|min|mins|minute|minutes|minuten|h|hr|hrs|hour|hours|std|stunde|stunden)\s*$",
    re.IGNORECASE,
)
_UNIT_NUMBER_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*(%|°?\s*[cf]|k|kelvin)\s*$", re.IGNORECASE)
_DOMAIN_ALIASES = {
    "lights": "light", "licht": "light", "lichter": "light", "lampe": "light", "lampen": "light",
    "switches": "switch", "schalter": "switch", "steckdose": "switch", "steckdosen": "switch",
    "sensors": "sensor", "sensoren": "sensor",
    "binary_sensors": "binary_sensor",
    "covers": "cover", "blinds": "cover", "shutters": "cover", "rollladen": "cover", "rollläden": "cover", "jalousie": "cover", "jalousien": "cover",
    "fans": "fan", "ventilator": "fan", "ventilatoren": "fan",
    "thermostats": "climate", "thermostat": "climate", "heizung": "climate", "heizungen": "climate",
    "media_players": "media_player",
    "locks": "lock", "schloss": "lock", "schlösser": "lock",
    "scenes": "scene", "szenen": "scene", "szene": "scene",
    "scripts": "script", "skript": "script", "skripte": "script",
    "vacuums": "vacuum", "staubsauger": "vacuum",
    "buttons": "button",
}
_ACTION_SYNONYMS = {
    "on": "turn_on", "switch_on": "turn_on", "enable": "turn_on", "power_on": "turn_on", "activate": "turn_on",
    "off": "turn_off", "switch_off": "turn_off", "disable": "turn_off", "power_off": "turn_off", "deactivate": "turn_off",
    "play_pause": "media_play_pause", "pause_play": "media_play_pause",
    "next": "media_next_track", "next_track": "media_next_track", "skip": "media_next_track",
    "previous": "media_previous_track", "prev_track": "media_previous_track", "previous_track": "media_previous_track",
}
_LIGHT_ADJUST_ACTIONS = frozenset({"dim", "brighten", "set_brightness", "set_color", "set_color_temp", "set_color_temperature"})
_TRIGGER_SYNONYMS = {
    "crossing": "on_crossing", "edge": "on_crossing", "next": "on_crossing", "change": "on_crossing", "on_change": "on_crossing",
    "true": "when_true", "immediate": "when_true", "now": "when_true", "already_true": "when_true",
}
_REFERENCE_SYNONYMS = {
    "last": "last_entity", "previous": "last_entity", "it": "last_entity",
    "last_search": "last_results", "last_room": "last_area",
    "this_room": "current_area", "here": "current_area",
}
_SCOPE_SYNONYMS = {
    "this_room": "current_area", "current_room": "current_area", "here": "current_area",
    "whole_home": "home", "all_rooms": "home",
}
_ORDER_SYNONYMS = {"ascending": "asc", "descending": "desc"}
_BINARY_STATE_ALIASES = {
    "open": "on", "opened": "on", "offen": "on", "geöffnet": "on", "geoeffnet": "on",
    "closed": "off", "close": "off", "zu": "off", "geschlossen": "off",
}


def _maybe_parse_json(key: str, value: Any) -> Any:
    if key not in _JSON_CONTAINER_FIELDS or not isinstance(value, str):
        return value
    s = value.strip()
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, (dict, list)):
                return parsed
        except ValueError:
            pass
    return value


def _parse_numeric_with_unit(key: str, s: str) -> int | float | None:
    if key in _SECONDS_FIELDS or key == "hours":
        m = _DURATION_STR_RE.match(s)
        if m:
            val = float(m.group(1))
            unit = m.group(2).casefold()
            if unit.startswith("h") or unit.startswith("st"):
                sec = val * 3600.0
            elif unit.startswith("m"):
                sec = val * 60.0
            else:
                sec = val
            out = sec / 3600.0 if key == "hours" else sec
            return int(out) if out.is_integer() else out
    if key in _PERCENT_FIELDS or key in ("color_temp_kelvin", "temperature"):
        m = _UNIT_NUMBER_RE.match(s)
        if m:
            val = float(m.group(1))
            unit = m.group(2).strip().casefold()
            if key in _PERCENT_FIELDS and unit == "%":
                return int(val) if val.is_integer() else val
            if key == "color_temp_kelvin" and unit in ("k", "kelvin"):
                return int(round(val))
            if key == "temperature" and ("c" in unit or "f" in unit):
                return int(val) if val.is_integer() else val
    return None


def _coerce_scalar(key: str, value: Any) -> Any:
    if isinstance(value, str):
        s = value.strip()
        if key in _BOOL_FIELDS:
            low = s.casefold()
            if low == "true":
                return True
            if low == "false":
                return False
        if key in _LOWER_ENUM_FIELDS and s:
            low = s.casefold()
            if key == "order":
                return _ORDER_SYNONYMS.get(low, low)
            if key == "reference":
                return _REFERENCE_SYNONYMS.get(low, low)
            if key == "scope":
                return _SCOPE_SYNONYMS.get(low, low)
            return low
        if key == "entity_id" and s:
            return s.lower()
        if key in _ISO_FIELDS and len(s) >= 19 and s[10] == " " and s[4] == "-" and s[7] == "-":
            return s[:10] + "T" + s[11:]
        if key in _INT_FIELDS and s:
            if s.lstrip("+-").isdigit():
                try:
                    return int(s)
                except ValueError:
                    pass
            parsed = _parse_numeric_with_unit(key, s)
            if isinstance(parsed, int):
                return parsed
        if key in _FLOAT_FIELDS and s:
            try:
                fval = float(s)
                return int(fval) if fval.is_integer() and s.lstrip("+-").isdigit() else fval
            except ValueError:
                parsed = _parse_numeric_with_unit(key, s)
                if parsed is not None:
                    return parsed
        return value
    return value


def _looks_like_entity_id(value: str) -> bool:
    if "." not in value or " " in value:
        return False
    dom, obj = value.split(".", 1)
    return bool(dom and obj) and all(c.isascii() and (c.isalnum() or c == "_") for c in dom + obj)


def _normalize_action_name(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    s = value.strip()
    if "." in s:
        dom, svc = s.split(".", 1)
        if dom.lower() in _KNOWN_HA_DOMAINS and svc:
            return svc
    return s


def _normalize_selector_block(obj: dict) -> dict:
    """Clean a dict containing selector fields (top-level args, target, or exclude)."""
    out: dict[str, Any] = {}
    for k, raw_v in obj.items():
        if raw_v is None:
            continue
        v = _coerce_scalar(k, _maybe_parse_json(k, raw_v))
        if isinstance(v, str) and not v.strip() and k not in _REQUIRED_TEXT_FIELDS:
            continue
        out[k] = v

    # Map common LLM alias 'type' -> 'domain' and normalize domain plurals / German words.
    if "type" in out and "domain" not in out and isinstance(out["type"], str):
        cand = _DOMAIN_ALIASES.get(out["type"].strip().lower(), out["type"].strip().lower())
        if cand in _KNOWN_HA_DOMAINS or cand in ("binary_sensor", "sensor", "person", "device_tracker", "weather", "calendar", "todo"):
            out.pop("type")
            out["domain"] = cand
    if isinstance(out.get("domain"), str):
        norm_dom = _DOMAIN_ALIASES.get(out["domain"].strip().lower())
        if norm_dom:
            out["domain"] = norm_dom

    # Map greater_than/gt -> above, less_than/lt -> below.
    for alias in ("greater_than", "gt"):
        if alias in out and "above" not in out:
            val = _coerce_scalar("above", out[alias])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out.pop(alias)
                out["above"] = val
    for alias in ("less_than", "lt"):
        if alias in out and "below" not in out:
            val = _coerce_scalar("below", out[alias])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out.pop(alias)
                out["below"] = val

    # Map unambiguous selector aliases: room -> area, entity -> entity_id/query, entities -> entity_ids.
    if "room" in out and "area" not in out and isinstance(out["room"], str) and out["room"].strip():
        out["area"] = out.pop("room")
    if "entity" in out and isinstance(out["entity"], str) and out["entity"].strip():
        cand = out["entity"].strip()
        if _looks_like_entity_id(cand.lower()) and "entity_id" not in out:
            out.pop("entity")
            out["entity_id"] = cand.lower()
        elif "query" not in out and not (out.keys() & {"entity_id", "entity_ids", "reference"}):
            out.pop("entity")
            out["query"] = cand
    if "entities" in out and "entity_ids" not in out and isinstance(out["entities"], (list, str)):
        out["entity_ids"] = out.pop("entities")

    # Normalize entity_id <-> entity_ids and deduplicate entity_ids.
    ent_id = out.get("entity_id")
    if isinstance(ent_id, list):
        cleaned_ids = list(dict.fromkeys(str(x).strip().lower() for x in ent_id if isinstance(x, str) and x.strip()))
        if len(cleaned_ids) == 1:
            out["entity_id"] = cleaned_ids[0]
        elif len(cleaned_ids) > 1 and "entity_ids" not in out:
            out.pop("entity_id")
            out["entity_ids"] = cleaned_ids

    ent_ids = out.get("entity_ids")
    if isinstance(ent_ids, str):
        parts = list(dict.fromkeys(p.strip().lower() for p in ent_ids.split(",") if p.strip()))
        if len(parts) == 1 and "entity_id" not in out:
            out.pop("entity_ids")
            out["entity_id"] = parts[0]
        elif len(parts) > 1:
            out["entity_ids"] = parts
    elif isinstance(ent_ids, list):
        cleaned_ids = list(dict.fromkeys(str(x).strip().lower() for x in ent_ids if isinstance(x, str) and x.strip()))
        if cleaned_ids:
            out["entity_ids"] = cleaned_ids
        else:
            out.pop("entity_ids")

    # Recursively normalize exclude (accept scalar entity_id or list of entity_ids;
    # never silently drop empty exclude:{}, because omitting a failed exclusion could act on unintended devices).
    if "exclude" in out:
        excl = out["exclude"]
        if isinstance(excl, str) and _looks_like_entity_id(excl.strip().lower()):
            out["exclude"] = {"entity_id": excl.strip().lower()}
        elif isinstance(excl, list) and excl and all(isinstance(x, str) and _looks_like_entity_id(x.strip().lower()) for x in excl):
            cleaned_excl = list(dict.fromkeys(x.strip().lower() for x in excl))
            out["exclude"] = {"entity_id": cleaned_excl[0]} if len(cleaned_excl) == 1 else {"entity_ids": cleaned_excl}
        elif isinstance(excl, dict) and excl:
            out["exclude"] = _normalize_selector_block(excl)

    # Normalize boolean or open/closed state words when clearly targeting a binary/on-off domain.
    st = out.get("state")
    ent = out.get("entity_id")
    dom = str(out.get("domain") or "").casefold()
    dc = str(out.get("device_class") or "").casefold()
    if isinstance(st, bool) and (
        dom in ("light", "switch", "fan", "binary_sensor", "input_boolean")
        or (isinstance(ent, str) and ent.split(".", 1)[0] in ("light", "switch", "fan", "binary_sensor", "input_boolean"))
    ):
        out["state"] = "on" if st else "off"
    elif isinstance(st, str):
        if (isinstance(ent, str) and ent.startswith("binary_sensor.")) or dc in ("window", "door", "opening", "garage_door"):
            mapped = _BINARY_STATE_ALIASES.get(st.strip().casefold())
            if mapped:
                out["state"] = mapped

    return out


def _canonicalize_condition(cond: Any) -> Any:
    cond = _maybe_parse_json("condition", cond)
    if not isinstance(cond, dict):
        return cond
    out = {k: v for k, v in cond.items() if v is not None}

    # Unwrap nested condition.trigger / condition.predicate / condition.when objects when unambiguous.
    for wrapper in ("trigger", "predicate", "when"):
        inner = _maybe_parse_json("condition", out.get(wrapper))
        if isinstance(inner, dict) and not (out.keys() & {"entity_id", "all", "any"}):
            out.pop(wrapper)
            for ik, iv in inner.items():
                if iv is None:
                    continue
                if ik not in out:
                    out[ik] = iv
            break

    # Coerce scalars and strip empty optional strings.
    cleaned: dict[str, Any] = {}
    for k, v in out.items():
        cv = _coerce_scalar(k, v)
        if isinstance(cv, str) and not cv.strip():
            continue
        cleaned[k] = cv
    out = cleaned

    # Map unambiguous condition field aliases.
    if "entity_id" not in out:
        for alias in ("sensor", "trigger_entity_id", "entity"):
            raw_ent = out.get(alias)
            if isinstance(raw_ent, str) and _looks_like_entity_id(raw_ent.strip().lower()):
                out.pop(alias)
                out["entity_id"] = raw_ent.strip().lower()
                break
    if "state" not in out:
        for alias in ("target_state", "to_state", "to"):
            raw_st = out.get(alias)
            if isinstance(raw_st, str) and raw_st.strip():
                out.pop(alias)
                out["state"] = raw_st.strip()
                break
    if "occurrence" not in out:
        for alias in ("count", "nth"):
            raw_occ = _coerce_scalar("occurrence", out.get(alias))
            if isinstance(raw_occ, int) and not isinstance(raw_occ, bool):
                out.pop(alias)
                out["occurrence"] = raw_occ
                break
    if "after" not in out and isinstance(out.get("start_after"), str) and out["start_after"].strip():
        out["after"] = _coerce_scalar("after", out.pop("start_after"))

    # Operator-style numeric condition: {entity_id, operator: '>'|'<'|'above'|'below', value, unit}.
    if "operator" in out and "value" in out and not (out.keys() & {"above", "below", "state"}):
        op_str = str(out["operator"]).strip().casefold()
        num_val = _coerce_scalar("above", out["value"])
        if isinstance(num_val, (int, float)) and not isinstance(num_val, bool):
            if op_str in (">", ">=", "gt", "gte", "above", "greater_than"):
                out.pop("operator")
                out.pop("value")
                out["above"] = num_val
            elif op_str in ("<", "<=", "lt", "lte", "below", "less_than"):
                out.pop("operator")
                out.pop("value")
                out["below"] = num_val
    for alias in ("greater_than", "gt"):
        if alias in out and "above" not in out:
            val = _coerce_scalar("above", out[alias])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out.pop(alias)
                out["above"] = val
    for alias in ("less_than", "lt"):
        if alias in out and "below" not in out:
            val = _coerce_scalar("below", out[alias])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out.pop(alias)
                out["below"] = val

    # Map common LLM aliases ('type', 'mode', 'trigger_type', 'trigger_mode') -> 'trigger'
    # and normalize trigger synonyms.
    if isinstance(out.get("trigger"), str):
        mapped_tr = _TRIGGER_SYNONYMS.get(out["trigger"].strip().casefold())
        if mapped_tr:
            out["trigger"] = mapped_tr
    if "trigger" not in out:
        for alias in ("type", "mode", "trigger_type", "trigger_mode"):
            raw_alias = out.get(alias)
            if isinstance(raw_alias, str):
                cand = raw_alias.strip().casefold()
                cand = _TRIGGER_SYNONYMS.get(cand, cand)
                if cand in ("on_crossing", "when_true"):
                    out.pop(alias)
                    out["trigger"] = cand
                    break

    # Normalize boolean or open/closed German & English state words for binary_sensor triggers.
    ent = out.get("entity_id")
    st = out.get("state")
    if isinstance(ent, str) and ent.startswith("binary_sensor."):
        if isinstance(st, bool):
            out["state"] = "on" if st else "off"
        elif isinstance(st, str):
            mapped = _BINARY_STATE_ALIASES.get(st.strip().casefold())
            if mapped:
                out["state"] = mapped

    # Recurse into all[] / any[] predicates.
    for group in ("all", "any"):
        if isinstance(out.get(group), dict):
            out[group] = [_canonicalize_condition(out[group])]
        elif isinstance(out.get(group), list):
            out[group] = [_canonicalize_condition(item) for item in out[group]]

    return out


def _target_domain_hint(obj: dict[str, Any]) -> str | None:
    src = obj.get("target") if isinstance(obj.get("target"), dict) else obj
    dom = src.get("domain")
    if isinstance(dom, str) and dom.strip():
        return dom.strip().lower()
    ent = src.get("entity_id")
    if isinstance(ent, str) and "." in ent:
        return ent.split(".", 1)[0].lower()
    ents = src.get("entity_ids")
    if isinstance(ents, list) and ents and all(isinstance(x, str) and "." in x for x in ents):
        doms = {x.split(".", 1)[0].lower() for x in ents}
        if len(doms) == 1:
            return next(iter(doms))
    return None


def _normalize_command_fields(obj: dict[str, Any], *, allow_timing: bool) -> None:
    """Normalize unambiguous command/light/timing aliases on a control call or batch item."""
    if "service" in obj and "action" not in obj and isinstance(obj["service"], str) and obj["service"].strip():
        obj["action"] = obj.pop("service")
    if "action" in obj:
        obj["action"] = _normalize_action_name(obj["action"])

    for alias in ("color", "colour"):
        if alias in obj and "color_name" not in obj and isinstance(obj[alias], str) and obj[alias].strip():
            obj["color_name"] = obj.pop(alias).strip()

    for alias in ("brightness_delta", "brightness_step_pct", "relative_brightness"):
        if alias in obj and "relative_brightness_pct" not in obj and "brightness_pct" not in obj:
            val = _coerce_scalar("relative_brightness_pct", obj[alias])
            if isinstance(val, (int, float)) and not isinstance(val, bool) and -100 <= val <= 100:
                obj.pop(alias)
                obj["relative_brightness_pct"] = val

    if "brightness" in obj and "brightness_pct" not in obj and "relative_brightness_pct" not in obj:
        val = _coerce_scalar("brightness_pct", obj["brightness"])
        if isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val <= 100:
            obj.pop("brightness")
            obj["brightness_pct"] = val

    for alias in ("kelvin", "color_temp"):
        if alias in obj and "color_temp_kelvin" not in obj:
            val = _coerce_scalar("color_temp_kelvin", obj[alias])
            if isinstance(val, int) and not isinstance(val, bool) and 1000 <= val <= 12000:
                obj.pop(alias)
                obj["color_temp_kelvin"] = val

    for alias in ("temp", "target_temperature"):
        if alias in obj and "temperature" not in obj:
            val = _coerce_scalar("temperature", obj[alias])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                obj.pop(alias)
                obj["temperature"] = val

    if "volume" in obj and "volume_level" not in obj:
        raw_vol = obj["volume"]
        if isinstance(raw_vol, str) and raw_vol.strip().endswith("%"):
            pct = _parse_numeric_with_unit("percentage", raw_vol.strip())
            if isinstance(pct, (int, float)) and 0 <= pct <= 100:
                obj.pop("volume")
                obj["volume_level"] = round(pct / 100.0, 3)
        else:
            val = _coerce_scalar("volume_level", raw_vol)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and 0.0 <= val <= 1.0:
                obj.pop("volume")
                obj["volume_level"] = val

    for alias in ("fade_seconds", "transition_seconds"):
        if alias in obj and "transition" not in obj:
            val = _coerce_scalar("transition", obj[alias])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                obj.pop(alias)
                obj["transition"] = val

    if allow_timing:
        if "delay" in obj and "delay_seconds" not in obj:
            val = _coerce_scalar("delay_seconds", obj["delay"])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                obj.pop("delay")
                obj["delay_seconds"] = val
        for alias in ("auto_off_seconds", "duration_seconds"):
            if alias in obj and "off_after_seconds" not in obj:
                val = _coerce_scalar("off_after_seconds", obj[alias])
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    obj.pop(alias)
                    obj["off_after_seconds"] = val

    # Hoist misplaced top-level light (and top-level timing) fields out of params:{...},
    # and strip None entries inside params.
    params_val = obj.get("params")
    if isinstance(params_val, dict):
        hoist_keys = _TOP_LEVEL_LIGHT_KEYS | (_TOP_LEVEL_TIMING_KEYS if allow_timing else frozenset())
        new_params = {k: _coerce_scalar(k, v) for k, v in params_val.items() if v is not None}
        for k in list(new_params.keys()):
            if k in hoist_keys and k not in obj:
                obj[k] = _coerce_scalar(k, new_params.pop(k))
        if new_params:
            obj["params"] = new_params
        else:
            obj.pop("params", None)

    # Normalize unambiguous action verb synonyms & infer implicit action when adjustment params make intent clear.
    dom_hint = _target_domain_hint(obj)
    act = obj.get("action")
    if isinstance(act, str):
        low_act = act.strip().casefold()
        if low_act in _ACTION_SYNONYMS:
            obj["action"] = _ACTION_SYNONYMS[low_act]
        elif low_act in _LIGHT_ADJUST_ACTIONS and (
            obj.keys() & {"brightness_pct", "relative_brightness_pct", "color_name", "color_temp_kelvin", "rgb_color", "hs_color", "xy_color", "effect"}
            or (isinstance(obj.get("params"), dict) and obj["params"].keys() & {"color_temp_kelvin", "rgb_color", "hs_color", "xy_color", "effect"})
        ):
            obj["action"] = "turn_on"
        elif dom_hint == "cover" and low_act in ("open", "close", "stop"):
            obj["action"] = f"{low_act}_cover"
    elif not act and "actions" not in obj:
        has_light_adjust = bool(
            (isinstance(obj.get("brightness_pct"), (int, float)) and obj["brightness_pct"] > 0)
            or obj.get("relative_brightness_pct") is not None
            or obj.get("color_name")
            or obj.keys() & {"color_temp_kelvin", "rgb_color", "hs_color", "xy_color", "effect"}
            or (isinstance(obj.get("params"), dict) and obj["params"].keys() & {"color_temp_kelvin", "rgb_color", "hs_color", "xy_color", "effect"})
        )
        if dom_hint == "light" and has_light_adjust:
            obj["action"] = "turn_on"
        elif dom_hint == "climate" and (
            "temperature" in obj or (isinstance(obj.get("params"), dict) and "temperature" in obj["params"])
        ):
            obj["action"] = "set_temperature"
        elif dom_hint == "cover" and (
            "position" in obj or (isinstance(obj.get("params"), dict) and "position" in obj["params"])
        ):
            obj["action"] = "set_cover_position"


def canonicalize_arguments(name: str, args: Any) -> Any:
    """Leniently normalize unambiguous structural wrappers without altering user intent."""
    if not isinstance(args, dict):
        return args
    # Unwrap accidental single-key {"arguments": {...}} / {"args": {...}} / {"parameters": {...}} envelopes.
    if len(args) == 1:
        only_key = next(iter(args))
        if only_key in ("arguments", "args", "parameters"):
            inner = _maybe_parse_json("params", args[only_key]) if isinstance(args[only_key], str) else args[only_key]
            if isinstance(inner, dict):
                args = inner
    out = _normalize_selector_block(args)

    if name == "control":
        _normalize_command_fields(out, allow_timing=True)

        # Wrap a single dict passed to actions into a 1-item list.
        if isinstance(out.get("actions"), dict):
            out["actions"] = [out["actions"]]

        # Flatten top-level target:{...} on single-target control calls when unambiguous.
        if "actions" not in out and isinstance(out.get("target"), dict) and not (out.keys() & _SELECTOR_KEYS):
            target = _normalize_selector_block(out.pop("target"))
            for tk, tv in target.items():
                if tk not in out:
                    out[tk] = tv

        # Move non-light extra action params (e.g. temperature, position, volume_level) into params:{...}.
        if "actions" not in out:
            extra_top = [k for k in list(out.keys()) if k in _EXTRA_PARAM_KEYS]
            if extra_top:
                params_obj = dict(out.get("params")) if isinstance(out.get("params"), dict) else {}
                for k in extra_top:
                    params_obj.setdefault(k, out.pop(k))
                out["params"] = params_obj

        # Canonicalize condition object and hoist misplaced for_seconds / expires_in_seconds to top level.
        if "condition" in out:
            cond = _canonicalize_condition(out["condition"])
            if isinstance(cond, dict):
                for top_key in ("for_seconds", "expires_in_seconds"):
                    if top_key in cond and top_key not in out:
                        out[top_key] = _coerce_scalar(top_key, cond.pop(top_key))
            out["condition"] = cond

        # Normalize actions[] items: wrap flat selector keys into target:{...}, normalize action, move extra params.
        if isinstance(out.get("actions"), list):
            norm_actions = []
            for item in out["actions"]:
                if not isinstance(item, dict):
                    norm_actions.append(item)
                    continue
                cleaned = _normalize_selector_block(item)
                _normalize_command_fields(cleaned, allow_timing=False)
                if isinstance(cleaned.get("target"), dict):
                    cleaned["target"] = _normalize_selector_block(cleaned["target"])
                elif cleaned.keys() & _SELECTOR_KEYS:
                    target_obj = {}
                    for k in list(cleaned.keys()):
                        if k in _SELECTOR_KEYS:
                            target_obj[k] = cleaned.pop(k)
                    cleaned["target"] = target_obj
                extra_item = [k for k in list(cleaned.keys()) if k in _EXTRA_PARAM_KEYS]
                if extra_item:
                    params_obj = dict(cleaned.get("params")) if isinstance(cleaned.get("params"), dict) else {}
                    for k in extra_item:
                        params_obj.setdefault(k, cleaned.pop(k))
                    cleaned["params"] = params_obj
                norm_actions.append(cleaned)
            out["actions"] = norm_actions

    elif name == "get_history":
        if "period" in out and isinstance(out["period"], str):
            norm_p = out["period"].strip().casefold().replace("-", "_").replace(" ", "_")
            if norm_p in _HISTORY_PERIODS:
                out["period"] = norm_p
        if "period" not in out:
            for alias in ("range", "timeframe"):
                raw_p = out.get(alias)
                if isinstance(raw_p, str):
                    norm_p = raw_p.strip().casefold().replace("-", "_").replace(" ", "_")
                    if norm_p in _HISTORY_PERIODS:
                        out.pop(alias)
                        out["period"] = norm_p
                        break
        if "hours" not in out and "lookback_hours" in out:
            val = _coerce_scalar("hours", out["lookback_hours"])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out.pop("lookback_hours")
                out["hours"] = val
        if "aggregation" not in out:
            for alias in ("metric", "stat", "mode"):
                raw_a = out.get(alias)
                if isinstance(raw_a, str):
                    cand = raw_a.strip().casefold().replace("-", "_").replace(" ", "_")
                    if cand in _HISTORY_AGGREGATIONS:
                        out.pop(alias)
                        out["aggregation"] = cand
                        break
        if "at" not in out and out.get("aggregation") == "state_at" and isinstance(out.get("timestamp"), str):
            out["at"] = _coerce_scalar("at", out.pop("timestamp"))

    elif name == "summarize_states":
        if "aggregation" not in out:
            for alias in ("metric", "stat"):
                if isinstance(out.get(alias), str) and out[alias].strip():
                    out["aggregation"] = out.pop(alias).strip().casefold()
                    break
        agg = out.get("aggregation")
        if isinstance(agg, str):
            mapped = {"avg": "average", "mean": "average", "total": "sum"}.get(agg.strip().casefold())
            if mapped:
                out["aggregation"] = mapped

    elif name == "manage_schedules":
        if "job_id" not in out:
            for alias in ("id", "schedule_id"):
                if isinstance(out.get(alias), str) and out[alias].strip():
                    out["job_id"] = out.pop(alias).strip()
                    break
        if "operation" not in out:
            for alias in ("action", "op"):
                raw_op = out.get(alias)
                if isinstance(raw_op, str) and raw_op.strip():
                    cand = raw_op.strip().casefold()
                    mapped = {
                        "delete": "cancel", "remove": "cancel", "stop": "cancel",
                        "show": "get" if "job_id" in out else "list",
                        "status": "get" if "job_id" in out else "list",
                    }.get(cand, cand)
                    if mapped in ("list", "get", "cancel", "reschedule"):
                        out.pop(alias)
                        out["operation"] = mapped
                        break
        if "delay" in out and "delay_seconds" not in out:
            val = _coerce_scalar("delay_seconds", out["delay"])
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out.pop("delay")
                out["delay_seconds"] = val

    elif name == "undo":
        if "operation" not in out:
            for alias in ("action", "op"):
                raw_op = out.get(alias)
                if isinstance(raw_op, str) and raw_op.strip():
                    cand = raw_op.strip().casefold()
                    mapped = {
                        "undo": "revert", "rollback": "revert",
                        "save": "capture", "snapshot": "capture",
                        "delete": "discard", "remove": "discard",
                    }.get(cand, cand)
                    if mapped in ("revert", "capture", "restore", "discard", "list"):
                        out.pop(alias)
                        out["operation"] = mapped
                        break
        op = out.get("operation")
        if "id" in out and isinstance(out["id"], str) and out["id"].strip():
            if op in ("restore", "discard") and "snapshot_id" not in out:
                out["snapshot_id"] = out.pop("id").strip()
            elif op == "revert" and "record_id" not in out:
                out["record_id"] = out.pop("id").strip()
        if op == "capture" and "target" not in out and (out.keys() & _SELECTOR_KEYS):
            target_obj = {}
            for k in list(out.keys()):
                if k in _SELECTOR_KEYS:
                    target_obj[k] = out.pop(k)
            out["target"] = target_obj
        elif op == "capture" and isinstance(out.get("target"), dict):
            out["target"] = _normalize_selector_block(out["target"])

    return out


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
                help_topic = _TOOL_HELP_ALIASES.get(name, "filters")
                diag_hint = (
                    "Unsupported argument(s): "
                    + ", ".join(extras[:4])
                    + f". Call get_tool_help(topic='{help_topic}') for exact parameters."
                )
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
