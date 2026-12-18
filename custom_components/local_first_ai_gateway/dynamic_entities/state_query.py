"""Live state selection, pagination and aggregate calculations."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import math
from typing import Any

from .actions import ALLOWED_ACTIONS, _allowed_params_for
from .index import EntityRecord

STATE_ATTRIBUTE_ALLOWLIST = frozenset({
    "unit_of_measurement",
    "device_class",
    "state_class",
    # light
    "brightness",
    "color_mode",
    "supported_color_modes",
    "color_temp_kelvin",
    "min_color_temp_kelvin",
    "max_color_temp_kelvin",
    "rgb_color",
    "hs_color",
    "xy_color",
    "effect",
    "effect_list",
    # climate
    "current_temperature",
    "temperature",
    "target_temp_high",
    "target_temp_low",
    "min_temp",
    "max_temp",
    "hvac_mode",
    "hvac_modes",
    "preset_mode",
    "preset_modes",
    "fan_mode",
    "fan_modes",
    "swing_mode",
    "swing_modes",
    "humidity",
    "current_humidity",
    "min_humidity",
    "max_humidity",
    "target_temp_step",
    # cover
    "current_position",
    "current_tilt_position",
    # fan
    "percentage",
    "oscillating",
    "direction",
    # media_player
    "volume_level",
    "is_volume_muted",
    "media_title",
    "media_artist",
    "source",
    "source_list",
    "sound_mode",
    "sound_mode_list",
    "shuffle",
    "repeat",
    # select / input_select
    "options",
    # number / input_number
    "min",
    "max",
    "step",
    # vacuum
    "battery_level",
    "fan_speed",
    "fan_speed_list",
    # timer
    "duration",
    "remaining",
    "finishes_at",
    # calendar
    "message",
    "start_time",
    "end_time",
    "all_day",
    "location",
    # input_datetime
    "has_date",
    "has_time",
})

# Only scalar, explicitly selected attributes can be used as measurements.
READABLE_ATTRIBUTES = STATE_ATTRIBUTE_ALLOWLIST - {
    "supported_color_modes", "rgb_color", "hs_color", "xy_color", "effect_list",
    "hvac_modes", "preset_modes", "fan_modes", "swing_modes", "source_list",
    "sound_mode_list", "options", "fan_speed_list",
} | {"brightness_pct"}

_CAPABILITY_FIELDS = {
    "supported_color_modes", "min_color_temp_kelvin", "max_color_temp_kelvin", "effect_list",
    "hvac_modes", "preset_modes", "fan_modes", "swing_modes", "min_temp", "max_temp",
    "target_temp_step", "min_humidity", "max_humidity", "source_list", "sound_mode_list",
    "options", "fan_speed_list", "min", "max", "step", "supported_features",
}
MAX_STATE_LOOKUP_ENTITIES = 20


@dataclass(frozen=True, slots=True)
class LiveEntityState:
    """Live HA state snapshot. Filter attributes before returning them to the agent."""

    entity_id: str
    state: str
    last_updated: str | None = None
    attributes: Mapping[str, Any] | None = None
    last_changed: str | None = None
    temperature_unit: str | None = None


def finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def attribute_reading(
    attrs: Mapping[str, Any], key: str, temperature_unit: str | None,
) -> tuple[Any, str | None]:
    if key not in READABLE_ATTRIBUTES:
        raise ValueError("unsupported_attribute")
    if key == "brightness_pct":
        level = finite_number(attrs.get("brightness"))
        return (round(level * 100 / 255, 2) if level is not None else None), "%"
    unit = None
    if key in {"current_temperature", "temperature", "target_temp_high", "target_temp_low",
               "min_temp", "max_temp", "target_temp_step"}:
        unit = attrs.get("temperature_unit") or temperature_unit
    elif key in {"humidity", "current_humidity", "battery_level", "percentage",
                 "current_position", "current_tilt_position", "min_humidity", "max_humidity"}:
        unit = "%"
    elif key.endswith("_kelvin"):
        unit = "K"
    value = attrs.get(key)
    if not isinstance(value, (str, bool, int, float)) or isinstance(value, float) and not math.isfinite(value):
        return None, unit
    return value, unit


# Home Assistant EntityFeature bit masks by domain. A service being registered
# for a domain does not mean every device in that domain implements it.
_ACTION_FEATURES = {
    "cover": {"open_cover": 1, "close_cover": 2, "set_cover_position": 4, "stop_cover": 8,
              "open_cover_tilt": 16, "close_cover_tilt": 32, "stop_cover_tilt": 64, "set_cover_tilt_position": 128},
    "climate": {"set_temperature": 1 | 2, "set_humidity": 4, "set_fan_mode": 8, "set_preset_mode": 16,
                "set_swing_mode": 32, "turn_off": 128, "turn_on": 256},
    "fan": {"set_percentage": 1, "increase_speed": 1, "decrease_speed": 1, "oscillate": 2,
            "set_direction": 4, "set_preset_mode": 8, "turn_off": 16, "turn_on": 32},
    "media_player": {"media_pause": 1, "volume_set": 4, "volume_mute": 8, "media_previous_track": 16,
                     "media_next_track": 32, "turn_on": 128, "turn_off": 256, "volume_up": 1024 | 4,
                     "volume_down": 1024 | 4, "select_source": 2048, "media_stop": 4096,
                     "media_play": 16384, "media_play_pause": 16384 | 1, "shuffle_set": 32768,
                     "select_sound_mode": 65536, "repeat_set": 262144},
    "vacuum": {"pause": 4, "stop": 8, "return_to_base": 16, "set_fan_speed": 32, "locate": 512,
               "clean_spot": 1024, "start": 8192},
    "todo": {"add_item": 1, "remove_item": 2, "remove_completed_items": 2, "update_item": 4},
}
_PARAM_FEATURES = {
    "light": {"effect": 4, "flash": 8},
    "climate": {"temperature": 1, "target_temp_low": 2, "target_temp_high": 2},
    "fan": {"percentage": 1, "preset_mode": 8},
    "remote": {"activity": 4},
    "todo": {"due_date": 16, "due_datetime": 32, "description": 64},
}


def _capabilities(rec: EntityRecord, attrs: Mapping[str, Any], controllable: bool) -> dict:
    details = {key: attrs[key] for key in _CAPABILITY_FIELDS if key in attrs}
    actions = set(ALLOWED_ACTIONS.get(rec.domain, ())) if controllable else set()
    if rec.capabilities:
        actions.intersection_update(rec.capabilities)
    features = attrs.get("supported_features")
    blocked = set()
    if isinstance(features, int):
        for action, mask in _ACTION_FEATURES.get(rec.domain, {}).items():
            if not features & mask:
                actions.discard(action)
        blocked.update(key for key, mask in _PARAM_FEATURES.get(rec.domain, {}).items() if not features & mask)
    modes = set(attrs.get("supported_color_modes") or ())
    if rec.domain == "light" and modes:
        if modes == {"onoff"}:
            blocked.update(("brightness", "brightness_pct", "relative_brightness_pct", "transition"))
        else:
            details["brightness_pct"] = [0, 100]
        if not modes.intersection({"hs", "xy", "rgb", "rgbw", "rgbww"}):
            actions.discard("rainbow")
            blocked.update(("rgb_color", "color_name", "xy_color", "hs_color"))
        if not modes.intersection({"color_temp", "rgbww"}):
            blocked.add("color_temp_kelvin")
    details["actions"] = {
        action: sorted(_allowed_params_for(rec.domain, action) - blocked) for action in sorted(actions)
    }
    return details


@dataclass(slots=True)
class _Match:
    rec: EntityRecord
    live: LiveEntityState
    value: Any
    unit: str | None
    number: float | None

    def row(self, compact: bool, attribute: str | None, capabilities: bool = False,
            can_control: Callable[[EntityRecord], bool] | None = None) -> dict:
        rec, live = self.rec, self.live
        row = {"entity_id": rec.entity_id, "name": rec.name, "state": live.state}
        attrs = live.attributes or {}
        if compact:
            row["area"] = rec.area_name or rec.area_id
            if self.unit:
                row["unit"] = self.unit
        else:
            row.update(
                available=live.state not in ("unavailable", "unknown"),
                last_updated=live.last_updated, last_changed=live.last_changed,
                attributes={k: v for k, v in attrs.items() if k in STATE_ATTRIBUTE_ALLOWLIST},
            )
        if attribute:
            row.update(attribute=attribute, value=self.value, unit=self.unit)
        if capabilities:
            row["capabilities"] = _capabilities(rec, attrs, bool(can_control and can_control(rec)))
        return row


def _aggregate(matches: list[_Match], aggregation: str, attribute: str | None) -> dict:
    result = {"count": len(matches)}
    if aggregation == "count":
        result["value"] = len(matches)
    elif not matches:
        result["error"] = "no_numeric_matches"
    else:
        result["unit"] = matches[0].unit
        if aggregation in ("min", "max"):
            extreme = (min if aggregation == "min" else max)(matches, key=lambda match: match.number)
            result.update(value=extreme.number, entity=extreme.row(True, attribute))
        else:
            try:
                total = math.fsum(match.number for match in matches)
            except OverflowError:
                return {"error": "numeric_overflow"}
            result["value"] = total / len(matches) if aggregation == "average" else total
    return result


def read_states(
    records: list[EntityRecord],
    get_state: Callable[[str], LiveEntityState | None],
    visible: Callable[[EntityRecord], bool],
    *,
    state: str | None,
    unit: str | None,
    above: Any,
    below: Any,
    aggregation: str | None,
    compact: bool,
    offset: int,
    limit: int,
    attribute: str | None = None,
    attribute_value: Any = None,
    group_by: str | None = None,
    sort_by: str | None = None,
    order: str = "asc",
    include_capabilities: bool = False,
    can_control: Callable[[EntityRecord], bool] | None = None,
) -> dict[str, Any]:
    """Filter and sort the authorized population before paging or aggregating."""
    if aggregation is not None:
        aggregation = aggregation.strip().lower()
        if aggregation in ("avg", "mean"):
            aggregation = "average"
    if aggregation not in (None, "count", "min", "max", "average", "sum"):
        return {
            "ok": False,
            "error": "unsupported_aggregation",
            "allowed_aggregations": ["count", "min", "max", "average", "sum"],
        }
    if attribute is not None and attribute not in READABLE_ATTRIBUTES:
        return {"ok": False, "error": "unsupported_attribute"}
    if attribute_value is not None and not attribute:
        return {"ok": False, "error": "missing_attribute"}
    if group_by is not None:
        group_by = group_by.strip().lower()
    if group_by not in (None, "area", "domain", "state"):
        return {"ok": False, "error": "unsupported_group_by", "allowed_group_by": ["area"]}
    if group_by and not aggregation:
        aggregation = "count"
    if sort_by is not None:
        sort_by = sort_by.strip().lower()
    order = order.strip().lower()
    sort_fields = ("area", "count", "value") if group_by else (
        "state", "value", "name", "area", "entity_id", "last_changed", "last_updated"
    )
    if (sort_by and sort_by not in sort_fields) or order not in ("asc", "desc"):
        return {
            "ok": False,
            "error": "invalid_sort",
            "allowed_sort_by": list(sort_fields),
            "allowed_order": ["asc", "desc"],
        }
    low, high = finite_number(above), finite_number(below)
    if (above is not None and low is None) or (below is not None and high is None):
        return {"ok": False, "error": "invalid_numeric_filter"}
    if low is not None and high is not None and low >= high:
        return {"ok": False, "error": "invalid_numeric_range"}

    numeric = (low is not None or high is not None or aggregation not in (None, "count")
               or (sort_by == "value" and not aggregation))
    matches: list[_Match] = []
    units: set[str | None] = set()
    skipped = 0
    more = False
    if not (aggregation or state or unit or numeric or attribute or sort_by):
        more = len(records) > offset + limit
        records = records[offset:offset + limit]
        page_start = 0
    else:
        page_start = offset
    for rec in records:
        if not visible(rec):
            return {"ok": False, "error": "not_found_or_unauthorized"}
        live = get_state(rec.entity_id)
        if live is None or not visible(rec):
            return {"ok": False, "error": "not_found_or_unauthorized"}
        if state is not None and live.state != state:
            continue
        attrs = live.attributes or {}
        if attribute:
            value, actual_unit = attribute_reading(attrs, attribute, live.temperature_unit)
            if value is None or live.state in ("unknown", "unavailable"):
                skipped += 1
                continue
            if attribute_value is not None and str(attribute_value) != str(value):
                continue
        else:
            value, actual_unit = live.state, attrs.get("unit_of_measurement")
        if unit is not None and actual_unit != unit:
            continue
        number = finite_number(value)
        if numeric:
            if number is None:
                skipped += 1
                continue
            units.add(str(actual_unit) if actual_unit is not None else None)
            if len(units) > 1:
                return {"ok": False, "error": "incompatible_units"}
            if (low is not None and number <= low) or (high is not None and number >= high):
                continue
        matches.append(_Match(rec, live, value, actual_unit, number))
        if not (aggregation or numeric or sort_by or attribute) and len(matches) > page_start + limit:
            break

    result = {"ok": True, "truncated": False}
    if skipped:
        result["skipped"] = skipped
    if aggregation:
        result["aggregation"] = aggregation
        if not group_by:
            result.update(_aggregate(matches, aggregation, attribute))
            result["ok"] = "error" not in result
            return result
        groups: dict[str | None, list[_Match]] = {}
        for match in matches:
            key = (match.live.state if group_by == "state" else match.rec.domain
                   if group_by == "domain" else match.rec.area_name or match.rec.area_id)
            groups.setdefault(key, []).append(match)
        rows = []
        for area, members in groups.items():
            group = _aggregate(members, aggregation, attribute)
            if "error" in group:
                return {"ok": False, **group}
            rows.append({group_by: area, **group})
        field = sort_by if sort_by and sort_by != "area" else group_by
        rows.sort(key=lambda row: row[field] if row[field] is not None else "", reverse=order == "desc")
        result["groups"] = rows[offset:offset + limit]
        more = len(rows) > offset + limit
    else:
        if sort_by:
            def key(item: _Match):
                if sort_by == "value":
                    return item.number
                if sort_by == "state":
                    return (0, item.number) if item.number is not None else (1, item.live.state.casefold())
                if sort_by == "area":
                    return (item.rec.area_name or item.rec.area_id or "").casefold()
                obj = item.rec if sort_by in ("name", "entity_id") else item.live
                return (getattr(obj, sort_by) or "").casefold()
            matches.sort(key=key, reverse=order == "desc")
        more = more or len(matches) > page_start + limit
        result["entities"] = [
            match.row(compact, attribute, include_capabilities, can_control)
            for match in matches[page_start:page_start + limit]
        ]
    result.update(truncated=more, has_more=more, next_cursor=str(offset + limit) if more else None)
    return result
