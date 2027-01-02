"""One v2 engine per integration entry. Keep HA I/O behind the existing ports."""

from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
import re
from time import perf_counter
from uuid import uuid4

from .contract import DESCRIPTIONS, WRITES, Rejected, canonicalize_arguments, contract, require, tool_help, validate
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


_WHOLE_HOME_INTENT_RE = re.compile(
    r"\b("
    r"alles|alle|allen|aller|all|everything|every|entire|whole|"
    r"überall|ueberall|everywhere|"
    r"ganze[nsrm]?|komplett(?:e[nsrm]?)?|sämtliche[nsrm]?|saemtliche[nsrm]?|"
    r"haus|hause|zuhause|wohnung|daheim|home|house|"
    r"gute\s+nacht|good\s+night|schlafenszeit|bedtime|"
    r"ich\s+gehe|wir\s+gehen|leaving|weggehen|verlasse"
    r")\b",
    re.IGNORECASE,
)


_FOLLOW_UP_APPROVAL_RE = re.compile(
    r"\b("
    r"ja|jawoll|genau|richtig|stimmt|ok|okay|klar|sicher|gerne|gern|los|"
    r"start(?:e|en)?|umsetzen|ausführen|ausfuehren|"
    r"nicht\s+mehr\s+(?:nach)?fragen|"
    r"einfach\s+machen|mach(?:s|\s+(?:bitte\s+)?(?:einfach|weiter|das|es|schon))|"
    r"tu(?:s|\s+(?:bitte\s+)?es)|"
    r"yes|yep|yeah|sure|go\s+ahead|do\s+it|just\s+do|proceed|continue|confirm(?:ed)?"
    r")\b",
    re.IGNORECASE,
)


def _is_unnamed_whole_home_target(target):
    return (
        isinstance(target, dict)
        and target.get("scope") == "home"
        and not (target.keys() & {"entity_id", "entity_ids", "query", "reference"})
    )


def _check_whole_home_intent(args, speech, recent_speeches=()):
    """Reject unnamed scope='home' writes when the user utterance did not request whole-home/all control."""
    if not isinstance(speech, str) or not speech.strip():
        return
    items = args.get("actions", [args])
    if not any(_is_unnamed_whole_home_target(item.get("target", args)) for item in items):
        return
    text = " ".join(speech.casefold().split())
    if _WHOLE_HOME_INTENT_RE.search(text):
        return
    if recent_speeches and _FOLLOW_UP_APPROVAL_RE.search(text):
        for prev in reversed(recent_speeches):
            if isinstance(prev, str) and _WHOLE_HOME_INTENT_RE.search(" ".join(prev.casefold().split())):
                return
    raise Rejected(
        "broad_scope_mismatch",
        "correct_parameters",
        field="scope",
        dispatched=False,
        hint=(
            "scope='home' without a specific target affects devices across the entire home, "
            "which does not match the user's request. Call find_entities(query=...) or pass "
            "entity_id, query, or area+domain for the requested device instead."
        ),
    )


def _is_domainless_whole_home_blast(view, args, commands):
    """Return True when a domainless scope='home' write hits multiple domains or areas."""
    if len(commands) <= 1:
        return False
    items = args.get("actions", [args])
    has_domainless_home = any(
        _is_unnamed_whole_home_target(item.get("target", args))
        and not item.get("target", args).get("domain")
        for item in items
    )
    if not has_domainless_home:
        return False
    domains = {view.records[c["eid"]].domain for c in commands if c["eid"] in view.records}
    areas = {
        view.records[c["eid"]].area_id
        for c in commands
        if c["eid"] in view.records and view.records[c["eid"]].area_id
    }
    return len(domains) > 1 or len(areas) > 1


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
        self._recent_failures: dict[tuple[str, str], tuple[int, float]] = {}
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
            self._recent_failures.clear()

    def names(self, *, compact: bool | None = None):
        names = list(DESCRIPTIONS)
        if not self.suite.history_service or not (
            self.cfg.history_enabled_private or self.cfg.history_enabled_public
        ):
            names.remove("get_history")
        if self.journal.failed:
            names = [name for name in names if name not in WRITES]
        use_compact = (
            compact
            if compact is not None
            else (
                self.cfg.tool_schema == "extended_compact"
                or "extended_compact" in self.cfg.profile_tool_schemas.values()
            )
        )
        if use_compact:
            names.append("get_tool_help")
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

    def _prune_sessions(self, now):
        limit = self.cfg.reference_minutes * 60
        for k, m in list(self.sessions.items()):
            if now - m["time"] >= limit:
                del self.sessions[k]

    def _lookup_session(self, c, local):
        if not (c.user_id or c.device_id) or not c.conversation_id:
            return {}, False, None
        self._prune_sessions(self.now())
        actor = self.binding(c)
        priv_key = (actor, True, c.conversation_id)
        pub_key = (actor, False, c.conversation_id)
        if priv_key in self.sessions:
            if not local:
                return {}, False, None
            return deepcopy(self.sessions[priv_key]), True, None
        if pub_key in self.sessions:
            return deepcopy(self.sessions[pub_key]), False, None
        prior = [k for k in self.sessions if k[0] == actor]
        if len(prior) == 1 and self.sessions[prior[0]].get("idle") and (local or not prior[0][1]):
            memory = deepcopy(self.sessions[prior[0]])
            for name in ("choices", "remaining_candidates", "continuation", "idle"):
                memory.pop(name, None)
            return memory, bool(prior[0][1]), prior[0]
        return {}, False, None

    def _save_session(self, c, memory, private, resumed_key=None):
        if not (c.user_id or c.device_id) or not c.conversation_id:
            return
        actor = self.binding(c)
        if resumed_key is not None:
            self.sessions.pop(resumed_key, None)
        key = (actor, bool(private), c.conversation_id)
        if private:
            self.sessions.pop((actor, False, c.conversation_id), None)
        if key not in self.sessions and len(self.sessions) >= 512:
            del self.sessions[min(self.sessions, key=lambda k: self.sessions[k]["time"])]
        self.sessions[key] = memory

    def session(self, c, local):
        memory, _, _ = self._lookup_session(c, local)
        return memory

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
        memory, _, _ = self._lookup_session(c, local)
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
            # Omit volatile per-turn `recent` from entity selection order so the static
            # hybrid entity directory preserves LLM KV prompt caching across turns;
            # recent entities are already surfaced at the end via `reference=last_selection`.
            return (not (area and area == r.area_id), -self.score(actor, r), r.name.casefold(), r.entity_id)

        hint_parts = []
        if recent:
            hint_parts.append(f"reference=last_selection ({len(recent)}): " + ", ".join(list(recent)[:3]))
        caller_owner = owner(c)
        pending_schedules = sum(
            1
            for job in self.journal.jobs.values()
            if job.get("phase") in WAITING
            and job.get("owner") == caller_owner
            and job.get("generation") == self.cfg.policy_generation
            and (local or not job.get("private"))
            and all(
                (dep := snap.records_by_id.get(eid)) is not None and visible(dep)
                for eid in job.get("dependencies", ())
            )
        )
        if pending_schedules:
            hint_parts.append(f"pending_schedules: {pending_schedules}")
        return priority, "\n".join(hint_parts)

    def _has_pending_confirmation_for_turn(self, caller, turn):
        if not turn or not caller.conversation_id:
            return False
        pending = self.pending.get(caller.conversation_id)
        if not pending:
            return False
        turn_id, _speech, previous_turn = turn[:3]
        return pending[1] == previous_turn and pending[1] != turn_id and pending[2] > self.now()

    def confirm(self, view, args, commands, force=False):
        if not force and not any(c["policy"] == Policy.PROTECTED for c in commands):
            return
        c = view.caller
        key = c.conversation_id
        if not key or not (c.user_id or c.device_id) or not self.turn:
            raise Rejected("confirmation_unavailable")
        turn_id, speech, previous_turn = self.turn[:3]
        self.pending = {k: v for k, v in self.pending.items() if v[2] > self.now()}
        plan_fields = {
            k: args[k]
            for k in (
                "operation",
                "delay_seconds",
                "execute_at",
                "off_after_seconds",
                "condition",
                "for_seconds",
                "expires_in_seconds",
            )
            if k in args
        }
        fingerprint = digest([self.binding(c), plan_fields, commands, view.private])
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

    def _may_touch_private(self, caller, name, args):
        if name == "get_tool_help":
            return False
        if not (self.cfg.private_entities or self.cfg.quarantined_entity_ids or self.cfg.private_label):
            return False
        snap = self.suite.index.snapshot
        if snap is None:
            return True
        policy = self.suite.policy
        if name == "manage_schedules":
            return any(job.get("private") for job in self.journal.jobs.values())
        actor = self.binding(caller)
        has_priv_session = any(k[0] == actor and k[1] for k in self.sessions)
        def _is_priv_rec(rec):
            return policy.is_private_entity(
                rec.entity_id,
                registry_id=rec.registry_id,
                unique_id=rec.unique_id,
                labels=rec.labels,
            )
        any_priv_in_index = any(_is_priv_rec(rec) for rec in snap.sorted_records)
        if name == "undo":
            if any(rec.get("private") for rec in self.journal.records.values()):
                return True
            if args.get("operation") == "capture":
                return any_priv_in_index or has_priv_session
            return False
        if not any_priv_in_index and not has_priv_session:
            explicit_ids = list(args.get("entity_ids") or ())
            if isinstance(args.get("entity_id"), str):
                explicit_ids.append(args["entity_id"])
            if not any(policy.is_private_entity(eid) for eid in explicit_ids):
                return False
        if (
            not has_priv_session
            and isinstance(args.get("entity_id"), str)
            and not (args.keys() & {"entity_ids", "query", "reference", "exclude", "actions", "condition", "include_related"})
        ):
            rec = snap.records_by_id.get(args["entity_id"])
            if (
                rec is not None
                and not (name == "control" and rec.domain == "climate")
                and snap.all_members_match(rec, lambda r: not _is_priv_rec(r))
            ):
                return False
        return True

    async def local_route(self, caller, name, args):
        if self.suite.scope == ScopeKind.PRIVATE or self.suite.policy.is_strict_local_caller(caller):
            return True
        if self.suite.route_checker and self._may_touch_private(caller, name, args):
            self.suite.metrics.route_checks += 1
            try:
                result = await self.suite.route_checker.check_tool_route(tool_call_fingerprint(name, args))
                return result == "local"
            except Exception:
                self.suite.metrics.route_check_failures += 1
        return False

    def _apply_repeated_failure_guard(self, caller, name: str, args: object, result: dict) -> None:
        conv_key = caller.conversation_id or caller.device_id or caller.user_id or "_"
        now = self.now()
        if len(self._recent_failures) > 256:
            cutoff = now - 60.0
            self._recent_failures = {
                k: v for k, v in self._recent_failures.items() if v[1] >= cutoff
            }
        if result.get("ok"):
            if name != "get_tool_help":
                for k in [k for k in self._recent_failures if k[0] == conv_key]:
                    del self._recent_failures[k]
            return
        try:
            fp = digest([name, args])
        except TypeError:
            fp = digest([name, repr(args)])
        key = (conv_key, fp)
        prev_count, prev_ts = self._recent_failures.get(key, (0, 0.0))
        count = prev_count + 1 if (now - prev_ts) <= 30.0 else 1
        self._recent_failures[key] = (count, now)
        if count >= 2:
            result["next_action"] = "do_not_retry"
            result["repeated_failure"] = True
            if count >= 3:
                result["hint"] = (
                    "Repeated identical failed call blocked. Stop retrying this tool call and "
                    "either use a different tool (e.g. get_states) or answer the user now."
                )
            else:
                orig_hint = result.get("hint")
                prefix = (
                    "You already tried this exact tool call and it failed. Do NOT repeat the same "
                    "arguments—change the parameters, use a different tool (e.g. get_states), or "
                    "answer the user directly."
                )
                result["hint"] = f"{prefix} ({orig_hint})" if orig_hint else prefix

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
                started_private = False
                resumed_key = None
                try:
                    require(not self.closed, "disabled")
                    caller_schema = self.cfg.tool_schema_for_caller(caller)
                    require(name in self.names(compact=(caller_schema == "extended_compact")), "tool_unavailable")
                    if name == "get_tool_help":
                        result = tool_help(args if isinstance(args, dict) else {})
                    else:
                        raw_args = args
                        args = canonicalize_arguments(name, args)
                        validate(name, args)
                        await self.refresh()
                        local = native or await self.local_route(caller, name, raw_args)
                        await self.warm(caller)
                        memory, started_private, resumed_key = self._lookup_session(caller, local)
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
                            self._save_session(caller, memory, bool(view.private or started_private), resumed_key)
                except Rejected as exc:
                    result = exc.result
                    if view and result.get("candidates") and view.current():
                        memory.setdefault("time", self.now())
                        memory.update(
                            choices={
                                r["entity_id"]: identity(view.records[r["entity_id"]])
                                for r in result["candidates"]
                            }
                        )
                        self._save_session(caller, memory, bool(view.private or started_private), resumed_key)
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
                self._apply_repeated_failure_guard(caller, name, args, result)
                if view and view.private:
                    result[TAINT_KEY] = TAINT_VALUE
                    self.suite.taint_tracker.mark_tainted(caller.conversation_id, self.cfg.policy_generation)
                    self.suite.metrics.private_tainted_responses += 1
                self._tool_lifecycle_counters["completed"] += 1
                self.suite.metrics.record_result(name, args, result)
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
            if self.turn and not self._has_pending_confirmation_for_turn(view.caller, self.turn):
                recent_speeches = self.turn[3] if len(self.turn) > 3 else ()
                _check_whole_home_intent(args, self.turn[1], recent_speeches)
            if self.turn and args.get("condition"):
                _check_occurrence(args["condition"], self.turn[1])
            commands, skipped = plan(view, args)
            if timed:
                for test in predicates(args.get("condition", {})) if args.get("condition") else ():
                    view.lookup(test["entity_id"])
                schedule_start(args, self.now())
            force_confirm = bool(self.turn) and _is_domainless_whole_home_blast(view, args, commands)
            self.confirm(view, args, commands, force=force_confirm)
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
