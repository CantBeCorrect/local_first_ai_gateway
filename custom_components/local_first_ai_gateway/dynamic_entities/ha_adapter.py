"""Version-scoped Home Assistant adapter isolating HA Core dependencies and schema differences."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import logging
import time
from typing import Any
import uuid

_LOGGER = logging.getLogger(__name__)

from ..voice_sessions import assist_tag
from ..const import CONF_BRAVE_SEARCH_KEY, CONF_URL, DOMAIN
from .actions import ALLOWED_ACTIONS, ActionExecutor, ActionInvocationOutcome
from .context import build_initial_context, build_static_instructions, is_german_language
from .forecast import daily_forecast, forecast_day
from .history import HistoryProvider, HistorySample, RecorderUnavailableError
from .index import EntityRecord
from .presence import PresenceReading, resolve_presence_hint
from .scope import CallerInfo, PUBLIC_API_ID, STRICT_PRIVATE_MODELS, ScopeKind, is_v2_tool_schema, normalize_url_origin
from .tools import DynamicToolSuite, enforce_result_byte_budget
from .verification import expected_outcome
from .state_query import attribute_reading, finite_number

# Shared by the concurrent operations of a single control invocation.
_action_marks: ContextVar[dict | None] = ContextVar("voice_action_marks", default=None)

CONF_MODEL = "model"
CONF_LLM_HASS_API = "llm_hass_api"
_PRIVATE_WEB_PROFILES = {"gateway-private", "gateway-private-interactive", "gateway-voice-private"}

_CONTROL_DESCRIPTION = (
    "Control exposed devices. Lights: turn_on (brightness/color), turn_off, toggle, rainbow (color cycle), "
    "stop_light_effect. Send one call per action; scheduled actions wait independently."
)
_GERMAN_CONTROL_DESCRIPTION = (
    "Steuere freigegebene Geräte. Licht: turn_on (Helligkeit/Farbe), turn_off, toggle, rainbow (Farbwechsel), "
    "stop_light_effect. Je Aktion ein Aufruf; geplante Aktionen laufen unabhängig."
)

try:
    from homeassistant.components.homeassistant.exposed_entities import async_should_expose
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.core import Context, HomeAssistant
    from homeassistant.exceptions import HomeAssistantError, Unauthorized
    from homeassistant.helpers import (
        area_registry as ar,
        device_registry as dr,
        entity_registry as er,
        floor_registry as fr,
        llm,
    )
    from homeassistant.helpers.entity_registry import RegistryEntryDisabler

    HA_AVAILABLE = True
    try:
        from homeassistant.components.conversation import chat_log as ha_chat_log
    except ImportError:  # pragma: no cover - older HA Core releases
        ha_chat_log = None  # type: ignore[assignment]
except ImportError:  # pragma: no cover - pure Python unit-test mode
    HA_AVAILABLE = False
    ha_chat_log = None  # type: ignore[assignment]
    async_should_expose = None  # type: ignore[assignment]
    llm = None  # type: ignore[assignment]


def detect_ha_capabilities() -> dict[str, Any]:
    """Inspect installed HA Core LLM schema, ToolResult, and agent_id capabilities."""
    if not HA_AVAILABLE:
        return {
            "ha_available": False,
            "schema_library": "pure",
            "tool_result_class": False,
            "llm_context_has_agent_id": False,
            "chat_log_partitioned_by_agent": False,
        }
    has_agent_id = hasattr(llm.LLMContext, "__dataclass_fields__") and "agent_id" in llm.LLMContext.__dataclass_fields__
    has_tool_result = hasattr(llm, "ToolResult")
    schema_lib = "probatio" if _load_probatio() is not None else "voluptuous"
    # Audited through HA Core 2026.12.1: DATA_CHAT_LOGS is keyed by conversation_id alone.
    chat_log_partitioned = False
    return {
        "ha_available": True,
        "schema_library": schema_lib,
        "tool_result_class": has_tool_result,
        "llm_context_has_agent_id": has_agent_id,
        "chat_log_partitioned_by_agent": chat_log_partitioned,
    }


def _load_probatio():
    try:
        import probatio
        return probatio
    except ImportError:
        return None


_SCHEMA_CACHE: dict[tuple[Any, ...], Any] = {}
_PASSTHROUGH_SCHEMA_CACHE: dict[tuple[Any, ...], Any] = {}
_PASSTHROUGH_SCHEMA_CLASSES: dict[type, type | None] = {}
INDEX_REFRESH_TTL_SECONDS = 300.0


def _spec_type_key(typ: Any) -> Any:
    if isinstance(typ, dict):
        return _spec_cache_key(typ)
    if hasattr(typ, "item"):
        return (type(typ).__name__, _spec_type_key(typ.item))
    return typ


def _spec_cache_key(spec: dict[str, tuple[Any, bool, str]]) -> tuple[Any, ...]:
    return tuple(
        (name, _spec_type_key(typ), req, desc)
        for name, (typ, req, desc) in spec.items()
    )


def _build_fields(lib: Any, spec: dict[str, tuple[Any, bool, str]]) -> Any:
    fields: dict[Any, Any] = {}
    for name, (typ, req, desc) in spec.items():
        key = lib.Required(name, description=desc) if req else lib.Optional(name, description=desc)
        if isinstance(typ, dict):
            fields[key] = _build_fields(lib, typ)
        elif hasattr(typ, "item"):
            item_schema = _build_fields(lib, typ.item) if isinstance(typ.item, dict) else typ.item
            fields[key] = [item_schema]
        elif isinstance(typ, tuple):
            fields[key] = lib.In(list(typ)) if hasattr(lib, "In") else str
        elif typ is object:
            fields[key] = lib.Any(str, bool, int, float)
        elif typ is float:
            fields[key] = lib.Any(int, float)
        else:
            fields[key] = typ
    return lib.Schema(fields)


def _passthrough_schema(lib: Any, base: Any) -> Any:
    """Wrap a compiled Schema so OpenAPI stays strict while dict args pass through to contract.validate()."""
    base_cls = lib.Schema
    if base_cls not in _PASSTHROUGH_SCHEMA_CLASSES:
        try:
            class _PassthroughSchema(base_cls):
                def __call__(self, data: Any) -> Any:
                    if isinstance(data, dict):
                        return data
                    return super().__call__(data)

            probe = _PassthroughSchema(base.schema)
            if hasattr(lib, "to_openapi"):
                lib.to_openapi(probe, openapi_version="3.1.0")
            _PASSTHROUGH_SCHEMA_CLASSES[base_cls] = _PassthroughSchema
        except Exception:  # noqa: BLE001 - fall back if schema library rejects subclasses
            _PASSTHROUGH_SCHEMA_CLASSES[base_cls] = None
    cls = _PASSTHROUGH_SCHEMA_CLASSES[base_cls]
    if cls is None:
        return base
    return cls(base.schema)


def _build_schema(
    spec: dict[str, tuple[Any, bool, str]],
    *,
    metrics: Any = None,
    passthrough_dicts: bool = False,
):
    """Build and cache probatio.Schema (>=2026.10) or voluptuous.Schema (<=2026.8)."""
    cache_key = _spec_cache_key(spec)
    cache = _PASSTHROUGH_SCHEMA_CACHE if passthrough_dicts else _SCHEMA_CACHE
    cached = cache.get(cache_key)
    if cached is not None:
        if metrics is not None and hasattr(metrics, "schema_cache_hits"):
            metrics.schema_cache_hits += 1
        return cached
    prob = _load_probatio()
    if prob is not None:
        lib = prob
    else:
        import voluptuous as vol  # type: ignore[import-not-found]
        lib = vol
    base = _SCHEMA_CACHE.get(cache_key)
    if base is None:
        base = _build_fields(lib, spec)
        _SCHEMA_CACHE[cache_key] = base
    schema = _passthrough_schema(lib, base) if passthrough_dicts else base
    cache[cache_key] = schema
    return schema


def load_entity_records_from_hass(hass: Any) -> list[EntityRecord]:
    """Build immutable metadata records from HA registries and current state table."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)
    floor_reg = fr.async_get(hass)
    label_reg = None
    try:
        from homeassistant.helpers import label_registry as lr
        label_reg = lr.async_get(hass)
    except Exception:  # noqa: BLE001
        label_reg = None

    states_by_id = {st.entity_id: st for st in hass.states.async_all()}
    seen_ids: set[str] = set()
    records: list[EntityRecord] = []

    def _area_and_floor(area_id: str | None):
        if not area_id:
            return None, (), None, None, ()
        area = area_reg.async_get_area(area_id)
        if area is None:
            return None, (), None, None, ()
        floor = floor_reg.async_get_floor(area.floor_id) if getattr(area, "floor_id", None) else None
        return (
            area.name,
            tuple(sorted(a.strip() for a in (getattr(area, "aliases", ()) or ()) if isinstance(a, str) and a.strip())),
            floor.floor_id if floor else None,
            floor.name if floor else None,
            tuple(sorted(a.strip() for a in (getattr(floor, "aliases", ()) or ()) if isinstance(a, str) and a.strip())) if floor else (),
        )

    for entry in ent_reg.entities.values():
        seen_ids.add(entry.entity_id)
        if getattr(entry, "disabled_by", None) is not None and not isinstance(entry.disabled_by, RegistryEntryDisabler):
            continue
        if entry.disabled_by is not None:
            continue
        if getattr(entry, "hidden_by", None) is not None:
            continue
        state = states_by_id.get(entry.entity_id)
        device = dev_reg.async_get(entry.device_id) if entry.device_id else None
        bridge_id: str | None = None
        if device is not None and getattr(device, "via_device_id", None):
            cur_bridge = device.via_device_id
            seen_bridges: set[str] = {device.id} if getattr(device, "id", None) else set()
            while cur_bridge and cur_bridge not in seen_bridges:
                seen_bridges.add(cur_bridge)
                bridge_id = cur_bridge
                parent_dev = dev_reg.async_get(cur_bridge)
                cur_bridge = getattr(parent_dev, "via_device_id", None) if parent_dev is not None else None
        effective_area_id = entry.area_id or (device.area_id if device else None)
        area_name, area_aliases, floor_id, floor_name, floor_aliases = _area_and_floor(effective_area_id)
        attrs = state.attributes if state is not None else {}
        member_ids = tuple(str(m) for m in (attrs.get("entity_id") or ()) if isinstance(m, str))
        is_group = (getattr(entry, "platform", None) == "group" or entry.domain == "group"
                    or bool(member_ids) and entry.domain in ("light", "switch", "cover", "fan"))
        name = (
            (state.name if state is not None else None)
            or entry.name
            or entry.original_name
            or entry.entity_id
        )
        aliases = tuple(sorted(a.strip() for a in (getattr(entry, "aliases", ()) or ()) if isinstance(a, str) and a.strip()))
        raw_labels = set(getattr(entry, "labels", ()) or ()) | set(getattr(device, "labels", ()) or ())
        label_values: set[str] = set()
        for lb in raw_labels:
            lb_str = str(lb).strip()
            if not lb_str:
                continue
            label_values.add(lb_str)
            if label_reg is not None:
                lb_entry = label_reg.async_get_label(lb_str)
                if lb_entry is not None and getattr(lb_entry, "name", None):
                    label_values.add(str(lb_entry.name).strip())
        labels = tuple(sorted(label_values))
        records.append(
            EntityRecord(
                entity_id=entry.entity_id,
                domain=entry.domain,
                name=name,
                aliases=aliases,
                device_class=entry.device_class or entry.original_device_class or attrs.get("device_class"),
                capabilities=tuple(sorted(ALLOWED_ACTIONS.get(entry.domain, ()))),
                area_id=effective_area_id,
                area_name=area_name,
                area_aliases=area_aliases,
                floor_id=floor_id,
                floor_name=floor_name,
                floor_aliases=floor_aliases,
                labels=labels,
                label_ids=tuple(sorted(raw_labels)),
                available=(state is not None and state.state not in ("unavailable",)),
                registry_id=entry.id,
                unique_id=entry.unique_id,
                source="registry",
                is_group=is_group,
                group_member_ids=member_ids,
                device_id=entry.device_id,
                device_name=(device.name_by_user or device.name) if device is not None else None,
                bridge_id=bridge_id,
                platform=getattr(entry, "platform", None),
                translation_key=getattr(entry, "translation_key", None),
            )
        )

    # Preserve exposed unregistered state-only entities without silent loss.
    for eid, state in states_by_id.items():
        if eid in seen_ids:
            continue
        attrs = state.attributes
        member_ids = tuple(str(m) for m in (attrs.get("entity_id") or ()) if isinstance(m, str))
        records.append(
            EntityRecord(
                entity_id=eid,
                domain=state.domain,
                name=state.name or eid,
                device_class=attrs.get("device_class"),
                capabilities=tuple(sorted(ALLOWED_ACTIONS.get(state.domain, ()))),
                available=state.state not in ("unavailable",),
                source="state_only",
                is_group=bool(member_ids) and state.domain in ("group", "light", "switch", "cover", "fan"),
                group_member_ids=member_ids,
            )
        )

    return records


class HaStateReader:
    """Authoritative live HA state, permission, exposure, and device-area adapter."""

    def __init__(self, hass: Any) -> None:
        self._hass = hass
        self._users: dict[str, Any] = {}

    async def async_warm_user(self, user_id: str | None) -> None:
        if not user_id:
            return
        getter = getattr(getattr(self._hass, "auth", None), "async_get_user", None)
        try:
            user = getter(user_id) if getter else None
            if inspect.isawaitable(user):
                user = await user
        except Exception:  # noqa: BLE001
            user = None
        if user is None:
            self._users.pop(user_id, None)
        else:
            self._users[user_id] = user

    def has_service(self, domain: str, action: str) -> bool:
        return self._hass.services.has_service(domain, action)

    def group_members_current(self, rec: EntityRecord) -> bool:
        """Block stale groups until their new members have been indexed."""
        state = self._hass.states.get(rec.entity_id)
        return state is not None and set(state.attributes.get("entity_id") or ()) == set(rec.group_member_ids)

    def is_exposed(self, assistant: str, entity_id: str) -> bool:
        return bool(async_should_expose(self._hass, assistant, entity_id))

    def can_read(self, user_id: str | None, entity_id: str) -> bool:
        return self._check_perm(user_id, entity_id, "read")

    def can_control(self, user_id: str | None, entity_id: str) -> bool:
        return self._check_perm(user_id, entity_id, "control")

    async def async_check_light_permissions(self, user_id: str | None, entity_ids: set[str]) -> bool:
        if user_id is None:
            return True
        user = await self._hass.auth.async_get_user(user_id)
        return bool(user and user.is_active and all(
            user.permissions.check_entity(entity_id, "read")
            and user.permissions.check_entity(entity_id, "control")
            for entity_id in entity_ids
        ))

    def _check_perm(self, user_id: str | None, entity_id: str, policy: str) -> bool:
        if not user_id:
            # Matches native Assist voice satellite behavior where context.user_id is absent.
            return True
        user = self._users.get(user_id)
        if user is None or not user.is_active or not hasattr(user, "permissions"):
            return False
        return bool(user.permissions.check_entity(entity_id, policy))

    def get_state(self, entity_id: str):
        from .tools import LiveEntityState
        st = self._hass.states.get(entity_id)
        if st is None:
            return None
        return LiveEntityState(
            entity_id=st.entity_id,
            state=st.state,
            last_updated=st.last_updated.isoformat() if st.last_updated else None,
            last_changed=st.last_changed.isoformat() if st.last_changed else None,
            temperature_unit=self._hass.config.units.temperature_unit,
            attributes=dict(st.attributes),
        )

    def area_for_device(self, device_id: str | None) -> tuple[str | None, str | None]:
        if not device_id:
            return None, None
        dev = dr.async_get(self._hass).async_get(device_id)
        if dev is None:
            return None, None
        area_id = dr.async_get_effective_area_id(self._hass, dev) if hasattr(dr, "async_get_effective_area_id") else dev.area_id
        if not area_id:
            return None, None
        area = ar.async_get(self._hass).async_get_area(area_id)
        return area_id, (area.name if area else area_id)

    def presence_reading(self, entity_id: str, confidence_entity: str) -> PresenceReading | None:
        st = self._hass.states.get(entity_id)
        if st is None:
            return None
        ts_raw = st.attributes.get("last_seen") or st.attributes.get("source_timestamp") or st.attributes.get("timestamp")
        source_ts = _parse_dt(ts_raw)
        conf_val: float | None = None
        if confidence_entity and (conf_st := self._hass.states.get(confidence_entity)) is not None:
            try:
                conf_val = float(conf_st.state)
            except (TypeError, ValueError):
                conf_val = None
        elif isinstance(st.attributes.get("confidence"), (int, float)):
            conf_val = float(st.attributes["confidence"])
        return PresenceReading(
            state=st.state,
            source_timestamp=source_ts,
            last_changed=st.last_changed,
            confidence=conf_val,
            available=st.state not in ("unavailable", "unknown"),
        )

    async def async_daily_forecast(self, entity_id, day, user_id):
        from homeassistant.util import dt as dt_util

        now = dt_util.now()
        target = forecast_day(day, now.date())
        state = self._hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        async with asyncio.timeout(10):
            response = await self._hass.services.async_call(
                "weather", "get_forecasts", {"entity_id": entity_id, "type": "daily"},
                blocking=True, return_response=True, context=Context(user_id=user_id),
            )
        rows = (response or {}).get(entity_id, {}).get("forecast")
        return daily_forecast(rows, target, now.tzinfo, state.attributes)

    async def async_get_todo_items(
        self,
        entity_ids: tuple[str, ...],
        *,
        status: str = "needs_action",
        user_id: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        service_data: dict[str, Any] = {"entity_id": list(entity_ids)}
        if status in ("needs_action", "completed"):
            service_data["status"] = status
        ctx = Context(user_id=user_id)
        raw = await self._hass.services.async_call(
            "todo",
            "get_items",
            service_data,
            blocking=True,
            return_response=True,
            context=ctx,
        )
        out: dict[str, list[dict[str, Any]]] = {}
        if isinstance(raw, dict):
            for eid in entity_ids:
                entry = raw.get(eid)
                if isinstance(entry, dict) and isinstance(entry.get("items"), list):
                    out[eid] = entry["items"]
        return out

    async def async_get_calendar_events(
        self,
        entity_ids: tuple[str, ...],
        *,
        start_date_time: str | None = None,
        end_date_time: str | None = None,
        hours: float = 24.0,
        user_id: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        try:
            from homeassistant.util import dt as dt_util
            now_dt = dt_util.now()
        except Exception:  # noqa: BLE001
            now_dt = datetime.now(timezone.utc)
        start_dt = _parse_dt(start_date_time) if start_date_time else now_dt
        if start_dt is None:
            start_dt = now_dt
        end_dt = _parse_dt(end_date_time) if end_date_time else (start_dt + timedelta(hours=hours))
        if end_dt is None or end_dt <= start_dt:
            end_dt = start_dt + timedelta(hours=hours)
        service_data: dict[str, Any] = {
            "entity_id": list(entity_ids),
            "start_date_time": start_dt.isoformat(),
            "end_date_time": end_dt.isoformat(),
        }
        ctx = Context(user_id=user_id)
        raw = await self._hass.services.async_call(
            "calendar",
            "get_events",
            service_data,
            blocking=True,
            return_response=True,
            context=ctx,
        )
        out: dict[str, list[dict[str, Any]]] = {}
        if isinstance(raw, dict):
            for eid in entity_ids:
                entry = raw.get(eid)
                if isinstance(entry, dict) and isinstance(entry.get("events"), list):
                    out[eid] = entry["events"]
        return out


def _parse_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    if isinstance(raw, str) and raw.strip():
        try:
            dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


class HaToolRouteChecker:
    """Queries the local gateway to verify whether a tool call originated on a local route."""

    def __init__(self, api: Any) -> None:
        self._api = api

    async def register_completion(self, payload):
        await self._api.request("/gateway/manage/voice/verified", method="POST", data=payload, timeout=0.15)

    async def check_tool_route(self, fingerprint: str) -> str:
        try:
            res = await self._api.request(
                "/gateway/manage/tool-route-check",
                method="POST",
                data={"fingerprint": fingerprint},
                timeout=2,
            )
            if isinstance(res, dict):
                return str(res.get("route", "unknown")).strip().lower()
        except Exception:  # noqa: BLE001
            return "unknown"
        return "unknown"


class HaActionExecutor(ActionExecutor):
    """Delegates validated allowlisted actions via HA native services preserving Context."""

    def __init__(self, hass: Any) -> None:
        self._hass = hass

    def subscribe_updates(self, entity_ids, notify):
        if not HA_AVAILABLE:
            return None
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_track_state_change_event

        @callback
        def changed(event):
            notify()

        return async_track_state_change_event(self._hass, list(entity_ids), changed)

    async def execute(
        self,
        entity_id: str,
        domain: str,
        action: str,
        params: dict[str, Any],
        *,
        user_id: str | None,
    ) -> ActionInvocationOutcome:
        relative = action in {
            "toggle", "increment", "decrement", "volume_up", "volume_down",
            "increase_speed", "decrease_speed", "media_play_pause",
        }
        marks = _action_marks.get()
        before = self._hass.states.get(entity_id) if relative or marks is not None else None
        requested = dict(params)
        if "color_name" in requested:
            requested["rgb_color"] = light_color_to_rgb("color_name", requested.pop("color_name"))
        check = expected_outcome(
            domain, action, requested, before.state if relative and before else None, before.attributes if relative and before else None
        )
        service_data = {"entity_id": entity_id, **params}
        ctx = Context(user_id=user_id)
        await self._hass.services.async_call(
            domain,
            action,
            service_data,
            blocking=True,
            context=ctx,
        )

        def observe() -> tuple[bool, str | None]:
            try:
                current = self._hass.states.get(entity_id)
                value = current.state if current is not None else None
                if check is None or value in (None, "unavailable", "unknown"):
                    return False, value
                verified = check(value, current.attributes)
                if (verified and marks is not None and "deviceActionMonotonic" not in marks
                        and before and before.state not in ("unknown", "unavailable")):
                    try:
                        if not check(before.state, before.attributes):
                            marks["deviceActionMonotonic"] = time.monotonic()
                    except Exception:
                        _LOGGER.debug("Could not compare prior state for voice timing")
                return verified, value
            except Exception:  # The service was accepted even if observation fails.
                _LOGGER.debug("Could not verify Home Assistant state for %s", entity_id)
                return False, None

        verified, state = observe()
        return ActionInvocationOutcome(
            service_accepted=True,
            state_verified=verified,
            resulting_state=state,
            recheck=observe if check is not None and not verified else None,
        )


def light_color_to_rgb(field: str, value: Any) -> tuple[int, int, int]:
    from homeassistant.util import color

    match field:
        case "color_name":
            return color.color_name_to_rgb(value)
        case "hs_color":
            return color.color_hs_to_RGB(*value)
        case "xy_color":
            return color.color_xy_to_RGB(*value)
        case "color_temp_kelvin":
            return color.color_temperature_to_rgb(value)
        case "rgb_color":
            return tuple(value)
    raise ValueError(f"Unknown light color field: {field}")


class HaHistoryProvider(HistoryProvider):
    """Bounded read-only HA recorder query bridge."""

    def __init__(self, hass: Any) -> None:
        self._hass = hass

    def retention_days(self) -> int | None:
        try:
            from homeassistant.components.recorder import get_instance
            return getattr(get_instance(self._hass), "keep_days", None)
        except (ImportError, KeyError, RuntimeError):
            return None

    async def fetch_history(
        self, entity_ids: tuple[str, ...], start: datetime, end: datetime, *, attribute: str | None,
    ) -> dict[str, list[HistorySample]]:
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.history import get_significant_states
            recorder = get_instance(self._hass)
        except (ImportError, KeyError, RuntimeError) as err:
            raise RecorderUnavailableError("recorder_unavailable") from err

        def _query() -> dict[str, list[HistorySample]]:
            rows = get_significant_states(
                # Recorder's start predicate is exclusive. Include an event at
                # exactly the requested boundary as well as the preceding state.
                self._hass, start - timedelta(microseconds=1), end, list(entity_ids), include_start_time_state=True,
                significant_changes_only=False, no_attributes=False,
            )
            out = {}
            for eid in entity_ids:
                samples = []
                for st in rows.get(eid, []):
                    attrs = st.attributes
                    state = st.state
                    unit = attrs.get("unit_of_measurement")
                    state_class = attrs.get("state_class")
                    if attribute:
                        value, unit = attribute_reading(attrs, attribute, self._hass.config.units.temperature_unit)
                        if state not in ("unknown", "unavailable"):
                            state = str(value) if value is not None else "unknown"
                        state_class = None
                    samples.append(HistorySample(
                        st.last_updated.isoformat(), state, finite_number(state), unit, state_class,
                    ))
                out[eid] = samples
            return out

        return await recorder.async_add_executor_job(_query)

    async def fetch_statistics(
        self, entity_ids: tuple[str, ...], start: datetime, end: datetime, *, aggregation: str,
    ) -> dict[str, dict[str, Any]]:
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistic_during_period
            recorder = get_instance(self._hass)
        except (ImportError, KeyError, RuntimeError) as err:
            raise RecorderUnavailableError("statistics_unavailable") from err
        fields = {"change"} if aggregation == "delta" else {"min", "mean", "max"}
        units = {
            eid: current.attributes.get("unit_of_measurement")
            for eid in entity_ids if (current := self._hass.states.get(eid)) is not None
        }

        def _query() -> dict[str, dict[str, Any]]:
            out = {}
            for eid in entity_ids:
                # HA combines its hourly and short-term tables, including counter resets.
                stats = statistic_during_period(self._hass, start, end, eid, fields, None)
                values = {
                    "delta" if key == "change" else key: number
                    for key in fields if (number := finite_number(stats.get(key))) is not None
                }
                if values:
                    out[eid] = {**values, "unit": units.get(eid), "coverage": "statistics"}
            return out

        return await recorder.async_add_executor_job(_query)


def inspect_ollama_caller(hass: Any, llm_context: Any) -> CallerInfo:
    """Build CallerInfo by inspecting HA LLMContext and live Ollama ConfigEntry/Subentry state."""
    agent_id = getattr(llm_context, "agent_id", None)
    conv_id: str | None = None
    if ha_chat_log is not None:
        active_log = ha_chat_log.current_chat_log.get()
        if active_log is not None:
            conv_id = active_log.conversation_id

    endpoint_url: str | None = None
    model: str | None = None
    api_ids: tuple[str, ...] = ()
    allow_cloud: bool | None = None

    if agent_id and hasattr(hass, "config_entries"):
        ent_reg = er.async_get(hass)
        ent = ent_reg.async_get(agent_id)
        if ent is not None and ent.config_entry_id:
            entry = hass.config_entries.async_get_entry(ent.config_entry_id)
            if entry is not None and entry.domain == "ollama":
                endpoint_url = entry.data.get(CONF_URL)
                sub = entry.subentries.get(ent.config_subentry_id) if getattr(ent, "config_subentry_id", None) else None
                cfg_data = dict(sub.data) if sub is not None else dict(entry.options)
                model = cfg_data.get(CONF_MODEL)
                raw_apis = cfg_data.get(CONF_LLM_HASS_API) or ()
                if isinstance(raw_apis, str):
                    api_ids = (raw_apis,)
                elif isinstance(raw_apis, (list, tuple)):
                    api_ids = tuple(str(a) for a in raw_apis)
                if model and model.strip() in STRICT_PRIVATE_MODELS:
                    allow_cloud = False

    caps = detect_ha_capabilities()
    return CallerInfo(
        platform=llm_context.platform,
        assistant=llm_context.assistant,
        agent_id=agent_id,
        user_id=llm_context.context.user_id if llm_context.context else None,
        device_id=llm_context.device_id,
        language=llm_context.language,
        conversation_id=conv_id,
        agent_endpoint_url=endpoint_url,
        agent_model=model,
        selected_api_ids=api_ids,
        allow_cloud=allow_cloud,
        native_history_partitioned=bool(caps["chat_log_partitioned_by_agent"]),
    )


class ConversationIdleResetManager:
    """Shortens HA's default 5-minute chat session timeout by expiring idle conversations cleanly."""

    def __init__(self, hass: Any, *, taint_tracker: Any = None, max_tracked: int = 512) -> None:
        self._hass = hass
        self._taint_tracker = taint_tracker
        self._max_tracked = max(1, max_tracked)
        self._handles: dict[str, asyncio.TimerHandle] = {}
        self._delays: dict[str, int] = {}

    def touch(self, conversation_id: str | None, idle_seconds: int) -> None:
        if not conversation_id or idle_seconds <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        prev = self._handles.pop(conversation_id, None)
        if prev is not None:
            prev.cancel()
        if len(self._handles) >= self._max_tracked:
            oldest_key = next(iter(self._handles))
            oldest = self._handles.pop(oldest_key)
            oldest.cancel()
            self._delays.pop(oldest_key, None)
        self._delays[conversation_id] = int(idle_seconds)
        self._handles[conversation_id] = loop.call_later(
            float(idle_seconds), self._on_idle_timeout, conversation_id
        )

    def _on_idle_timeout(self, conversation_id: str) -> None:
        self._handles.pop(conversation_id, None)
        delay = self._delays.get(conversation_id, 60)
        if not self.expire_conversation(conversation_id):
            # Conversation turn is still active; reschedule cleanly instead of interrupting it.
            self.touch(conversation_id, delay)
            return
        self._delays.pop(conversation_id, None)

    def expire_conversation(self, conversation_id: str) -> bool:
        """Expire an idle HA chat session/log. Returns False if a turn is currently active."""
        data = getattr(self._hass, "data", None)
        if not isinstance(data, dict):
            return True

        chat_logs_key = getattr(ha_chat_log, "DATA_CHAT_LOGS", "chat_logs") if ha_chat_log is not None else "chat_logs"
        all_logs = data.get(chat_logs_key)
        if isinstance(all_logs, dict):
            active_log = all_logs.get(conversation_id)
            if active_log is not None and getattr(active_log, "turn_active", False):
                return False

        # Prefer HA Core's ChatSession.async_cleanup() so all registered listeners/logs clean up cleanly.
        try:
            from homeassistant.helpers import chat_session as ha_chat_session

            for attr in ("DATA_CHAT_SESSION", "DATA_CHAT_SESSIONS"):
                sess_key = getattr(ha_chat_session, attr, None)
                if sess_key is None:
                    continue
                sessions = data.get(sess_key)
                if isinstance(sessions, dict) and conversation_id in sessions:
                    session = sessions.get(conversation_id)
                    cleanup = getattr(session, "async_cleanup", None)
                    if callable(cleanup):
                        cleanup()
                    sessions.pop(conversation_id, None)
        except Exception:  # noqa: BLE001
            pass

        if isinstance(all_logs, dict):
            all_logs.pop(conversation_id, None)
        if getattr(self, "on_expire", None):
            self.on_expire(conversation_id)
        if self._taint_tracker is not None and hasattr(self._taint_tracker, "clear_conversation"):
            self._taint_tracker.clear_conversation(conversation_id)
        _LOGGER.debug("Expired idle conversation %s after configured timeout", conversation_id)
        return True

    def cancel_all(self) -> None:
        for handle in self._handles.values():
            handle.cancel()
        self._handles.clear()
        self._delays.clear()


def _v1_states_tool_spec(simple_schema: bool) -> tuple[str, dict[str, tuple[Any, bool, str]]]:
    """Return (description, schema_spec) for v1 get_entity_states in simple or standard mode."""
    if simple_schema:
        return (
            "Fetch live states for exposed entities (window/door 'on'=open, 'off'=closed).",
            {
                "entity_ids": (list, False, "List of exact entity IDs"),
                "entity_id": (str, False, "Single exact entity ID"),
                "query": (str, False, "Optional query when ID was not yet looked up"),
                "area": (str, False, "Optional area filter"),
                "domain": (str, False, "Optional domain filter"),
            },
        )
    return (
        "Read live states (window/door 'on'=open, 'off'=closed). Use compact=true for lists, aggregation=count for totals (e.g. domain=light, state=on).",
        {
            "entity_ids": (list, False, "List of exact entity IDs"),
            "entity_id": (str, False, "Single exact entity ID"),
            "query": (str, False, "Optional query when ID was not yet looked up"),
            "area": (str, False, "Area name or ID, usable alone"),
            "floor": (str, False, "Floor name or ID"),
            "domain": (str, False, "Domain, usable alone"),
            "device_class": (str, False, "Device class, e.g. window for binary_sensor"),
            "state": (str, False, "Exact live HA state, e.g. on, off, unlocked, unavailable. Applied before paging."),
            "limit": (int, False, "Page size (1-20)"),
            "cursor": (str, False, "next_cursor from the previous page"),
            "compact": (bool, False, "Return a short list. Omit for last_changed and last_updated."),
            "exclude_groups": (bool, False, "Omit groups before counting or listing individual devices"),
            "group_by": (str, False, "area for per-room aggregates. Defaults to count."),
            "sort_by": (str, False, "value (numeric), state, area, name, entity_id, last_changed, last_updated or grouped count"),
            "order": (str, False, "asc or desc before paging"),
            "attribute": (str, False, "Read/filter an allowed scalar attribute, e.g. brightness_pct or current_temperature"),
            "attribute_value": (str, False, "Exact attribute filter. above and below also apply to attribute."),
            "include_capabilities": (bool, False, "Include device modes, ranges, choices and allowed controls"),
            "above": (float, False, "Numeric state strictly greater than this value"),
            "below": (float, False, "Numeric state strictly less than this value"),
            "unit": (str, False, "Exact unit of measurement, e.g. %, °C or W. No conversion."),
            "aggregation": (str, False, "count, min, max, average or sum across all matches, independent of paging"),
        },
    )


def _v1_history_tool_spec(cfg: Any, simple_schema: bool) -> tuple[str, dict[str, tuple[Any, bool, str]]]:
    """Return (description, schema_spec) for v1 get_entity_history in simple or standard mode."""
    if simple_schema:
        return (
            "Read bounded historical summary, delta, or transitions for authorized entities.",
            {
                "entity_ids": (list, False, f"Up to {cfg.history_max_entities} entity IDs"),
                "entity_id": (str, False, "Single entity ID"),
                "hours": (float, False, "Lookback interval in hours"),
                "aggregation": (str, False, "summary, delta, or transitions"),
            },
        )
    return (
        "Read bounded historical summary (includes min/max/mean), delta, or transitions for authorized entities.",
        {
            "entity_ids": (list, False, f"Up to {cfg.history_max_entities} entity IDs"),
            "entity_id": (str, False, "Single entity ID"),
            "query": (str, False, "Optional query when entity IDs were not yet looked up"),
            "area": (str, False, "Optional area name or ID filter"),
            "floor": (str, False, "Optional floor name or ID filter"),
            "domain": (str, False, "Optional domain filter (e.g. sensor, climate)"),
            "device_class": (str, False, "Optional device class (e.g. temperature, humidity)"),
            "hours": (float, False, f"Rolling hours. Max {cfg.history_max_hours} hours per interval, raw history up to 168."),
            "period": (str, False, "today, yesterday, this_week, last_week, this_month or last_month in home time zone"),
            "start": (str, False, "ISO local or offset start instead of hours or period"),
            "end": (str, False, "Exclusive ISO end, defaults to now"),
            "at": (str, False, "ISO timestamp for state_at"),
            "aggregation": (str, False, "summary (includes min, max, mean), delta (meters), transitions, count, duration, last_occurrence or state_at"),
            "state": (str, False, "Target state for duration, count, transitions or last_occurrence, e.g. on"),
            "attribute": (str, False, "Allowed scalar attribute, e.g. current_temperature or brightness_pct"),
            "compare_to": (str, False, "Another named period or previous_period for an equal-length preceding interval"),
            "compare_start": (str, False, "ISO start of custom comparison interval"),
            "compare_end": (str, False, "ISO end of custom comparison interval"),
            "source": (str, False, "auto (default), recorder or statistics for long-term summary and delta"),
        },
    )


_V1_DOMAIN_ACTION_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("light", "switch", "input_boolean", "fan", "climate", "media_player", "remote", "script", "scene"), "turn_on, turn_off, toggle"),
    (("button", "input_button"), "press"),
    (("climate",), "set_temperature, set_preset_mode"),
    (("cover",), "open_cover, close_cover, set_cover_position"),
    (("media_player",), "media_play_pause, media_next_track, volume_up, select_source"),
    (("vacuum", "timer"), "start, pause, stop"),
    (("todo",), "add_item, update_item, remove_item"),
)

_V1_DOMAIN_PARAM_HINTS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("light",), "Light: color_temp_kelvin, rgb_color, effect.", "Light: rgb_color, color_temp_kelvin, hs_color, xy_color, brightness, effect, flash."),
    (("climate",), "Climate: temperature, hvac_mode, preset_mode.", "Climate: temperature, target_temp_high, target_temp_low, hvac_mode, preset_mode, fan_mode, swing_mode, humidity."),
    (("cover",), "Cover: position.", "Cover: position, tilt_position."),
    (("fan",), "Fan: percentage, oscillating, preset_mode.", "Fan: percentage, oscillating, direction, preset_mode, percentage_step."),
    (("media_player",), "Media: volume_level, is_volume_muted, source.", "Media: volume_level, is_volume_muted, source, sound_mode, shuffle, repeat."),
    (("vacuum",), "Vacuum: fan_speed.", "Vacuum: fan_speed."),
    (("timer",), "Timer: duration.", "Timer: duration."),
    (("todo",), "Todo: item, status, due_date.", "Todo: item, rename, status (needs_action/completed), due_date, due_datetime, description."),
    (("datetime", "date", "time", "input_datetime"), "Datetime: date, time, datetime.", "Datetime/Date/Time: date, time, datetime."),
    (("remote",), "Remote: activity.", "Remote: activity."),
    (("number", "input_number", "counter", "text", "input_text"), "Number/Text: value.", "Number/Counter/Text: value."),
    (("select", "input_select"), "Select: option.", "Select: option."),
)


def _v1_control_tool_spec(
    visible_domains: set[str] | frozenset[str],
    language: str | None,
    simple_schema: bool,
) -> tuple[str, dict[str, tuple[Any, bool, str]]]:
    """Return (description, schema_spec) for v1 control_entities scoped to visible home domains."""
    domains = set(visible_domains)
    action_parts: list[str] = []
    for doms, hint in _V1_DOMAIN_ACTION_HINTS:
        if not domains or domains.intersection(doms):
            action_parts.append(hint)
    action_desc = f"HA action ({', '.join(action_parts)}, cancel_scheduled)." if action_parts else "Allowed HA action (turn_on, turn_off, toggle, etc.)."

    param_parts: list[str] = []
    for doms, simple_hint, std_hint in _V1_DOMAIN_PARAM_HINTS:
        if not domains or domains.intersection(doms):
            param_parts.append(simple_hint if simple_schema else std_hint)
    params_desc = (
        ("Extra action params (not delay_seconds/off_after_seconds). " + " ".join(param_parts))
        if param_parts
        else "Optional extra action parameters."
    )

    spec: dict[str, tuple[Any, bool, str]] = {
        "action": (str, True, action_desc),
        "entity_ids": (list, False, "Exact target entity IDs"),
        "entity_id": (str, False, "Single exact target entity ID"),
        "query": (str, False, "Target name or alias"),
        "area": (str, False, "Target area"),
        "floor": (str, False, "Target floor"),
        "domain": (str, False, "Target domain"),
        "group_intent": (bool, False, "Set true only for explicit multi-device/all commands"),
        "brightness_pct": (float, False, "Light brightness 0-100 (absolute target)."),
        "relative_brightness_pct": (float, False, "Signed light brightness change at start (+50 brighter, -10 dimmer). Omit brightness_pct."),
        "color_name": (str, False, "Light color (CSS or German name, e.g. blue, blau)."),
        "transition": (float, False, "Fade duration in seconds ('over'/'innerhalb')."),
        "delay_seconds": (float, False, "Top-level wait seconds before execution."),
        "off_after_seconds": (float, False, "Top-level seconds to hold before switching off/stopping."),
        "cycle_seconds": (float, False, "Rainbow cycle duration in seconds."),
        "params": (dict, False, params_desc),
    }
    desc = _GERMAN_CONTROL_DESCRIPTION if is_german_language(language) else _CONTROL_DESCRIPTION
    return desc, spec


def _v2_scoped_control_spec(
    base_spec: dict[str, tuple[Any, bool, str]],
    visible_domains: set[str] | frozenset[str],
) -> dict[str, tuple[Any, bool, str]]:
    """Return a copy of v2's control spec with action/params hints scoped to visible domains."""
    domains = set(visible_domains)
    if not domains:
        return base_spec
    action_parts = [hint for doms, hint in _V1_DOMAIN_ACTION_HINTS if domains.intersection(doms)]
    param_parts = [std_hint for doms, _simple, std_hint in _V1_DOMAIN_PARAM_HINTS if domains.intersection(doms)]
    scoped = dict(base_spec)
    if "action" in scoped and action_parts:
        typ, req, _ = scoped["action"]
        scoped["action"] = (typ, req, f"HA action ({', '.join(action_parts)}).")
    if "params" in scoped and param_parts:
        typ, req, _ = scoped["params"]
        scoped["params"] = (typ, req, "Extra action fields (not delay_seconds/off_after_seconds). " + " ".join(param_parts))
    return scoped


def verified_reply(suite, name, args, result, text, language):
    """Match the entire utterance against the verified target, never a prefix."""
    if name not in ("control", "control_entities") or not result.get("ok"):
        return None
    if result.get("status", "completed") != "completed" or any(
        result.get(k) for k in ("truncated", "error", "side_effect_disclosure", "next_action")
    ):
        return None
    if set(args) - {"entity_id", "entity_ids", "query", "domain", "action", "params"} or args.get("params"):
        return None
    rows = result.get("results", [])
    if len(rows) != 1 or args.get("action") not in ("turn_on", "turn_off"):
        return None
    row = rows[0]
    if row.get("status") != "completed" or row.get("state_verified") is not True or row.get("service_accepted") is not True:
        return None
    record = suite.index.snapshot.records_by_id.get(row.get("entity_id"))
    if not record or record.is_group or record.domain not in ("light", "switch"):
        return None
    if args.get("entity_id", record.entity_id) != record.entity_id or args.get("entity_ids", [record.entity_id]) != [record.entity_id]:
        return None
    target = record.name.casefold()
    if not target or sum(r.name.casefold() == target for r in suite.index.snapshot.records_by_id.values()) != 1:
        return None
    on = args["action"] == "turn_on"
    utterance = text.casefold().strip().rstrip(".!")
    if language.startswith("en"):
        state = "on" if on else "off"
        if any(utterance in (f"turn {state} {noun}", f"turn {noun} {state}",
                             f"switch {state} {noun}", f"switch {noun} {state}")
               for noun in (target, "the " + target)):
            return "Done."
    if language.startswith("de"):
        state = "an" if on else "aus"
        if any(utterance == f"schalte {article}{target} {state}" for article in ("", "das ", "die ", "den ")):
            return "Erledigt."
    return None


if HA_AVAILABLE:

    def _voice_action_marks(hass, caller):
        try:
            origin = normalize_url_origin(caller.agent_endpoint_url or "")
            if origin and caller.device_id and caller.conversation_id:
                for entry in hass.config_entries.async_entries(DOMAIN):
                    if entry.state is ConfigEntryState.LOADED and normalize_url_origin(entry.data[CONF_URL]) == origin:
                        bridge = getattr(entry.runtime_data, "voice_sessions", None)
                        if bridge and bridge.extended_events:
                            return bridge.action_marks(caller.device_id, caller.conversation_id, er.async_get(hass))
        except Exception:
            _LOGGER.debug("Voice action timing unavailable")
        return None

    def _history_tag(hass: HomeAssistant, caller: CallerInfo, *, acknowledgement=False) -> str:
        # Only send to a gateway that advertises support for stripping diagnostic labels.
        origin = normalize_url_origin(caller.agent_endpoint_url or "")
        if not origin:
            return ""
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED or normalize_url_origin(entry.data[CONF_URL]) != origin:
                continue
            runtime = getattr(entry, "runtime_data", None)
            if runtime and (runtime.status.data or {}).get("assistContextV1") is True:
                if acknowledgement and runtime.status.data.get("voiceLocalAcknowledgements") is not True:
                    return ""
                satellites = runtime.voice_options_snapshot[0] if runtime.voice_options_snapshot else ()
                registry = er.async_get(hass)
                tag = assist_tag(entry.entry_id, caller.conversation_id, caller.device_id, satellites, registry)
                if not acknowledgement:
                    bridge = getattr(runtime, "voice_sessions", None)
                    if bridge is not None and hasattr(bridge, "consume_arbitration_ref"):
                        arb_tag = bridge.consume_arbitration_ref(caller.device_id, registry)
                        if arb_tag:
                            tag += arb_tag
                return tag
        return ""

    def _brave_search_key(hass: HomeAssistant, suite: DynamicToolSuite, caller: CallerInfo) -> str | None:
        model = (caller.agent_model or "").strip().casefold()
        if (
            suite.scope is not ScopeKind.PUBLIC
            or PUBLIC_API_ID not in caller.selected_api_ids
            or not model
            or model.split(":", 1)[0] in _PRIVATE_WEB_PROFILES
            or not caller.conversation_id
            or suite.taint_tracker.is_tainted(caller.conversation_id, suite.policy.config.policy_generation)
        ):
            return None
        origin = normalize_url_origin(caller.agent_endpoint_url or "")
        if not origin:
            return None
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED and origin == normalize_url_origin(entry.data[CONF_URL]):
                return entry.options.get(CONF_BRAVE_SEARCH_KEY)
        return None

    def _user_turn_with_log():
        """Capture HA-authored user turn and active ChatLog once. LLM arguments cannot supply consent."""
        if ha_chat_log is None or not (log := ha_chat_log.current_chat_log.get()) or not getattr(log, "content", None):
            return None, None
        users = [m for m in log.content if isinstance(m, ha_chat_log.UserContent)]
        if not users or users[-1] not in log.content[log.turn_start:]:
            return None, None
        recent_speeches = tuple(
            m.content for m in users[-4:-1] if isinstance(m.content, str) and m.content.strip()
        )
        turn = (
            users[-1].created.isoformat(),
            users[-1].content,
            users[-2].created.isoformat() if len(users) > 1 else None,
            recent_speeches,
        )
        return turn, log

    def _user_turn():
        """Use HA-authored user turns only. LLM arguments cannot supply consent."""
        turn, _ = _user_turn_with_log()
        return turn


    class _DynamicTool(llm.Tool):
        """HA Tool delegating directly to DynamicToolSuite."""

        integration = DOMAIN

        def __init__(self, suite: DynamicToolSuite, tool_name: str, description: str, schema: Any, *, read_only: bool) -> None:
            self.name = tool_name
            self.description = description
            self.parameters = schema
            self.integration = DOMAIN
            if hasattr(llm, "ToolAnnotations"):
                self.annotations = llm.ToolAnnotations(
                    read_only=read_only,
                    destructive=not read_only,
                    idempotent=False,
                    open_world=False,
                )
            self._suite = suite

        async def async_call(
            self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
        ) -> Any:
            caller = inspect_ollama_caller(hass, llm_context)
            turn, active_chat_log = _user_turn_with_log()
            lang = caller.language or getattr(hass.config, "language", "en")
            call_id = getattr(tool_input, "id", None) or uuid.uuid4().hex
            learned = getattr(self._suite, "learned_sentences", None)
            if learned is not None and turn is not None:
                try:
                    learned.observe_tool_start(
                        conversation_id=caller.conversation_id,
                        turn_id=turn[0],
                        call_id=call_id,
                        utterance=turn[1],
                        language=lang,
                        tool_name=self.name,
                        chat_log=active_chat_log,
                        suite=self._suite,
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Learned sentences start observation skipped", exc_info=True)
            if hasattr(self._suite.state_reader, "async_warm_user"):
                await self._suite.state_reader.async_warm_user(caller.user_id)
            marks = _voice_action_marks(hass, caller) if self.name in ("control", "control_entities") else None
            token = _action_marks.set(marks)
            try:
                result = await self._suite.call_tool(
                    self.name,
                    tool_input.tool_args,
                    caller,
                    invocation_id=getattr(tool_input, "id", None),
                    turn=turn if self._suite.v2 else None,
                )
            except BaseException:
                if learned is not None and turn is not None:
                    try:
                        learned.observe_tool_error(
                            conversation_id=caller.conversation_id,
                            turn_id=turn[0],
                            call_id=call_id,
                            tool_name=self.name,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                raise
            finally:
                _action_marks.reset(token)
            if learned is not None and turn is not None:
                try:
                    learned.observe_tool_finish(
                        conversation_id=caller.conversation_id,
                        turn_id=turn[0],
                        call_id=call_id,
                        tool_name=self.name,
                        tool_args=tool_input.tool_args,
                        result=result,
                        snapshot=self._suite.index.snapshot,
                        scope_policy=self._suite.policy,
                        suite=self._suite,
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Learned sentences finish observation skipped", exc_info=True)
            if self.name in ("control", "control_entities") and caller.agent_model in (
                "gateway-voice:latest", "gateway-voice-private:latest", "gateway-voice", "gateway-voice-private"
            ):
                try:
                    reply = turn and verified_reply(self._suite, self.name, tool_input.tool_args, result,
                                                    turn[1], caller.language or "")
                    if reply and (tag := _history_tag(hass, caller, acknowledgement=True)):
                        _, conversation, satellite = tag.strip()[1:-1].split(":")
                        if "-" not in (conversation, satellite):
                            await self._suite.route_checker.register_completion({
                                "conversation": "ha-" + conversation, "satellite": satellite,
                                "user": turn[1], "model": caller.agent_model, "reply": reply,
                                "tool": self.name, "arguments": tool_input.tool_args, "result": result,
                            })
                except Exception:
                    # An optional acknowledgement failure must never retry the action.
                    _LOGGER.debug("Local acknowledgement unavailable")
            if hasattr(llm, "ToolResult"):
                return llm.ToolResult(data=result, error=not result.get("ok", True))
            return result


    class _WebSearchTool(llm.Tool):
        """Use a configured Brave credential for public lookups from the existing API."""

        integration = DOMAIN
        name = "search_web"
        description = (
            "Search the public web for current events, recent or uncertain facts, local tips, or public "
            "information beyond your knowledge. Call immediately when up-to-date info is needed."
        )
        if hasattr(llm, "ToolAnnotations"):
            annotations = llm.ToolAnnotations(read_only=True, destructive=False, open_world=True)

        def __init__(self, suite: DynamicToolSuite) -> None:
            self._suite = suite
            self.parameters = _build_schema({"query": (str, True, "Short public search query without personal data")})

        async def async_call(
            self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
        ) -> Any:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession
            from ..web_lookup import async_search_web

            caller = inspect_ollama_caller(hass, llm_context)
            turn, active_chat_log = _user_turn_with_log()
            call_id = getattr(tool_input, "id", None) or uuid.uuid4().hex
            learned = getattr(self._suite, "learned_sentences", None)
            if learned is not None and turn is not None:
                try:
                    learned.observe_tool_start(
                        conversation_id=caller.conversation_id,
                        turn_id=turn[0],
                        call_id=call_id,
                        utterance=turn[1],
                        language=caller.language or getattr(hass.config, "language", "en"),
                        tool_name=self.name,
                        chat_log=active_chat_log,
                        suite=self._suite,
                    )
                except Exception:  # noqa: BLE001
                    pass
            verification = self._suite.policy.verify_caller(self._suite.scope, caller)
            key = _brave_search_key(hass, self._suite, caller) if verification.allowed else None
            try:
                if key and self._suite.active:
                    result = await async_search_web(async_get_clientsession(hass), tool_input.tool_args.get("query"), key)
                    result, _ = enforce_result_byte_budget(result, self._suite.policy.config.result_bytes)
                else:
                    result = {"ok": False, "error": "Web search is unavailable for this conversation."}
            except BaseException:
                if learned is not None and turn is not None:
                    try:
                        learned.observe_tool_error(
                            conversation_id=caller.conversation_id,
                            turn_id=turn[0],
                            call_id=call_id,
                            tool_name=self.name,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                raise
            if learned is not None and turn is not None:
                try:
                    learned.observe_tool_finish(
                        conversation_id=caller.conversation_id,
                        turn_id=turn[0],
                        call_id=call_id,
                        tool_name=self.name,
                        tool_args=tool_input.tool_args,
                        result=result,
                        snapshot=self._suite.index.snapshot,
                        scope_policy=self._suite.policy,
                        suite=self._suite,
                    )
                except Exception:  # noqa: BLE001
                    pass
            if hasattr(llm, "ToolResult"):
                return llm.ToolResult(data=result, error=not result["ok"])
            return result


    def _report_ha_prep_timings(
        hass: HomeAssistant,
        caller: CallerInfo,
        *,
        index_rebuild_ms: float,
        context_build_ms: float,
        tool_schema_ms: float,
    ) -> None:
        """Attach HA preparation timings to the active tracked satellite voice run when extended events are enabled."""
        if not caller.device_id:
            return
        origin = normalize_url_origin(caller.agent_endpoint_url or "")
        if not origin:
            return
        registry = er.async_get(hass)
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED or normalize_url_origin(entry.data[CONF_URL]) != origin:
                continue
            runtime = getattr(entry, "runtime_data", None)
            bridge = getattr(runtime, "voice_sessions", None)
            if bridge is None or not getattr(bridge, "extended_events", False):
                continue
            matches = [
                entity for entity in bridge.entities
                if (record := registry.async_get(entity)) and record.device_id == caller.device_id
            ]
            if len(matches) == 1:
                sat_entity = matches[0]
                cur = bridge.sessions.get(sat_entity)
                phase = cur[1] if cur is not None else "processing"
                bridge.report_run_event(
                    sat_entity,
                    phase,
                    haIndexRebuildMs=index_rebuild_ms,
                    haContextBuildMs=context_build_ms,
                    haToolSchemaMs=tool_schema_ms,
                )
                return

    class DynamicHomeControlAPI(llm.API):
        """HA LLM API exposing compact search/state/control/history tools for a verified scope."""

        def __init__(
            self,
            hass: HomeAssistant,
            *,
            api_id: str,
            name: str,
            suite: DynamicToolSuite,
            idle_reset: ConversationIdleResetManager | None = None,
        ) -> None:
            super().__init__(hass=hass, id=api_id, name=name)
            self._suite = suite
            self._idle_reset = idle_reset
            self._static_prefix_cache: dict[tuple[Any, ...], tuple[str, bool]] = {}

        async def async_get_api_instance(self, llm_context: llm.LLMContext) -> llm.APIInstance:
            caller = inspect_ollama_caller(self.hass, llm_context)
            ver = self._suite.policy.verify_caller(self._suite.scope, caller)
            if not ver.allowed:
                self._suite.metrics.rejected_callers += 1
                raise Unauthorized(context=llm_context.context)

            if self._idle_reset is not None and caller.conversation_id:
                self._idle_reset.touch(caller.conversation_id, self._suite.policy.config.conversation_idle_reset_seconds)

            if hasattr(self._suite.state_reader, "async_warm_user"):
                await self._suite.state_reader.async_warm_user(caller.user_id)

            t_index = time.perf_counter()
            snap = self._suite.index.snapshot
            age = self._suite.index.age_seconds()
            if snap is None or self._suite.index._dirty or (age is not None and age > INDEX_REFRESH_TTL_SECONDS):
                snap = await self._suite.index.async_rebuild_now()
                index_rebuild_ms = (time.perf_counter() - t_index) * 1000.0
                self._suite.metrics.record_index_build(index_rebuild_ms, len(snap.sorted_records))
            else:
                index_rebuild_ms = 0.0
                self._suite.metrics.index_cache_hits += 1

            t_context = time.perf_counter()
            sat_area_id, sat_area_name = self._suite.state_reader.area_for_device(caller.device_id)
            presence_hint = None
            cfg = self._suite.policy.config
            if cfg.presence_enabled and cfg.presence_entity:
                reading = self._suite.state_reader.presence_reading(cfg.presence_entity, cfg.presence_confidence_entity)
                presence_hint = resolve_presence_hint(
                    cfg,
                    self._suite.scope,
                    reading,
                    now=datetime.now(timezone.utc),
                    known_area_ids=self._suite.index.known_area_ids(),
                )

            prompt_scope = (
                ScopeKind.PRIVATE
                if (self._suite.scope is ScopeKind.PRIVATE or self._suite.policy.is_strict_local_caller(caller))
                else ScopeKind.PUBLIC
            )
            if presence_hint is not None and prompt_scope is not self._suite.scope:
                presence_hint = resolve_presence_hint(
                    cfg,
                    prompt_scope,
                    reading,
                    now=datetime.now(timezone.utc),
                    known_area_ids=self._suite.index.known_area_ids(),
                )

            _visible = self._suite._visibility_checker(caller, prompt_scope)
            language = caller.language or self.hass.config.language
            web_search_enabled = bool(_brave_search_key(self.hass, self._suite, caller))
            tag = _history_tag(self.hass, caller)
            caller_schema = cfg.tool_schema_for_caller(caller)
            caller_v2 = is_v2_tool_schema(caller_schema) and self._suite.v2 is not None
            effective_cfg = (
                replace(cfg, tool_schema=caller_schema, v2=caller_v2)
                if (caller_schema != cfg.tool_schema or caller_v2 != cfg.v2)
                else cfg
            )
            priority, hint = self._suite.v2.context(
                caller, sat_area_id, prompt_scope is ScopeKind.PRIVATE, _visible
            ) if caller_v2 else (None, "")
            prefix_key = (
                snap.generation,
                cfg.policy_generation,
                effective_cfg.v2,
                effective_cfg.tool_schema,
                cfg.history_enabled_public,
                cfg.history_enabled_private,
                prompt_scope,
                language,
                web_search_enabled,
                caller.user_id,
                caller.assistant,
            )
            cached_prefix = self._static_prefix_cache.get(prefix_key)
            if cached_prefix is not None:
                self._suite.metrics.prompt_prefix_cache_hits += 1
            else:
                if len(self._static_prefix_cache) >= 32:
                    self._static_prefix_cache.clear()
                cached_prefix = build_static_instructions(
                    snap,
                    effective_cfg,
                    prompt_scope,
                    is_visible=_visible,
                    language=language,
                    web_search_enabled=web_search_enabled,
                )
                self._static_prefix_cache[prefix_key] = cached_prefix
            prompt, _ = build_initial_context(
                snap,
                replace(effective_cfg, initial_context_bytes=effective_cfg.initial_context_bytes - len(tag)) if tag else effective_cfg,
                prompt_scope,
                is_visible=_visible,
                language=language,
                satellite_area_name=sat_area_name or sat_area_id,
                satellite_area_id=sat_area_id,
                presence_hint=presence_hint,
                web_search_enabled=web_search_enabled,
                priority=priority,
                reference_hint=hint,
                static_prefix=cached_prefix,
            )
            prompt += tag
            context_build_ms = (time.perf_counter() - t_context) * 1000.0
            self._suite.metrics.record_context_build(context_build_ms)
            self._suite.metrics.last_initial_context_bytes = len(prompt.encode("utf-8"))

            t_schema = time.perf_counter()
            if caller_v2 and (engine := self._suite.v2):
                from .contract import COMPACT_DESCRIPTIONS, DESCRIPTIONS, WRITES, compact_specs, contract
                compact_v2 = caller_schema == "extended_compact"
                specs = compact_specs() if compact_v2 else contract()[1]
                descriptions = COMPACT_DESCRIPTIONS if compact_v2 else DESCRIPTIONS
                v2_controllable_domains = {
                    rec.domain
                    for rec in snap.sorted_records
                    if rec.domain in ALLOWED_ACTIONS
                    and _visible(rec)
                    and self._suite.state_reader.can_control(caller.user_id, rec.entity_id)
                    and engine.policies.get(rec.entity_id, 0) < 3
                }
                tools = [
                    _DynamicTool(
                        self._suite,
                        name,
                        descriptions[name],
                        _build_schema(
                            _v2_scoped_control_spec(specs[name], v2_controllable_domains) if name == "control" else specs[name],
                            metrics=self._suite.metrics,
                            passthrough_dicts=True,
                        ),
                        read_only=name not in WRITES,
                    )
                    for name in engine.names(compact=compact_v2)
                    if (name != "get_history" or (cfg.history_enabled_private if prompt_scope is ScopeKind.PRIVATE
                                                  else cfg.history_enabled_public))
                    and (name != "control" or bool(v2_controllable_domains))
                ]
            else:
                simple_schema = caller_schema == "simple"
                states_description, states_spec = _v1_states_tool_spec(simple_schema)
                controllable_domains = {
                    rec.domain
                    for rec in snap.sorted_records
                    if rec.domain in ALLOWED_ACTIONS
                    and _visible(rec)
                    and self._suite.state_reader.can_control(caller.user_id, rec.entity_id)
                }
                tools: list[llm.Tool] = [
                    _DynamicTool(
                        self._suite,
                        "search_entities",
                        "Search exposed smart-home entities by name, alias, area, floor, or domain.",
                        _build_schema({
                            "query": (str, False, "Entity name, alias, or device type keywords"),
                            "area": (str, False, "Optional area name"),
                            "floor": (str, False, "Optional floor name"),
                            "domain": (str, False, "Optional domain filter (light, switch, sensor, climate, etc.)"),
                            "device_class": (str, False, "Optional device class"),
                            "limit": (int, False, "Max matches to return (1-20)"),
                            "cursor": (str, False, "Pagination cursor from prior search"),
                        }, metrics=self._suite.metrics),
                        read_only=True,
                    ),
                    _DynamicTool(
                        self._suite,
                        "get_area_entities",
                        "List exposed entities in an explicit area or floor.",
                        _build_schema({
                            "area": (str, False, "Area name or ID"),
                            "floor": (str, False, "Floor name or ID"),
                            "domain": (str, False, "Optional domain filter"),
                            "limit": (int, False, "Page size (1-20)"),
                            "cursor": (str, False, "Pagination cursor"),
                        }, metrics=self._suite.metrics),
                        read_only=True,
                    ),
                    _DynamicTool(
                        self._suite,
                        "get_entity_states",
                        states_description,
                        _build_schema(states_spec, metrics=self._suite.metrics),
                        read_only=True,
                    ),
                ]
                control_description, control_spec = _v1_control_tool_spec(
                    controllable_domains, language, simple_schema
                )
                tools.append(
                    _DynamicTool(
                        self._suite,
                        "control_entities",
                        control_description,
                        _build_schema(control_spec, metrics=self._suite.metrics),
                        read_only=False,
                    )
                )
            if any(
                rec.domain == "todo" and _visible(rec)
                for rec in snap.sorted_records
            ):
                tools.append(
                    _DynamicTool(
                        self._suite,
                        "get_todo_items",
                        "Read items from exposed Home Assistant to-do / shopping lists.",
                        _build_schema({
                            "entity_ids": (list, False, "Exact todo entity IDs"),
                            "entity_id": (str, False, "Single todo entity ID"),
                            "query": (str, False, "Optional list name keywords"),
                            "status": (str, False, "Filter: needs_action (default), completed, or all"),
                        }, metrics=self._suite.metrics),
                        read_only=True,
                    )
                )
            if any(
                rec.domain == "calendar" and _visible(rec)
                for rec in snap.sorted_records
            ):
                tools.append(
                    _DynamicTool(
                        self._suite,
                        "get_calendar_events",
                        "Read upcoming events from exposed Home Assistant calendars.",
                        _build_schema({
                            "entity_ids": (list, False, "Exact calendar entity IDs"),
                            "entity_id": (str, False, "Single calendar entity ID"),
                            "query": (str, False, "Optional calendar name keywords"),
                            "hours": (float, False, "Lookahead hours from start (default 24, max 720)"),
                            "start_date_time": (str, False, "Optional ISO start timestamp"),
                            "end_date_time": (str, False, "Optional ISO end timestamp"),
                        }, metrics=self._suite.metrics),
                        read_only=True,
                    )
                )
            if any(rec.domain == "weather" and _visible(rec) for rec in snap.sorted_records):
                tools.append(_DynamicTool(
                    self._suite, "get_weather_forecast",
                    "Get a daily forecast for an exposed weather entity. Temperature is the high, templow the low.",
                    _build_schema({
                        "entity_id": (str, True, "Exact weather entity ID"),
                        "day": (str, True, "today, tomorrow or local YYYY-MM-DD"),
                    }, metrics=self._suite.metrics),
                    read_only=True,
                ))
            if not caller_v2 and "get_entity_history" in self._suite.available_tool_names(caller):
                history_description, history_spec = _v1_history_tool_spec(cfg, caller_schema == "simple")
                tools.append(
                    _DynamicTool(
                        self._suite,
                        "get_entity_history",
                        history_description,
                        _build_schema(history_spec, metrics=self._suite.metrics),
                        read_only=True,
                    )
                )

            if web_search_enabled:
                tools.append(_WebSearchTool(self._suite))

            tool_schema_ms = (time.perf_counter() - t_schema) * 1000.0
            self._suite.metrics.record_tool_schema(tool_schema_ms)
            _report_ha_prep_timings(
                self.hass,
                caller,
                index_rebuild_ms=index_rebuild_ms,
                context_build_ms=context_build_ms,
                tool_schema_ms=tool_schema_ms,
            )

            return llm.APIInstance(
                api=self,
                api_prompt=prompt,
                llm_context=llm_context,
                tools=tools,
                custom_serializer=getattr(llm, "selector_serializer", None),
            )
else:
    DynamicHomeControlAPI = None  # type: ignore[assignment,misc]
