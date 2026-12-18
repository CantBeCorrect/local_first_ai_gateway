"""Validate the v2 design examples without importing Home Assistant or calling devices."""

import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parent
TOOLS = {
    "find_entities", "get_states", "summarize_states", "get_history",
    "control", "manage_schedules", "undo",
}
INVALID = [
    ("get_area_entities", {}),
    ("find_entities", {"entity_id": "light.desk", "entity_ids": ["light.desk"]}),
    ("get_states", {"attribute_value": 5}),
    ("get_states", {"limit": 21}),
    ("get_states", {"aggregation": "sum"}),
    ("summarize_states", {}),
    ("summarize_states", {"aggregation": "median"}),
    ("get_history", {"area": "Office", "period": "today", "hours": 3}),
    ("get_history", {"area": "Office", "aggregation": "duration"}),
    ("get_history", {"area": "Office", "aggregation": "state_at"}),
    ("control", {"action": "turn_off"}),
    ("control", {"entity_ids": [], "action": "turn_on"}),
    ("control", {"domain": "light", "action": "turn_on", "confirmed": True}),
    ("control", {"domain": "light", "action": "turn_on", "brightness_pct": 101}),
    ("control", {"action": "turn_off", "area": "Office", "scope": "home"}),
    ("control", {"action": "turn_off", "scope": "home", "exclude": {"exclude": {}}}),
    ("control", {"actions": []}),
    ("control", {"actions": [{"action": "turn_off", "target": {}}]}),
    ("control", {"domain": "cover", "action": "close_cover", "condition": {
        "entity_id": "sensor.office", "above": 25,
    }}),
    ("control", {"domain": "light", "action": "turn_on", "delay_seconds": 2,
                 "condition": {"entity_id": "binary_sensor.motion", "state": "on"}}),
    ("manage_schedules", {"operation": "cancel"}),
    ("manage_schedules", {"operation": "reschedule", "job_id": "a", "delay_seconds": 0}),
    ("undo", {"operation": "restore"}),
    ("undo", {"operation": "revert", "record_id": "a", "steps": 2}),
]

TARGET = {"entity_id": "light.desk", "action": "turn_on"}
AT = "2026-12-24T23:00:00+01:00"
SENSOR = {"entity_id": "sensor.office", "above": 25, "unit": "°C"}
VALID = [
    ("control", {**TARGET, "delay_seconds": 2592000, "off_after_seconds": 604800}),
    ("control", {**TARGET, "transition": 86400}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "when_true"},
                 "for_seconds": 604799, "expires_in_seconds": 604800}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "on_crossing"}}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "on_crossing", "occurrence": 2}}),
    ("control", {**TARGET, "condition": {**SENSOR, "occurrence": 2}}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "on_crossing", "after": AT}}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "on_crossing", "occurrence": 2, "after": AT}}),
    ("control", {**TARGET, "execute_at": AT, "condition": {**SENSOR, "trigger": "on_crossing"}}),
    ("control", {"entity_ids": [f"light.l{i}" for i in range(100)], "action": "turn_off"}),
    ("manage_schedules", {"operation": "reschedule", "job_id": "a", "execute_at": AT}),
]
INVALID.extend([
    ("control", {**TARGET, "delay_seconds": 2592001}),
    ("control", {**TARGET, "off_after_seconds": 604801}),
    ("control", {**TARGET, "transition": 86401}),
    ("control", {**TARGET, "cycle_seconds": 86401}),
    ("control", {**TARGET, "condition": SENSOR, "expires_in_seconds": 604801}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "always"}}),
    ("control", {**TARGET, "condition": {"any": [SENSOR] * 9}}),
    ("control", {**TARGET, "execute_at": AT, "delay_seconds": 1}),
    ("control", {**TARGET, "execute_at": AT, "condition": {**SENSOR, "after": AT}}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "when_true", "occurrence": 2}}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "on_crossing", "occurrence": 0}}),
    ("control", {**TARGET, "condition": {**SENSOR, "trigger": "on_crossing", "occurrence": 21}}),
    ("control", {**TARGET, "execute_at": "2026-12-24T23:00:00"}),
    ("control", {"entity_ids": [f"light.l{i}" for i in range(101)], "action": "turn_off"}),
    ("control", {"actions": [{"target": {"entity_id": f"light.l{i}"}, "action": "turn_off"}
                             for i in range(11)]}),
    ("manage_schedules", {"operation": "reschedule", "job_id": "a",
                          "delay_seconds": 1, "execute_at": AT}),
])


def check_contract():
    schema = json.loads((ROOT.parents[1] / "custom_components/local_first_ai_gateway/dynamic_entities/requests.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    covered = set()
    requests = responses = 0
    for path in sorted(ROOT.glob("*.md")):
        document = path.read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([^)]+)\)", document):
            if "://" not in link and not (ROOT / link.split("#")[0]).exists():
                raise ValueError(f"{path.name} has broken link {link}")
        for block in re.findall(r"```json\n(.*?)\n```", document, re.DOTALL):
            value = json.loads(block)
            if "ok" in value:
                if type(value["ok"]) is not bool or (
                    not value["ok"] and not {"error", "next_action"} <= value.keys()
                ):
                    raise ValueError(f"Invalid response in {path.name}: {value}")
                responses += 1
            else:
                validator.validate(value)
                covered.add(value["name"])
                requests += 1
    if covered != TOOLS or not responses:
        raise ValueError(f"Unexpected example coverage: {covered}, {responses} responses")
    for name, arguments in VALID:
        validator.validate({"name": name, "arguments": arguments})
    for name, arguments in INVALID:
        if validator.is_valid({"name": name, "arguments": arguments}):
            raise ValueError(f"Unexpectedly accepted {name} {arguments}")
    print(f"Checked {requests} calls across {len(covered)} tools, {responses} response "
          f"examples, {len(VALID)} valid boundary cases, {len(INVALID)} rejection cases and local links.")


if __name__ == "__main__":
    check_contract()
