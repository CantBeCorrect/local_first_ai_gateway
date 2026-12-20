"""One-time operations. All state transitions run under the entry's command lock."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

from .contract import Rejected, require
from .plans import capture, check_count, command, dispatch, inverse, recheck
from .queries import selected
from .resolver import Policy, View, digest, identity, matches_live
from .schedules import AUTO_OFF_ACTIONS
from .scope import CallerInfo
from .state_query import finite_number

DAY = 86400
WAITING = {"waiting_time", "waiting_condition", "waiting_follow_up"}
_INVERSE_ALREADY_DONE = {
    "turn_off": frozenset({"off"}),
    "media_pause": frozenset({"paused", "idle", "off"}),
    "stop": frozenset({"docked", "idle"}),
    "close_cover": frozenset({"closed"}),
}


def ha_store(hass, entry_id):
    from homeassistant.helpers.storage import Store

    return Store(hass, 1, f"local_first_ai_gateway.dynamic_v2.{entry_id}", private=True, atomic_writes=True)


def owner(caller):
    return digest(
        [
            caller.agent_id,
            caller.user_id,
            None if caller.user_id else caller.device_id,
            None if caller.user_id else caller.conversation_id,
        ]
    )


def stable(rec):
    return bool(rec.registry_id or rec.unique_id)


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def parse_future_timestamp(value, now):
    try:
        dt = datetime.fromisoformat(value)
        require(dt.tzinfo is not None)
        due = dt.timestamp()
    except (ValueError, OverflowError, TypeError):
        raise Rejected("invalid_timestamp", "correct_parameters") from None
    require(now < due <= now + 30 * DAY, "invalid_timestamp")
    return due


def schedule_start(args, now):
    if "execute_at" in args:
        return parse_future_timestamp(args["execute_at"], now)
    cond = args.get("condition")
    if isinstance(cond, dict) and cond.get("after") is not None:
        return parse_future_timestamp(cond["after"], now)
    return now + args.get("delay_seconds", 0)


def predicates(condition):
    return condition.get("all") or condition.get("any") or [condition]


def condition_occurrence(condition):
    return int(condition.get("occurrence", 1))


def condition_crossing(condition):
    return condition.get("trigger") == "on_crossing" or condition_occurrence(condition) > 1


def truth(view, condition):
    values = []
    for test in predicates(condition):
        rec = view.lookup(test["entity_id"])
        live = view.reader.get_state(rec.entity_id)
        if not live or live.state in ("unknown", "unavailable"):
            values.append(None)
        elif "state" in test:
            values.append(live.state == test["state"])
        elif (live.attributes or {}).get("unit_of_measurement") != test["unit"] or finite_number(
            live.state
        ) is None:
            values.append(None)
        else:
            values.append(matches_live(rec, view.reader.get_state, test))
    if "any" in condition:
        return True if True in values else None if None in values else False
    return False if False in values else None if None in values else True


def due_now(job, view, now):
    if job["phase"] != "waiting_condition":
        return now >= job["due"]
    if now >= job["expires"]:
        job.update(phase="expired", updated=now)
        return False
    value = truth(view, job["condition"])
    not_before = job.get("not_before")
    if not_before is not None and now < not_before:
        job.update(since=None, armed=value is False)
        return False
    if value is not True:
        job.update(since=None, armed=value is False)
        return False
    if condition_crossing(job["condition"]) and not job.get("armed"):
        return False
    if job.get("since") is None:
        job["since"] = now
    if now < job["since"] + job["sustain"]:
        return False
    target_occurrence = condition_occurrence(job["condition"])
    if target_occurrence > 1:
        seen = int(job.get("seen", 0)) + 1
        job["seen"] = seen
        if seen < target_occurrence:
            job.update(since=None, armed=False)
            return False
    return True


def binding(view, rec):
    return digest([identity(rec), int(view.policy(rec)), view.public(rec)])


def dependencies(view):
    return {eid: binding(view, r) for eid, r in view.used.items()}


def allowed(record, view):
    if record["owner"] != owner(view.caller) or record["private"] and not view.local:
        return False
    return all(
        eid in view.records and binding(view, view.records[eid]) == fingerprint
        for eid, fingerprint in record["dependencies"].items()
    )


def access(record, view):
    if not record or not allowed(record, view):
        raise Rejected()
    for eid in record["dependencies"]:
        view.lookup(eid)
    view.private |= record["private"]


def job_info(job, *, include_details=False):
    row = dict(
        job_id=job["id"],
        status=job["phase"],
        target_count=len(job["commands"]),
        actions=sorted({c["action"] for c in job["commands"]}),
    )
    if job.get("counts"):
        row["counts"] = job["counts"]
    if job.get("not_before") is not None:
        row["active_after"] = iso(job["not_before"])
    if job.get("condition") and condition_occurrence(job["condition"]) > 1:
        row["occurrence"] = condition_occurrence(job["condition"])
        row["seen"] = int(job.get("seen", 0))
    if job.get("expires"):
        row["expires_at"] = iso(job["expires"])
    if job.get("due"):
        row["due_at"] = iso(job["due"])
    if job.get("reason"):
        row["reason"] = job["reason"]
    if include_details:
        commands = job.get("commands") or []
        targets = []
        for cmd in commands[:10]:
            item = dict(entity_id=cmd["eid"], action=cmd["action"])
            if cmd.get("params"):
                item["params"] = dict(cmd["params"])
            targets.append(item)
        row["targets"] = targets
        if len(commands) > 10:
            row["targets_truncated"] = True
        if job.get("condition"):
            cond = dict(job["condition"])
            if "all" in cond:
                cond["all"] = [dict(p) for p in cond["all"]]
            if "any" in cond:
                cond["any"] = [dict(p) for p in cond["any"]]
            row["condition"] = cond
        if job.get("sustain"):
            row["for_seconds"] = job["sustain"]
        if job.get("hold"):
            row["off_after_seconds"] = job["hold"]
    return row


def validate_store(raw):
    """Reject an incomplete store as a whole before attaching any timers."""
    require(raw["version"] == 1)
    for field in ("jobs", "records", "usage", "claims"):
        require(isinstance(raw[field], dict))
    for value, when in raw["usage"].values():
        require(finite_number(value) is not None and finite_number(when) is not None)
    for claim in raw["claims"].values():
        require(claim["operation"] and finite_number(claim["created"]) is not None)
    for key, record in raw["records"].items():
        require(record["owner"] and isinstance(record["dependencies"], dict))
        require(isinstance(record["private"], bool) and finite_number(record["created"]) is not None)
        for eid, change in record["changes"].items():
            require(
                eid in record["dependencies"] and change["identity"] and isinstance(change["before"], dict)
            )
            require(
                isinstance(change["explicit"], bool)
                and ("name" in record or isinstance(change["after"], dict))
            )
    for key, job in raw["jobs"].items():
        require(key == job["id"] and job["operation"] and job["owner"] == owner(CallerInfo(**job["caller"])))
        require(finite_number(job["updated"]) is not None and isinstance(job["private"], bool))
        require(
            job["phase"]
            in WAITING
            | {
                "completed",
                "partial",
                "failed",
                "expired",
                "unknown",
                "cancelled",
                "blocked",
                "dispatching",
                "running",
                "interrupted",
                "accepted_unverified",
            }
        )
        require(job["commands"] and isinstance(job["dependencies"], dict))
        for cmd in job["commands"]:
            require(cmd["eid"] in job["dependencies"] and cmd["items"] and cmd["action"] and cmd["identity"])
            require(isinstance(cmd["params"], dict) and isinstance(cmd["filters"], dict))
        if job["phase"] == "waiting_condition":
            require(finite_number(job["expires"]) is not None and 0 <= job["sustain"] < 7 * DAY)
            require(all(t["entity_id"] in job["dependencies"] for t in predicates(job["condition"])))
            if job.get("not_before") is not None:
                require(finite_number(job["not_before"]) is not None and job["not_before"] < job["expires"])
            if "seen" in job:
                require(isinstance(job["seen"], int) and not isinstance(job["seen"], bool) and job["seen"] >= 0)
        elif job["phase"] in WAITING:
            require(finite_number(job["due"]) is not None)


class Journal:
    def __init__(self, engine, storage):
        self.engine = engine
        self.storage = storage
        self.jobs = {}
        self.records = {}
        self.usage = {}
        self.claims = {}
        self.timer = None
        self.unlisten = None
        self.failed = False
        self.ready = True
        self.watching = set()

    async def load(self):
        try:
            raw = await self.storage.async_load() if self.storage else None
            if raw is not None:
                validate_store(raw)
                for field in ("jobs", "records", "usage", "claims"):
                    setattr(self, field, raw[field])
            for job in self.jobs.values():
                if job["phase"] == "running":
                    job.update(phase="interrupted", reason="interrupted_effect")
                if job["phase"] == "dispatching":
                    job.update(phase="unknown", reason="interrupted_dispatch")
                if job["phase"] == "waiting_condition":
                    job.update(since=None, armed=False)
            for record in self.records.values():
                for change in record["changes"].values():
                    if change.pop("running", False):
                        change["interrupted"] = True
            self.prune()
        except Exception:
            self.jobs, self.records, self.claims, self.usage = {}, {}, {}, {}
            self.failed = True

    def prune(self):
        now = self.engine.now()
        for key, job in list(self.jobs.items()):
            if job["phase"] not in WAITING and job["phase"] != "dispatching" and now - job["updated"] > DAY:
                del self.jobs[key]
        active = {j["operation"] for j in self.jobs.values() if j["phase"] in WAITING}
        for key, record in list(self.records.items()):
            if "name" in record and record.get("ephemeral") and now - record["created"] > DAY:
                del self.records[key]
        autos = sorted(
            (r["created"], k) for k, r in self.records.items() if "name" not in r and k not in active
        )
        for i, (created, key) in enumerate(autos):
            if now - created > DAY or i < len(autos) - 50:
                del self.records[key]
        self.claims = {
            k: v for k, v in self.claims.items() if v["operation"] in active or now - v["created"] < DAY
        }

    async def save(self):
        require(not self.failed, "storage_unavailable")
        self.prune()
        if self.storage:
            try:
                revision = uuid4().hex
                await self.storage.async_save(
                    dict(
                        version=1,
                        revision=revision,
                        jobs=self.jobs,
                        records=self.records,
                        usage=self.usage,
                        claims=self.claims,
                    )
                )
                # HA Store can log and swallow a WriteError. Check the persisted
                # revision through a fresh handle, independent of pending data.
                reader = (
                    ha_store(self.engine.hass, self.engine.entry_id) if self.engine.hass else self.storage
                )
                saved = await reader.async_load()
                if not saved or saved.get("revision") != revision:
                    raise OSError("Uncommitted journal revision")
            except Exception:
                self.failed = True
                self.close()
                raise Rejected("storage_unavailable", status="unknown") from None
        self.arm()

    def close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.unlisten:
            self.unlisten()
            self.unlisten = None

    def arm(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if not self.ready or self.failed or self.engine.closed or not self.engine.hass:
            return
        deadlines = []
        self.watching.clear()
        now = self.engine.now()
        for job in self.jobs.values():
            if job["phase"] == "waiting_condition":
                deadlines.append(job["expires"])
                if job.get("not_before") is not None and job["not_before"] > now:
                    deadlines.append(job["not_before"])
                if job.get("since") is not None:
                    deadlines.append(job["since"] + job["sustain"])
                self.watching.update(t["entity_id"] for t in predicates(job["condition"]))
            elif job["phase"] in WAITING:
                deadlines.append(job["due"])
        if deadlines:
            self.timer = asyncio.get_running_loop().call_later(
                max(0, min(deadlines) - now), self.wake
            )

    def wake(self):
        if self.ready and not self.failed and not self.engine.closed:
            self.engine.hass.async_create_background_task(self.tick(), "Gateway pending entity commands")

    async def tick(self):
        async with self.engine.lock:
            if self.engine.closed or self.failed or not self.ready:
                return
            try:
                await self.engine.refresh()
            except Exception:
                # A temporary registry failure cannot authorize a dispatch.
                if self.engine.hass:
                    if self.timer:
                        self.timer.cancel()
                    self.timer = asyncio.get_running_loop().call_later(30, self.wake)
                return
            dirty = False
            now = self.engine.now()
            for job in list(self.jobs.values()):
                if job["phase"] not in WAITING:
                    continue
                try:
                    caller = CallerInfo(**job["caller"])
                    await self.engine.warm(caller)
                    view = View(self.engine.suite, caller, job["private"], {})
                    access(job, view)
                    require(job["generation"] == view.cfg.policy_generation)
                    previous = (job.get("since"), job.get("armed"), job.get("seen"), job["phase"])
                    if due_now(job, view, now):
                        await self.fire(view, job)
                        dirty = True
                    dirty |= previous != (job.get("since"), job.get("armed"), job.get("seen"), job["phase"])
                except Exception:
                    if self.failed:
                        return
                    job.update(
                        phase="unknown" if job["phase"] == "dispatching" else "blocked",
                        reason="revalidation_or_execution_failed",
                        updated=now,
                    )
                    dirty = True
            if dirty:
                await self.save()
            else:
                self.arm()

    async def effect_finished(self, operation, eid, verified, cancelled):
        async with self.engine.lock:
            if self.failed or self.engine.closed:
                return
            record = self.records.get(operation)
            if not record or record.get("reverted"):
                return
            changes = record["changes"]
            change = changes.get(eid)
            if not change or not change.pop("running", False):
                return
            suite = self.engine.suite
            rec = suite.index.snapshot.records_by_id.get(eid) if suite.index.snapshot else None
            if verified and rec and identity(rec) == change["identity"] and stable(rec):
                state = suite.state_reader.get_state(eid)
                after = capture(rec, state)
                before = {k: v for k, v in change["before"].items() if v != after.get(k)}
                change.update(before=before, after={k: after.get(k) for k in before})
            else:
                change["interrupted"] = True
            for job in self.jobs.values():
                if job["operation"] != operation:
                    continue
                if job["phase"] == "running" and not any(c.get("running") for c in changes.values()):
                    job.update(
                        phase="interrupted"
                        if any(c.get("interrupted") for c in changes.values())
                        else "completed",
                        updated=self.engine.now(),
                    )
                if job["phase"] == "waiting_follow_up" and verified and not cancelled:
                    for command_data in job["commands"]:
                        if (
                            command_data["eid"] == eid
                            and rec
                            and stable(rec)
                            and identity(rec) == change["identity"]
                        ):
                            command_data.update(expected=after, changed=state.last_changed if state else None)
            await self.save()

    def record(self, view, key, changes):
        self.records[key] = dict(
            owner=owner(view.caller),
            created=self.engine.now(),
            private=view.private,
            dependencies=dependencies(view),
            changes=changes,
        )

    async def start(self, view, args, commands, operation):
        require(sum(j["phase"] in WAITING for j in self.jobs.values()) < 100, "schedule_limit")
        now = self.engine.now()
        condition = args.get("condition")
        not_before = None
        if condition:
            after_raw = condition.get("after") or args.get("execute_at")
            if after_raw is not None:
                not_before = parse_future_timestamp(after_raw, now)
            require(args.get("for_seconds", 0) < args.get("expires_in_seconds", DAY))
            for test in predicates(condition):
                view.lookup(test["entity_id"])
        require(all(stable(r) for r in view.used.values()), "unstable_target")
        caller = view.caller
        require(caller.user_id or caller.device_id and caller.conversation_id, "owner_required")
        key = uuid4().hex
        active_from = not_before if not_before is not None else now
        job = dict(
            id=key,
            operation=operation,
            owner=owner(caller),
            private=view.private,
            updated=now,
            dependencies=dependencies(view),
            generation=view.cfg.policy_generation,
            caller={
                k: getattr(caller, k)
                for k in ("platform", "assistant", "user_id", "agent_id", "device_id", "conversation_id")
            },
            commands=commands,
            hold=args.get("off_after_seconds", 0),
            condition=condition,
            phase="waiting_condition" if condition else "waiting_time",
            sustain=args.get("for_seconds", 0),
            not_before=not_before,
            seen=0,
            expires=active_from + args.get("expires_in_seconds", DAY) if condition else None,
            due=None if condition else schedule_start(args, now),
        )
        self.jobs[key] = job
        self.record(view, operation, {})
        if due_now(job, view, now):
            try:
                return await self.fire(view, job, immediate=True)
            except Exception:
                job.update(
                    phase="unknown" if job["phase"] == "dispatching" else "blocked", updated=self.engine.now()
                )
                raise
        selected(view, [view.lookup(cmd["eid"]) for cmd in commands])
        return {**job_info(job), "ok": True, "status": "scheduled", "record_id": operation}

    async def fire(self, view, job, immediate=False):
        now = self.engine.now()
        follow = job["phase"] == "waiting_follow_up"
        commands, skipped = [], []
        for cmd in job["commands"]:
            try:
                rec = recheck(view, cmd)
            except Rejected as exc:
                if exc.result.get("error") == "state_changed":
                    skipped.append(dict(entity_id=cmd["eid"], status="skipped", error="state_changed"))
                    continue
                raise
            live = view.reader.get_state(rec.entity_id)
            late = now - (job["due"] or now)
            if not live or live.state == "unavailable":
                skipped.append(dict(entity_id=rec.entity_id, status="skipped", error="target_unavailable"))
                continue
            if follow:
                if cmd.get("expected") is not None:
                    if capture(rec, live) != cmd["expected"] or (
                        cmd.get("changed") and live.last_changed != cmd["changed"]
                    ):
                        skipped.append(dict(entity_id=rec.entity_id, status="skipped", error="state_changed"))
                        continue
                elif cmd.get("unverified_start") and live.state in _INVERSE_ALREADY_DONE.get(cmd["action"], ()):
                    skipped.append(dict(entity_id=rec.entity_id, status="skipped", error="state_changed"))
                    continue
            if late > 300 and not (rec.domain in {"light", "fan"} and cmd["action"] == "turn_off"):
                skipped.append(dict(entity_id=rec.entity_id, status="skipped", error="expired"))
                continue
            if late > 1 and (
                cmd["action"] in ("press", "toggle")
                or rec.domain in ("scene", "script")
                or job["hold"]
                and not follow
                and late >= job["hold"]
            ):
                skipped.append(dict(entity_id=rec.entity_id, status="skipped", error="expired"))
                continue
            commands.append(cmd)
        if not commands:
            all_expired = all(s["error"] == "expired" for s in skipped)
            reason = "expired" if all_expired else (skipped[0]["error"] if skipped else "no_eligible_targets")
            job.update(phase="expired" if all_expired else "blocked", reason=reason, updated=now)
            return dict(ok=False, status="failed", error=reason, next_action="do_not_retry", results=skipped)
        job.update(phase="dispatching", updated=now)
        await self.save()
        result, changes = await dispatch(
            self.engine, view, commands, skipped, job["operation"], background=not immediate
        )
        job.update(phase=result["status"], updated=self.engine.now(), counts=result["counts"])
        if not follow:
            self.record(view, job["operation"], changes)
            result["record_id"] = job["operation"]
        if not follow and job["hold"]:
            inverses = []
            for cmd, outcome in zip(commands, result["results"]):
                if outcome.get("service_accepted"):
                    rec = view.lookup(cmd["eid"])
                    action = AUTO_OFF_ACTIONS.get((rec.domain, cmd["action"]), "turn_off")
                    inv = command(view, rec, action, {}, cmd["items"], cmd["explicit"])
                    state = view.reader.get_state(rec.entity_id)
                    if outcome.get("status") == "accepted_unverified":
                        inv["expected"] = None
                        inv["changed"] = None
                        inv["unverified_start"] = True
                    else:
                        inv["expected"] = capture(rec, state)
                        inv["changed"] = state.last_changed if state else None
                    inverses.append(inv)
            if inverses:
                job.update(
                    commands=inverses,
                    due=self.engine.now() + job["hold"],
                    phase="waiting_follow_up",
                    expires=None,
                    not_before=None,
                    condition=None,
                )
                result["follow_up_at"] = iso(job["due"])
        result["job_id"] = job["id"]
        return result

    def manage(self, view, args):
        op = args["operation"]
        if op == "list":
            rows = []
            for job in self.jobs.values():
                if job["phase"] in WAITING and allowed(job, view):
                    access(job, view)
                    rows.append(job_info(job, include_details=True))
            return dict(ok=True, status="completed", jobs=rows)
        job = self.jobs.get(args["job_id"])
        access(job, view)
        if op == "get":
            return dict(ok=True, status="completed", job=job_info(job, include_details=True))
        if op == "cancel":
            require(job["phase"] in WAITING | {"cancelled"}, "too_late")
            job.update(phase="cancelled", updated=self.engine.now())
            return dict(ok=True, status="cancelled", job=job_info(job, include_details=True))
        require(job["phase"] == "waiting_time", "cannot_reschedule")
        job.update(due=schedule_start(args, self.engine.now()), updated=self.engine.now())
        return dict(ok=True, status="scheduled", job=job_info(job, include_details=True))

    async def undo(self, view, args, operation):
        op = args["operation"]
        records = []
        for key, record in sorted(self.records.items(), key=lambda pair: pair[1]["created"], reverse=True):
            if allowed(record, view) and not record.get("reverted"):
                records.append((key, record))
        if op == "list":
            rows = []
            for key, r in records:
                access(r, view)
                row = dict(created=iso(r["created"]), target_count=len(r["changes"]))
                row.update(dict(snapshot_id=key, name=r["name"]) if "name" in r else dict(record_id=key))
                rows.append(row)
            return dict(ok=True, status="completed", records=rows)
        if op == "capture":
            require(sum("name" in r for r in self.records.values()) < 20, "snapshot_limit")
            target = args["target"]
            selected_rows = view.leaves(view.resolve(target))
            check_count(view, len(selected_rows))
            changes = {}
            for eid, rec in selected_rows.items():
                live = view.reader.get_state(eid)
                values = capture(rec, live)
                if (
                    values
                    and stable(rec)
                    and matches_live(rec, view.reader.get_state, target)
                    and view.can_control(rec)
                ):
                    if view.policy(rec) == Policy.NORMAL or eid in view.explicit:
                        changes[eid] = dict(
                            before=values, identity=identity(rec), explicit=eid in view.explicit
                        )
            require(changes, "no_eligible_targets")
            self.record(view, operation, changes)
            self.records[operation]["name"] = args["name"]
            if not view.caller.user_id:
                self.records[operation]["ephemeral"] = True
            return dict(ok=True, status="completed", snapshot_id=operation, target_count=len(changes))
        if op in ("discard", "restore"):
            key = args["snapshot_id"]
            record = self.records.get(key)
            access(record, view)
            require("name" in record)
            if op == "discard":
                del self.records[key]
                return dict(ok=True, status="completed")
            chosen = [(key, record)]
        else:
            chosen = [
                (k, r)
                for k, r in records
                if "name" not in r and ("record_id" not in args or k == args["record_id"])
            ][: int(args.get("steps", 1))]
            require(chosen, "no_undo_record")
        commands, skipped, desired = [], [], {}
        confirm = False
        effects = []
        for key, record in chosen:
            access(record, view)
            for eid, change in record["changes"].items():
                rec = view.lookup(eid)
                if change.get("interrupted"):
                    skipped.append(dict(entity_id=eid, status="skipped", error="interrupted_effect"))
                    continue
                if change.get("running"):
                    effects.append(command(view, rec, "stop_light_effect", {}, [0], change["explicit"]))
                    continue
                current = capture(rec, view.reader.get_state(eid))
                if not current or identity(rec) != change["identity"]:
                    skipped.append(dict(entity_id=eid, status="skipped", error="state_changed"))
                    continue
                prior = desired.setdefault(eid, {})
                for field, value in change["before"].items():
                    if op == "restore":
                        confirm |= current.get(field) != value
                    elif prior.get(field, current.get(field)) != change["after"].get(field):
                        skipped.append(
                            dict(entity_id=eid, status="skipped", error="state_changed", field=field)
                        )
                        continue
                    prior[field] = value
        for eid, values in desired.items():
            if not values:
                continue
            rec = view.lookup(eid)
            action, params = inverse(rec, values)
            explicit = all(r["changes"][eid]["explicit"] for _, r in chosen if eid in r["changes"])
            commands.append(command(view, rec, action, params, [0], explicit))
        check_count(view, len({c["eid"] for c in commands + effects}))
        self.engine.confirm(view, args, commands + effects, confirm)
        cancelled = 0
        for key, record in chosen:
            if op == "revert":
                record["reverted"] = True
                if effects and (programs := view.suite.action_controller._light_programs):
                    cancelled += programs.cancel_operation(key)
                for job in self.jobs.values():
                    if job["operation"] == key and job["phase"] in WAITING:
                        job.update(phase="cancelled", updated=self.engine.now())
                        cancelled += 1
        await self.save()
        if commands:
            result, _ = await dispatch(self.engine, view, commands, skipped, operation)
        elif cancelled:
            result = dict(ok=not skipped, status="partial" if skipped else "cancelled", results=skipped)
        else:
            raise Rejected("nothing_to_restore", skipped=skipped)
        result["cancelled_jobs"] = cancelled
        return result
