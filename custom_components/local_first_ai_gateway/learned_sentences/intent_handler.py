"""IntentHandler executing approved learned sentences through Dynamic Home Control with live safety checks."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..dynamic_entities.actions import (
    LIGHT_TIMING,
    MAX_SCHEDULE_SECONDS,
    NON_IDEMPOTENT_ACTIONS,
    SIDE_EFFECT_DOMAINS,
    validate_action_params,
)
from ..dynamic_entities.scope import CallerInfo
from .models import ApprovedRule, LearnedActionStep
from .safety import normalize_language, validate_step_live
from .yaml_writer import INTENT_TYPE

if TYPE_CHECKING:
    from ..dynamic_entities.tools import DynamicToolSuite
    from .manager import LearnedSentencesManager

try:
    from homeassistant.helpers import intent as ha_intent
except ImportError:  # pragma: no cover - pure Python unit-test mode
    ha_intent = None  # type: ignore[assignment]


def resolve_step_params(
    step: LearnedActionStep,
    slots: dict[str, Any],
    *,
    temp_min: int = 10,
    temp_max: int = 32,
) -> tuple[dict[str, Any] | None, str | None]:
    """Merge fixed step parameters with typed dynamic hassil slots and validate bounds."""
    params = dict(step.params)
    for param_key, binding in step.slot_bindings.items():
        kind = binding.get("kind")
        if kind == "percentage":
            raw = slots.get(binding["slot"])
            if raw is None:
                return None, f"missing_slot:{binding['slot']}"
            try:
                val = int(round(float(raw)))
            except (TypeError, ValueError):
                return None, f"invalid_slot:{binding['slot']}"
            if not (0 <= val <= 100):
                return None, f"out_of_range:{binding['slot']}"
            params[param_key] = val
        elif kind == "volume_pct":
            raw = slots.get(binding["slot"])
            if raw is None:
                return None, f"missing_slot:{binding['slot']}"
            try:
                pct = float(raw)
            except (TypeError, ValueError):
                return None, f"invalid_slot:{binding['slot']}"
            if not (0.0 <= pct <= 100.0):
                return None, f"out_of_range:{binding['slot']}"
            params[param_key] = round(pct / 100.0, 4)
        elif kind == "temperature":
            raw = slots.get(binding["slot"])
            if raw is None:
                return None, f"missing_slot:{binding['slot']}"
            try:
                val = float(raw)
            except (TypeError, ValueError):
                return None, f"invalid_slot:{binding['slot']}"
            if not (float(temp_min) <= val <= float(temp_max)):
                return None, f"out_of_range:{binding['slot']}"
            params[param_key] = val
        elif kind == "color_name":
            raw = slots.get(binding["slot"])
            if not isinstance(raw, str) or not raw.strip():
                return None, f"missing_slot:{binding['slot']}"
            params[param_key] = raw.strip()
        elif kind == "duration":
            amt_raw = slots.get(binding["amount_slot"])
            unit_raw = slots.get(binding["unit_slot"])
            if amt_raw is None or unit_raw is None:
                return None, f"missing_slot:{param_key}"
            try:
                seconds = float(amt_raw) * float(unit_raw)
            except (TypeError, ValueError):
                return None, f"invalid_slot:{param_key}"
            if seconds <= 0 or seconds > MAX_SCHEDULE_SECONDS:
                return None, f"out_of_range:{param_key}"
            params[param_key] = int(round(seconds)) if seconds.is_integer() else seconds
        else:
            return None, f"unsupported_slot_kind:{kind}"

    clean, err = validate_action_params(step.domain, step.action, params)
    if err:
        return None, err
    return clean, None


def _localized_speech(language: str, key: str) -> str:
    lang = normalize_language(language)
    if lang == "de":
        return {
            "done": "Erledigt.",
            "scheduled": "Geplant.",
            "running": "Wird ausgeführt.",
            "unverified": "Befehl gesendet, aber der Zustand konnte nicht bestätigt werden.",
            "unavailable": "Dieser Kurzbefehl ist nicht mehr aktiv.",
            "blocked": "Dieser Kurzbefehl ist nicht mehr zulässig.",
            "invalid_params": "Die angegebenen Werte liegen außerhalb des gültigen Bereichs.",
            "failed": "Ich konnte den Kurzbefehl nicht ausführen.",
        }.get(key, "Erledigt.")
    return {
        "done": "Done.",
        "scheduled": "Scheduled.",
        "running": "Running.",
        "unverified": "I sent the command but couldn't confirm every device changed.",
        "unavailable": "That shortcut is no longer active.",
        "blocked": "That shortcut is no longer permitted.",
        "invalid_params": "Those values are out of range for that device.",
        "failed": "I couldn't complete that shortcut.",
    }.get(key, "Done.")


_BaseIntentHandler = ha_intent.IntentHandler if ha_intent is not None else object


class GatewayLearnedActionIntent(_BaseIntentHandler):  # type: ignore[misc]
    """Dispatch an approved learned Assist sentence through Dynamic Home Control."""

    intent_type = INTENT_TYPE
    platforms = {"conversation"}

    def __init__(self, suite: "DynamicToolSuite", manager: "LearnedSentencesManager") -> None:
        self._suite = suite
        self._manager = manager

    async def async_handle(self, intent_obj: Any) -> Any:
        response = intent_obj.create_response()
        lang = normalize_language(getattr(intent_obj, "language", None) or "en")
        error_code = ha_intent.IntentResponseErrorCode.FAILED_TO_HANDLE if ha_intent is not None else "failed_to_handle"

        if getattr(intent_obj, "platform", None) != "conversation" or getattr(intent_obj, "assistant", None) != "conversation":
            response.async_set_error(error_code, _localized_speech(lang, "unavailable"))
            return response

        raw_slots = getattr(intent_obj, "slots", None) or {}
        slots = {
            key: (data["value"] if isinstance(data, dict) and "value" in data else data)
            for key, data in raw_slots.items()
        }
        rule_id = str(slots.get("rule_id") or "").strip()
        rule: ApprovedRule | None = self._manager.get_active_rule(rule_id)
        if rule is None:
            response.async_set_error(error_code, _localized_speech(lang, "unavailable"))
            return response

        suite = self._suite
        ctx = getattr(intent_obj, "context", None)
        ctx_id = getattr(ctx, "id", None)
        intent_id = getattr(intent_obj, "id", None)
        turn_key = str(ctx_id).strip() if ctx_id else (str(intent_id).strip() if intent_id else "")
        conv_id = getattr(intent_obj, "conversation_id", None) or (f"learned:{turn_key}" if turn_key else None)
        caller = CallerInfo(
            platform="conversation",
            assistant="conversation",
            user_id=getattr(ctx, "user_id", None),
            device_id=getattr(intent_obj, "device_id", None),
            conversation_id=conv_id,
            language=lang,
        )
        if hasattr(suite.state_reader, "async_warm_user"):
            await suite.state_reader.async_warm_user(caller.user_id)

        snapshot = suite.index.snapshot
        if snapshot is None or getattr(suite.index, "_dirty", False) or (suite.index.age_seconds() or 0) > 30:
            snapshot = await suite.index.async_rebuild_now()

        visible = suite._visibility_checker(caller)
        can_control = suite._control_checker(caller)

        # Pre-flight live validation for ALL steps and parameters before dispatching ANY action.
        # Independently check native Assist exposure alongside gateway protection labels and identity.
        prepared: list[tuple[LearnedActionStep, dict[str, Any]]] = []
        has_non_idempotent = False
        for step in rule.steps:
            rec = snapshot.records_by_id.get(step.entity_id) if snapshot is not None else None
            if rec is None:
                self._manager.mark_rule_stale(rule.rule_id, "entity_missing")
                response.async_set_error(error_code, _localized_speech(lang, "blocked"))
                return response
            if not snapshot.all_members_match(
                rec,
                lambda m: bool(suite.state_reader.is_exposed("conversation", m.entity_id)),
            ):
                self._manager.mark_rule_stale(rule.rule_id, "entity_not_exposed_to_assist")
                response.async_set_error(error_code, _localized_speech(lang, "blocked"))
                return response
            ok, reason = validate_step_live(
                step,
                snapshot,
                suite.policy,
                is_visible=visible,
                can_control=can_control,
                allow_scenes_scripts=self._manager.allow_scenes_scripts,
            )
            if not ok:
                self._manager.mark_rule_stale(rule.rule_id, reason or "blocked")
                response.async_set_error(error_code, _localized_speech(lang, "blocked"))
                return response
            resolved_params, param_err = resolve_step_params(
                step,
                slots,
                temp_min=self._manager.config.temp_min,
                temp_max=self._manager.config.temp_max,
            )
            if param_err or resolved_params is None:
                response.async_set_error(error_code, _localized_speech(lang, "invalid_params"))
                return response
            if (
                step.action in NON_IDEMPOTENT_ACTIONS
                or step.domain in SIDE_EFFECT_DOMAINS
                or any(resolved_params.get(k) for k in LIGHT_TIMING)
            ):
                has_non_idempotent = True
            prepared.append((step, resolved_params))

        # Skip non-idempotent actions when no reliable HA turn/invocation key exists.
        if has_non_idempotent and not turn_key:
            response.async_set_error(error_code, _localized_speech(lang, "blocked"))
            return response

        # Clear any prior transient stale marker now that pre-flight passed.
        if rule.stale_reason:
            self._manager.clear_rule_stale(rule.rule_id)

        # Execute each prepared step via Dynamic Home Control (v2 or v1) with a stable replay key.
        unverified = False
        replayed_any = False
        statuses: list[str] = []
        for idx, (step, params) in enumerate(prepared):
            step_invocation_id = f"learned:{rule.rule_id}:{turn_key}:{idx}" if turn_key else None
            if suite.v2:
                v2_args: dict[str, Any] = {
                    "entity_id": step.entity_id,
                    "action": step.action,
                }
                extra_params: dict[str, Any] = {}
                for k, v in params.items():
                    if k in ("delay_seconds", "off_after_seconds", "brightness_pct", "relative_brightness_pct", "color_name", "transition", "cycle_seconds"):
                        v2_args[k] = v
                    else:
                        extra_params[k] = v
                if extra_params:
                    v2_args["params"] = extra_params
                result = await suite.v2.call(
                    "control",
                    v2_args,
                    caller,
                    step_invocation_id,
                    native=True,
                )
            else:
                result = await suite.action_controller.execute_control(
                    snapshot,
                    suite.policy.config,
                    scope_label="assist",
                    conversation_id=conv_id,
                    invocation_id=step_invocation_id,
                    action=step.action,
                    params=params,
                    target_ids=(step.entity_id,),
                    domain=step.domain,
                    is_visible=visible,
                    can_control=can_control,
                    is_private_or_unauthorized_id=lambda eid: (
                        (rec := snapshot.records_by_id.get(eid)) is None or not visible(rec)
                    ),
                    user_id=caller.user_id,
                    authorize_light=(
                        (lambda rec: suite.authorize_light(caller, rec, allow_private=False))
                        if hasattr(suite, "authorize_light") else None
                    ),
                )

            if result.get("replay_blocked") or result.get("replayed"):
                replayed_any = True
                if result.get("replay_blocked"):
                    prior = result.get("prior") if isinstance(result.get("prior"), dict) else None
                    if prior and prior.get("ok"):
                        statuses.append("completed")
                        continue
                    response.async_set_error(error_code, _localized_speech(lang, "failed"))
                    return response
            if not result.get("ok"):
                response.async_set_error(error_code, _localized_speech(lang, "failed"))
                return response
            rows = result.get("results", ())
            if any(row.get("status") == "accepted_unverified" for row in rows):
                unverified = True
            statuses.append(str(result.get("status") or (rows[0].get("status") if rows else "completed")))

        if not replayed_any:
            self._manager.record_rule_hit(rule.rule_id)

        if unverified:
            response.async_set_speech(_localized_speech(lang, "unverified"))
        elif all(s == "scheduled" for s in statuses):
            response.async_set_speech(_localized_speech(lang, "scheduled"))
        elif any(s == "running" for s in statuses):
            response.async_set_speech(_localized_speech(lang, "running"))
        else:
            response.async_set_speech(_localized_speech(lang, "done"))
        return response
