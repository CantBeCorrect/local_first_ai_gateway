"""Read handlers for the dynamic entity v2 contract."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections import Counter

from .contract import Rejected, require
from .resolver import LIVE, describe, digest, identity
from .scope import ScopeKind
from .state_query import finite_number, read_states

_KEY = secrets.token_bytes(32)


def remember(view, key, rows):
    if not rows or len(rows) > 100:
        view.memory.pop(key, None)
        return
    view.memory[key] = {r.entity_id: identity(r) for r in rows}


def selected(view, rows):
    m = view.memory
    remember(view, "last_selection", rows)
    remember(view, "last_entity", rows if len(rows) == 1 else [])
    if view.area:
        m["last_area"] = view.area
    m["explicit_id"] = None
    if len(rows) == 1:
        eid = rows[0].entity_id
        if eid in view.explicit:
            m["explicit_id"] = eid
        pending = m.pop("choices", {})
        if eid in pending:
            del pending[eid]
            m["remaining_candidates"] = pending
        else:
            m.pop("remaining_candidates", None)


def related(view, rec):
    rows = []
    for r in view.records.values():
        if r == rec:
            continue
        if rec.device_id and rec.device_id == r.device_id:
            priority = 0
        elif r.entity_id in rec.group_member_ids:
            priority = 1
        elif rec.entity_id in r.group_member_ids:
            priority = 2
        elif rec.area_id and r.area_id == rec.area_id:
            priority = 3
        elif rec.floor_id and r.floor_id == rec.floor_id:
            priority = 4
        else:
            continue
        rows.append((priority, r.entity_id))
    labels = ("same_device", "group_member", "member_of", "same_area", "same_floor")
    return {
        "related": [
            {"relation": labels[p], "entity_id": view.lookup(eid).entity_id} for p, eid in sorted(rows)[:8]
        ],
        "related_truncated": len(rows) > 8,
    }


def overview(view, records):
    lights, openings, power, temperatures = Counter(), [], [], {}
    missing = 0
    leaves = [rec for rec in records if not rec.is_group]
    for rec in leaves:
        live = view.reader.get_state(rec.entity_id)
        if not live or live.state in ("unknown", "unavailable"):
            missing += 1
            continue
        unit = (live.attributes or {}).get("unit_of_measurement")
        value = finite_number(live.state)
        if rec.domain == "light":
            lights[live.state] += 1
        if rec.device_class in ("door", "window", "opening", "garage_door") and live.state == "on":
            openings.append(rec.entity_id)
        if rec.device_class == "power" and value is not None and unit:
            power.append(dict(entity_id=rec.entity_id, value=value, unit=unit))
        if rec.device_class == "temperature" and value is not None and unit:
            temperatures.setdefault(unit, []).append(value)
    return dict(
        ok=True,
        aggregation="overview",
        lighting=dict(lights),
        openings=openings[:20],
        open_count=len(openings),
        power=power[:20],
        power_count=len(power),
        climate=[dict(unit=u, min=min(v), max=max(v), count=len(v)) for u, v in temperatures.items()],
        availability=dict(total=len(leaves), missing=missing),
        truncated=len(openings) > 20 or len(power) > 20,
    )


async def query(view, name, args):
    discovery = name == "find_entities"
    rows = view.resolve(args, discovery=discovery)
    if name == "get_history":
        if not view.suite.history_service:
            raise Rejected("history_disabled_for_scope")
        options = {
            k: args[k]
            for k in (
                "start",
                "end",
                "at",
                "hours",
                "period",
                "compare_to",
                "compare_start",
                "compare_end",
                "attribute",
                "state",
                "source",
                "aggregation",
            )
            if k in args
        }
        result = await view.suite.history_service.query(
            view.snap,
            ScopeKind.PRIVATE if view.private else ScopeKind.PUBLIC,
            entity_ids=tuple(r.entity_id for r in rows),
            now=view.suite._now(),
            is_visible=view.visible,
            **options,
        )
        if result.get("error") in ("no_history", "no_usable_history", "no_statistics"):
            result["hint"] = "Report that history is unavailable. The query bounds give no evidence of a state or change time."
        return result
    if args.get("aggregation") == "overview":
        require(not args.keys() & {*LIVE, "sort_by", "group_by", "order", "cursor", "limit"})
        return overview(view, rows)
    if discovery:
        out = dict(
            ok=True,
            entities=[dict(describe(r), match_kind=view.matches.get(r.entity_id, "exact_id")) for r in rows],
            ambiguous=getattr(view, "ambiguous", False),
        )
        recovery = getattr(view, "label_recovery", None) or getattr(view, "capability_recovery", None)
        if recovery:
            out["hint"] = recovery["hint"]
            out["suggested_parameter"] = recovery["suggested_parameter"]
            if recovery.get("suggestions"):
                out["suggestions"] = list(recovery["suggestions"])
    else:
        if args.get("aggregation") in ("min", "max", "average", "sum") and not args.get("attribute"):
            classes = {r.device_class for r in rows if r.device_class}
            if len(classes) > 1 and not (args.keys() & {"unit", "state", "above", "below"}):
                raise Rejected("incompatible_quantities", "refine_search")
        out = read_states(
            rows,
            view.reader.get_state,
            view.visible,
            **{k: args.get(k) for k in (*LIVE, "aggregation", "group_by", "sort_by")},
            order=args.get("order", "asc"),
            compact=args.get("compact", False),
            offset=0,
            limit=max(len(rows), 1),
        )
    return out


def page(view, name, args, data):
    """Sign offsets and charge the actual serialized cursor to the byte budget."""
    field = next((k for k in ("entities", "groups", "jobs", "records") if k in data), None)
    if not field or name == "get_history" or not data.get("ok"):
        return data
    rows = data[field]
    keys = [
        r.get("entity_id")
        or r.get("job_id")
        or r.get("record_id")
        or r.get("snapshot_id")
        or r.get(args.get("group_by"))
        for r in rows
    ]
    c = view.caller
    token = digest(
        [
            name,
            {k: v for k, v in args.items() if k != "cursor"},
            keys,
            c.user_id,
            c.device_id,
            c.agent_id,
            c.conversation_id,
            view.cfg.policy_generation,
            view.snap.generation,
            view.private,
        ]
    )

    def sign(n):
        return f"{n}." + hmac.new(_KEY, f"{token}:{n}".encode(), hashlib.sha256).hexdigest()[:24]

    offset = 0
    if cursor := args.get("cursor"):
        part = cursor.split(".")[0]
        if (
            not part.isascii()
            or not part.isdigit()
            or not cursor.isascii()
            or not hmac.compare_digest(cursor, sign(int(part)))
        ):
            raise Rejected("stale_cursor", "refine_search")
        offset = int(part)
    subset = rows[offset : offset + int(args.get("limit", view.cfg.search_limit))]
    if field == "entities":
        for row in subset:
            rec = view.lookup(row["entity_id"])
            if args.get("include_capabilities"):
                row["capabilities"] = view.capabilities(rec)
            if args.get("include_related"):
                row.update(related(view, rec))
    while True:
        end = offset + len(subset)
        more = end < len(rows)
        data.update({field: subset}, has_more=more, truncated=more, next_cursor=sign(end) if more else None)
        if (
            len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
            <= view.cfg.result_bytes - 48
        ):
            break
        if data.get("suggestions"):
            data["suggestions"].pop()
            if not data["suggestions"]:
                data.pop("suggestions", None)
            continue
        if len(subset) <= 1:
            raise Rejected("result_too_large", "refine_search")
        subset.pop()
    if field == "entities":
        m = view.memory
        complete = not offset or m.get("continuation") == [token, offset]
        m["continuation"] = [token, end] if complete and more else None
        m.pop("last_results", None)
        if (
            complete
            and not more
            and len(rows) <= 100
            and not data.get("ambiguous")
            and not (
                name == "find_entities"
                and args.get("query")
                and any(r["match_kind"] not in ("exact_name", "exact_id", "exact_alias") for r in rows)
            )
        ):
            selected_rows = [view.lookup(eid) for eid in keys]
            remember(view, "last_results", selected_rows)
            selected(view, selected_rows)
    return data
