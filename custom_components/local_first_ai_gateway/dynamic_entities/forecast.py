"""Select one provider's daily forecast by Home Assistant's local date."""
from datetime import date, datetime, timedelta
from math import isfinite


def forecast_day(day: str, today: date) -> date:
    if day in ("today", "tomorrow"):
        return today + timedelta(days=int(day == "tomorrow"))
    target = date.fromisoformat(day)
    if target < today or target.isoformat() != day:
        raise ValueError("invalid_day")
    return target


def daily_forecast(rows, target, zone, attributes):
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        try:
            stamp = datetime.fromisoformat(row["datetime"])
        except (KeyError, TypeError, ValueError):
            continue
        if stamp.tzinfo:
            stamp = stamp.astimezone(zone)
        if stamp.date() != target:
            continue
        result = {}
        condition = row.get("condition")
        if isinstance(condition, str) and condition:
            result["condition"] = condition[:64]
        for field in ("temperature", "templow", "precipitation_probability", "precipitation", "wind_speed"):
            value = row.get(field)
            if type(value) in (float, int) and isfinite(value):
                result[field] = value
        if not result:
            continue
        for key in ("temperature_unit", "precipitation_unit", "wind_speed_unit"):
            if isinstance(attributes.get(key), str):
                result[key] = attributes[key][:16]
        return {"date": target.isoformat(), **result}
    return None
