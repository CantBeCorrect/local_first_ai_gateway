"""Validate complete plans before dispatch and capture only reversible state."""

from __future__ import annotations

import asyncio
from functools import partial

from datetime import datetime

from .verification import VerificationWindow
from .contract import Rejected, require
from .queries import selected
from .resolver import LIVE, Policy, identity, matches_live
from .schedules import AUTO_OFF_ACTIONS
from .state_query import finite_number

LIGHT = ("brightness_pct", "relative_brightness_pct", "color_name", "transition", "cycle_seconds")
RESTORABLE = {
    "light": ("brightness", "color_temp_kelvin", "rgb_color"),
    "switch": (),
    "input_boolean": (),
    "cover": ("current_position",),
    "climate": ("temperature",),
    "fan": ("percentage",),
    "media_player": ("volume_level",),
}


def capture(rec, state):
    if not state or state.state in ("unknown", "unavailable") or rec.domain not in RESTORABLE:
        return {}
    attrs = state.attributes or {}
    fields = {}
    if rec.domain in ("light", "switch", "input_boolean", "fan", "climate"):
        fields["state"] = state.state
    for key in RESTORABLE[rec.domain]:
        value = attrs.get(key)
        if key == "rgb_color":
            if isinstance(value, (tuple, list)) and len(value) == 3 and "color_temp_kelvin" not in fields:
                fields[key] = list(value)
        elif finite_number(value) is not None:
            fields[key] = value
    return fields


def inverse(rec, fields):
    values = dict(fields)
    state = values.pop("state", None)
    if state == "off":
        return "turn_off", {}
    if rec.domain == "cover":
        return "set_cover_position", {"position": values["current_position"]}
    if rec.domain == "climate":
        if state:
            values["hvac_mode"] = state
        return ("set_temperature" if "temperature" in values else "set_hvac_mode"), values
    if rec.domain == "media_player":
        return "volume_set", values
    if rec.domain == "fan" and state is None and "percentage" in values:
        return "set_percentage", values
    return "turn_on", values


def command(view, rec, action, params, indexes, explicit, filters=None):
    if rec.is_group or not view.can_control(rec):
        raise Rejected()
    if view.policy(rec) >= Policy.EXPLICIT and not explicit:
        raise Rejected("explicit_target_required", "ask_user")
    clean = view.checked_params(rec, action, params)
    return dict(
        eid=rec.entity_id,
        identity=identity(rec),
        policy=int(view.policy(rec)),
        action=action,
        params=clean,
        items=indexes,
        explicit=explicit,
        filters=filters or {},
    )


def plan(view, args):
    commands = {}
    skipped = []
    items = args.get("actions", [args])
    for i, item in enumerate(items):
        target = item.get("target", args)
        action = item["action"]
        params = dict(item.get("params", {}))
        require(
            not params.keys() & {"delay_seconds", "off_after_seconds"},
            "invalid_timing",
            field="params",
            hint="Put delay_seconds/off_after_seconds at top level (not inside params). For fade duration ('in/over/innerhalb X s'), use transition instead of delay_seconds.",
        )
        for key in LIGHT:
            if key in item:
                require(key not in params, "duplicate_action_parameters")
                params[key] = item[key]
        for key in ("transition", "cycle_seconds"):
            if key in params:
                require(
                    isinstance(params[key], (float, int)) and 0 < params[key] <= 86400,
                    "invalid_timing",
                    field=key,
                    hint=f"{key} must be a positive number of seconds (<= 86400).",
                )
        view.explicit.clear()
        targets = view.resolve({**target, "action": action}, write=True)
        require(targets, "no_eligible_targets")
        broad_or_multi = (
            not target.keys() & {"entity_id", "entity_ids", "query", "reference"}
            or len(targets) > 1
        )
        filters = {k: target[k] for k in LIVE if k in target}
        if "relative_brightness_pct" in params and not target.keys() & {"entity_id", "entity_ids", "query"}:
            filters["state"] = "on"
        item_commands = 0
        capability_rejection = None
        for r in targets:
            eid = r.entity_id
            explicit = eid in view.explicit
            if not explicit and not target.get("reference") and view.policy(r) != Policy.NORMAL:
                continue
            if not view.can_control(r):
                raise Rejected()
            if not target.keys() & {"domain", "entity_id", "entity_ids", "query", "reference"} and (
                action == "turn_off" and "turn_off" not in view.capabilities(r)["actions"]
            ):
                continue
            if r.domain in ("script", "scene") and not (target.get("domain") or explicit):
                raise Rejected("explicit_target_required")
            state = view.reader.get_state(eid)
            if not state or state.state == "unavailable":
                skipped.append(dict(entity_id=eid, status="skipped", error="target_unavailable", item=i))
                continue
            if not matches_live(r, view.reader.get_state, filters):
                continue
            try:
                cmd = command(view, r, action, params, [i], explicit, filters)
            except Rejected as exc:
                err = exc.result.get("error")
                if broad_or_multi and err in ("unsupported_capability", "invalid_choice"):
                    skipped.append(dict(entity_id=eid, status="skipped", error=err, item=i))
                    if capability_rejection is None or (
                        err == "invalid_choice"
                        and capability_rejection.result.get("error") != "invalid_choice"
                    ):
                        capability_rejection = exc
                    continue
                raise
            if args.get("off_after_seconds"):
                require(
                    (r.domain, action) in AUTO_OFF_ACTIONS or (r.domain == "light" and action == "turn_on"),
                    "off_after_unsupported_for_action",
                )
            previous = commands.get(eid)
            if previous:
                require(
                    previous["action"] == action
                    and previous["params"] == cmd["params"]
                    and previous["filters"] == filters,
                    "conflicting_actions",
                )
                previous["items"].append(i)
            else:
                commands[eid] = cmd
            item_commands += 1
        if item_commands == 0 and capability_rejection is not None:
            raise capability_rejection
    if not commands:
        unavail = [s["entity_id"] for s in skipped if s.get("error") == "target_unavailable"]
        if unavail:
            raise Rejected(
                "no_eligible_targets",
                "correct_parameters",
                unavailable_entities=unavail[:8],
                hint=(
                    f"Target entity {', '.join(unavail[:4])} is currently unavailable in Home Assistant and was NOT executed/scheduled. "
                    "Do NOT claim it succeeded; either target available room lights via area + domain='light' or tell the user it is unavailable."
                ),
            )
        require(commands, "no_eligible_targets")
    check_count(view, len(commands.keys() | {r["entity_id"] for r in skipped}))
    return list(commands.values()), skipped


def check_count(view, count):
    require(count <= view.cfg.action_target_limit, "target_limit_exceeded")
    require(count <= 1 or view.cfg.group_actions_enabled, "group_actions_disabled")


def recheck(view, cmd):
    r = view.lookup(cmd["eid"])
    if identity(r) != cmd["identity"] or int(view.policy(r)) != cmd["policy"] or not view.current():
        raise Rejected()
    view.checked_params(r, cmd["action"], cmd["params"])
    if not matches_live(r, view.reader.get_state, cmd["filters"]):
        raise Rejected("state_changed")
    return r


async def dispatch(engine, view, commands, skipped, operation, *, background=False):
    """The engine holds its write lock. Each leaf is dispatched at most once."""
    check_count(view, len(commands))
    controller = view.suite.action_controller
    reader = view.reader
    user = view.caller.user_id
    before, changes = {}, {}
    pending = []
    slots = asyncio.Semaphore(4)

    async def run(cmd):
        eid = cmd["eid"]
        result = dict(item=cmd["items"][0], entity_id=eid, service_accepted=False, state_verified=False)
        if len(cmd["items"]) > 1:
            result["items"] = cmd["items"]
        async with slots:
            try:
                await engine.warm(view.caller)
                rec = recheck(view, cmd)
                live = reader.get_state(eid)
                if engine.closed or not live or live.state == "unavailable":
                    raise Rejected("target_unavailable")
                before[eid] = capture(rec, live)
                action, params = cmd["action"], cmd["params"]
                if rec.domain == "light" and controller._light_programs:

                    async def allowed():
                        if engine.closed or not await view.suite.authorize_light(
                            view.caller, rec, allow_private=view.private
                        ):
                            return False
                        # A long fade can span multiple registry rebuilds.
                        index = view.suite.index
                        return (
                            not engine.closed
                            and not index._dirty
                            and index.snapshot is not None
                            and index.snapshot.records_by_id.get(eid) == rec
                            and view.visible(rec)
                            and int(engine.policies.get(eid, 0)) == cmd["policy"]
                        )

                    async def finished(verified, cancelled):
                        await engine.journal.effect_finished(operation, eid, verified, cancelled)

                    outcome = await controller._light_programs.execute(
                        eid,
                        action,
                        params,
                        user_id=user,
                        authorize=allowed,
                        operation=operation,
                        finished=finished,
                    )
                else:
                    outcome = await controller._executor.execute(
                        eid, rec.domain, action, params, user_id=user
                    )
                result.update(
                    service_accepted=outcome.service_accepted,
                    state_verified=outcome.state_verified,
                    status=outcome.status
                    or (
                        "failed"
                        if not outcome.service_accepted
                        else "completed"
                        if outcome.state_verified
                        else "accepted_unverified"
                    ),
                )
                if outcome.error:
                    result["error"] = outcome.error
                if result["status"] == "accepted_unverified" and outcome.recheck:
                    pending.append((result, outcome.recheck))
            except Rejected as exc:
                result.update(status="failed", error=str(exc))
            except Exception:
                result.update(status="unknown", error="dispatch_uncertain")
        return result

    def resolved(row, observe):
        rec = view.records[row["entity_id"]]
        if engine.closed or not view.current() or not view.can_control(rec):
            return True
        if not observe()[0]:
            return False
        row.update(state_verified=True, status="completed")
        return True

    window = VerificationWindow()
    window.start(controller._executor, {cmd["eid"] for cmd in commands})
    try:
        rows = await asyncio.gather(*(run(cmd) for cmd in commands))
        await window.verify([partial(resolved, row, observe) for row, observe in pending])
    finally:
        window.close()

    accepted = []
    for row, cmd in zip(rows, commands):
        eid = cmd["eid"]
        if not row["service_accepted"]:
            continue
        rec = view.records[eid]
        accepted.append(rec)
        if row["status"] == "running":
            changes[eid] = dict(
                before=before.get(eid, {}),
                after={},
                identity=identity(rec),
                explicit=cmd["explicit"],
                running=True,
                policy=cmd["policy"],
            )
        elif row["state_verified"] and before.get(eid):
            after = capture(rec, reader.get_state(eid))
            changed = {k: v for k, v in before[eid].items() if v != after.get(k)}
            if changed and (rec.registry_id or rec.unique_id):
                changes[eid] = dict(
                    before=changed,
                    after={k: after.get(k) for k in changed},
                    identity=identity(rec),
                    explicit=cmd["explicit"],
                )
    unknown = sum(r["status"] == "unknown" for r in rows)
    verified = sum(r["state_verified"] for r in rows)
    failed = len(rows) - len(accepted) - unknown
    status = (
        ("unknown" if unknown else "failed")
        if not accepted
        else (
            "partial"
            if skipped or failed or unknown
            else "running"
            if any(r["status"] == "running" for r in rows)
            else "completed"
            if verified == len(rows)
            else "accepted_unverified"
        )
    )
    if rows and not skipped and all(r["status"] == "cancelled" for r in rows):
        status = "cancelled"
    result = dict(
        ok=status in ("completed", "accepted_unverified", "running", "cancelled"),
        status=status,
        operation_id=operation,
        results=rows + skipped,
        counts=dict(
            planned=len(rows),
            accepted=len(accepted),
            failed=failed,
            unknown=unknown,
            verified=verified,
            skipped=len(skipped),
        ),
    )
    if not result["ok"]:
        result.update(error=status, next_action="do_not_retry")
    elif status == "accepted_unverified":
        result["next_action"] = "report_unconfirmed"
    if any(r.domain in ("script", "scene") for r in accepted):
        result["side_effect_disclosure"] = "Scripts and scenes may affect other devices."
    if accepted and not background:
        from .queries import remember

        view.explicit = {cmd["eid"] for cmd in commands if cmd["explicit"]}
        selected(view, accepted)
        remember(view, "last_controlled", accepted)
        engine.bump(view, accepted)
        observations = []
        heated = {rec.area_id for rec in accepted if rec.domain == "climate" and rec.area_id}
        deadline = asyncio.get_running_loop().time() + 0.1
        if heated:
            for rec in view.records.values():
                if asyncio.get_running_loop().time() >= deadline or len(observations) == 3:
                    break
                if rec.device_class == "window" and rec.area_id in heated:
                    try:
                        live = reader.get_state(rec.entity_id)
                        if live and live.state == "on":
                            view.use(rec)
                            observation = dict(type="open_window", area=rec.area_name or rec.area_id)
                            if live.last_changed:
                                since = datetime.fromisoformat(live.last_changed)
                                observation["duration_seconds"] = max(
                                    0, int(engine.now() - since.timestamp())
                                )
                            observations.append(observation)
                    except Exception:
                        continue
        if observations:
            result["observations"] = observations
    return result, changes
