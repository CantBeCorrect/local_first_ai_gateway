"""Lifecycle, persistence, alias engine, local deferred advisor, metrics, and one-click management."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import json
import logging
import time
from typing import Any
from zoneinfo import ZoneInfo

from .advisor import ADVISOR_SYSTEM_PROMPT, build_advisor_payload, parse_advisor_json, validate_advisor_output
from .aliases import (
    apply_ha_entity_alias,
    build_deterministic_alias_recommendations,
    check_alias_candidate,
    remove_ha_entity_alias,
)
from .generalizer import build_recommendations
from .models import (
    AdvisorTip,
    AliasRecommendation,
    AppliedAlias,
    ApprovedRule,
    LearnedActionStep,
    LearnedRuntimeConfig,
    ObservationRecord,
    Recommendation,
    canonical_digest,
)
from .safety import (
    ALLOWED_DISCOVERY_TOOLS,
    CONTROL_TOOLS,
    DISQUALIFYING_TOOLS,
    check_turn_tools_safety,
    check_utterance_safety,
    extract_verified_steps,
    normalize_language,
    validate_step_live,
)
from .yaml_writer import (
    custom_sentence_path,
    detect_builtin_collisions,
    remove_all_managed_yaml_sync,
    render_yaml,
    test_utterance_match,
    validate_with_hassil,
    write_managed_yaml_sync,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 2
MAX_DISMISSED = 200
MAX_NEVER_AGAIN = 300
MAX_APPLIED_ALIASES = 200
HIT_FLUSH_DELAY_SECONDS = 5.0
MAX_OPEN_PENDING_TURNS = 128
MAX_PENDING_TURN_AGE_SECONDS = 180.0


class _MemoryStore:
    """In-memory storage fallback for pure-Python unit tests without HA."""

    def __init__(self) -> None:
        self.data: dict[str, Any] | None = None

    async def async_load(self) -> dict[str, Any] | None:
        return self.data

    async def async_save(self, data: dict[str, Any]) -> None:
        self.data = data

    async def async_remove(self) -> None:
        self.data = None


def ha_learned_store(hass: Any, entry_id: str) -> Any:
    from homeassistant.helpers.storage import Store

    return Store(
        hass,
        STORAGE_VERSION,
        f"local_first_ai_gateway.learned_sentences.{entry_id}",
        private=True,
        atomic_writes=True,
    )


class _PendingTurn:
    """In-flight tool observations for a single user conversation turn."""

    __slots__ = (
        "language",
        "raw_utterance",
        "normalized",
        "politeness",
        "created_at",
        "chat_log",
        "turn_id",
        "in_flight_calls",
        "completed_calls",
        "verified_control_call_ids",
        "tool_names",
        "steps",
        "cautions",
        "disqualified",
        "handle",
    )

    def __init__(
        self,
        language: str,
        raw_utterance: str,
        normalized: str,
        politeness: bool,
        *,
        created_at: float = 0.0,
        chat_log: Any = None,
        turn_id: str = "",
    ) -> None:
        self.language = language
        self.raw_utterance = raw_utterance
        self.normalized = normalized
        self.politeness = politeness
        self.created_at = created_at
        self.chat_log = chat_log
        self.turn_id = turn_id
        self.in_flight_calls: dict[str, str] = {}
        self.completed_calls: set[str] = set()
        self.verified_control_call_ids: set[str] = set()
        self.tool_names: list[str] = []
        self.steps: list[LearnedActionStep] = []
        self.cautions: list[str] = []
        self.disqualified: bool = False
        self.handle: asyncio.TimerHandle | None = None

    def veto(self) -> None:
        """Drop utterance text and steps immediately, retaining only a rejection marker."""
        self.disqualified = True
        self.raw_utterance = ""
        self.normalized = ""
        self.politeness = False
        self.steps.clear()
        self.cautions.clear()
        if self.handle is not None:
            self.handle.cancel()
            self.handle = None


class LearnedSentencesManager:
    """Manages passive learning, alias suggestions, optional local advisor, and approved HA sentence sync."""

    def __init__(
        self,
        hass: Any,
        entry_id: str,
        *,
        options: Mapping[str, Any] | None = None,
        store: Any = None,
        config_dir: str | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self._store = store if store is not None else (
            ha_learned_store(hass, entry_id) if hass is not None and hasattr(hass, "config") else _MemoryStore()
        )
        self._config_dir = config_dir if config_dir is not None else (
            hass.config.config_dir if hass is not None and hasattr(hass, "config") else None
        )
        self._now = now_fn or time.time

        self._loaded: bool = False
        self.config: LearnedRuntimeConfig = LearnedRuntimeConfig.from_options(options)

        self._observations: dict[str, ObservationRecord] = {}
        self._rules: dict[str, ApprovedRule] = {}
        self._dismissed: dict[str, dict[str, Any]] = {}
        self._never_again: dict[str, dict[str, Any]] = {}
        self._applied_aliases: dict[str, AppliedAlias] = {}
        self._advisor_aliases: dict[str, AliasRecommendation] = {}
        self._advisor_variants: dict[str, list[str]] = {}
        self._advisor_tips: dict[str, AdvisorTip] = {}
        self._advisor_job_id: str | None = None
        self._advisor_last_run: dict[str, Any] | None = None
        self._daily_metrics: dict[str, dict[str, int]] = {}

        self._pending_turns: dict[tuple[str, str, str], _PendingTurn] = {}
        self._closed_turns: dict[tuple[str, str, str], float] = {}
        self._auto_call_seq: int = 0
        self._listeners: list[Callable[[], None]] = []
        self._hit_flush_handle: asyncio.TimerHandle | None = None
        self._advisor_task: asyncio.Task | None = None
        self._last_sync_error: str | None = None
        self._yaml_paths: dict[str, str] = {}
        self._cached_recommendations: list[Recommendation] = []
        self._cached_aliases: list[AliasRecommendation] = []
        self._last_suite: Any = None

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    @property
    def min_observations(self) -> int:
        return self.config.min_observations

    @property
    def allow_scenes_scripts(self) -> bool:
        return self.config.allow_scenes_scripts

    @property
    def allow_parameterized(self) -> bool:
        return self.config.allow_parameterized

    def configure(self, options: Mapping[str, Any]) -> None:
        prev = self.config
        self.config = LearnedRuntimeConfig.from_options(options)
        if not self.config.enabled:
            self._cancel_all_pending_turns()
        if self._loaded:
            self._prune_state()
            self._recompute_recommendations(self._last_suite)
            if (prev.temp_min, prev.temp_max) != (self.config.temp_min, self.config.temp_max):
                try:
                    asyncio.get_running_loop().create_task(self.async_sync_yaml(reload_conversation=True))
                except RuntimeError:
                    pass
            self._notify_listeners()

    def _local_tz(self):
        tz_name = getattr(getattr(self.hass, "config", None), "time_zone", None) or "UTC"
        try:
            return ZoneInfo(str(tz_name))
        except Exception:  # noqa: BLE001
            return timezone.utc

    def _today_key(self, ts: float | None = None) -> str:
        epoch = max(0.0, float(ts if ts is not None else self._now()))
        dt = datetime.fromtimestamp(epoch, self._local_tz())
        return dt.strftime("%Y-%m-%d")

    def _bump_daily(self, field: str, delta: int = 1) -> None:
        day = self._today_key()
        row = self._daily_metrics.setdefault(day, {"fallbacks": 0, "repeated_fallbacks": 0, "shortcut_hits": 0})
        row[field] = row.get(field, 0) + delta

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def _unsub() -> None:
            try:
                self._listeners.remove(callback)
            except ValueError:
                pass

        return _unsub

    def _notify_listeners(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Learned sentences listener error", exc_info=True)

    async def async_load(self) -> None:
        raw = await self._store.async_load()
        if isinstance(raw, dict):
            self._observations = {}
            for item in raw.get("observations") or ():
                try:
                    rec = ObservationRecord.from_dict(item)
                    self._observations[rec.obs_id] = rec
                except Exception:  # noqa: BLE001
                    continue
            self._rules = {}
            for item in raw.get("rules") or ():
                try:
                    rule = ApprovedRule.from_dict(item)
                    self._rules[rule.rule_id] = rule
                except Exception:  # noqa: BLE001
                    continue
            self._dismissed = {
                str(k): dict(v)
                for k, v in (raw.get("dismissed") or {}).items()
                if isinstance(v, Mapping)
            }
            self._never_again = {
                str(k): dict(v)
                for k, v in (raw.get("never_again") or {}).items()
                if isinstance(v, Mapping)
            }
            self._applied_aliases = {}
            for item in raw.get("applied_aliases") or ():
                try:
                    aa = AppliedAlias.from_dict(item)
                    self._applied_aliases[aa.id] = aa
                except Exception:  # noqa: BLE001
                    continue
            self._advisor_aliases = {}
            for item in raw.get("advisor_aliases") or ():
                try:
                    ar = AliasRecommendation.from_dict(item)
                    self._advisor_aliases[ar.id] = ar
                except Exception:  # noqa: BLE001
                    continue
            self._advisor_variants = {
                str(k): [str(x) for x in v if isinstance(x, str)]
                for k, v in (raw.get("advisor_variants") or {}).items()
                if isinstance(v, list)
            }
            self._advisor_tips = {}
            for item in raw.get("advisor_tips") or ():
                try:
                    tip = AdvisorTip.from_dict(item)
                    self._advisor_tips[tip.id] = tip
                except Exception:  # noqa: BLE001
                    continue
            self._advisor_job_id = str(raw["advisor_job_id"]) if raw.get("advisor_job_id") else None
            self._advisor_last_run = dict(raw["advisor_last_run"]) if isinstance(raw.get("advisor_last_run"), Mapping) else None
            self._daily_metrics = {
                str(day): {
                    "fallbacks": int(m.get("fallbacks", 0)),
                    "repeated_fallbacks": int(m.get("repeated_fallbacks", 0)),
                    "shortcut_hits": int(m.get("shortcut_hits", 0)),
                }
                for day, m in (raw.get("daily_metrics") or {}).items()
                if isinstance(m, Mapping)
            }
        self._prune_state()
        self._loaded = True
        self._recompute_recommendations(self._last_suite)
        await self.async_sync_yaml(reload_conversation=False)
        self._notify_listeners()

    async def async_save(self) -> None:
        payload = {
            "observations": [o.to_dict() for o in self._observations.values()],
            "rules": [r.to_dict() for r in self._rules.values()],
            "dismissed": self._dismissed,
            "never_again": self._never_again,
            "applied_aliases": [a.to_dict() for a in self._applied_aliases.values()],
            "advisor_aliases": [a.to_dict() for a in self._advisor_aliases.values()],
            "advisor_variants": self._advisor_variants,
            "advisor_tips": [t.to_dict() for t in self._advisor_tips.values()],
            "advisor_job_id": self._advisor_job_id,
            "advisor_last_run": self._advisor_last_run,
            "daily_metrics": self._daily_metrics,
        }
        await self._store.async_save(payload)

    def start_advisor_scheduler(self, api: Any, suite_getter: Callable[[], Any]) -> None:
        """Start periodic hourly check for opt-in daily local advisor runs."""
        if self._advisor_task is not None and not self._advisor_task.done():
            return

        async def _loop() -> None:
            while True:
                await asyncio.sleep(300)
                try:
                    if self._advisor_job_id:
                        await self.async_collect_advisor_job(api, suite=suite_getter())
                    elif self.advisor_due():
                        await self.async_run_advisor(api, suite=suite_getter())
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Scheduled learned-sentences advisor check skipped", exc_info=True)

        try:
            self._advisor_task = asyncio.get_running_loop().create_task(_loop())
        except RuntimeError:
            pass

    def _cancel_all_pending_turns(self) -> None:
        for pending in self._pending_turns.values():
            if pending.handle is not None:
                pending.handle.cancel()
                pending.handle = None
        self._pending_turns.clear()
        self._closed_turns.clear()

    async def async_shutdown(self) -> None:
        if self._advisor_task is not None:
            self._advisor_task.cancel()
            try:
                await self._advisor_task
            except asyncio.CancelledError:
                pass
            self._advisor_task = None
        self._cancel_all_pending_turns()
        if self._hit_flush_handle is not None:
            self._hit_flush_handle.cancel()
            self._hit_flush_handle = None
            await self.async_save()

    async def async_remove_all(self) -> None:
        await self.async_shutdown()
        await self._store.async_remove()
        if self._config_dir:
            removed_langs = await self._run_executor(remove_all_managed_yaml_sync, self._config_dir)
            for lang in removed_langs:
                await self._reload_conversation(lang)

    async def _run_executor(self, func: Callable[..., Any], *args: Any) -> Any:
        if self.hass is not None and hasattr(self.hass, "async_add_executor_job"):
            return await self.hass.async_add_executor_job(func, *args)
        return func(*args)

    async def _reload_conversation(self, language: str) -> None:
        if self.hass is None or not hasattr(self.hass, "services"):
            return
        if not self.hass.services.has_service("conversation", "reload"):
            return
        await self.hass.services.async_call(
            "conversation",
            "reload",
            {"language": language},
            blocking=True,
        )

    def _active_dismissed_ids(self) -> set[str]:
        now = self._now()
        snooze_seconds = self.config.dismiss_snooze_days * 86400
        active: set[str] = set()
        expired: list[str] = []
        for item_id, meta in self._dismissed.items():
            dismissed_at = float(meta.get("dismissed_at", 0.0))
            if now - dismissed_at < snooze_seconds:
                active.add(item_id)
            else:
                expired.append(item_id)
        for item_id in expired:
            self._dismissed.pop(item_id, None)
        return active

    def _prune_state(self) -> None:
        now = self._now()
        retention_seconds = self.config.observation_retention_days * 86400
        cutoff = now - retention_seconds
        stale_ids = [oid for oid, o in self._observations.items() if o.last_seen and o.last_seen < cutoff]
        for oid in stale_ids:
            self._observations.pop(oid, None)
        if len(self._observations) > self.config.max_observations:
            ordered = sorted(self._observations.values(), key=lambda o: (o.count, o.last_seen))
            for rec in ordered[: len(self._observations) - self.config.max_observations]:
                self._observations.pop(rec.obs_id, None)
        if len(self._dismissed) > MAX_DISMISSED:
            ordered_dis = sorted(self._dismissed.items(), key=lambda kv: float(kv[1].get("dismissed_at", 0.0)))
            for key, _ in ordered_dis[: len(self._dismissed) - MAX_DISMISSED]:
                self._dismissed.pop(key, None)
        if len(self._never_again) > MAX_NEVER_AGAIN:
            ordered_na = sorted(self._never_again.items(), key=lambda kv: float(kv[1].get("blocked_at", 0.0)))
            for key, _ in ordered_na[: len(self._never_again) - MAX_NEVER_AGAIN]:
                self._never_again.pop(key, None)
        if len(self._applied_aliases) > MAX_APPLIED_ALIASES:
            ordered_aa = sorted(self._applied_aliases.values(), key=lambda a: a.applied_at)
            for item in ordered_aa[: len(self._applied_aliases) - MAX_APPLIED_ALIASES]:
                self._applied_aliases.pop(item.id, None)
        # Keep daily metrics within retention_days.
        cutoff_day = self._today_key(cutoff)
        for day in [d for d in self._daily_metrics if d < cutoff_day]:
            self._daily_metrics.pop(day, None)

    def _recompute_recommendations(self, suite: Any = None) -> None:
        if suite is not None:
            self._last_suite = suite
        dismissed_active = self._active_dismissed_ids()
        blocked_ids = dismissed_active | set(self._never_again.keys())

        recs = build_recommendations(
            list(self._observations.values()),
            list(self._rules.values()),
            blocked_ids,
            min_observations=self.config.min_observations,
            allow_parameterized=self.config.allow_parameterized,
            allow_scenes_scripts=self.config.allow_scenes_scripts,
            min_content_words=self.config.min_content_words,
            temp_min=self.config.temp_min,
            temp_max=self.config.temp_max,
        )
        valid_recs: list[Recommendation] = []
        for rec in recs:
            # Merge any validated advisor extra variants into exact recommendations.
            extra_vars = self._advisor_variants.get(rec.id, [])
            if extra_vars and rec.kind == "exact":
                prefix = "[bitte] " if rec.language == "de" else "[please] "
                rec.advisor_variants = list(extra_vars)
                for v in extra_vars:
                    pat = f"{prefix}{v}"
                    if pat not in rec.sentences:
                        rec.sentences.append(pat)
            ok, _err = validate_with_hassil(
                rec.language,
                [rec],
                sample_checks=[(u, rec.id) for u in rec.sample_utterances[:3]],
                temp_min=self.config.temp_min,
                temp_max=self.config.temp_max,
            )
            if not ok:
                continue
            rec.yaml_preview = render_yaml(
                rec.language,
                [rec],
                header=False,
                temp_min=self.config.temp_min,
                temp_max=self.config.temp_max,
            )
            rec.collision_warnings = detect_builtin_collisions(rec.language, rec.sample_utterances)
            valid_recs.append(rec)
        self._cached_recommendations = valid_recs

        # Compute deterministic + advisor entity alias recommendations.
        aliases_by_id: dict[str, AliasRecommendation] = {}
        if self.config.allow_aliases and self._last_suite is not None and self._last_suite.index.snapshot is not None:
            snap = self._last_suite.index.snapshot
            reader = self._last_suite.state_reader
            is_exposed = lambda r: reader.is_exposed("conversation", r.entity_id)
            det_aliases = build_deterministic_alias_recommendations(
                list(self._observations.values()),
                snap,
                self._last_suite.policy,
                list(self._applied_aliases.values()),
                dismissed_active,
                set(self._never_again.keys()),
                self.config,
                is_exposed=is_exposed,
            )
            for item in det_aliases:
                aliases_by_id[item.id] = item
            # Include still-valid advisor aliases.
            applied_keys = {(a.entity_id, a.alias.casefold()) for a in self._applied_aliases.values()}
            for aid, item in list(self._advisor_aliases.items()):
                if aid in blocked_ids or (item.entity_id, item.alias.casefold()) in applied_keys:
                    continue
                cleaned, err = check_alias_candidate(
                    item.alias,
                    item.entity_id,
                    snap,
                    self._last_suite.policy,
                    max_alias_length=self.config.max_alias_length,
                    is_exposed=is_exposed,
                )
                if err or not cleaned:
                    continue
                if aid not in aliases_by_id:
                    aliases_by_id[aid] = item
        elif self.config.allow_aliases:
            for aid, item in self._advisor_aliases.items():
                if aid not in blocked_ids:
                    aliases_by_id[aid] = item
        self._cached_aliases = sorted(aliases_by_id.values(), key=lambda a: (-a.observations, -a.last_seen, a.id))

    # --- Passive observation hooks (Start / Finish / Close lifecycle) ---

    def _turn_key(self, conversation_id: str, turn_id: str) -> tuple[str, str, str]:
        return (self.entry_id, conversation_id, turn_id)

    def prune_pending_turns(self) -> int:
        """Expire open turns and closed-turn tombstones older than MAX_PENDING_TURN_AGE_SECONDS."""
        now = self._now()
        removed = 0
        for key, pending in list(self._pending_turns.items()):
            if (now - pending.created_at) >= MAX_PENDING_TURN_AGE_SECONDS:
                if pending.handle is not None:
                    pending.handle.cancel()
                    pending.handle = None
                self._pending_turns.pop(key, None)
                removed += 1
        for key, closed_at in list(self._closed_turns.items()):
            if (now - closed_at) >= MAX_PENDING_TURN_AGE_SECONDS:
                self._closed_turns.pop(key, None)
        while len(self._closed_turns) > MAX_OPEN_PENDING_TURNS * 2:
            self._closed_turns.pop(next(iter(self._closed_turns)), None)
        return removed

    def _schedule_turn_recheck(self, key: tuple[str, str, str], pending: _PendingTurn) -> None:
        if pending.handle is not None:
            pending.handle.cancel()
            pending.handle = None
        try:
            loop = asyncio.get_running_loop()
            delay_s = self.config.turn_commit_delay_ms / 1000.0
            pending.handle = loop.call_later(
                delay_s,
                lambda k=key: asyncio.create_task(self._async_recheck_pending_turn(k)),
            )
        except RuntimeError:
            self._commit_pending_turn(key)

    def _get_or_create_pending(
        self,
        key: tuple[str, str, str],
        *,
        turn_id: str,
        utterance: str | None,
        language: str | None,
        chat_log: Any = None,
        allow_create: bool = True,
    ) -> _PendingTurn | None:
        self.prune_pending_turns()
        if key in self._closed_turns:
            return None
        pending = self._pending_turns.get(key)
        if pending is not None:
            if pending.chat_log is None and chat_log is not None:
                pending.chat_log = chat_log
            return pending
        if not allow_create:
            return None
        if len(self._pending_turns) >= MAX_OPEN_PENDING_TURNS:
            return None
        now = self._now()
        lang = normalize_language(language)
        ok, _reason, normalized, politeness = check_utterance_safety(
            utterance or "",
            lang,
            min_chars=self.config.min_utterance_chars,
            max_chars=self.config.max_utterance_chars,
            min_words=self.config.min_content_words,
        )
        if not ok:
            marker = _PendingTurn(lang, "", "", False, created_at=now, chat_log=chat_log, turn_id=turn_id)
            marker.veto()
            self._pending_turns[key] = marker
            return marker
        pending = _PendingTurn(
            lang,
            (utterance or "").strip(),
            normalized,
            politeness,
            created_at=now,
            chat_log=chat_log,
            turn_id=turn_id,
        )
        self._pending_turns[key] = pending
        return pending

    def observe_tool_start(
        self,
        *,
        conversation_id: str | None,
        turn_id: str | None,
        call_id: str | None,
        utterance: str | None,
        language: str | None,
        tool_name: str,
        chat_log: Any = None,
        suite: Any = None,
    ) -> bool:
        """Start event: register an in-flight tool invocation without evaluating an absent result."""
        if suite is not None:
            self._last_suite = suite
        if not self.config.enabled or not conversation_id or not turn_id:
            return False

        key = self._turn_key(conversation_id, turn_id)
        cid = str(call_id).strip() if call_id else ""
        if not cid:
            self._auto_call_seq += 1
            cid = f"auto-{self._auto_call_seq}"

        # Disqualifying or unknown tools veto learning for the entire turn, in any order.
        if tool_name not in CONTROL_TOOLS and tool_name not in ALLOWED_DISCOVERY_TOOLS:
            pending = self._pending_turns.get(key)
            if pending is not None:
                pending.tool_names.append(tool_name)
                pending.veto()
            elif key not in self._closed_turns:
                self.prune_pending_turns()
                if len(self._pending_turns) < MAX_OPEN_PENDING_TURNS:
                    marker = _PendingTurn(
                        normalize_language(language),
                        "",
                        "",
                        False,
                        created_at=self._now(),
                        chat_log=chat_log,
                        turn_id=turn_id,
                    )
                    marker.tool_names.append(tool_name)
                    marker.veto()
                    self._pending_turns[key] = marker
            return False

        pending = self._get_or_create_pending(
            key,
            turn_id=turn_id,
            utterance=utterance,
            language=language,
            chat_log=chat_log,
            allow_create=True,
        )
        if pending is None or pending.disqualified:
            return False
        if cid in pending.in_flight_calls or cid in pending.completed_calls:
            pending.veto()
            return False
        # Cancel any commit timer while another invocation is in flight.
        if pending.handle is not None:
            pending.handle.cancel()
            pending.handle = None
        pending.in_flight_calls[cid] = tool_name
        return True

    def observe_tool_error(
        self,
        *,
        conversation_id: str | None,
        turn_id: str | None,
        call_id: str | None,
        tool_name: str,
    ) -> None:
        """Exception/cancellation event: veto learning for this turn without blocking propagation."""
        if not conversation_id or not turn_id:
            return
        key = self._turn_key(conversation_id, turn_id)
        pending = self._pending_turns.get(key)
        if pending is None:
            return
        if call_id:
            pending.in_flight_calls.pop(str(call_id).strip(), None)
        pending.tool_names.append(tool_name)
        pending.veto()

    def observe_tool_finish(
        self,
        *,
        conversation_id: str | None,
        turn_id: str | None,
        call_id: str | None,
        tool_name: str,
        tool_args: Mapping[str, Any] | None = None,
        result: Mapping[str, Any] | None = None,
        snapshot: Any = None,
        scope_policy: Any = None,
        suite: Any = None,
        commit_immediately: bool = False,
    ) -> bool:
        """Finish event: match a started invocation once, validate verified result, and schedule close recheck."""
        if suite is not None:
            self._last_suite = suite
        if not self.config.enabled or not conversation_id or not turn_id:
            return False

        self.prune_pending_turns()
        key = self._turn_key(conversation_id, turn_id)
        if key in self._closed_turns:
            return False
        # Late completions cannot create or reopen entries.
        pending = self._pending_turns.get(key)
        if pending is None:
            return False

        cid = str(call_id).strip() if call_id else ""
        if not cid or cid not in pending.in_flight_calls:
            return False
        started_tool = pending.in_flight_calls.pop(cid)
        if started_tool != tool_name:
            pending.veto()
            return False
        pending.completed_calls.add(cid)

        if pending.disqualified:
            return False

        if tool_name in ALLOWED_DISCOVERY_TOOLS:
            pending.tool_names.append(tool_name)
            if not pending.in_flight_calls and pending.steps:
                if commit_immediately:
                    return self._commit_pending_turn(key)
                self._schedule_turn_recheck(key, pending)
            return True

        if tool_name not in CONTROL_TOOLS:
            pending.tool_names.append(tool_name)
            pending.veto()
            return False

        if not isinstance(result, Mapping):
            pending.veto()
            return False

        steps, cautions, reject = extract_verified_steps(
            tool_name,
            tool_args or {},
            result,
            snapshot,
            scope_policy,
            allow_scenes_scripts=self.config.allow_scenes_scripts,
            max_steps=self.config.max_steps_per_rule,
        )
        if reject or not steps:
            pending.veto()
            return False

        pending.tool_names.append(tool_name)
        pending.verified_control_call_ids.add(cid)
        pending.steps.extend(steps)
        if len(pending.steps) > self.config.max_steps_per_rule:
            pending.veto()
            return False
        for c in cautions:
            if c not in pending.cautions:
                pending.cautions.append(c)
        if len(pending.steps) > 1 and "multi_action" not in pending.cautions:
            pending.cautions.append("multi_action")

        if pending.in_flight_calls:
            return True

        if commit_immediately:
            return self._commit_pending_turn(key)

        self._schedule_turn_recheck(key, pending)
        return True

    def observe_tool_call(
        self,
        *,
        conversation_id: str | None,
        turn_id: str | None,
        utterance: str | None,
        language: str | None,
        tool_name: str,
        tool_args: Mapping[str, Any] | None = None,
        result: Mapping[str, Any] | None = None,
        snapshot: Any = None,
        scope_policy: Any = None,
        suite: Any = None,
        commit_immediately: bool = False,
        call_id: str | None = None,
        chat_log: Any = None,
    ) -> bool:
        """Backward-compatible single-call helper for direct unit tests."""
        if suite is not None:
            self._last_suite = suite
        if not self.config.enabled or not conversation_id or not turn_id:
            return False

        cid = str(call_id).strip() if call_id else ""
        if not cid:
            self._auto_call_seq += 1
            cid = f"direct-{self._auto_call_seq}"

        if tool_name in DISQUALIFYING_TOOLS or (tool_name not in CONTROL_TOOLS and tool_name not in ALLOWED_DISCOVERY_TOOLS):
            return self.observe_tool_start(
                conversation_id=conversation_id,
                turn_id=turn_id,
                call_id=cid,
                utterance=utterance,
                language=language,
                tool_name=tool_name,
                chat_log=chat_log,
                suite=suite,
            )

        if result is None and tool_name in CONTROL_TOOLS:
            # Start-only invocation without result must NOT evaluate an absent result.
            return self.observe_tool_start(
                conversation_id=conversation_id,
                turn_id=turn_id,
                call_id=cid,
                utterance=utterance,
                language=language,
                tool_name=tool_name,
                chat_log=chat_log,
                suite=suite,
            )

        started = self.observe_tool_start(
            conversation_id=conversation_id,
            turn_id=turn_id,
            call_id=cid,
            utterance=utterance,
            language=language,
            tool_name=tool_name,
            chat_log=chat_log,
            suite=suite,
        )
        if not started:
            return False
        return self.observe_tool_finish(
            conversation_id=conversation_id,
            turn_id=turn_id,
            call_id=cid,
            tool_name=tool_name,
            tool_args=tool_args,
            result=result,
            snapshot=snapshot,
            scope_policy=scope_policy,
            suite=suite,
            commit_immediately=commit_immediately,
        )

    def _reconcile_chat_log(self, pending: _PendingTurn) -> tuple[str, list[str]]:
        """Inspect HA ChatLog for turn closure and external tool reconciliation.

        Returns (status, reconciled_tool_names) where status is:
        - 'ready': turn closed and reconciled cleanly
        - 'wait': HA turn is still active
        - 'reject': turn ambiguous, incomplete, or ran disqualifying/external tools
        """
        log = pending.chat_log
        if log is None:
            return "ready", list(pending.tool_names)
        if getattr(log, "turn_active", False):
            return "wait", []
        content = getattr(log, "content", None)
        if not isinstance(content, (list, tuple)) or not content:
            return "reject", []

        # Locate the exact user message for pending.turn_id.
        user_indices: list[int] = []
        matching_idx: int | None = None
        for idx, msg in enumerate(content):
            cls_name = type(msg).__name__
            is_user = cls_name == "UserContent" or getattr(msg, "role", None) == "user"
            if is_user:
                user_indices.append(idx)
                created = getattr(msg, "created", None)
                created_iso = created.isoformat() if hasattr(created, "isoformat") else str(created or "")
                if created_iso == pending.turn_id:
                    if matching_idx is not None:
                        return "reject", []  # ambiguous duplicate timestamp
                    matching_idx = idx
        if matching_idx is None:
            return "reject", []

        # Slice messages belonging solely to this user turn (up to the next user turn).
        next_user = next((i for i in user_indices if i > matching_idx), len(content))
        turn_slice = content[matching_idx + 1 : next_user]

        observed_tools: list[str] = list(pending.tool_names)
        chat_control_call_ids: set[str] = set()
        for msg in turn_slice:
            tool_calls = getattr(msg, "tool_calls", None)
            if isinstance(tool_calls, (list, tuple)):
                for tc in tool_calls:
                    tname = getattr(tc, "tool_name", None) or getattr(tc, "name", None)
                    tc_id = getattr(tc, "id", None)
                    if not isinstance(tname, str) or not tname:
                        return "reject", []
                    if tname not in CONTROL_TOOLS and tname not in ALLOWED_DISCOVERY_TOOLS:
                        return "reject", []
                    observed_tools.append(tname)
                    if tname in CONTROL_TOOLS:
                        if not tc_id:
                            return "reject", []
                        chat_control_call_ids.add(str(tc_id))
            t_res_name = getattr(msg, "tool_name", None)
            if isinstance(t_res_name, str) and t_res_name:
                if t_res_name not in CONTROL_TOOLS and t_res_name not in ALLOWED_DISCOVERY_TOOLS:
                    return "reject", []
                observed_tools.append(t_res_name)
                if t_res_name in CONTROL_TOOLS:
                    tc_id = getattr(msg, "tool_call_id", None) or getattr(msg, "id", None)
                    if tc_id:
                        chat_control_call_ids.add(str(tc_id))

        # Every control tool recorded in HA's chat log for this turn must be verified by us.
        if chat_control_call_ids and not chat_control_call_ids <= pending.verified_control_call_ids:
            return "reject", []
        return "ready", observed_tools

    def _commit_pending_turn(self, key: tuple[str, str, str] | tuple[str, str]) -> bool:
        if len(key) == 2:
            key = (self.entry_id, key[0], key[1])
        self.prune_pending_turns()
        pending = self._pending_turns.get(key)
        if pending is None:
            return False
        if pending.in_flight_calls:
            return False

        # Reconcile HA chat log closure if attached.
        status, reconciled_tools = self._reconcile_chat_log(pending)
        if status == "wait":
            # Turn still open in HA; recheck until closure or MAX_PENDING_TURN_AGE_SECONDS expiry.
            if (self._now() - pending.created_at) >= MAX_PENDING_TURN_AGE_SECONDS:
                self._discard_pending_turn(key)
                return False
            self._schedule_turn_recheck(key, pending)
            return False

        self._pending_turns.pop(key, None)
        if pending.handle is not None:
            pending.handle.cancel()
            pending.handle = None
        self._closed_turns[key] = self._now()

        if status != "ready" or pending.disqualified or not pending.steps:
            return False
        ok_tools, _ = check_turn_tools_safety(reconciled_tools)
        if not ok_tools:
            return False

        obs_id = canonical_digest({"lang": pending.language, "norm": pending.normalized}, length=16)
        action_sig = canonical_digest([s.canonical_exact_key() for s in pending.steps], length=16)
        now = self._now()

        existing = self._observations.get(obs_id)
        self._bump_daily("fallbacks", 1)
        if existing is not None:
            self._bump_daily("repeated_fallbacks", 1)

        if existing is None:
            self._observations[obs_id] = ObservationRecord(
                obs_id=obs_id,
                language=pending.language,
                normalized=pending.normalized,
                politeness_seen=pending.politeness,
                sample_utterances=[pending.raw_utterance],
                action_signature=action_sig,
                steps=pending.steps,
                count=1,
                conflict_count=0,
                first_seen=now,
                last_seen=now,
                cautions=pending.cautions,
            )
        elif existing.action_signature == action_sig:
            existing.count += 1
            existing.last_seen = now
            existing.politeness_seen = existing.politeness_seen or pending.politeness
            existing.steps = pending.steps
            existing.cautions = list(dict.fromkeys([*existing.cautions, *pending.cautions]))
            if pending.raw_utterance not in existing.sample_utterances:
                existing.sample_utterances = (existing.sample_utterances + [pending.raw_utterance])[-5:]
        else:
            existing.conflict_count += 1
            existing.last_seen = now

        self._prune_state()
        self._recompute_recommendations(self._last_suite)
        self._notify_listeners()
        return True

    def _discard_pending_turn(self, key: tuple[str, str, str]) -> None:
        pending = self._pending_turns.pop(key, None)
        if pending is not None and pending.handle is not None:
            pending.handle.cancel()
            pending.handle = None
        self._closed_turns[key] = self._now()

    async def _async_recheck_pending_turn(self, key: tuple[str, str, str]) -> None:
        if self._commit_pending_turn(key):
            try:
                await self.async_save()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Failed saving learned observation", exc_info=True)

    async def _async_commit_pending_turn(self, key: tuple[str, str, str]) -> None:
        await self._async_recheck_pending_turn(key)

    # --- Runtime lookup & hit tracking ---

    def get_active_rule(self, rule_id: str) -> ApprovedRule | None:
        rule = self._rules.get(rule_id)
        if rule is None or not rule.enabled:
            return None
        return rule

    def record_rule_hit(self, rule_id: str) -> None:
        rule = self._rules.get(rule_id)
        if rule is None:
            return
        rule.hit_count += 1
        rule.last_hit_at = self._now()
        self._bump_daily("shortcut_hits", 1)
        self._notify_listeners()
        self._schedule_hit_flush()

    def mark_rule_stale(self, rule_id: str, reason: str) -> None:
        rule = self._rules.get(rule_id)
        if rule is None or rule.stale_reason == reason:
            return
        rule.stale_reason = reason
        self._notify_listeners()
        self._schedule_hit_flush()

    def clear_rule_stale(self, rule_id: str) -> None:
        rule = self._rules.get(rule_id)
        if rule is None or not rule.stale_reason:
            return
        rule.stale_reason = None
        self._notify_listeners()
        self._schedule_hit_flush()

    def _schedule_hit_flush(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._hit_flush_handle is not None:
            return
        self._hit_flush_handle = loop.call_later(
            HIT_FLUSH_DELAY_SECONDS,
            lambda: asyncio.create_task(self._flush_hits()),
        )

    async def _flush_hits(self) -> None:
        self._hit_flush_handle = None
        try:
            await self.async_save()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Failed flushing learned sentence hit counts", exc_info=True)

    # --- YAML sync & pipeline inspection ---

    def _check_prefer_local_intents(self) -> bool | None:
        if self.hass is None:
            return None
        try:
            from homeassistant.components.assist_pipeline import async_get_pipelines

            pipelines = list(async_get_pipelines(self.hass))
            if not pipelines:
                return None
            return all(bool(getattr(p, "prefer_local_intents", False)) for p in pipelines)
        except Exception:  # noqa: BLE001
            return None

    async def async_sync_yaml(
        self,
        *,
        languages: set[str] | None = None,
        reload_conversation: bool = True,
    ) -> dict[str, Any]:
        if not self._config_dir:
            self._last_sync_error = None
            return {"synced": True, "paths": {}}

        langs = set(languages or ())
        langs.update(r.language for r in self._rules.values())
        langs.update(self._yaml_paths.keys())

        errors: list[str] = []
        changed_langs: list[str] = []
        for lang in sorted(langs):
            lang_rules = [r for r in self._rules.values() if r.language == lang and r.enabled]
            ok, err = validate_with_hassil(
                lang,
                lang_rules,
                temp_min=self.config.temp_min,
                temp_max=self.config.temp_max,
            )
            if not ok:
                errors.append(f"{lang}:{err}")
                continue
            content = render_yaml(
                lang,
                lang_rules,
                header=True,
                temp_min=self.config.temp_min,
                temp_max=self.config.temp_max,
            )
            try:
                path_str, changed = await self._run_executor(write_managed_yaml_sync, self._config_dir, lang, content)
                if content:
                    self._yaml_paths[lang] = path_str
                else:
                    self._yaml_paths.pop(lang, None)
                if changed:
                    changed_langs.append(lang)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{lang}:write_failed:{exc}")

        if reload_conversation:
            for lang in changed_langs:
                try:
                    await self._reload_conversation(lang)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{lang}:reload_failed:{exc}")

        self._last_sync_error = "; ".join(errors) if errors else None
        self._notify_listeners()
        return {"synced": not errors, "paths": dict(self._yaml_paths), "error": self._last_sync_error}

    # --- Local-only Deferred LLM Advisor ---

    def advisor_due(self) -> bool:
        if not self.config.advisor_enabled or self.config.advisor_hour < 0 or self._advisor_job_id:
            return False
        now_dt = datetime.fromtimestamp(self._now(), self._local_tz())
        if now_dt.hour != self.config.advisor_hour:
            return False
        if self._advisor_last_run and self._advisor_last_run.get("ts"):
            last_dt = datetime.fromtimestamp(float(self._advisor_last_run["ts"]), self._local_tz())
            if last_dt.date() == now_dt.date():
                return False
        return bool(self._observations)

    async def async_run_advisor(self, api: Any, *, suite: Any = None) -> dict[str, Any]:
        """Submit a strictly local-only deferred Advisor job to the gateway."""
        if suite is not None:
            self._last_suite = suite
        if api is None:
            raise ValueError("Gateway API unavailable.")
        if self._advisor_job_id:
            # Check if an earlier job already finished.
            return await self.async_collect_advisor_job(api, suite=suite)

        self._recompute_recommendations(suite)
        snap = self._last_suite.index.snapshot if self._last_suite is not None else None
        policy = self._last_suite.policy if self._last_suite is not None else None
        if policy is None:
            raise ValueError("Dynamic Home Control must be enabled to run the local Advisor.")
        reader = self._last_suite.state_reader
        payload = build_advisor_payload(
            list(self._observations.values()),
            self._cached_recommendations,
            list(self._rules.values()),
            self._never_again,
            snap,
            policy,
            self.config,
            now=self._now(),
            is_exposed=lambda r: reader.is_exposed("conversation", r.entity_id),
        )
        if not payload["observations"]:
            self._advisor_last_run = {
                "ts": self._now(),
                "status": "nothing_to_analyze",
                "accepted_aliases": 0,
                "accepted_variants": 0,
                "accepted_tips": 0,
                "rejected": 0,
            }
            await self.async_save()
            return self.snapshot(suite)

        prompt = json.dumps(payload, ensure_ascii=False)
        job = await api.deferred_submit(
            prompt,
            system=ADVISOR_SYSTEM_PROMPT,
            wait_seconds=self.config.advisor_wait_seconds,
            delay_seconds=0,
            policy="eventually",
            allow_cloud=False,
            wake_at_deadline=self.config.advisor_wake_at_deadline,
        )
        self._advisor_job_id = str(job["id"])
        self._advisor_last_run = {
            "ts": self._now(),
            "status": "queued",
            "job_id": self._advisor_job_id,
            "phrases": len(payload["observations"]),
        }
        await self.async_save()
        self._notify_listeners()
        return self.snapshot(suite)

    async def async_collect_advisor_job(
        self,
        api: Any,
        *,
        job_id: str | None = None,
        suite: Any = None,
    ) -> dict[str, Any]:
        """Collect and deterministically validate the result of a finished local Advisor job."""
        if suite is not None:
            self._last_suite = suite
        target_id = job_id or self._advisor_job_id
        if not target_id or target_id != self._advisor_job_id or api is None:
            return self.snapshot(suite)

        res = await api.deferred_result(target_id)
        job = res.get("job") or {}
        state = str(job.get("state") or "")
        if state in ("waiting", "running", "queued"):
            return self.snapshot(suite)

        raw_text = res.get("result")
        self._advisor_job_id = None
        try:
            await api.deferred_mutate(target_id, "delete")
        except Exception:  # noqa: BLE001
            pass

        if state != "completed" or not isinstance(raw_text, str):
            self._advisor_last_run = {
                "ts": self._now(),
                "status": "error",
                "error": str(job.get("error") or state or "advisor_failed"),
            }
            await self.async_save()
            self._notify_listeners()
            return self.snapshot(suite)

        return await self.async_ingest_advisor_text(raw_text, suite=suite)

    async def async_ingest_advisor_text(self, raw_text: str, *, suite: Any = None) -> dict[str, Any]:
        """Deterministically parse and validate an Advisor JSON response (also used by tests)."""
        if suite is not None:
            self._last_suite = suite
        self._recompute_recommendations(suite)
        snap = self._last_suite.index.snapshot if self._last_suite is not None else None
        policy = self._last_suite.policy if self._last_suite is not None else None
        reader = self._last_suite.state_reader if self._last_suite is not None else None
        if policy is None:
            raise ValueError("Dynamic Home Control is unavailable.")

        try:
            parsed = parse_advisor_json(raw_text)
        except Exception as exc:  # noqa: BLE001
            self._advisor_last_run = {"ts": self._now(), "status": "error", "error": f"parse_error:{exc}"}
            await self.async_save()
            self._notify_listeners()
            return self.snapshot(suite)

        dismissed_active = self._active_dismissed_ids()
        applied_keys = {(a.entity_id, a.alias.casefold()) for a in self._applied_aliases.values()}
        aliases, variants, tips, rejected = validate_advisor_output(
            parsed,
            list(self._observations.values()),
            self._cached_recommendations,
            snap,
            policy,
            self.config,
            dismissed_active_ids=dismissed_active,
            never_again_ids=set(self._never_again.keys()),
            applied_alias_keys=applied_keys,
            now=self._now(),
            is_exposed=(lambda r: reader.is_exposed("conversation", r.entity_id)) if reader else None,
        )

        for a in aliases:
            self._advisor_aliases[a.id] = a
        for rid, extra in variants.items():
            merged = list(dict.fromkeys([*self._advisor_variants.get(rid, []), *extra]))[:3]
            self._advisor_variants[rid] = merged
        self._advisor_tips = {t.id: t for t in tips}

        self._advisor_last_run = {
            "ts": self._now(),
            "status": "ok",
            "accepted_aliases": len(aliases),
            "accepted_variants": sum(len(v) for v in variants.values()),
            "accepted_tips": len(tips),
            "rejected": len(rejected),
            "rejected_reasons": rejected[:10],
        }
        self._recompute_recommendations(suite)
        await self.async_save()
        self._notify_listeners()
        return self.snapshot(suite)

    # --- Admin-gated management operations ---

    def _refresh_rule_staleness(self, suite: Any = None) -> None:
        if suite is None or suite.index.snapshot is None:
            return
        snap = suite.index.snapshot
        for rule in self._rules.values():
            reason = None
            for step in rule.steps:
                ok, err = validate_step_live(
                    step,
                    snap,
                    suite.policy,
                    is_visible=lambda _r: True,
                    can_control=lambda _r: True,
                    allow_scenes_scripts=self.config.allow_scenes_scripts,
                )
                if not ok:
                    reason = err
                    break
            rule.stale_reason = reason

    def snapshot(self, suite: Any = None) -> dict[str, Any]:
        """Full admin-only snapshot for dashboard card and list_learned_sentences service."""
        self._recompute_recommendations(suite)
        self._refresh_rule_staleness(suite)
        active_list = sorted(self._rules.values(), key=lambda r: (-r.hit_count, -r.approved_at, r.rule_id))
        dismissed_active = self._active_dismissed_ids()
        dismissed_list = sorted(
            (v for k, v in self._dismissed.items() if k in dismissed_active),
            key=lambda d: -float(d.get("dismissed_at", 0.0)),
        )
        never_again_list = sorted(
            self._never_again.values(),
            key=lambda d: -float(d.get("blocked_at", 0.0)),
        )
        applied_aliases = sorted(self._applied_aliases.values(), key=lambda a: -a.applied_at)
        tips_list = [
            t.to_dict()
            for t in sorted(self._advisor_tips.values(), key=lambda x: -x.created_at)
            if t.id not in dismissed_active and t.id not in self._never_again
        ]
        today = self._today_key()
        today_m = self._daily_metrics.get(today, {"fallbacks": 0, "repeated_fallbacks": 0, "shortcut_hits": 0})
        recent_days = [
            {"date": day, **self._daily_metrics[day]}
            for day in sorted(self._daily_metrics.keys())[-14:]
        ]

        return {
            "pending": [r.to_dict() for r in self._cached_recommendations],
            "pending_aliases": [a.to_dict() for a in self._cached_aliases],
            "active": [r.to_dict() for r in active_list],
            "applied_aliases": [a.to_dict() for a in applied_aliases],
            "tips": tips_list,
            "dismissed": dismissed_list,
            "never_again": never_again_list,
            "daily_metrics": recent_days,
            "advisor": {
                "enabled": self.config.advisor_enabled,
                "hour": self.config.advisor_hour,
                "pending_job_id": self._advisor_job_id,
                "last_run": self._advisor_last_run,
            },
            "status": {
                "enabled": self.config.enabled,
                "min_observations": self.config.min_observations,
                "allow_scenes_scripts": self.config.allow_scenes_scripts,
                "allow_parameterized": self.config.allow_parameterized,
                "allow_aliases": self.config.allow_aliases,
                "dismiss_snooze_days": self.config.dismiss_snooze_days,
                "pending_count": len(self._cached_recommendations) + len(self._cached_aliases),
                "pending_sentences": len(self._cached_recommendations),
                "pending_aliases": len(self._cached_aliases),
                "active_count": sum(1 for r in self._rules.values() if r.enabled),
                "applied_aliases_count": len(self._applied_aliases),
                "paused_count": sum(1 for r in self._rules.values() if not r.enabled),
                "stale_count": sum(1 for r in self._rules.values() if r.stale_reason),
                "total_hits": sum(r.hit_count for r in self._rules.values()),
                "today_fallbacks": today_m.get("fallbacks", 0),
                "today_repeated_fallbacks": today_m.get("repeated_fallbacks", 0),
                "today_shortcut_hits": today_m.get("shortcut_hits", 0),
                "observation_count": len(self._observations),
                "languages": sorted({r.language for r in self._rules.values() if r.enabled}),
                "prefer_local_intents_ok": self._check_prefer_local_intents(),
                "yaml_paths": dict(self._yaml_paths),
                "sync_error": self._last_sync_error,
            },
        }

    def sensor_value(self) -> int:
        return len(self._cached_recommendations) + len(self._cached_aliases)

    def sensor_attributes(self) -> dict[str, Any]:
        """Content-free aggregate counts only — never utterances or entity names."""
        today = self._daily_metrics.get(self._today_key(), {})
        return {
            "enabled": self.config.enabled,
            "pending_sentences": len(self._cached_recommendations),
            "pending_aliases": len(self._cached_aliases),
            "active_rules": sum(1 for r in self._rules.values() if r.enabled),
            "applied_aliases": len(self._applied_aliases),
            "paused_rules": sum(1 for r in self._rules.values() if not r.enabled),
            "stale_rules": sum(1 for r in self._rules.values() if r.stale_reason),
            "total_hits": sum(r.hit_count for r in self._rules.values()),
            "today_fallbacks": today.get("fallbacks", 0),
            "today_repeated_fallbacks": today.get("repeated_fallbacks", 0),
            "today_shortcut_hits": today.get("shortcut_hits", 0),
            "advisor_enabled": self.config.advisor_enabled,
            "advisor_running": bool(self._advisor_job_id),
            "languages": sorted({r.language for r in self._rules.values() if r.enabled}),
            "prefer_local_intents_ok": self._check_prefer_local_intents(),
            "sync_error": self._last_sync_error,
        }

    def diagnostics_snapshot(self) -> dict[str, Any]:
        """Content-free diagnostics metadata."""
        return {
            "enabled": self.config.enabled,
            "min_observations": self.config.min_observations,
            "allow_scenes_scripts": self.config.allow_scenes_scripts,
            "allow_parameterized": self.config.allow_parameterized,
            "allow_aliases": self.config.allow_aliases,
            "advisor_enabled": self.config.advisor_enabled,
            "advisor_running": bool(self._advisor_job_id),
            "observation_count": len(self._observations),
            "pending_sentences": len(self._cached_recommendations),
            "pending_aliases": len(self._cached_aliases),
            "active_rules": sum(1 for r in self._rules.values() if r.enabled),
            "applied_aliases": len(self._applied_aliases),
            "paused_rules": sum(1 for r in self._rules.values() if not r.enabled),
            "stale_rules": sum(1 for r in self._rules.values() if r.stale_reason),
            "dismissed_count": len(self._dismissed),
            "never_again_count": len(self._never_again),
            "tips_count": len(self._advisor_tips),
            "total_hits": sum(r.hit_count for r in self._rules.values()),
            "languages": sorted({r.language for r in self._rules.values() if r.enabled}),
            "prefer_local_intents_ok": self._check_prefer_local_intents(),
            "sync_error": self._last_sync_error,
        }

    async def async_approve(
        self,
        recommendation_id: str,
        *,
        custom_sentences: list[str] | None = None,
        suite: Any = None,
    ) -> dict[str, Any]:
        self._recompute_recommendations(suite)
        rec = next((r for r in self._cached_recommendations if r.id == recommendation_id), None)
        if rec is None:
            raise ValueError("Recommendation not found or no longer eligible.")
        if len(self._rules) >= self.config.max_approved_rules:
            raise ValueError(f"Maximum of {self.config.max_approved_rules} approved learned sentences reached.")

        sentences = [s.strip() for s in (custom_sentences or rec.sentences) if isinstance(s, str) and s.strip()]
        if not sentences:
            raise ValueError("At least one sentence pattern is required.")

        existing_lang_rules = [r for r in self._rules.values() if r.language == rec.language and r.enabled]
        for sample in rec.sample_utterances:
            probe = test_utterance_match(
                rec.language,
                existing_lang_rules,
                sample,
                temp_min=self.config.temp_min,
                temp_max=self.config.temp_max,
            )
            if probe.get("matched"):
                raise ValueError(f"Phrase collides with existing active shortcut ({probe.get('rule_id')}).")

        rule_id = "lr_" + canonical_digest({"source": rec.id, "t": self._now()}, length=10)
        new_rule = ApprovedRule(
            rule_id=rule_id,
            source_id=rec.id,
            kind=rec.kind,
            language=rec.language,
            sentences=sentences,
            display_pattern=rec.display_pattern,
            slots=[dict(s) for s in rec.slots],
            steps=[LearnedActionStep.from_dict(s.to_dict()) for s in rec.steps],
            cautions=list(rec.cautions),
            enabled=True,
            approved_at=self._now(),
        )

        combined = [*existing_lang_rules, new_rule]
        ok, err = validate_with_hassil(
            rec.language,
            combined,
            sample_checks=[(u, rule_id) for u in rec.sample_utterances[:3]],
            temp_min=self.config.temp_min,
            temp_max=self.config.temp_max,
        )
        if not ok:
            raise ValueError(f"Sentence validation failed: {err}")

        self._rules[rule_id] = new_rule
        self._dismissed.pop(rec.id, None)
        self._advisor_variants.pop(rec.id, None)
        self._recompute_recommendations(suite)
        await self.async_save()
        sync_res = await self.async_sync_yaml(languages={rec.language}, reload_conversation=True)
        result = self.snapshot(suite)
        result["approved_rule_id"] = rule_id
        result["sync"] = sync_res
        return result

    async def async_approve_alias(
        self,
        alias_id: str,
        *,
        suite: Any = None,
        apply_fn: Callable[[Any, str, str], Any] | None = None,
    ) -> dict[str, Any]:
        """Re-validate and apply a recommended native HA entity alias with one click (supports Undo)."""
        self._recompute_recommendations(suite)
        cand = next((a for a in self._cached_aliases if a.id == alias_id), None)
        if cand is None:
            raise ValueError("Alias recommendation not found or no longer eligible.")

        active_suite = suite or self._last_suite
        if active_suite is not None and active_suite.index.snapshot is not None:
            reader = active_suite.state_reader
            cleaned, err = check_alias_candidate(
                cand.alias,
                cand.entity_id,
                active_suite.index.snapshot,
                active_suite.policy,
                max_alias_length=self.config.max_alias_length,
                is_exposed=lambda r: reader.is_exposed("conversation", r.entity_id),
            )
            if err or not cleaned:
                raise ValueError(f"Alias is no longer valid: {err}")
        else:
            cleaned = cand.alias

        applier = apply_fn or apply_ha_entity_alias
        prior_aliases = await applier(self.hass, cand.entity_id, cleaned)
        applied = AppliedAlias(
            id=cand.id,
            entity_id=cand.entity_id,
            entity_name=cand.entity_name,
            alias=cleaned,
            applied_at=self._now(),
            source=cand.source,
            prior_aliases=list(prior_aliases or ()),
        )
        self._applied_aliases[applied.id] = applied
        self._advisor_aliases.pop(cand.id, None)
        self._dismissed.pop(cand.id, None)
        if active_suite is not None and hasattr(active_suite.index, "schedule_rebuild"):
            active_suite.index.schedule_rebuild()
        self._recompute_recommendations(suite)
        await self.async_save()
        self._notify_listeners()
        result = self.snapshot(suite)
        result["applied_alias_id"] = applied.id
        return result

    async def async_undo_alias(
        self,
        alias_id: str,
        *,
        suite: Any = None,
        remove_fn: Callable[[Any, str, str], Any] | None = None,
    ) -> dict[str, Any]:
        """Undo a previously applied native HA entity alias."""
        applied = self._applied_aliases.pop(alias_id, None)
        if applied is None:
            raise ValueError("Applied alias record not found.")
        remover = remove_fn or remove_ha_entity_alias
        await remover(self.hass, applied.entity_id, applied.alias)
        active_suite = suite or self._last_suite
        if active_suite is not None and hasattr(active_suite.index, "schedule_rebuild"):
            active_suite.index.schedule_rebuild()
        self._recompute_recommendations(suite)
        await self.async_save()
        self._notify_listeners()
        return self.snapshot(suite)

    async def async_dismiss(self, item_id: str, *, permanent: bool = False, suite: Any = None) -> dict[str, Any]:
        """Snooze (permanent=False) or permanently block (permanent=True) a recommendation, alias, or tip."""
        self._recompute_recommendations(suite)
        meta: dict[str, Any] | None = None
        if rec := next((r for r in self._cached_recommendations if r.id == item_id), None):
            meta = {"id": rec.id, "kind": rec.kind, "language": rec.language, "display_pattern": rec.display_pattern}
        elif ali := next((a for a in self._cached_aliases if a.id == item_id), None):
            meta = {"id": ali.id, "kind": "alias", "language": ali.language, "display_pattern": f"{ali.alias} → {ali.entity_name}"}
        elif tip := self._advisor_tips.get(item_id):
            meta = {"id": tip.id, "kind": "tip", "language": "", "display_pattern": tip.title}
        if meta is None:
            raise ValueError("Recommendation not found.")

        now = self._now()
        if permanent:
            meta["blocked_at"] = now
            self._never_again[item_id] = meta
            self._dismissed.pop(item_id, None)
        else:
            meta["dismissed_at"] = now
            meta["snooze_until"] = now + self.config.dismiss_snooze_days * 86400
            self._dismissed[item_id] = meta
        self._recompute_recommendations(suite)
        await self.async_save()
        self._notify_listeners()
        return self.snapshot(suite)

    async def async_restore(self, item_id: str, *, suite: Any = None) -> dict[str, Any]:
        removed = (self._dismissed.pop(item_id, None) is not None) or (self._never_again.pop(item_id, None) is not None)
        if not removed:
            raise ValueError("Dismissed or blocked item not found.")
        self._recompute_recommendations(suite)
        await self.async_save()
        self._notify_listeners()
        return self.snapshot(suite)

    async def async_set_rule_enabled(self, rule_id: str, enabled: bool, *, suite: Any = None) -> dict[str, Any]:
        rule = self._rules.get(rule_id)
        if rule is None:
            raise ValueError("Rule not found.")
        rule.enabled = bool(enabled)
        await self.async_save()
        await self.async_sync_yaml(languages={rule.language}, reload_conversation=True)
        return self.snapshot(suite)

    async def async_delete_rule(self, rule_id: str, *, suite: Any = None) -> dict[str, Any]:
        rule = self._rules.pop(rule_id, None)
        if rule is None:
            raise ValueError("Rule not found.")
        self._recompute_recommendations(suite)
        await self.async_save()
        await self.async_sync_yaml(languages={rule.language}, reload_conversation=True)
        return self.snapshot(suite)

    async def async_clear_observations(self, *, suite: Any = None) -> dict[str, Any]:
        self._observations.clear()
        self._dismissed.clear()
        self._advisor_aliases.clear()
        self._advisor_variants.clear()
        self._advisor_tips.clear()
        self._recompute_recommendations(suite)
        await self.async_save()
        self._notify_listeners()
        return self.snapshot(suite)

    def dry_run_test(self, utterance: str, language: str = "en", *, suite: Any = None) -> dict[str, Any]:
        lang = normalize_language(language)
        match = test_utterance_match(
            lang,
            list(self._rules.values()),
            utterance,
            temp_min=self.config.temp_min,
            temp_max=self.config.temp_max,
        )
        if match.get("matched"):
            rule = self._rules.get(match["rule_id"])
            if rule is not None:
                match["steps"] = [s.to_dict() for s in rule.steps]
                match["cautions"] = list(rule.cautions)
                match["stale_reason"] = rule.stale_reason
        return match

    def preview_managed_yaml(self, language: str = "en") -> dict[str, Any]:
        lang = normalize_language(language)
        lang_rules = [r for r in self._rules.values() if r.language == lang and r.enabled]
        path = str(custom_sentence_path(self._config_dir, lang)) if self._config_dir else ""
        return {
            "language": lang,
            "path": path,
            "yaml": render_yaml(
                lang,
                lang_rules,
                header=True,
                temp_min=self.config.temp_min,
                temp_max=self.config.temp_max,
            ),
        }
