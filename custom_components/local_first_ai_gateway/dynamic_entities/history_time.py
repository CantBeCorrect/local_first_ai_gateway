"""Resolve local calendar periods once, then do elapsed-time math in UTC."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import math
from zoneinfo import ZoneInfo


@dataclass(frozen=True, slots=True)
class Window:
    start: datetime
    end: datetime

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600

    def describe(self) -> dict:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "interval_hours": self.hours}


def _parse(value: str, zone: ZoneInfo) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("invalid_timestamp") from None
    if dt.tzinfo is None:
        local = dt.replace(tzinfo=zone)
        if local.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != dt:
            raise ValueError("nonexistent_local_time")
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError("ambiguous_local_time_specify_offset")
        dt = local
    return dt.astimezone(UTC)


ALLOWED_PERIODS = ("today", "yesterday", "this_week", "last_week", "this_month", "last_month")


def _normalize_period(period: str) -> str:
    return period.strip().lower().replace(" ", "_").replace("-", "_")


def _calendar(period: str, now: datetime, zone: ZoneInfo) -> Window:
    period = _normalize_period(period)
    today = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    if period == "today":
        start, end = today, now
    elif period == "yesterday":
        start, end = today - timedelta(days=1), today
    elif period == "this_week":
        start, end = week, now
    elif period == "last_week":
        start, end = week - timedelta(days=7), week
    elif period == "this_month":
        start, end = month, now
    elif period == "last_month":
        start, end = (month - timedelta(days=1)).replace(day=1), month
    else:
        raise ValueError("invalid_period")
    return Window(start.astimezone(UTC), end.astimezone(UTC))


def resolve_windows(
    *, now: datetime, zone: ZoneInfo, max_hours: int, aggregation: str,
    hours: float | None = None, period: str | None = None, start: str | None = None,
    end: str | None = None, at: str | None = None, compare_to: str | None = None,
    compare_start: str | None = None, compare_end: str | None = None,
) -> list[Window]:
    now = now.astimezone(UTC)
    if aggregation == "state_at":
        if not at or any((period, start, end, hours is not None, compare_to, compare_start, compare_end)):
            raise ValueError("state_at_requires_only_at")
        instant = _parse(at, zone)
        if instant > now:
            raise ValueError("future_timestamp")
        # Include the exact instant even on recorders with an exclusive upper bound.
        return [Window(instant - timedelta(seconds=1), instant + timedelta(microseconds=1))]
    if at or sum((bool(period), bool(start or end), hours is not None)) > 1:
        raise ValueError("conflicting_time_selectors")
    if period:
        primary = _calendar(period, now, zone)
    elif start or end:
        if not start:
            raise ValueError("missing_start")
        primary = Window(_parse(start, zone), _parse(end, zone) if end else now)
    else:
        try:
            length = min(24, max_hours) if hours is None else float(hours)
        except (ValueError, TypeError, OverflowError):
            raise ValueError("invalid_interval") from None
        if isinstance(hours, bool) or not math.isfinite(length) or length <= 0:
            raise ValueError("invalid_interval")
        if length > max_hours:
            raise ValueError("interval_exceeds_limit")
        primary = Window(now - timedelta(hours=length), now)
    windows = [primary]
    if compare_start or compare_end:
        if compare_to or not compare_start or not compare_end:
            raise ValueError("invalid_comparison_range")
        windows.append(Window(_parse(compare_start, zone), _parse(compare_end, zone)))
    elif compare_to and _normalize_period(compare_to) == "previous_period":
        windows.append(Window(primary.start - (primary.end - primary.start), primary.start))
    elif compare_to:
        windows.append(_calendar(compare_to, now, zone))
    for window in windows:
        if window.end > now or window.start >= window.end:
            raise ValueError("invalid_interval")
        if window.hours > max_hours:
            raise ValueError("interval_exceeds_limit")
    return windows
