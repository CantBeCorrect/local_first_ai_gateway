"""Freshness-verified local presence hints for secondary entity ranking."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

from .scope import DynamicEntitiesConfig, ScopeKind

STALE_STATES = frozenset({"unknown", "unavailable", "none", ""})


@dataclass(frozen=True, slots=True)
class PresenceReading:
    """Snapshot of a configured HA-local presence sensor."""

    state: str
    source_timestamp: datetime | None
    last_changed: datetime | None = None
    confidence: float | None = None
    available: bool = True


@dataclass(frozen=True, slots=True)
class PresenceHint:
    """Validated local area hint from presence; never grants authorization or overrides explicit wording."""

    area_id: str
    fresh: bool
    reason: str
    expose_text_in_prompt: bool = False


def resolve_presence_hint(
    config: DynamicEntitiesConfig,
    scope: ScopeKind,
    reading: PresenceReading | None,
    *,
    now: datetime,
    known_area_ids: frozenset[str] | set[str],
) -> PresenceHint | None:
    """Validate freshness, confidence, and explicit area mapping before surfacing a presence hint."""
    if not config.presence_enabled:
        return None
    if scope is ScopeKind.PUBLIC and not config.presence_enabled_public:
        return None
    if scope is ScopeKind.PRIVATE and not config.presence_enabled_private:
        return None
    if reading is None or not reading.available:
        return None

    state_clean = reading.state.strip()
    if state_clean.casefold() in STALE_STATES:
        return None

    # Freshness requires an actual observation timestamp, never last_changed alone.
    if reading.source_timestamp is None:
        return None

    obs = reading.source_timestamp
    if obs.tzinfo is None:
        obs = obs.replace(tzinfo=timezone.utc)
    now_utc = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    age_seconds = (now_utc - obs).total_seconds()
    if age_seconds < -5.0 or age_seconds > float(config.presence_max_age_seconds):
        return None

    if reading.confidence is not None and reading.confidence < config.presence_min_confidence:
        return None

    mapped_area = config.presence_area_map.get(state_clean)
    if not mapped_area:
        return None
    if known_area_ids and mapped_area not in known_area_ids:
        return None

    expose_text = (scope is ScopeKind.PRIVATE) or bool(config.public_presence_text)
    return PresenceHint(
        area_id=mapped_area,
        fresh=True,
        reason="fresh_presence_sensor",
        expose_text_in_prompt=expose_text,
    )
