"""Run delayed and auto-off actions for non-light entities on the HA event loop."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
import logging
from typing import Any

from .actions import ActionExecutor, ActionInvocationOutcome

_LOGGER = logging.getLogger(__name__)

# Natural follow-up action when off_after_seconds elapses on non-light domains.
AUTO_OFF_ACTIONS: dict[tuple[str, str], str] = {
    ("switch", "turn_on"): "turn_off",
    ("input_boolean", "turn_on"): "turn_off",
    ("fan", "turn_on"): "turn_off",
    ("fan", "set_percentage"): "turn_off",
    ("climate", "turn_on"): "turn_off",
    ("climate", "set_hvac_mode"): "turn_off",
    ("climate", "set_temperature"): "turn_off",
    ("media_player", "turn_on"): "turn_off",
    ("media_player", "media_play"): "media_pause",
    ("remote", "turn_on"): "turn_off",
    ("vacuum", "start"): "stop",
    ("cover", "open_cover"): "close_cover",
}


@dataclass(eq=False, slots=True)
class _ScheduledJob:
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)

    async def wait(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self.cancelled.wait(), max(0.0, seconds))
        except TimeoutError:
            return not self.cancelled.is_set()
        return False


class ScheduledActions:
    """Manage delayed and auto-off actions for non-light entities with live re-authorization."""

    def __init__(
        self,
        executor: ActionExecutor,
        create_task: Callable[[Coroutine, str], asyncio.Task],
    ) -> None:
        self._executor = executor
        self._create_task = create_task
        self._jobs: dict[str, set[_ScheduledJob]] = {}
        self._closed = False

    def close(self) -> None:
        self._closed = True
        for entity_id in list(self._jobs):
            self._cancel(entity_id)
        self._jobs.clear()

    def _cancel(self, entity_id: str, *, except_job: _ScheduledJob | None = None) -> bool:
        cancelled = False
        for job in self._jobs.get(entity_id, ()):
            if job is except_job or job.cancelled.is_set():
                continue
            job.cancelled.set()
            cancelled = True
        return cancelled

    def _register(self, entity_id: str, job: _ScheduledJob) -> None:
        self._jobs.setdefault(entity_id, set()).add(job)

    def _finish(self, entity_id: str, job: _ScheduledJob) -> None:
        jobs = self._jobs.get(entity_id)
        if jobs is not None:
            jobs.discard(job)
            if not jobs:
                self._jobs.pop(entity_id, None)

    async def execute(
        self,
        entity_id: str,
        domain: str,
        action: str,
        params: dict[str, Any],
        *,
        user_id: str | None,
        authorize: Callable[[], Awaitable[bool]],
    ) -> ActionInvocationOutcome:
        if self._closed:
            return ActionInvocationOutcome(False, False, error="scheduled_controls_unavailable")

        delay = float(params.get("delay_seconds", 0) or 0)
        hold = float(params.get("off_after_seconds", 0) or 0)
        service_params = {
            k: v for k, v in params.items() if k not in ("delay_seconds", "off_after_seconds")
        }

        if action == "cancel_scheduled":
            if not await authorize():
                return ActionInvocationOutcome(False, False, error="not_found_or_unauthorized")
            had_jobs = self._cancel(entity_id)
            return ActionInvocationOutcome(
                True,
                True,
                status="cancelled" if had_jobs else "no_active_schedule",
            )

        if delay <= 0 and hold <= 0:
            # New immediate command supersedes pending scheduled jobs on the same entity.
            self._cancel(entity_id)
            return await self._executor.execute(entity_id, domain, action, service_params, user_id=user_id)

        if not await authorize():
            return ActionInvocationOutcome(False, False, error="not_found_or_unauthorized")

        follow_up = AUTO_OFF_ACTIONS.get((domain, action)) if hold > 0 else None
        if hold > 0 and follow_up is None:
            return ActionInvocationOutcome(False, False, error="off_after_unsupported_for_action")

        if delay <= 0 and hold > 0:
            # Execute the initial action immediately, then schedule the follow-up auto-off.
            self._cancel(entity_id)
            outcome = await self._executor.execute(entity_id, domain, action, service_params, user_id=user_id)
            if not outcome.service_accepted:
                return outcome
            job = _ScheduledJob()
            self._register(entity_id, job)
            self._create_task(
                self._run_auto_off(job, entity_id, domain, follow_up, hold, user_id, authorize),
                f"gateway_scheduled_off_{entity_id}",
            )
            return ActionInvocationOutcome(
                True,
                outcome.state_verified,
                resulting_state=outcome.resulting_state,
                status="scheduled_off",
            )

        # Delayed execution (with optional auto-off afterwards).
        job = _ScheduledJob()
        self._register(entity_id, job)
        self._create_task(
            self._run_delayed(job, entity_id, domain, action, service_params, delay, follow_up, hold, user_id, authorize),
            f"gateway_scheduled_{entity_id}",
        )
        return ActionInvocationOutcome(True, False, status="scheduled")

    async def _run_delayed(
        self,
        job: _ScheduledJob,
        entity_id: str,
        domain: str,
        action: str,
        service_params: dict[str, Any],
        delay: float,
        follow_up: str | None,
        hold: float,
        user_id: str | None,
        authorize: Callable[[], Awaitable[bool]],
    ) -> None:
        try:
            if not await job.wait(delay):
                return
            if self._closed:
                return
            if not await authorize():
                _LOGGER.warning("Scheduled %s.%s for %s skipped because live authorization failed", domain, action, entity_id)
                return
            self._cancel(entity_id, except_job=job)
            outcome = await self._executor.execute(entity_id, domain, action, service_params, user_id=user_id)
            if not outcome.service_accepted or not follow_up or hold <= 0:
                return
            if not await job.wait(hold):
                return
            if self._closed:
                return
            if not await authorize():
                _LOGGER.warning("Scheduled auto-off %s.%s for %s skipped because live authorization failed", domain, follow_up, entity_id)
                return
            await self._executor.execute(entity_id, domain, follow_up, {}, user_id=user_id)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Scheduled %s.%s for %s failed: %s", domain, action, entity_id, type(err).__name__)
        finally:
            self._finish(entity_id, job)

    async def _run_auto_off(
        self,
        job: _ScheduledJob,
        entity_id: str,
        domain: str,
        follow_up: str | None,
        hold: float,
        user_id: str | None,
        authorize: Callable[[], Awaitable[bool]],
    ) -> None:
        try:
            if not follow_up or not await job.wait(hold):
                return
            if self._closed:
                return
            if not await authorize():
                _LOGGER.warning("Scheduled auto-off %s.%s for %s skipped because live authorization failed", domain, follow_up, entity_id)
                return
            await self._executor.execute(entity_id, domain, follow_up, {}, user_id=user_id)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Scheduled auto-off %s.%s for %s failed: %s", domain, follow_up, entity_id, type(err).__name__)
        finally:
            self._finish(entity_id, job)
