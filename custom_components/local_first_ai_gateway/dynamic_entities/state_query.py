"""Live state selection, pagination and aggregate calculations."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import math
from typing import Any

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

MAX_STATE_LOOKUP_ENTITIES = 20


@dataclass(frozen=True, slots=True)
class LiveEntityState:
    """Live HA state snapshot. Filter attributes before returning them to the agent."""

    entity_id: str
    state: str
    last_updated: str | None = None
    attributes: Mapping[str, Any] | None = None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _row(rec: EntityRecord, live: LiveEntityState, compact: bool) -> dict[str, Any]:
    row = {"entity_id": rec.entity_id, "name": rec.name, "state": live.state}
    attrs = live.attributes or {}
    if compact:
        row["area"] = rec.area_name or rec.area_id
        if attrs.get("unit_of_measurement"):
            row["unit"] = attrs["unit_of_measurement"]
    else:
        row.update(
            available=live.state not in ("unavailable", "unknown"),
            last_updated=live.last_updated,
            attributes={k: v for k, v in attrs.items() if k in STATE_ATTRIBUTE_ALLOWLIST},
        )
    return row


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
) -> dict[str, Any]:
    """Apply live filters before pagination. Never aggregate only the first page."""
    if aggregation not in (None, "count", "min", "max", "average", "sum"):
        return {"ok": False, "error": "unsupported_aggregation"}
    low, high = _number(above), _number(below)
    if (above is not None and low is None) or (below is not None and high is None):
        return {"ok": False, "error": "invalid_numeric_filter"}
    if low is not None and high is not None and low >= high:
        return {"ok": False, "error": "invalid_numeric_range"}

    numeric = low is not None or high is not None or aggregation not in (None, "count")
    rows: list[dict[str, Any]] = []
    values: list[float] = []
    units: set[str | None] = set()
    extreme: tuple[float, EntityRecord, LiveEntityState] | None = None
    count = skipped = 0
    more = False
    if not (aggregation or state or unit or numeric):
        more = len(records) > offset + limit
        records = records[offset:offset + limit]
        # The unfiltered slice starts at the requested offset.
        count = offset

    for rec in records:
        if not visible(rec):
            return {"ok": False, "error": "not_found_or_unauthorized"}
        live = get_state(rec.entity_id)
        if live is None or not visible(rec):
            return {"ok": False, "error": "not_found_or_unauthorized"}
        if state is not None and live.state != state:
            continue
        actual_unit = (live.attributes or {}).get("unit_of_measurement")
        if unit is not None and actual_unit != unit:
            continue
        if numeric:
            value = _number(live.state)
            if value is None:
                skipped += 1
                continue
            # Check units before comparing thresholds, even across page boundaries.
            units.add(str(actual_unit) if actual_unit is not None else None)
            if len(units) > 1:
                return {"ok": False, "error": "incompatible_units"}
            if (low is not None and value <= low) or (high is not None and value >= high):
                continue
            if aggregation in ("average", "sum"):
                values.append(value)
            elif aggregation in ("min", "max") and (
                extreme is None or (value < extreme[0] if aggregation == "min" else value > extreme[0])
            ):
                extreme = (value, rec, live)
        count += 1
        if aggregation or count <= offset:
            continue
        if len(rows) == limit:
            more = True
            if not numeric:
                break
            continue
        rows.append(_row(rec, live, compact))

    if aggregation is None:
        result = {
            "ok": True, "entities": rows, "truncated": more, "has_more": more,
            "next_cursor": str(offset + len(rows)) if more else None,
        }
    else:
        result = {"ok": True, "aggregation": aggregation, "count": count, "truncated": False}
        if aggregation == "count":
            result["value"] = count
        elif not count:
            return {"ok": False, "error": "no_numeric_matches", "skipped": skipped}
        else:
            result["unit"] = next(iter(units))
            if extreme is not None:
                result["value"] = extreme[0]
                result["entity"] = _row(extreme[1], extreme[2], compact=True)
            else:
                try:
                    total = math.fsum(values)
                except OverflowError:
                    return {"ok": False, "error": "numeric_overflow"}
                result["value"] = total / count if aggregation == "average" else total
    if skipped:
        result["skipped"] = skipped
    return result
