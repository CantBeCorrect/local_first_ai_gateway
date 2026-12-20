"""One v2 engine per integration entry. Keep HA I/O behind the existing ports."""

from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
import re
from time import perf_counter
from uuid import uuid4

from .contract import DESCRIPTIONS, WRITES, Rejected, contract, require, validate
from .durable import (
    WAITING,
    Journal,
    access,
    dependencies,
    ha_store,
    job_info,
    owner,
    predicates,
    schedule_start,
)
from .plans import dispatch, plan
from .queries import page, query
from .resolver import Policy, View, digest, identity, inherited_policies
from .scope import TAINT_KEY, TAINT_VALUE, ScopeKind, tool_call_fingerprint


def _check_occurrence(condition, speech):
    """Reject clear contradictions in a single HA user turn. Never rewrite a command."""
    if not isinstance(speech, str):
        return
    # Relative follow-ups can refer to an earlier schedule. Only check an
    # explicit total from now or an unambiguous "übernächstes Mal".
    text = " ".join(speech.casefold().split())
    if re.search(r"\b(nicht|statt|anstatt|sondern)\b", text):
        return
    # Multi-schedule turns that also ask for the next/first occurrence (e.g.
    # "das nächste Mal ... und das übernächste Mal ...") legitimately need
    # occurrence=1 alongside higher occurrences, unless "nächstes Mal danach"
    # is only clarified by an explicit total ("also das dritte Mal insgesamt").
    if re.search(r"\b(erst|nächst)(?:e|en|es) mal\b(?!\s+(?:danach|darauf|später)\b)", text):
        return
    counts = re.findall(
        r"\b(übernächst|zweit|dritt|viert)(?:e|en|es) mal\b( insgesamt\b| von jetzt an\b)?",
        text,
    )
    if len(counts) != 1:
        return
    ordinal, total = counts[0]
    if not total and (ordinal != "übernächst" or re.search(r"\b(danach|darauf|später)\b", text)):
        return
    expected = {"übernächst": 2, "zweit": 2, "dritt": 3, "viert": 4}[ordinal]
    require(
        condition.get("occurrence", 1) == expected,
        field="condition.occurrence",
        hint=f"Check the requested count from now. For that total use occurrence={expected}, without adding prior schedules.",
    )


class EntityAPI:
    def __init__(self, suite, hass=None, entry_id=None, storage=None):
        self.suite = suite
        self.cfg = suite.policy.config
        self.hass = hass
        self.entry_id = entry_id
        self.closed = False
        self.lock = asyncio.Lock()
        self.pending = {}
        self.sessions = {}
        self.policy_generation = None
        self.turn = None
        self._active_calls_by_device: dict[str, int] = {}
        self._active_call_count = 0
        self._tool_lifecycle_counters = {
            "started": 0,
            "completed": 0,
            "cancelled": 0,
            "incomplete_batches": 0,
        }
        self._tool_lifecycle_events: deque[dict[str, object]] = deque(maxlen=128)
        self.journal = Journal(self, storage if hass is None else ha_store(hass, entry_id))
        suite.v2 = self

    def has_active_tool_for_device(self, device_id: str | None) -> bool:
        if device_id:
            return self._active_calls_by_device.get(device_id, 0) > 0
        return self._active_call_count > 0

    def tool_lifecycle_diagnostics(self) -> dict[str, object]:
        return {
            "active_call_count": self._active_call_count,
            "counters": dict(self._tool_lifecycle_counters),
            "recent_events": list(self._tool_lifecycle_events),
        }

    def now(self):
        return self.suite._now().timestamp()

    async def open(self):
        await asyncio.to_thread(contract)
        await self.journal.load()
        if self.hass and not self.journal.failed:
            from homeassistant.core import callback
            from homeassistant.helpers.start import async_at_started

            @callback
            def changed(event):
                if event.data.get("entity_id") in self.journal.watching:
                    self.journal.wake()

            @callback
            def started(_hass):
                self.journal.ready = True
                self.journal.arm()
                self.journal.wake()

            self.journal.ready = False
            self.journal.unlisten = self.hass.bus.async_listen("state_changed", changed)
            async_at_started(self.hass, started)

    async def close(self, disable=False):
        self.closed = True
        self.journal.close()
        async with self.lock:
            if disable and not self.journal.failed:
                for job in self.journal.jobs.values():
                    if job["phase"] in WAITING:
                        job.update(phase="blocked", reason="disabled", updated=self.now())
                await self.journal.save()
            self.sessions.clear()
            self.pending.clear()

    def names(self):
        names = list(DESCRIPTIONS)
        if not self.suite.history_service or not (
            self.cfg.history_enabled_private or self.cfg.history_enabled_public
        ):
            names.remove("get_history")
        if self.journal.failed:
            names = [name for name in names if name not in WRITES]
        return tuple(names)

    def hidden(self, rec):
        snap = self.suite.index.snapshot
        if not snap:
            return True
        if self.policy_generation != snap.generation:
            self.policies = inherited_policies(snap, self.cfg.protection_labels)
            self.policy_generation = snap.generation
        return self.policies.get(rec.entity_id) == Policy.HIDDEN

    async def refresh(self):
        index = self.suite.index
        if index.snapshot is None or index._dirty or (index.age_seconds() or 0) > 300:
            await index.async_rebuild_now()

    async def warm(self, caller):
        warm = getattr(self.suite.state_reader, "async_warm_user", None)
        if warm:
            await warm(caller.user_id)

    def binding(self, c):
        return digest([c.agent_id, c.user_id, c.device_id, self.cfg.policy_generation])

    def session(self, c, local):
        if not (c.user_id or c.device_id) or not c.conversation_id:
            return {}
        now = self.now()
        key = (self.binding(c), local, c.conversation_id)
        for k, m in list(self.sessions.items()):
            if now - m["time"] >= self.cfg.reference_minutes * 60:
                del self.sessions[k]
        if key not in self.sessions:
            prior = [k for k in self.sessions if k[:2] == key[:2]]
            memory = {"time": now}
            if len(prior) == 1 and self.sessions[prior[0]].get("idle"):
                memory = self.sessions.pop(prior[0])
                for name in ("choices", "remaining_candidates", "continuation", "idle"):
                    memory.pop(name, None)
            if len(self.sessions) >= 512:
                del self.sessions[min(self.sessions, key=lambda k: self.sessions[k]["time"])]
            self.sessions[key] = memory
        return self.sessions[key]

    def expire(self, conversation):
        for key, memory in self.sessions.items():
            if key[-1] == conversation:
                memory["idle"] = True
        self.pending.pop(conversation, None)

    def score(self, actor, r):
        value, then = self.journal.usage.get(digest([actor, identity(r)]), (0, 0))
        return value * 2 ** (-max(0, self.now() - then) / (14 * 86400))

    def bump(self, view, records):
        actor = self.binding(view.caller)
        if not (view.caller.user_id or view.caller.device_id):
            return
        for r in records:
            self.journal.usage[digest([actor, identity(r)])] = [self.score(actor, r) + 1, self.now()]
        if len(self.journal.usage) > 5000:
            self.journal.usage = dict(sorted(self.journal.usage.items(), key=lambda p: p[1][1])[-5000:])

    def context(self, c, area, local, visible):
        actor = self.binding(c)
        memory = self.sessions.get((actor, local, c.conversation_id))
        if memory is None:
            prior = [
                m
                for k, m in self.sessions.items()
                if k[:2] == (actor, local) and self.now() - m["time"] < self.cfg.reference_minutes * 60
            ]
            memory = prior[0] if len(prior) == 1 and prior[0].get("idle") else {}
        if self.now() - memory.get("time", 0) >= self.cfg.reference_minutes * 60:
            memory = {}
        snap = self.suite.index.snapshot
        recent = memory.get("last_selection", {})
        if not all(
            (rec := snap.records_by_id.get(eid)) and visible(rec) and identity(rec) == saved
            for eid, saved in recent.items()
        ):
            recent = {}

        def priority(r):
            return (not (area and area == r.area_id), r.entity_id not in recent, -self.score(actor, r))

        hint_parts = []
        if recent:
            hint_parts.append(f"reference=last_selection ({len(recent)}): " + ", ".join(list(recent)[:3]))
        pending_schedules = sum(
            1
            for job in self.journal.jobs.values()
            if job.get("phase") in WAITING and (local or not job.get("private"))
        )
        if pending_schedules:
            hint_parts.append(f"pending_schedules: {pending_schedules}")
        return priority, "\n".join(hint_parts)

    def confirm(self, view, args, commands, force=False):
        if not force and not any(c["policy"] == Policy.PROTECTED for c in commands):
            return
        c = view.caller
        key = c.conversation_id
        if not key or not (c.user_id or c.device_id) or not self.turn:
            raise Rejected("confirmation_unavailable")
        turn_id, speech, previous_turn = self.turn
        self.pending = {k: v for k, v in self.pending.items() if v[2] > self.now()}
        fingerprint = digest([self.binding(c), args, commands, view.private])
        pending = self.pending.pop(key, None)
        if (
            pending
            and pending[0] == fingerprint
            and pending[1] == previous_turn
            and pending[1] != turn_id
            and pending[2] > self.now()
        ):
            normalized_speech = " ".join(speech.replace(",", " ").strip(" .!?").casefold().split())
            if normalized_speech in (
                "yes",
                "yes please",
                "confirm",
                "confirmed",
                "ok",
                "okay",
                "sure",
                "go ahead",
                "do it",
                "ja",
                "ja bitte",
                "ja gerne",
                "ja mach das",
                "mach das",
                "bestätigen",
                "bestätigt",
                "genau",
                "stimmt",
                "einverstanden",
            ):
                return
            raise Rejected("confirmation_cancelled")
        self.pending[key] = (fingerprint, turn_id, self.now() + 60)
        raise Rejected(
            "confirmation_required",
            "await_confirmation",
            status="pending_confirmation",
            targets=[c["eid"] for c in commands],
        )

    async def local_route(self, caller, name, args):
        if self.suite.scope == ScopeKind.PRIVATE or self.suite.policy.is_strict_local_caller(caller):
            return True
        if self.suite.route_checker and (
            self.cfg.private_entities or self.cfg.quarantined_entity_ids or self.cfg.private_label
        ):
            self.suite.metrics.route_checks += 1
            try:
                result = await self.suite.route_checker.check_tool_route(tool_call_fingerprint(name, args))
                return result == "local"
            except Exception:
                self.suite.metrics.route_check_failures += 1
        return False

    async def call(self, name, args, caller, invocation, *, turn=None, native=False):
        started = perf_counter()
        dev_key = caller.device_id
        self._active_call_count += 1
        if dev_key:
            self._active_calls_by_device[dev_key] = self._active_calls_by_device.get(dev_key, 0) + 1
        self._tool_lifecycle_counters["started"] += 1
        self._tool_lifecycle_events.append({"event": "start", "tool": name, "write": name in WRITES})
        cancelled = False
        try:
            async with self.lock:
                acquired = perf_counter()
                view = None
                memory = {}
                try:
                    require(not self.closed, "disabled")
                    require(name in self.names(), "tool_unavailable")
                    validate(name, args)
                    local = native or await self.local_route(caller, name, args)
                    await self.refresh()
                    await self.warm(caller)
                    memory = self.session(caller, local)
                    view = View(self.suite, caller, local, deepcopy(memory))
                    self.turn = turn
                    if name in WRITES:
                        result = await self.write(view, name, args, invocation)
                    else:
                        result = await query(view, name, args)
                    await self.warm(caller)
                    if self.closed or not view.current():
                        raise Rejected()
                    if result.get("ok") or result.get("status") == "partial":
                        if result.get("ok"):
                            result = page(view, name, args, result)
                        memory.clear()
                        memory.update(view.memory, time=self.now())
                except Rejected as exc:
                    result = exc.result
                    if view and result.get("candidates") and view.current():
                        memory.update(
                            choices={
                                r["entity_id"]: identity(view.records[r["entity_id"]])
                                for r in result["candidates"]
                            }
                        )
                except (TypeError, KeyError, ValueError, OverflowError):
                    result = dict(ok=False, error="invalid_arguments", next_action="do_not_retry")
                except asyncio.CancelledError:
                    cancelled = True
                    self._tool_lifecycle_counters["cancelled"] += 1
                    self._tool_lifecycle_counters["incomplete_batches"] += 1
                    self._tool_lifecycle_events.append({"event": "cancelled", "tool": name, "write": name in WRITES})
                    raise
                except Exception:
                    # A provider or storage failure after dispatch is never evidence of failure to execute.
                    result = dict(
                        ok=False, error="operation_uncertain", status="unknown", next_action="do_not_retry"
                    )
                finally:
                    self.turn = None
                if not result.get("ok"):
                    result.setdefault("next_action", "do_not_retry")
                    if name in WRITES:
                        result.setdefault("status", "failed")
                if view and view.private:
                    result[TAINT_KEY] = TAINT_VALUE
                    self.suite.taint_tracker.mark_tainted(caller.conversation_id, self.cfg.policy_generation)
                    self.suite.metrics.private_tainted_responses += 1
                self._tool_lifecycle_counters["completed"] += 1
                result = self.suite._finalize(result)
                self._tool_lifecycle_events.append({
                    "event": "complete", "tool": name, "ok": bool(result.get("ok")),
                    "duration_ms": round((perf_counter() - started) * 1000, 3),
                    "lock_wait_ms": round((acquired - started) * 1000, 3),
                })
                return result
        except asyncio.CancelledError:
            if not cancelled:
                self._tool_lifecycle_counters["cancelled"] += 1
                self._tool_lifecycle_counters["incomplete_batches"] += 1
                self._tool_lifecycle_events.append({"event": "cancelled_waiting_lock", "tool": name, "write": name in WRITES})
            raise
        finally:
            self._active_call_count = max(0, self._active_call_count - 1)
            if dev_key:
                remaining = self._active_calls_by_device.get(dev_key, 0) - 1
                if remaining <= 0:
                    self._active_calls_by_device.pop(dev_key, None)
                else:
                    self._active_calls_by_device[dev_key] = remaining

    async def write(self, view, name, args, invocation):
        j = self.journal
        j.prune()
        if args.get("operation") in ("get", "list"):
            return j.manage(view, args) if name == "manage_schedules" else await j.undo(view, args, "")
        timed = bool(args.keys() & {"execute_at", "delay_seconds", "condition", "off_after_seconds"})
        require(invocation or not timed, "invocation_required")
        op = uuid4().hex
        key = digest([owner(view.caller), view.caller.conversation_id, invocation or op])
        request = digest([name, args, self.binding(view.caller)])
        if claim := j.claims.get(key):
            self.suite.metrics.replay_blocks += 1
            if claim.get("request") != request:
                raise Rejected("duplicate_invocation_conflict")
            if "result" not in claim:
                raise Rejected("invocation_in_progress", status="unknown", operation_id=claim["operation"])
            access(claim, view)
            return dict(claim["result"], replayed=True)
        if name == "control":
            if self.turn and args.get("condition"):
                _check_occurrence(args["condition"], self.turn[1])
            commands, skipped = plan(view, args)
            if timed:
                for test in predicates(args.get("condition", {})) if args.get("condition") else ():
                    view.lookup(test["entity_id"])
                schedule_start(args, self.now())
            self.confirm(view, args, commands)
        if name == "undo" and args["operation"] == "capture":
            require(
                view.caller.user_id or view.caller.device_id and view.caller.conversation_id, "owner_required"
            )
        if len(j.claims) >= 10000:
            raise Rejected("invocation_limit")
        claim = j.claims[key] = dict(operation=op, created=self.now(), request=request)
        if name == "control":
            claim["plan"] = digest(commands)
            if timed:
                result = await j.start(view, args, commands, op)
                if skipped:
                    result.update(ok=False, status="partial", error="partial", skipped=skipped)
            else:
                await j.save()
                result, changes = await dispatch(self, view, commands, skipped, op)
                if changes and (view.caller.user_id or view.caller.device_id and view.caller.conversation_id):
                    j.record(view, op, changes)
                    result["record_id"] = op
        elif name == "manage_schedules":
            result = j.manage(view, args)
        else:
            result = await j.undo(view, args, op)
        # Cache only the small outcome envelope. Do not retain response text or observations.
        fields = (
            "ok",
            "status",
            "error",
            "next_action",
            "counts",
            "operation_id",
            "job_id",
            "record_id",
            "snapshot_id",
            "target_count",
            "due_at",
            "active_after",
            "occurrence",
            "seen",
            "follow_up_at",
            "expires_at",
            "cancelled_jobs",
        )
        claim.update(
            owner=owner(view.caller),
            private=view.private,
            dependencies=dependencies(view),
            result={key: result[key] for key in fields if key in result},
        )
        await j.save()
        return result

    def dashboard(self):
        return [
            job_info(j)
            for j in self.journal.jobs.values()
            if j["phase"] in WAITING | {"failed", "expired", "blocked", "unknown", "partial", "interrupted"}
        ]

    async def cancel(self, key):
        async with self.lock:
            job = self.journal.jobs.get(key)
            if job and job["phase"] in WAITING:
                job.update(phase="cancelled", updated=self.now())
                await self.journal.save()
                return True
            return False
