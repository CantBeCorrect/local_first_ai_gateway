"""Optional Home Assistant electricity telemetry bridge to the gateway."""
from __future__ import annotations

import asyncio
import logging
import math
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event

from .const import (
    CONF_ELECTRICITY_BASE_PRICE_ENTITY,
    CONF_ELECTRICITY_DESKTOP_ENERGY_ENTITY,
    CONF_ELECTRICITY_DESKTOP_POWER_ENTITY,
    CONF_ELECTRICITY_HOUSE_DAILY_ENERGY_ENTITY,
    CONF_ELECTRICITY_PRICE_ENTITY,
)

_LOGGER = logging.getLogger(__name__)

ELECTRICITY_OPTION_KEYS = (
    CONF_ELECTRICITY_PRICE_ENTITY,
    CONF_ELECTRICITY_BASE_PRICE_ENTITY,
    CONF_ELECTRICITY_DESKTOP_POWER_ENTITY,
    CONF_ELECTRICITY_DESKTOP_ENERGY_ENTITY,
    CONF_ELECTRICITY_HOUSE_DAILY_ENERGY_ENTITY,
)


def _clean_entity_id(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _parse_float(state_obj) -> float | None:
    if state_obj is None or state_obj.state in (None, "", "unknown", "unavailable", "none"):
        return None
    try:
        num = float(state_obj.state)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num >= 0 else None


def _detect_currency(state_obj) -> str | None:
    if state_obj is None:
        return None
    unit = str(state_obj.attributes.get("unit_of_measurement") or "").strip().upper()
    if not unit:
        return None
    if "EUR" in unit or "€" in unit:
        return "EUR"
    if "USD" in unit or "$" in unit:
        return "USD"
    if "GBP" in unit or "£" in unit:
        return "GBP"
    if "CHF" in unit:
        return "CHF"
    if "CAD" in unit:
        return "CAD"
    if "AUD" in unit:
        return "AUD"
    return None


def _to_watts(state_obj) -> float | None:
    val = _parse_float(state_obj)
    if val is None:
        return None
    unit = str(state_obj.attributes.get("unit_of_measurement") or "").strip().lower()
    if unit == "kw":
        return val * 1000.0
    if unit == "mw":
        return val / 1000.0
    return val


def _to_kwh(state_obj) -> float | None:
    val = _parse_float(state_obj)
    if val is None:
        return None
    unit = str(state_obj.attributes.get("unit_of_measurement") or "").strip().lower()
    if unit == "wh":
        return val / 1000.0
    if unit == "mwh":
        return val * 1000.0
    return val


def build_electricity_payload(hass, options: dict[str, Any]) -> dict[str, Any]:
    """Read configured electricity entities from HA state and normalize units."""
    price_eid = _clean_entity_id(options.get(CONF_ELECTRICITY_PRICE_ENTITY))
    base_eid = _clean_entity_id(options.get(CONF_ELECTRICITY_BASE_PRICE_ENTITY))
    power_eid = _clean_entity_id(options.get(CONF_ELECTRICITY_DESKTOP_POWER_ENTITY))
    energy_eid = _clean_entity_id(options.get(CONF_ELECTRICITY_DESKTOP_ENERGY_ENTITY))
    house_eid = _clean_entity_id(options.get(CONF_ELECTRICITY_HOUSE_DAILY_ENERGY_ENTITY))

    price_state = hass.states.get(price_eid) if price_eid else None
    base_state = hass.states.get(base_eid) if base_eid else None
    power_state = hass.states.get(power_eid) if power_eid else None
    energy_state = hass.states.get(energy_eid) if energy_eid else None
    house_state = hass.states.get(house_eid) if house_eid else None

    price_val = _parse_float(price_state)
    base_val = _parse_float(base_state)
    power_w = _to_watts(power_state)
    energy_kwh = _to_kwh(energy_state)
    house_kwh = _to_kwh(house_state)
    currency = _detect_currency(price_state) or _detect_currency(base_state)

    return {
        "configured": bool(price_eid),
        "pricePerKwh": price_val,
        "basePriceMonthly": base_val,
        "desktopPowerWatts": power_w,
        "desktopEnergyKwh": energy_kwh,
        "houseDailyEnergyKwh": house_kwh,
        "currency": currency,
    }


class ElectricityTelemetryBridge:
    """Pushes user-configured HA electricity entity states to the gateway."""

    def __init__(self, hass, entry, api, debounce_seconds: float = 0.5):
        self._hass = hass
        self._entry = entry
        self._api = api
        self._debounce_seconds = debounce_seconds
        self._unsub = None
        self._pending_task: asyncio.Task | None = None
        self._tracked: tuple[str, ...] = ()
        self._closed = False

    def _entity_tuple(self, options: dict[str, Any]) -> tuple[str, ...]:
        ids = []
        for key in ELECTRICITY_OPTION_KEYS:
            eid = _clean_entity_id(options.get(key))
            if eid and eid not in ids:
                ids.append(eid)
        return tuple(ids)

    def start(self) -> None:
        self._resubscribe(self._entry.options)
        self._schedule_push(immediate=True)

    def reconfigure(self, options: dict[str, Any]) -> None:
        if self._closed:
            return
        self._resubscribe(options)
        self._schedule_push(immediate=True)

    def close(self) -> None:
        self._closed = True
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        if self._pending_task is not None and not self._pending_task.done():
            self._pending_task.cancel()
        self._pending_task = None

    def _resubscribe(self, options: dict[str, Any]) -> None:
        new_tracked = self._entity_tuple(options)
        if new_tracked == self._tracked and self._unsub is not None:
            return
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        self._tracked = new_tracked
        if new_tracked:
            self._unsub = async_track_state_change_event(
                self._hass, list(new_tracked), self._handle_state_change
            )

    @callback
    def _handle_state_change(self, _event) -> None:
        self._schedule_push(immediate=False)

    def _schedule_push(self, *, immediate: bool) -> None:
        if self._closed:
            return
        if self._pending_task is not None and not self._pending_task.done():
            if not immediate:
                return
            self._pending_task.cancel()
        delay = 0.0 if immediate else self._debounce_seconds
        self._pending_task = self._hass.async_create_task(self._push_after(delay))

    async def _push_after(self, delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            if self._closed:
                return
            payload = build_electricity_payload(self._hass, self._entry.options)
            await self._api.push_electricity_telemetry(payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.debug("Electricity telemetry push skipped (gateway unavailable or unsupported).")
