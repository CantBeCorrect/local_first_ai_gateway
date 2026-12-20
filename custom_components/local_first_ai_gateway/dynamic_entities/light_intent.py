"""Handle timed light sentences recognized by Home Assistant's built-in Assist."""
from __future__ import annotations

from homeassistant.helpers import intent

from .index import EntityRecord
from .scope import CallerInfo
from .tools import DynamicToolSuite


class GatewayLightIntent(intent.IntentHandler):
    """Dispatch a native Assist sentence through the shared light controller."""

    intent_type = "LocalFirstGatewayLight"
    platforms = {"conversation"}

    def __init__(self, suite: DynamicToolSuite) -> None:
        self._suite = suite

    async def async_handle(self, intent_obj: intent.Intent) -> intent.IntentResponse:
        response = intent_obj.create_response()
        if intent_obj.platform != "conversation" or intent_obj.assistant != "conversation":
            response.async_set_error(intent.IntentResponseErrorCode.FAILED_TO_HANDLE, "This command requires Assist.")
            return response

        suite = self._suite
        conv_id = getattr(intent_obj, "conversation_id", None) or (
            f"intent:{intent_obj.context.id}" if getattr(intent_obj.context, "id", None) else None
        )
        caller = CallerInfo(
            platform="conversation",
            assistant="conversation",
            user_id=intent_obj.context.user_id,
            device_id=intent_obj.device_id,
            conversation_id=conv_id,
        )
        await suite.state_reader.async_warm_user(caller.user_id)
        snapshot = suite.index.snapshot
        if snapshot is None or (suite.index.age_seconds() or 0) > 30:
            snapshot = await suite.index.async_rebuild_now()

        slots = {key: data["value"] for key, data in intent_obj.slots.items()}
        duration = sum(slots.get(key, 0) * multiplier for key, multiplier in (
            ("days", 86400), ("hours", 3600), ("minutes", 60), ("seconds", 1),
        ))
        params = {key: slots[key] for key in ("brightness_pct", "color_name") if key in slots}
        if "relative_brightness_pct" in slots:
            params["relative_brightness_pct"] = slots["relative_brightness_pct"] * slots["brightness_direction"]
        if "delay_amount" in slots:
            params["delay_seconds"] = slots["delay_amount"] * slots["delay_unit"]
        timing = slots.get("timing")
        if timing:
            params[timing] = duration
        commands = [(slots["action"], params)]
        if slots.get("also_rainbow"):
            commands.append(("rainbow", {
                "delay_seconds": slots["rainbow_delay_amount"] * slots["rainbow_delay_unit"],
                "cycle_seconds": slots["rainbow_amount"] * slots["rainbow_unit"],
            }))

        name = slots.get("name")
        area = slots.get("area") or (slots.get("preferred_area_id") if not name else None)

        async def _authorize(rec: EntityRecord) -> bool:
            return await suite.authorize_light(caller, rec, allow_private=True)

        visible = suite._visibility_checker_all(caller)
        accepted = 0
        for action, params in commands:
            if suite.v2:
                target = {"domain": "light", "action": action, **params}
                if name:
                    target["query"] = name
                if area:
                    target["area"] = area
                result = await suite.v2.call("control", target, caller,
                                             f"{intent_obj.context.id}:{accepted}", native=True)
            else:
                result = await suite.action_controller.execute_control(
                    snapshot,
                    suite.policy.config,
                    scope_label="assist",
                    conversation_id=None,
                    invocation_id=None,
                    action=action,
                    params=params,
                    query=name,
                    area=area,
                    domain="light",
                    group_intent=not name and bool(area),
                    satellite_area_id=slots.get("preferred_area_id"),
                    is_visible=visible,
                    can_control=suite._control_checker(caller),
                    is_private_or_unauthorized_id=lambda entity_id: (
                        (record := snapshot.records_by_id.get(entity_id)) is None or not visible(record)
                    ),
                    user_id=caller.user_id,
                    authorize_light=_authorize,
                )
            if not result["ok"]:
                break
            accepted += 1

        results = result.get("results", ())
        if not result["ok"]:
            error = result.get("error")
            if error in (None, "failed", "partial") and results:
                error = next((row.get("error") for row in results if row.get("error")), error)
            speech = {
                "missing_target_selector": "Which light or room?",
                "location_required": "Which light or room?",
                "not_found_or_unauthorized": "I couldn't find that light.",
                "no_eligible_targets": "I couldn't find a matching light.",
                "ambiguous_clarification_required": "I found several matches. Which light did you mean?",
                "ambiguous_target": "I found several matches. Which light did you mean?",
                "light_dimming_unsupported": "That light does not support dimming.",
                "light_brightness_unknown": "I couldn't read the current brightness.",
                "light_color_unsupported": "That light does not support color changes.",
                "light_color_temperature_unsupported": "That light does not support color temperature changes.",
                "no_active_light_program": "There is no timer, fade, or color cycle running for that light.",
                "owner_required": "I can't schedule that without a room satellite or signed-in user.",
                "confirmation_required": "That light requires confirmation in chat.",
                "confirmation_unavailable": "That light requires confirmation in chat.",
                "explicit_target_required": "Please name that light directly.",
            }.get(error, "I couldn't complete the light command.")
            if accepted:
                speech = f"The fade is scheduled. {speech}"
            response.async_set_error(intent.IntentResponseErrorCode.FAILED_TO_HANDLE, speech)
            return response

        if any(row["status"] == "accepted_unverified" for row in results):
            response.async_set_speech("I sent the command but couldn't confirm every light changed.")
            return response
        if accepted > 1:
            response.async_set_speech("Scheduled the fade and rainbow cycle.")
            return response
        response.async_set_speech({
            "scheduled": "Light change scheduled.",
            "running": "The light change is running.",
            "cancelled": "Stopped the timed light change.",
        }.get(result.get("status") or results[0]["status"], "Done."))
        return response
