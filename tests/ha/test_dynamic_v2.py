"""Contract, policy, control and recovery tests using a deterministic HA boundary."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from importlib.util import find_spec
from itertools import count
import json
import unittest

from test_dynamic_tools_actions_history import (
    FakeHistoryProvider,
    hist_mod,
    act_mod,
    ctx_mod,
    idx_mod,
    tools_mod,
    scope_mod,
    make_fixture,
)
from local_first_ai_gateway.dynamic_entities.v2 import EntityAPI
from local_first_ai_gateway.dynamic_entities.contract import contract
from local_first_ai_gateway.dynamic_entities.scope import TAINT_KEY


class Store:
    data = None
    broken = False

    async def async_save(self, data):
        if self.broken:
            raise OSError("failure")
        self.data = json.loads(json.dumps(data))

    async def async_load(self):
        return deepcopy(self.data)


def device(eid, area="office", *labels, **kwargs):
    return idx_mod.EntityRecord(
        eid, eid.split(".")[0], eid.split(".")[1], area_id=area, registry_id=eid, labels=labels, **kwargs
    )


class DynamicV2Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.store = Store()
        self.ids = count(1)
        self.caller = scope_mod.CallerInfo(
            platform="ollama",
            assistant="conversation",
            agent_id="a",
            user_id="u",
            device_id="dev-office",
            conversation_id="c",
        )
        extra = [
            device("switch.plug"),
            device("fan.air"),
            device("cover.blind"),
            device("light.guard", "office", "ai_gateway_protected"),
            device("light.direct", "office", "ai_gateway_explicit_only"),
            device("light.read", "office", "ai_gateway_read_only"),
            device("light.secret", "office", "ai_gateway_hidden"),
            device("sensor.heat", device_class="temperature"),
            device("light.g", "hall", is_group=True, group_member_ids=("light.desk_lamp", "light.living_1")),
        ]
        self.s, self.reader, self.executor, *_ = make_fixture(
            {"dynamic_api_v2": True, "dynamic_action_target_limit": 100, "dynamic_history_enabled": True},
            now=lambda: self.now,
            extra=extra,
        )
        self.states = self.reader.states
        self.set("fan.air", "off")
        self.set("cover.blind", "open", supported_features=3)
        self.set("sensor.heat", "21", unit_of_measurement="°C")
        self.calls = []
        self.executor.execute = self.execute
        await self.restart()

    def set(self, eid, state, **attrs):
        self.states[eid] = tools_mod.LiveEntityState(eid, state, attributes=attrs)

    async def execute(self, eid, domain, action, params, *, user_id=None):
        self.calls.append((eid, action, params))
        current = self.states[eid]
        state = {"turn_on": "on", "turn_off": "off", "close_cover": "closed"}.get(action, current.state)
        self.set(eid, state, **{**current.attributes, **params})
        return act_mod.ActionInvocationOutcome(True, True, state)

    async def restart(self):
        self.engine = EntityAPI(self.s, storage=self.store)
        await self.engine.open()

    async def call(self, name="control", /, *, turn=None, invocation=None, **args):
        return await self.s.call_tool(
            name, args, self.caller, invocation_id=invocation or str(next(self.ids)), turn=turn
        )

    async def advance(self, seconds):
        self.now += timedelta(seconds=seconds)
        await self.engine.journal.tick()

    async def test_names_and_registration(self):
        self.assertEqual(set(self.engine.names()), set(contract()[1]))
        self.assertTrue(scope_mod.DynamicEntitiesConfig.from_options({}).action_target_limit == 100)
        self.assertFalse(scope_mod.DynamicEntitiesConfig.from_options({}).v2)
        self.assertFalse((await self.call("control_entities", entity_id="fan.air", action="turn_on"))["ok"])
        if find_spec("homeassistant"):
            from local_first_ai_gateway.dynamic_entities.ha_adapter import _build_schema, _load_probatio

            for tool_name, spec in contract()[1].items():
                schema = _build_schema(spec)
                if prob := _load_probatio():
                    doc = prob.to_openapi(schema, openapi_version="3.1.0")
                    self.assertEqual(doc["type"], "object")
                    if tool_name == "control":
                        cond_props = doc["properties"]["condition"]["properties"]
                        for key in ("entity_id", "state", "trigger", "occurrence", "after"):
                            self.assertIn(key, cond_props)
                        self.assertEqual(set(cond_props["trigger"].get("enum", ())), {"on_crossing", "when_true"})
                    if tool_name == "manage_schedules":
                        self.assertEqual(
                            set(doc["properties"]["operation"].get("enum", ())),
                            {"list", "get", "cancel", "reschedule"},
                        )

    async def test_resolution_and_counts(self):
        self.assertEqual(
            (await self.call("summarize_states", query="Temperatur Büro", aggregation="count"))["value"], 1
        )
        self.assertEqual(
            (await self.call("get_states", entity_id="light.desklamp"))["entities"][0]["entity_id"],
            "light.desk_lamp",
        )
        correction = await self.call(action="turn_on", entity_id="light.desklamp")
        self.assertFalse(correction["dispatched"])
        self.assertEqual(correction["suggested_entity_id"], "light.desk_lamp")
        for args in [
            dict(area="kitchen", entity_id="light.desk_lamp"),
            dict(entity_id="light.desk_lamp", entity_ids=["light.living_1"]),
            dict(domain="light", scope="home", exclude={"area": "Nonexistent"}),
            dict(query="Deckenlampe"),
            dict(scope="home", exclude={}),
        ]:
            self.assertFalse((await self.call(action="turn_off", **args))["ok"])
        self.assertFalse(self.calls)

    async def test_room_scope_and_hidden(self):
        out = await self.call(action="turn_off", domain="light")
        self.assertTrue(out["ok"], out)
        self.assertEqual([c[0] for c in self.calls], ["light.desk_lamp"])
        self.assertNotIn(
            "secret", json.dumps(await self.call("find_entities", area="office", include_related=True))
        )
        self.calls.clear()
        await self.call(action="turn_off", scope="current_area")
        self.assertEqual({c[0] for c in self.calls}, {"light.desk_lamp", "fan.air"})
        self.caller = replace(self.caller, device_id=None)
        self.assertEqual((await self.call(action="turn_off", domain="light"))["error"], "location_required")

    async def test_nested_exclusion(self):
        result = await self.call(action="turn_off", domain="light", scope="home", exclude=dict(area="office"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            {c[0] for c in self.calls}, {"light.kitchen_ceil", "light.living_1", "light.living_2"}
        )
        self.assertEqual(len(self.calls), 3)

    async def test_references(self):
        await self.call(action="turn_off", entity_id="light.direct")
        self.engine.expire("c")
        self.caller = replace(self.caller, conversation_id="next")
        await self.advance(900)
        self.assertTrue((await self.call(action="turn_on", reference="last_controlled"))["ok"])
        await self.advance(1201)
        self.assertFalse((await self.call(action="turn_off", reference="last_controlled"))["ok"])

        counts = self.s.metrics.snapshot()["counters"]
        self.assertEqual((counts["references"], counts["reference_errors"]), (2, 1))
        self.assertEqual((counts["accepted_targets"], counts["verified_targets"]), (2, 2))
        self.s.metrics.reset()
        self.assertEqual(self.s.metrics.snapshot()["counters"]["references"], 0)

    async def test_confirmation(self):
        args = dict(entity_id="light.guard", action="turn_off")
        first = await self.call(**args, turn=("t0", "turn it off", None))
        self.assertEqual(first["status"], "pending_confirmation")
        self.assertFalse((await self.call(**args, confirmed=True))["ok"])
        self.assertFalse(self.calls)
        out = await self.call(**args, turn=("t1", "Ja!", "t0"))
        self.assertTrue(out["ok"], out)
        await self.call(**args, turn=("t1", "Ja!", "t0"))
        self.assertEqual(len(self.calls), 1)

    async def test_batch_preflight(self):
        batch = [
            {"action": "turn_on", "target": {"entity_id": "fan.air"}},
            {
                "action": "set_cover_position",
                "params": {"position": 20},
                "target": {"entity_id": "cover.blind"},
            },
        ]
        self.assertFalse((await self.call(actions=batch))["ok"])
        self.assertFalse(self.calls)
        self.set("cover.blind", "unavailable")
        batch[-1] = dict(action="close_cover", target={"entity_id": "cover.blind"})
        out = await self.call(actions=batch)
        self.assertEqual(out["status"], "partial", out)
        self.assertEqual(self.calls, [("fan.air", "turn_on", {})])

    async def test_replay_and_contradiction(self):
        args = dict(action="turn_on", entity_id="fan.air")
        await self.call(**args, invocation="one")
        out = await self.call(**args, invocation="one")
        self.assertTrue(out["replayed"])
        self.assertEqual(out["status"], "completed")
        conflict = await self.call(action="turn_off", entity_id="fan.air", invocation="one")
        self.assertEqual(conflict["error"], "duplicate_invocation_conflict")
        self.assertEqual(len(self.calls), 1)
        await self.call(
            actions=[dict(action=act, target=dict(entity_id="fan.air")) for act in ("turn_on", "turn_off")]
        )
        self.assertEqual(len(self.calls), 1)

    async def test_undo_linked_jobs(self):
        out = await self.call(action="turn_on", entity_id="fan.air", off_after_seconds=3600)
        self.assertTrue(out["ok"], out)
        await self.advance(300)
        undo = await self.call("undo", operation="revert")
        self.assertTrue(undo["ok"], undo)
        self.assertEqual(undo["cancelled_jobs"], 1)
        await self.advance(3600)
        self.assertEqual([c[1] for c in self.calls], ["turn_on", "turn_off"])

    async def test_snapshot_and_conflict(self):
        out = await self.call("undo", operation="capture", name="Movie", target=dict(entity_id="fan.air"))
        await self.restart()
        await self.advance(8 * 86400)
        self.assertEqual(
            (await self.call("undo", operation="list"))["records"][0]["snapshot_id"], out["snapshot_id"]
        )
        await self.call(action="turn_on", entity_id="fan.air")
        self.set("fan.air", "off")
        self.assertFalse((await self.call("undo", operation="revert"))["ok"])
        self.assertEqual(len(self.calls), 1)

    async def test_schedule_restart(self):
        args = dict(action="turn_on", entity_id="fan.air", execute_at="2026-12-03T00:00:00Z")
        res = await self.call(**args)
        self.assertEqual(res["status"], "scheduled")
        await self.restart()
        await self.advance(2 * 86400)
        await self.restart()
        await self.advance(1)
        self.assertEqual(len(self.calls), 1)

    async def test_cancel_pending_and_expire_late(self):
        res = await self.call(action="turn_on", entity_id="fan.air", delay_seconds=1200)
        self.assertTrue((await self.call("manage_schedules", operation="cancel", job_id=res["job_id"]))["ok"])
        await self.call(action="close_cover", entity_id="cover.blind", delay_seconds=1200)
        await self.restart()
        await self.advance(3600)
        self.assertFalse(self.calls)

    async def test_threshold(self):
        args = dict(
            action="close_cover",
            entity_id="cover.blind",
            condition={"entity_id": "sensor.heat", "above": 25, "unit": "°C", "trigger": "on_crossing"},
            for_seconds=30,
        )
        self.set("sensor.heat", "27", unit_of_measurement="°C")
        self.assertEqual((await self.call(**args))["status"], "scheduled")
        await self.advance(50)
        self.assertFalse(self.calls)
        for temp in ("21", "27", "unavailable", "28", "20", "27"):
            self.set("sensor.heat", temp, unit_of_measurement="°C")
            await self.advance(5)
        self.assertFalse(self.calls)
        await self.advance(30)
        await self.advance(30)
        self.assertEqual(len(self.calls), 1)

    async def test_revocation_and_save_failure(self):
        await self.call(action="turn_on", entity_id="fan.air", delay_seconds=10)
        self.reader.exposed.remove("fan.air")
        await self.advance(10)
        self.store.broken = True
        self.assertFalse((await self.call(action="turn_off", entity_id="light.living_2"))["ok"])
        self.assertFalse(self.calls)

    async def test_private_and_paging(self):
        first = await self.call("get_states", domain="light", limit=1)
        self.assertTrue(first["has_more"])
        self.assertFalse((await self.call("get_states", domain="sensor", cursor=first["next_cursor"]))["ok"])
        self.assertFalse((await self.call(action="turn_on", entity_id="light.priv_member"))["ok"])
        from unittest.mock import AsyncMock

        self.s.route_checker = AsyncMock()
        self.s.route_checker.check_tool_route.return_value = "local"
        out = await self.call("get_states", entity_id="light.priv_member")
        self.assertEqual(out[TAINT_KEY], "local_only")

    async def test_running_fade_undo(self):
        from local_first_ai_gateway.dynamic_entities.lights import LightPrograms

        tasks = []

        def start(coro, name):
            task = asyncio.create_task(coro, name=name)
            tasks.append(task)
            return task

        programs = LightPrograms(self.executor, self.reader.get_state, lambda key, val: tuple(val), start)
        self.s.action_controller = act_mod.ActionController(self.executor, light_programs=programs)
        try:
            out = await self.call(
                entity_id="light.desk_lamp", action="turn_on", brightness_pct=90, transition=10
            )
            self.assertEqual(out["status"], "running", out)
            result = await self.call("undo", operation="revert")
            self.assertEqual(result["status"], "cancelled", result)
            self.assertEqual(result["cancelled_jobs"], 1)
            await asyncio.wait_for(asyncio.gather(*tasks), 1)
            self.assertFalse(self.calls)
        finally:
            programs.close()
            await asyncio.gather(*tasks)

    async def test_light_brightness_undo_preserves_new_color(self):
        eid = "light.direct"
        self.set(eid, "on", brightness=100, rgb_color=[128, 10, 255])
        await self.call(action="turn_on", entity_id=eid, params={"brightness": 80})
        self.set(eid, "on", brightness=80, rgb_color=[1, 255, 1])
        out = await self.call("undo", operation="revert")
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.calls[-1], (eid, "turn_on", {"brightness": 100}))

    async def test_limit_concurrency_and_partial_output(self):
        lights = [device(f"light.item_{i}", "big") for i in range(101)]
        self.s.index = idx_mod.EntityMetadataIndex(lambda: lights)
        self.s.index.rebuild_sync()
        for light in lights:
            self.reader.exposed.add(light.entity_id)
            self.set(light.entity_id, "on")
        self.assertEqual(
            (await self.call(action="turn_off", area="big", domain="light"))["error"], "target_limit_exceeded"
        )
        self.assertFalse(self.calls)
        active = peak = 0

        async def service(eid, *args, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(0)
            active -= 1
            if eid == "light.item_98":
                raise TimeoutError
            return await self.execute(eid, *args, **kwargs)

        self.executor.execute = service
        out = await self.call(
            actions=[
                dict(action="turn_off", target=dict(entity_ids=[r.entity_id for r in lights[:60]])),
                dict(action="turn_off", target=dict(entity_ids=[r.entity_id for r in lights[59:100]])),
            ]
        )
        self.assertEqual(peak, 4, out)
        self.assertEqual(len(self.calls), 99)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["counts"]["unknown"], 1)
        self.assertEqual(out["results"][0]["entity_id"], "light.item_98")
        self.assertLessEqual(len(json.dumps(out, separators=(",", ":")).encode()), 8192)

    async def test_custom_label_and_group_policy(self):
        cfg = scope_mod.DynamicEntitiesConfig.from_options({"dynamic_label_read_only": "view_only"})
        self.assertEqual(cfg.protection_labels[2], "view_only")
        self.assertNotIn("switch", cfg.broad_off)
        self.assertEqual(cfg.reference_minutes, 20)
        lights = [
            device(
                "light.outer",
                "office",
                "ai_gateway_read_only",
                is_group=True,
                group_member_ids=("light.inner",),
            ),
            device("light.inner", is_group=True, group_member_ids=("light.direct",)),
            device("light.direct", "office", "ai_gateway_explicit_only"),
        ]
        self.s.index = idx_mod.EntityMetadataIndex(lambda: lights)
        self.s.index.rebuild_sync()
        result = await self.call("get_states", entity_id="light.direct", include_capabilities=True)
        self.assertEqual(result["entities"][0]["capabilities"]["actions"], {})
        self.assertFalse((await self.call(action="turn_off", entity_id="light.direct"))["ok"])
        self.assertFalse(self.calls)

    async def test_query_and_remaining_candidate(self):
        out = await self.call("get_states", query="Deckenlampe")
        self.assertEqual(out["error"], "ambiguous_target")
        await self.call("get_states", entity_id="light.living_2")
        out = await self.call(action="turn_off", reference="remaining_candidates")
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.calls[0][0], "light.kitchen_ceil")
        self.assertFalse((await self.call(action="turn_off", reference="remaining_candidates"))["ok"])
        result = await self.call("summarize_states", aggregation="overview")
        self.assertTrue(result["ok"], result)
        self.assertGreater(result["availability"]["total"], 0)
        result = await self.call("summarize_states", aggregation="count", group_by="domain")
        self.assertGreater(len(result["groups"]), 1)
        result = await self.call("get_history", entity_id="sensor.heat", hours=1)
        self.assertIn("sensor.heat", json.dumps(result), result)

    async def test_same_device_tv_disambiguation(self):
        tv_entities = [
            idx_mod.EntityRecord(
                entity_id="media_player.google_tv_streamer",
                domain="media_player",
                name="Living Room TV",
                aliases=("Fernseher",),
                capabilities=("turn_on", "turn_off"),
                area_id="living",
                area_name="Livingroom",
                device_id="dev-tv-1",
                registry_id="media_player.google_tv_streamer",
            ),
            idx_mod.EntityRecord(
                entity_id="remote.google_tv_streamer",
                domain="remote",
                name="Living Room TV",
                aliases=("Fernseher",),
                capabilities=("turn_on", "turn_off"),
                area_id="living",
                area_name="Livingroom",
                device_id="dev-tv-1",
                registry_id="remote.google_tv_streamer",
            ),
        ]
        self.s.index = idx_mod.EntityMetadataIndex(lambda: tv_entities)
        self.s.index.rebuild_sync()
        self.set("media_player.google_tv_streamer", "off", friendly_name="Living Room TV")
        self.set("remote.google_tv_streamer", "off", friendly_name="Living Room TV")
        self.reader.exposed.update({"media_player.google_tv_streamer", "remote.google_tv_streamer"})
        tv_out = await self.call(action="turn_on", query="Fernseher")
        self.assertTrue(tv_out["ok"], tv_out)
        self.assertEqual(self.calls[-1][0], "media_player.google_tv_streamer")

    async def test_history_window_correction_uses_home_midnight(self):
        self.now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        entity = "light.desk_lamp"
        provider = FakeHistoryProvider({entity: [
            hist_mod.HistorySample("2026-11-30T22:00:00Z", "off"),
            hist_mod.HistorySample("2026-11-30T23:15:00Z", "on"),
        ]})
        self.s.history_service = hist_mod.BoundedHistoryService(
            provider, self.s.policy.config, timezone_name="Europe/Berlin"
        )
        for aggregation in ("last_occurrence", "state_at", "transitions"):
            out = await self.call("get_history", entity_id=entity, period="today",
                                  start="2026-12-01T00:00:00Z", aggregation=aggregation)
            self.assertEqual(out["field"], "start", out)
            self.assertEqual(out["next_action"], "correct_parameters")
            self.assertIn("omit start", out["hint"])
        self.assertFalse(provider.calls)
        args = dict(entity_id=entity, aggregation="last_occurrence", state="on", period="today")
        out = await self.call("get_history", **args)
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(provider.calls[0][1], self.now - timedelta(hours=13))
        self.assertEqual(out["entities"][0]["last_occurrence"]["at"], "2026-11-30T23:15:00+00:00")
        provider.data.clear()
        out = await self.call("get_history", **args)
        self.assertEqual(out["error"], "no_history")
        self.assertIn("unavailable", out["hint"])

    async def test_history_error_fields_come_from_history_only(self):
        for args, field in [
            (dict(aggregation="state_at", period="today"), "at"),
            (dict(aggregation="transitions", end="2026-12-01T00:00:00Z"), "end"),
            (dict(aggregation="summary", compare_end="2026-12-01T00:00:00Z"), "compare_start"),
            (dict(aggregation="overview"), "aggregation"),
            (dict(aggregation="last_occurrence", hours=-1), "hours"),
        ]:
            out = await self.call("get_history", entity_id="light.desk_lamp", **args)
            self.assertEqual(out["field"], field, out)

    async def test_repeated_identical_failed_tool_call_guard(self):
        bad = dict(entity_id="light.desk_lamp", aggregation="state_at", period="today")
        first = await self.call("get_history", **bad)
        self.assertFalse(first["ok"])
        self.assertEqual(first["next_action"], "correct_parameters")
        self.assertNotIn("repeated_failure", first)

        # Intervening get_tool_help does not reset the failure counter.
        help_res = await self.call("get_tool_help", topic="history")
        self.assertTrue(help_res["ok"] or help_res.get("error") == "tool_unavailable")

        second = await self.call("get_history", **bad)
        self.assertFalse(second["ok"])
        self.assertTrue(second.get("repeated_failure"))
        self.assertEqual(second["next_action"], "do_not_retry")
        self.assertIn("Do NOT repeat", second["hint"])

        third = await self.call("get_history", **bad)
        self.assertFalse(third["ok"])
        self.assertTrue(third.get("repeated_failure"))
        self.assertEqual(third["next_action"], "do_not_retry")
        self.assertIn("Stop retrying", third["hint"])

        # A successful non-help call clears the repeated-failure state for the conversation.
        ok = await self.call("get_states", entity_id="light.desk_lamp")
        self.assertTrue(ok["ok"])
        after_ok = await self.call("get_history", **bad)
        self.assertFalse(after_ok["ok"])
        self.assertNotIn("repeated_failure", after_ok)

    async def test_explicit_occurrence_mismatch_never_schedules(self):
        for text, count in [
            ("Das übernächste Mal, wenn das Fenster aufgeht", 2),
            ("Das nächste Mal danach, also das dritte Mal insgesamt von jetzt an", 3),
        ]:
            args = dict(action="turn_on", entity_id="fan.air",
                        condition=dict(entity_id="switch.plug", state="on",
                                       trigger="on_crossing", occurrence=count + 1))
            turn = (str(count), text, None)
            before = len(self.engine.journal.claims)
            out = await self.call(turn=turn, **args)
            self.assertEqual(out["field"], "condition.occurrence", out)
            self.assertIn(f"occurrence={count}", out["hint"])
            self.assertEqual(len(self.engine.journal.claims), before)
            args["condition"]["occurrence"] = count
            out = await self.call(turn=turn, **args)
            self.assertEqual(out["status"], "scheduled", out)
            self.assertEqual(out["occurrence"], count)
        self.assertFalse(self.calls)
        event = self.engine.tool_lifecycle_diagnostics()["recent_events"][-1]
        self.assertGreaterEqual(event["duration_ms"], event["lock_wait_ms"])
        self.assertGreaterEqual(event["lock_wait_ms"], 0)

    async def test_occurrence_check_leaves_relative_and_negated_references_alone(self):
        for text, occ in (
            ("Nicht das übernächste Mal, sondern erst danach.", 3),
            ("Beim übernächsten Mal danach.", 3),
            ("Beim zweiten Mal ausschalten und beim dritten Mal insgesamt einschalten.", 3),
            (
                "Das nächste Mal, wenn die Balkontür aufgeht, mach bitte die Treppenlichter warmweiß "
                "und das übernächste Mal, wenn die Balkontür aufgeht, mach bitte die Lichter in der Küche bunt.",
                1,
            ),
            (
                "Das nächste Mal, wenn die Balkontür aufgeht, mach bitte die Treppenlichter warmweiß "
                "und das übernächste Mal, wenn die Balkontür aufgeht, mach bitte die Lichter in der Küche bunt.",
                2,
            ),
        ):
            out = await self.call(
                turn=(str(next(self.ids)), text, None), action="turn_on", entity_id="fan.air",
                condition=dict(entity_id="switch.plug", state="on", trigger="on_crossing", occurrence=occ),
            )
            self.assertEqual(out["status"], "scheduled", out)
            self.assertEqual(out.get("occurrence", 1), occ)

    async def test_control_missing_target_returns_actionable_hint(self):
        out = await self.call(
            action="turn_on",
            color_name="warmweiß",
            condition=dict(entity_id="switch.plug", state="on", trigger="on_crossing"),
            transition=5,
        )
        self.assertEqual(out["error"], "invalid_arguments", out)
        self.assertEqual(out["field"], "entity_id", out)
        self.assertIn("Missing target", out["hint"])

    async def test_control_missing_action_returns_actionable_hint(self):
        out = await self.call(
            scope="current_area",
            params=dict(color_temp_kelvin=3000),
        )
        self.assertEqual(out["error"], "invalid_arguments", out)
        self.assertEqual(out["field"], "action", out)
        self.assertIn("turn_on", out["hint"])

    async def test_warmweiss_color_name_converts_to_color_temp_kelvin_on_ct_light(self):
        self.states["light.kitchen_ceil"].attributes.update(
            supported_color_modes=["color_temp", "xy"],
            min_color_temp_kelvin=2000,
            max_color_temp_kelvin=6500,
        )
        out = await self.call(
            action="turn_on",
            entity_id="light.kitchen_ceil",
            color_name="warmweiß",
        )
        self.assertTrue(out["ok"], out)
        self.assertTrue(self.calls)
        entity_id, action, params = self.calls[-1][:3]
        self.assertEqual((entity_id, action), ("light.kitchen_ceil", "turn_on"))
        self.assertEqual(params.get("color_temp_kelvin"), 2700, params)
        self.assertNotIn("color_name", params)

    async def test_expired_consent_and_revoked_dispatch(self):
        args = dict(entity_id="light.guard", action="turn_off")
        await self.call(**args, turn=("0", "Turn it off", None))
        await self.advance(61)
        result = await self.call(**args, turn=("1", "yes", "0"))
        self.assertEqual(result["status"], "pending_confirmation")
        self.assertFalse(self.calls)
        calls = 0

        async def warm(user):
            nonlocal calls
            calls += 1
            if calls == 2:
                self.reader.exposed.remove("fan.air")

        self.reader.async_warm_user = warm
        result = await self.call(action="turn_on", entity_id="fan.air")
        self.assertFalse(result["ok"])
        self.assertNotIn("fan.air", json.dumps(result))
        self.assertFalse(self.calls)

    async def test_interrupted_and_corrupt_store(self):
        out = await self.call(action="turn_on", entity_id="fan.air", delay_seconds=20)
        job_id = out["job_id"]
        self.store.data["jobs"][job_id]["phase"] = "dispatching"
        await self.restart()
        await self.advance(30)
        self.assertEqual(self.engine.dashboard()[0]["status"], "unknown")
        del self.store.data["jobs"][job_id]["commands"]
        await self.restart()
        self.assertTrue(self.engine.journal.failed)
        self.assertNotIn("control", self.engine.names())
        self.assertTrue((await self.call("get_states", entity_id="fan.air"))["ok"])
        self.assertFalse(self.calls)

    async def test_snapshot_confirm_and_owner(self):
        out = await self.call("undo", operation="capture", name="Movie", target=dict(entity_id="fan.air"))
        self.set("fan.air", "on")
        args = dict(operation="restore", snapshot_id=out["snapshot_id"])
        self.caller = replace(self.caller, user_id="other")
        self.assertFalse((await self.call("undo", **args))["ok"])
        self.caller = replace(self.caller, user_id="u")
        self.assertEqual(
            (await self.call("undo", **args, turn=("a", "restore", None)))["status"], "pending_confirmation"
        )
        self.assertFalse(self.calls)
        result = await self.call("undo", **args, turn=("b", "yes", "a"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.calls, [("fan.air", "turn_off", {})])

    async def test_durations_and_combined_conditions(self):
        args = dict(action="turn_on", entity_id="fan.air")
        for extra in [
            {"delay_seconds": 2592001},
            {"off_after_seconds": 604801},
            {"execute_at": "2026-12-01T10:00:00"},
            {"condition": dict(entity_id="sensor.heat", above=30, below=25, unit="°C")},
        ]:
            self.assertFalse((await self.call(**args, **extra))["ok"])
        self.assertTrue((await self.call(**args, delay_seconds=2592000, off_after_seconds=604800))["ok"])
        conditions = [
            dict(entity_id="sensor.heat", above=25, unit="°C"),
            dict(entity_id="cover.blind", state="open"),
        ]
        await self.call(**args, condition={"all": conditions})
        self.assertFalse(self.calls)
        await self.call(**args, condition={"any": conditions})
        self.assertEqual(len(self.calls), 1)
        self.set("sensor.heat", "27", unit_of_measurement="°C")
        await self.advance(2)
        self.assertEqual(len(self.calls), 2)

    async def test_catalog_budget(self):
        from test_dynamic_index_ranking import build_synthetic_home

        snap = idx_mod.EntityMetadataIndex(lambda: build_synthetic_home(300)).rebuild_sync()
        for v2 in (False, True):
            for language in ("de", "en"):
                counts = []
                for size in (4096, 6144, 8000, 8192):
                    cfg = scope_mod.DynamicEntitiesConfig(enabled=True, initial_context_bytes=size, v2=v2)
                    prompt, _ = ctx_mod.build_initial_context(
                        snap,
                        cfg,
                        scope_mod.ScopeKind.PUBLIC,
                        is_visible=lambda r: True,
                        language=language,
                        satellite_area_name="Büro",
                    )
                    self.assertLessEqual(len(prompt.encode()), size)
                    counts.append(prompt.count(".synthetic_"))
                self.assertEqual(counts, sorted(counts))
                self.assertGreater(counts[-1], 65)


    async def test_v2_enum_specs_validation_hints_confirmation_and_schedule_cue(self):
        specs = contract()[1]
        self.assertIsInstance(specs["manage_schedules"]["operation"][0], tuple)
        self.assertIsInstance(specs["undo"]["operation"][0], tuple)
        self.assertIsInstance(specs["summarize_states"]["aggregation"][0], tuple)
        self.assertIsInstance(specs["get_history"]["period"][0], tuple)
        self.assertEqual(specs["control"]["condition"][0]["trigger"][0], ("on_crossing", "when_true"))

        # Broadened validation diagnostics for enum, additionalProperties, and actions[] shape
        bad_period = await self.call("get_history", entity_id="sensor.heat", period="last_decade")
        self.assertFalse(bad_period["ok"])
        self.assertIn("Choose one of", bad_period.get("hint", ""))

        bad_extra = await self.call("find_entities", query="Fan", bogus_field="nope")
        self.assertFalse(bad_extra["ok"])
        self.assertIn("bogus_field", bad_extra.get("hint", ""))

        bad_batch = await self.call("control", actions=[{"action": "turn_on"}])
        self.assertFalse(bad_batch["ok"])
        self.assertIn("target:{...}", bad_batch.get("hint", ""))

        # Natural voice confirmation phrases succeed while caveats/negations remain rejected
        pending = await self.call(action="turn_off", entity_id="light.guard", turn=("t1", "Turn off guard light", None))
        self.assertEqual(pending.get("status"), "pending_confirmation")
        approved = await self.call(action="turn_off", entity_id="light.guard", turn=("t2", "Ja, mach das!", "t1"))
        self.assertTrue(approved["ok"], approved)

        pending2 = await self.call(action="turn_on", entity_id="light.guard", turn=("t3", "Turn on guard light", "t2"))
        self.assertEqual(pending2.get("status"), "pending_confirmation")
        rejected = await self.call(action="turn_on", entity_id="light.guard", turn=("t4", "Ja, aber mach es nicht", "t3"))
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error"], "confirmation_cancelled")

        # Active schedule count appears in context() hint when pending schedules exist
        _, hint_before = self.engine.context(self.caller, "office", False, lambda _r: True)
        self.assertNotIn("pending_schedules", hint_before)
        sched = await self.call(action="turn_on", entity_id="fan.air", delay_seconds=120)
        self.assertTrue(sched["ok"])
        _, hint_after = self.engine.context(self.caller, "office", False, lambda _r: True)
        self.assertIn("pending_schedules: 1", hint_after)

    async def test_per_leaf_schedule_and_follow_up_recovery(self):
        # 1) Multi-target scheduled batch continues when one leaf goes unavailable
        stable_lights = [device("light.s1", "bedroom"), device("light.s2", "bedroom")]
        base_records = list(self.s.index.snapshot.sorted_records)
        self.s.index = idx_mod.EntityMetadataIndex(lambda: base_records + stable_lights)
        self.s.index.rebuild_sync()
        for eid in ("light.s1", "light.s2"):
            self.reader.exposed.add(eid)
            self.set(eid, "on")
        sched = await self.call(
            entity_ids=["light.s1", "light.s2"], action="turn_off", delay_seconds=60
        )
        self.assertEqual(sched["status"], "scheduled", sched)
        self.set("light.s2", "unavailable")
        await self.advance(61)
        self.assertEqual([c[0] for c in self.calls], ["light.s1"])
        job = self.engine.journal.jobs[sched["job_id"]]
        self.assertEqual(job["phase"], "partial")
        self.assertEqual(job["counts"]["skipped"], 1)

        # 2) Multi-target auto-off continues for unchanged leaves when one is manually turned off
        self.calls.clear()
        self.set("light.s1", "off")
        self.set("light.s2", "off")
        hold = await self.call(
            entity_ids=["light.s1", "light.s2"], action="turn_on", off_after_seconds=60
        )
        self.assertEqual(hold["status"], "completed", hold)
        self.calls.clear()
        self.set("light.s2", "off")
        await self.advance(61)
        self.assertEqual([(c[0], c[1]) for c in self.calls], [("light.s1", "turn_off")])
        self.assertEqual(self.engine.journal.jobs[hold["job_id"]]["phase"], "partial")

        # 3) Slow device (accepted_unverified) auto-off still executes once device flips on
        self.calls.clear()
        self.set("fan.air", "off")

        async def slow_exec(eid, domain, action, params, *, user_id=None):
            self.calls.append((eid, action, params))
            return act_mod.ActionInvocationOutcome(True, False, "off")

        self.executor.execute = slow_exec
        slow = await self.call(entity_id="fan.air", action="turn_on", off_after_seconds=60)
        self.assertEqual(slow["status"], "accepted_unverified", slow)
        self.executor.execute = self.execute
        self.calls.clear()
        self.set("fan.air", "on", last_changed="2026-12-01T00:05:00+00:00")
        await self.advance(61)
        self.assertEqual([(c[0], c[1]) for c in self.calls], [("fan.air", "turn_off")])
        self.assertEqual(self.engine.journal.jobs[slow["job_id"]]["phase"], "completed")

        # 4) Slow device (accepted_unverified) auto-off skips if device actually stayed off
        self.calls.clear()
        self.set("fan.air", "off")
        self.executor.execute = slow_exec
        slow_stay_off = await self.call(entity_id="fan.air", action="turn_on", off_after_seconds=60)
        self.assertEqual(slow_stay_off["status"], "accepted_unverified", slow_stay_off)
        self.executor.execute = self.execute
        self.calls.clear()
        await self.advance(61)
        self.assertFalse(self.calls)
        self.assertEqual(self.engine.journal.jobs[slow_stay_off["job_id"]]["phase"], "blocked")
        self.assertEqual(self.engine.journal.jobs[slow_stay_off["job_id"]]["reason"], "state_changed")

    async def test_hybrid_session_continuity_and_route_check_gating(self):
        from unittest.mock import AsyncMock

        # Home with zero private entities skips route_checker completely
        no_priv_suite, no_priv_reader, _, *_ = make_fixture(
            {"dynamic_tool_schema": "extended", "dynamic_entity_api_enabled": True, "dynamic_private_entities": []},
            now=lambda: self.now,
            extra=[device("switch.plug"), device("fan.air")],
        )
        no_priv_suite.route_checker = AsyncMock()
        no_priv_suite.route_checker.check_tool_route.return_value = "local"
        no_priv_engine = EntityAPI(no_priv_suite, storage=Store())
        await no_priv_engine.open()
        pub_records = [r for r in no_priv_suite.index.snapshot.sorted_records if "priv" not in r.entity_id]
        no_priv_suite.index = idx_mod.EntityMetadataIndex(lambda: pub_records)
        no_priv_suite.index.rebuild_sync()
        out = await no_priv_suite.call_tool("find_entities", {"domain": "light"}, self.caller, invocation_id="np1")
        self.assertTrue(out["ok"], out)
        self.assertEqual(no_priv_suite.metrics.route_checks, 0)

        # Hybrid caller: local public turn keeps prompt hint & cloud fallback reference
        self.s.route_checker = AsyncMock()
        self.s.route_checker.check_tool_route.return_value = "local"
        res_pub = await self.call("get_states", entity_id="light.desk_lamp")
        self.assertTrue(res_pub["ok"], res_pub)
        # Explicit public non-climate entity_id does not trigger HTTP route_checker
        self.assertEqual(self.s.metrics.route_checks, 0)
        # Broad local public read triggers route_checker once and stores public session
        res_broad = await self.call("find_entities", domain="switch")
        self.assertTrue(res_broad["ok"], res_broad)
        self.assertEqual(self.s.metrics.route_checks, 1)
        _, hint = self.engine.context(self.caller, "office", False, lambda _r: True)
        self.assertIn("reference=last_selection", hint)
        self.assertIn("switch.plug", hint)
        self.s.route_checker.check_tool_route.return_value = "cloud"
        res_cloud = await self.call("control", reference="last_entity", action="turn_on")
        self.assertTrue(res_cloud["ok"], res_cloud)
        self.assertEqual(self.calls[-1][0], "switch.plug")

        # Private local turn isolates session: cloud context/call sees no private data and no stale public ref
        self.s.route_checker.check_tool_route.return_value = "local"
        res_priv = await self.call("get_states", entity_id="light.priv_member")
        self.assertEqual(res_priv[TAINT_KEY], "local_only")
        _, priv_cloud_hint = self.engine.context(self.caller, "office", False, lambda _r: True)
        self.assertNotIn("priv_member", priv_cloud_hint)
        self.assertNotIn("switch.plug", priv_cloud_hint)
        self.s.route_checker.check_tool_route.return_value = "cloud"
        res_priv_ref = await self.call("control", reference="last_entity", action="turn_off")
        self.assertFalse(res_priv_ref["ok"])
        self.assertEqual(res_priv_ref["error"], "reference_unavailable")

    async def test_native_light_intent_v2_schedule_and_errors(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import sys

        # Provide minimal homeassistant.helpers.intent stub when running outside HA Core
        injected = {}
        if "homeassistant" not in sys.modules:
            intent_mod = SimpleNamespace(
                IntentHandler=object,
                IntentResponseErrorCode=SimpleNamespace(FAILED_TO_HANDLE="failed_to_handle"),
            )
            helpers_mod = SimpleNamespace(intent=intent_mod)
            ha_mod = SimpleNamespace(helpers=helpers_mod)
            for mod_name, mod_obj in (
                ("homeassistant", ha_mod),
                ("homeassistant.helpers", helpers_mod),
                ("homeassistant.helpers.intent", intent_mod),
            ):
                injected[mod_name] = mod_obj
                sys.modules[mod_name] = mod_obj
        try:
            from local_first_ai_gateway.dynamic_entities.light_intent import GatewayLightIntent

            async def _warm(_user_id):
                return None

            self.reader.async_warm_user = _warm
            sat_lamp = device("light.sat_lamp", "bath")
            base_records = list(self.s.index.snapshot.sorted_records)
            self.s.index = idx_mod.EntityMetadataIndex(lambda: base_records + [sat_lamp])
            self.s.index.rebuild_sync()
            self.reader.exposed.add("light.sat_lamp")
            self.set("light.sat_lamp", "off")
            handler = GatewayLightIntent(self.s)

            def make_intent(slots, *, device_id="dev-office", ctx_id="ctx-1"):
                resp = SimpleNamespace(
                    async_set_speech=Mock(),
                    async_set_error=Mock(),
                )
                return SimpleNamespace(
                    platform="conversation",
                    assistant="conversation",
                    context=SimpleNamespace(user_id=None, id=ctx_id),
                    device_id=device_id,
                    slots={k: {"value": v} for k, v in slots.items()},
                    create_response=lambda: resp,
                ), resp

            # Delayed light intent from anonymous voice satellite succeeds in v2
            intent_obj, resp = make_intent(
                {"action": "turn_on", "area": "bath", "delay_amount": 5, "delay_unit": 60}
            )
            await handler.async_handle(intent_obj)
            resp.async_set_error.assert_not_called()
            resp.async_set_speech.assert_called_once_with("Light change scheduled.")

            # Missing location maps v2 location_required
            intent_obj, resp = make_intent({"action": "turn_on"}, device_id=None, ctx_id="ctx-2")
            await handler.async_handle(intent_obj)
            resp.async_set_error.assert_called_once()
            self.assertEqual(resp.async_set_error.call_args.args[1], "Which light or room?")

            # Nested per-entity error (no_active_light_program) is not masked by top-level "failed"
            from local_first_ai_gateway.dynamic_entities.lights import LightPrograms

            programs = LightPrograms(self.executor, self.reader.get_state, lambda k, v: tuple(v), lambda c, n: None)
            self.s.action_controller = act_mod.ActionController(self.executor, light_programs=programs)
            intent_obj, resp = make_intent(
                {"action": "stop_light_effect", "name": "sat_lamp", "area": "bath"},
                ctx_id="ctx-3",
            )
            await handler.async_handle(intent_obj)
            resp.async_set_error.assert_called_once()
            self.assertIn("no timer, fade, or color cycle", resp.async_set_error.call_args.args[1])
        finally:
            for mod_name in injected:
                sys.modules.pop(mod_name, None)

    async def test_v2_schema_array_types_compare_to_enum_and_passthrough(self):
        from local_first_ai_gateway.dynamic_entities.contract import ArrayOf
        from local_first_ai_gateway.dynamic_entities.ha_adapter import _build_schema

        specs = contract()[1]
        # compare_to carries the full period enum + previous_period
        self.assertEqual(
            specs["get_history"]["compare_to"][0],
            ("today", "yesterday", "this_week", "last_week", "this_month", "last_month", "previous_period"),
        )
        # Object arrays use ArrayOf(dict), while string arrays remain plain list
        self.assertEqual(specs["control"]["actions"][0], ArrayOf(dict))
        self.assertEqual(specs["control"]["condition"][0]["all"][0], ArrayOf(dict))
        self.assertEqual(specs["control"]["condition"][0]["any"][0], ArrayOf(dict))
        self.assertIs(specs["control"]["entity_ids"][0], list)

        if find_spec("voluptuous") and find_spec("voluptuous_openapi"):
            import voluptuous_openapi

            control_schema = _build_schema(specs["control"], passthrough_dicts=True)
            oa = voluptuous_openapi.convert(control_schema)
            self.assertEqual(oa["properties"]["actions"]["items"]["type"], "object")
            self.assertEqual(oa["properties"]["condition"]["properties"]["all"]["items"]["type"], "object")
            self.assertEqual(oa["properties"]["condition"]["properties"]["any"]["items"]["type"], "object")
            self.assertEqual(oa["properties"]["entity_ids"]["items"]["type"], "string")

            # Invalid dict passes through tool.parameters so contract.validate() returns hints
            history_schema = _build_schema(specs["get_history"], passthrough_dicts=True)
            bad = {"entity_id": "sensor.heat", "period": "last_decade"}
            self.assertEqual(history_schema(bad), bad)
            oa_hist = voluptuous_openapi.convert(history_schema)
            self.assertIn("previous_period", oa_hist["properties"]["compare_to"]["enum"])

    async def test_ephemeral_voice_snapshot_pruning_and_scoped_schedule_cue(self):
        # Anonymous voice-satellite snapshot is marked ephemeral and pruned after 24h
        anon = scope_mod.CallerInfo(
            platform="ollama",
            assistant="conversation",
            agent_id="a",
            user_id=None,
            device_id="dev-office",
            conversation_id="sat-1",
        )
        snap_anon = await self.s.call_tool(
            "undo",
            {"operation": "capture", "name": "Movie", "target": {"entity_id": "fan.air"}},
            anon,
            invocation_id="snap-anon-1",
        )
        self.assertTrue(snap_anon["ok"], snap_anon)
        snap_id = snap_anon["snapshot_id"]
        self.assertTrue(self.engine.journal.records[snap_id]["ephemeral"])
        # Still accessible within the same conversation before 24h
        listed = await self.s.call_tool("undo", {"operation": "list"}, anon, invocation_id="snap-list-1")
        self.assertEqual([r["snapshot_id"] for r in listed["records"]], [snap_id])

        # Schedule on sat-1 must NOT show up in pending_schedules cue for another owner or expired sat-2
        sched = await self.s.call_tool(
            "control",
            {"entity_id": "fan.air", "action": "turn_on", "delay_seconds": 600},
            anon,
            invocation_id="sched-anon-1",
        )
        self.assertTrue(sched["ok"], sched)
        _, hint_owner = self.engine.context(anon, "office", False, lambda _r: True)
        self.assertIn("pending_schedules: 1", hint_owner)
        anon_next = replace(anon, conversation_id="sat-2")
        _, hint_other_conv = self.engine.context(anon_next, "office", False, lambda _r: True)
        self.assertNotIn("pending_schedules", hint_other_conv)
        _, hint_other_user = self.engine.context(self.caller, "office", False, lambda _r: True)
        self.assertNotIn("pending_schedules", hint_other_user)
        # Hidden dependency also suppresses the cue for the owner
        _, hint_hidden = self.engine.context(anon, "office", False, lambda r: r.entity_id != "fan.air")
        self.assertNotIn("pending_schedules", hint_hidden)

        # Authenticated snapshot persists >24h while ephemeral voice snapshot is pruned
        snap_user = await self.call("undo", operation="capture", name="UserScene", target=dict(entity_id="fan.air"))
        self.assertTrue(snap_user["ok"], snap_user)
        self.assertFalse(self.engine.journal.records[snap_user["snapshot_id"]].get("ephemeral", False))
        self.now += timedelta(hours=25)
        self.engine.journal.prune()
        self.assertNotIn(snap_id, self.engine.journal.records)
        self.assertIn(snap_user["snapshot_id"], self.engine.journal.records)

    async def test_confirmation_canonicalizes_selector_and_requires_fresh_for_timing(self):
        # Turn 1 uses query='guard'; Turn 2 uses canonical entity_id='light.guard' after user says 'Yes'
        pending = await self.call(query="guard", action="turn_off", turn=("c0", "Turn off guard", None))
        self.assertEqual(pending["status"], "pending_confirmation", pending)
        approved = await self.call(entity_id="light.guard", action="turn_off", turn=("c1", "Yes", "c0"))
        self.assertTrue(approved["ok"], approved)
        self.assertEqual([(c[0], c[1]) for c in self.calls], [("light.guard", "turn_off")])

        # Changing timing still invalidates pending confirmation
        self.calls.clear()
        pending2 = await self.call(
            query="guard", action="turn_on", delay_seconds=60, turn=("c2", "Turn on guard in 1m", "c1")
        )
        self.assertEqual(pending2["status"], "pending_confirmation", pending2)
        changed = await self.call(
            entity_id="light.guard", action="turn_on", delay_seconds=120, turn=("c3", "Yes", "c2")
        )
        self.assertEqual(changed["status"], "pending_confirmation", changed)
        self.assertFalse(self.calls)

    async def test_on_crossing_rearms_after_restart(self):
        self.set("sensor.heat", "20", unit_of_measurement="°C")
        sched = await self.call(
            action="close_cover",
            entity_id="cover.blind",
            condition={"entity_id": "sensor.heat", "above": 25, "unit": "°C", "trigger": "on_crossing"},
        )
        self.assertEqual(sched["status"], "scheduled", sched)
        # Before restart, sensor is below threshold -> job is armed=True
        await self.advance(1)
        self.assertTrue(self.engine.journal.jobs[sched["job_id"]]["armed"])
        # Simulate restart during which sensor crossed above threshold
        await self.engine.journal.save()
        self.set("sensor.heat", "28", unit_of_measurement="°C")
        await self.restart()
        self.assertFalse(self.engine.journal.jobs[sched["job_id"]]["armed"])
        await self.advance(5)
        self.assertFalse(self.calls)
        # After returning below threshold and crossing again, the job fires
        self.set("sensor.heat", "20", unit_of_measurement="°C")
        await self.advance(5)
        self.assertTrue(self.engine.journal.jobs[sched["job_id"]]["armed"])
        self.set("sensor.heat", "28", unit_of_measurement="°C")
        await self.advance(5)
        self.assertEqual(len(self.calls), 1)

    async def test_lenient_canonicalization_and_uebernaechste_occurrence(self):
        # 1. Nested condition.trigger wrapper is canonicalized so _check_occurrence
        #    catches 'übernächsten Mal' with occurrence=3 -> hint occurrence=2.
        wrong_occ = await self.call(
            action="fan.turn_on",
            entity_id=["Fan.Air"],
            condition={
                "occurrence": 3,
                "trigger": {
                    "entity_id": "Switch.Plug",
                    "state": "on",
                    "trigger": "ON_CROSSING",
                },
            },
            turn=("u1", "Beim übernächsten Mal, wenn ich das Fenster öffne, mach den Lüfter an", None),
        )
        self.assertFalse(wrong_occ["ok"], wrong_occ)
        self.assertEqual(wrong_occ["field"], "condition.occurrence", wrong_occ)
        self.assertIn("occurrence=2", wrong_occ.get("hint", ""), wrong_occ)

        # 2. Nested condition.trigger with 'type':'on_crossing' + string occurrence='2' + flat actions[] items (without target:{})
        #    + domain-prefixed action + double-encoded JSON + null/empty optional fields all canonicalize cleanly.
        ok = await self.call(
            actions=[
                {"action": "fan.turn_on", "entity_id": ["Fan.Air"]},
                {"action": "cover.close_cover", "entity_ids": "cover.blind", "area": ""},
            ],
            condition='{"occurrence": "2", "after": null, "trigger": {"entity_id": "Switch.Plug", "state": "on", "type": "ON_CROSSING"}}',
            turn=("u2", "Beim übernächsten Mal, wenn das Fenster aufgeht, mach den Lüfter an und die Jalousie zu", None),
        )
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["status"], "scheduled", ok)
        self.assertEqual(ok["occurrence"], 2)

        # 3. query matching an area name returns a safe corrective hint (never silently broadens),
        #    and 'type' maps cleanly to 'domain'.
        area_miss = await self.call(action="turn_on", query="office")
        self.assertFalse(area_miss["ok"], area_miss)
        self.assertEqual(area_miss["next_action"], "correct_parameters", area_miss)
        self.assertEqual(area_miss["suggested_parameter"], "area", area_miss)
        self.assertIn("area=", area_miss.get("hint", ""), area_miss)

        typed = await self.call("find_entities", area="office", type="Light")
        self.assertTrue(typed["ok"], typed)
        self.assertTrue(all(e["domain"] == "light" for e in typed["entities"]), typed)

        # Catalog-formatted "Area (Floor)" resolves cleanly when the parenthesized suffix matches the area's floor.
        s_floor, *_ = make_fixture(
            {"dynamic_api_v2": True},
            now=lambda: self.now,
            extra=[device("light.bedroom_lamp", "bedroom", area_name="Bedroom", floor_id="second", floor_name="Second")],
        )
        engine_floor = EntityAPI(s_floor)
        await engine_floor.open()
        floor_annotated = await s_floor.call_tool(
            "find_entities", {"area": "Bedroom (Second)", "domain": "light"}, self.caller
        )
        self.assertTrue(floor_annotated["ok"], floor_annotated)
        self.assertEqual([e["entity_id"] for e in floor_annotated["entities"]], ["light.bedroom_lamp"], floor_annotated)
        wrong_floor = await s_floor.call_tool(
            "find_entities", {"area": "Bedroom (First)", "domain": "light"}, self.caller
        )
        self.assertFalse(wrong_floor["ok"], wrong_floor)
        self.assertEqual(wrong_floor["error"], "location_required", wrong_floor)

        # 4. Unavailable target returns explicit unavailable_entities + corrective hint.
        self.set("fan.air", "unavailable")
        unavail = await self.call(action="turn_on", entity_id="fan.air")
        self.assertFalse(unavail["ok"], unavail)
        self.assertEqual(unavail["error"], "no_eligible_targets", unavail)
        self.assertEqual(unavail.get("unavailable_entities"), ["fan.air"], unavail)
        self.assertIn("unavailable", unavail.get("hint", "").lower(), unavail)

    @unittest.skip("Covered by test_dynamic_tools_actions_history; extended/v2 forces parallel_light_actions off")
    async def test_d_extended_preview_batch_preserves_order_and_bounded_concurrency(self):
        """Extended preview (v2) dispatches up to 4 concurrent writes and preserves partial/unverified reporting."""
        recs = [
            device(
                f"light.v2_room_{i}",
                "room",
                area_name="Room",
                source="registry",
                device_id=f"dev-v2-{i}",
                bridge_id=f"bridge-v2-{i}",
            )
            for i in range(8)
        ]
        active = 0
        peak = 0
        gates = {r.entity_id: asyncio.Event() for r in recs}
        entered = {r.entity_id: asyncio.Event() for r in recs}

        class ControlledV2Exec:
            def __init__(self):
                self.calls = []

            async def execute(self, entity_id, domain, action, params, *, user_id=None):
                nonlocal active, peak
                self.calls.append((entity_id, action))
                active += 1
                peak = max(peak, active)
                entered[entity_id].set()
                try:
                    await gates[entity_id].wait()
                finally:
                    active -= 1
                return act_mod.ActionInvocationOutcome(True, True, "off")

        exec_obj = ControlledV2Exec()
        suite, reader, _, _, _ = make_fixture(
            {"dynamic_tool_schema": "standard", "dynamic_action_target_limit": 20, "dynamic_parallel_light_actions": True},
            executor=exec_obj,
            now=lambda: self.now,
            extra=recs,
        )
        for r in recs:
            reader.states[r.entity_id] = tools_mod.LiveEntityState(r.entity_id, "on")
        engine = EntityAPI(suite)
        await engine.open()

        eids = [r.entity_id for r in recs]
        task = asyncio.create_task(suite.call_tool(
            "control_entities",
            {"action": "turn_off", "entity_ids": eids, "group_intent": True},
            self.caller,
            invocation_id="v2-par-8",
        ))
        await asyncio.wait_for(asyncio.gather(*(entered[e].wait() for e in eids[:4])), timeout=1.0)
        self.assertEqual(peak, 4)
        for e in reversed(eids[:4]):
            gates[e].set()
        await asyncio.wait_for(asyncio.gather(*(entered[e].wait() for e in eids[4:])), timeout=1.0)
        for e in reversed(eids[4:]):
            gates[e].set()
        res = await asyncio.wait_for(task, timeout=1.0)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(peak, 4)
        self.assertEqual([r["entity_id"] for r in res["results"]], eids)
        await engine.close()

    async def test_window_history_redundant_german_query_and_capability_recovery(self):
        self.now = datetime(2026, 12, 27, 17, 0, tzinfo=timezone.utc)
        windows = [
            idx_mod.EntityRecord(
                entity_id="binary_sensor.window_kitchen_contact",
                domain="binary_sensor",
                name="Window Kitchen",
                device_class="window",
                area_id="kitchen",
                area_name="Kitchen",
                registry_id="binary_sensor.window_kitchen_contact",
            ),
            idx_mod.EntityRecord(
                entity_id="binary_sensor.window_bedroom_contact",
                domain="binary_sensor",
                name="Window Bedroom",
                device_class="window",
                area_id="bedroom",
                area_name="Bedroom",
                registry_id="binary_sensor.window_bedroom_contact",
            ),
            idx_mod.EntityRecord(
                entity_id="binary_sensor.door_balcony_contact",
                domain="binary_sensor",
                name="Door Balcony",
                device_class="door",
                area_id="living",
                area_name="Livingroom",
                registry_id="binary_sensor.door_balcony_contact",
            ),
        ]
        self.s.index = idx_mod.EntityMetadataIndex(lambda: windows)
        self.s.index.rebuild_sync()
        for r in windows:
            self.set(r.entity_id, "off", friendly_name=r.name, device_class=r.device_class)
            self.reader.exposed.add(r.entity_id)
        provider = FakeHistoryProvider({
            "binary_sensor.window_kitchen_contact": [
                hist_mod.HistorySample("2026-12-27T08:00:00Z", "off"),
                hist_mod.HistorySample("2026-12-27T09:00:00Z", "on"),
                hist_mod.HistorySample("2026-12-27T09:15:00Z", "off"),
            ],
            "binary_sensor.window_bedroom_contact": [
                hist_mod.HistorySample("2026-12-27T08:00:00Z", "off"),
            ],
        })
        self.s.history_service = hist_mod.BoundedHistoryService(
            provider, self.s.policy.config, timezone_name="Europe/Berlin"
        )
        # 1. Redundant German category query alongside device_class="window" resolves all window sensors in 1 round.
        out = await self.call(
            "get_history",
            device_class="window",
            query="Fenster",
            period="today",
            aggregation="count",
            state="on",
        )
        self.assertTrue(out["ok"], out)
        returned_ids = {e["entity_id"] for e in out["entities"]}
        self.assertEqual(
            returned_ids,
            {"binary_sensor.window_kitchen_contact", "binary_sensor.window_bedroom_contact"},
        )
        # 2. Pure German category query without device_class also resolves window sensors for reads.
        out_bare = await self.call(
            "get_history",
            query="Fenster",
            period="today",
            aggregation="count",
            state="on",
        )
        self.assertTrue(out_bare["ok"], out_bare)
        self.assertEqual({e["entity_id"] for e in out_bare["entities"]}, returned_ids)
        # 3. find_entities with action capability='open' on read-only sensors surfaces capability recovery suggestions.
        found = await self.call(
            "find_entities",
            capability="open",
            device_class="window",
            query="Fenster",
            scope="home",
        )
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["entities"], [])
        self.assertIn("omit 'capability'", found.get("hint", ""))
        suggestion_ids = {e["entity_id"] for e in found.get("suggestions", [])}
        self.assertEqual(suggestion_ids, returned_ids)

    async def test_history_count_groups_simultaneous_multi_bulb_events(self):
        self.now = datetime(2026, 12, 27, 17, 0, tzinfo=timezone.utc)
        bulbs = [
            idx_mod.EntityRecord(
                entity_id=f"light.kitchen_ceiling_{i}",
                domain="light",
                name=f"Kitchen Ceiling {i}",
                capabilities=("turn_on", "turn_off"),
                area_id="kitchen",
                area_name="Kitchen",
                registry_id=f"light.kitchen_ceiling_{i}",
            )
            for i in range(1, 5)
        ]
        self.s.index = idx_mod.EntityMetadataIndex(lambda: bulbs)
        self.s.index.rebuild_sync()
        for r in bulbs:
            self.set(r.entity_id, "off", friendly_name=r.name)
            self.reader.exposed.add(r.entity_id)
        # All 4 bulbs turned on together once at 16:59:41 (within 0.3s) and again at 16:59:55.
        provider = FakeHistoryProvider({
            "light.kitchen_ceiling_1": [
                hist_mod.HistorySample("2026-12-27T08:00:00Z", "off"),
                hist_mod.HistorySample("2026-12-27T16:59:41.100000Z", "on"),
                hist_mod.HistorySample("2026-12-27T16:59:48.000000Z", "off"),
                hist_mod.HistorySample("2026-12-27T16:59:55.000000Z", "on"),
            ],
            "light.kitchen_ceiling_2": [
                hist_mod.HistorySample("2026-12-27T08:00:00Z", "off"),
                hist_mod.HistorySample("2026-12-27T16:59:41.200000Z", "on"),
                hist_mod.HistorySample("2026-12-27T16:59:48.100000Z", "off"),
                hist_mod.HistorySample("2026-12-27T16:59:55.200000Z", "on"),
            ],
            "light.kitchen_ceiling_3": [
                hist_mod.HistorySample("2026-12-27T08:00:00Z", "off"),
                hist_mod.HistorySample("2026-12-27T16:59:41.250000Z", "on"),
                hist_mod.HistorySample("2026-12-27T16:59:48.200000Z", "off"),
                hist_mod.HistorySample("2026-12-27T16:59:55.300000Z", "on"),
            ],
            "light.kitchen_ceiling_4": [
                hist_mod.HistorySample("2026-12-27T08:00:00Z", "off"),
                hist_mod.HistorySample("2026-12-27T16:59:41.350000Z", "on"),
                hist_mod.HistorySample("2026-12-27T16:59:48.300000Z", "off"),
                hist_mod.HistorySample("2026-12-27T16:59:55.400000Z", "on"),
            ],
        })
        self.s.history_service = hist_mod.BoundedHistoryService(
            provider, self.s.policy.config, timezone_name="Europe/Berlin"
        )
        out = await self.call(
            "get_history",
            area="Kitchen",
            domain="light",
            period="today",
            aggregation="count",
            state="on",
        )
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["grouped_count"], 2, out)
        self.assertEqual(out["grouped_window_seconds"], 5)
        self.assertIn("do not sum", out.get("note", ""))

    async def test_hybrid_context_order_stays_stable_after_usage_bumps(self):
        snap = self.s.index.snapshot
        visible = lambda _r: True
        p1, _ = self.engine.context(self.caller, "office", False, visible)
        prompt_before, _ = ctx_mod.build_initial_context(
            snap,
            self.s.policy.config,
            self.s.scope,
            is_visible=visible,
            satellite_area_name="Office",
            satellite_area_id="office",
            priority=p1,
        )
        # Controlling an entity bumps its usage score and last_selection, but must not shuffle the directory.
        await self.call(action="turn_on", entity_id="switch.plug")
        p2, _ = self.engine.context(self.caller, "office", False, visible)
        prompt_after, _ = ctx_mod.build_initial_context(
            snap,
            self.s.policy.config,
            self.s.scope,
            is_visible=visible,
            satellite_area_name="Office",
            satellite_area_id="office",
            priority=p2,
        )
        self.assertEqual(prompt_before, prompt_after)

    async def test_whole_home_control_guardrails(self):
        # 1. Single-device utterance with hallucinated scope='home' (domainless or domain-only) is rejected before dispatch.
        rejected = await self.call(
            action="turn_off",
            scope="home",
            turn=("t-tv-1", "macht den Fernseher aus.", None),
        )
        self.assertFalse(rejected["ok"], rejected)
        self.assertEqual(rejected["error"], "broad_scope_mismatch")
        self.assertEqual(rejected["next_action"], "correct_parameters")
        self.assertFalse(rejected["dispatched"])
        self.assertIn("find_entities", rejected.get("hint", ""))
        self.assertFalse(self.calls)

        rejected_domain = await self.call(
            action="turn_off",
            scope="home",
            domain="light",
            turn=("t-tv-2", "macht den Fernseher aus.", None),
        )
        self.assertFalse(rejected_domain["ok"], rejected_domain)
        self.assertEqual(rejected_domain["error"], "broad_scope_mismatch")
        self.assertFalse(self.calls)

        # 2. Explicit all-lights utterance with scope='home' + domain='light' executes immediately without extra confirmation.
        all_lights = await self.call(
            action="turn_off",
            scope="home",
            domain="light",
            turn=("t-all-lights", "Mach alle Lichter aus", None),
        )
        self.assertTrue(all_lights["ok"], all_lights)
        self.assertTrue(self.calls)
        self.assertTrue(all(c[0].startswith("light.") for c in self.calls))
        self.calls.clear()

        # 3. Domainless whole-home turn-off matching explicit "alles" requires confirmation before multi-domain/multi-room blast.
        pending = await self.call(
            action="turn_off",
            scope="home",
            turn=("t-all-1", "Mach alles aus", None),
        )
        self.assertFalse(pending["ok"], pending)
        self.assertEqual(pending["status"], "pending_confirmation")
        self.assertFalse(self.calls)

        # 4. Confirming on the next turn ("Ja") bypasses whole-home phrasing re-check and executes cleanly.
        confirmed = await self.call(
            action="turn_off",
            scope="home",
            turn=("t-all-2", "Ja", "t-all-1"),
        )
        self.assertTrue(confirmed["ok"], confirmed)
        self.assertGreater(len(self.calls), 1)
        self.assertIn("fan.air", {c[0] for c in self.calls})
        self.calls.clear()

        # 5. Follow-up approval inherits whole-home intent from recent user turns in the same conversation.
        follow_up = await self.call(
            action="turn_on",
            scope="home",
            domain="light",
            turn=(
                "t-follow-2",
                "Du sollst nicht mehr nachfragen, du sollst bitte einfach machen.",
                "t-follow-1",
                ("Kannst du die Lichter im ganzen Haus spannender gestalten?",),
            ),
        )
        self.assertTrue(follow_up["ok"], follow_up)
        self.assertTrue(self.calls)
        self.calls.clear()

        # 6. Unrelated single-device utterance is still rejected even when an earlier turn mentioned the whole home.
        unrelated = await self.call(
            action="turn_off",
            scope="home",
            domain="light",
            turn=(
                "t-follow-3",
                "Mach den Fernseher bitte aus.",
                "t-follow-2",
                ("Kannst du die Lichter im ganzen Haus spannender gestalten?",),
            ),
        )
        self.assertFalse(unrelated["ok"], unrelated)
        self.assertEqual(unrelated["error"], "broad_scope_mismatch")
        self.assertFalse(self.calls)

    async def test_invalid_choice_returns_allowed_values_and_broad_scope_skips_incapable_lights(self):
        # Mix a color+effect light with a brightness-only light (like an Echo Spot screen).
        self.set(
            "light.desk_lamp",
            "on",
            supported_color_modes=["color_temp", "xy"],
            effect_list=["blink", "breathe", "colorloop", "cosmos", "opal"],
        )
        self.set(
            "light.living_1",
            "on",
            supported_color_modes=["brightness"],
            effect_list=None,
        )

        # 1. Invalid effect on a single light returns allowed_values so the model doesn't guess blind.
        bad_single = await self.call(
            entity_id="light.desk_lamp",
            action="turn_on",
            params={"effect": "color_cycle"},
        )
        self.assertFalse(bad_single["ok"], bad_single)
        self.assertEqual(bad_single["error"], "invalid_choice")
        self.assertEqual(bad_single["field"], "effect")
        self.assertIn("colorloop", bad_single.get("allowed_values", []))
        self.assertIn("cosmos", bad_single.get("allowed_values", []))

        # 2. Broad-scope whole-home invalid effect still surfaces invalid_choice + allowed_values (not just unsupported_capability).
        bad_home = await self.call(
            scope="home",
            domain="light",
            action="turn_on",
            params={"effect": "color_cycle"},
            turn=("t-eff-1", "Mach alle Lichter im ganzen Haus dynamisch", None),
        )
        self.assertFalse(bad_home["ok"], bad_home)
        self.assertEqual(bad_home["error"], "invalid_choice")
        self.assertIn("colorloop", bad_home.get("allowed_values", []))
        self.assertFalse(self.calls)

        # 3. Broad-scope whole-home color or effect skips brightness-only lights instead of aborting capable color lights.
        home_color = await self.call(
            scope="home",
            domain="light",
            action="turn_on",
            params={"effect": "colorloop"},
            turn=("t-eff-2", "Mach alle Lichter im ganzen Haus auf colorloop", None),
        )
        self.assertEqual(home_color["status"], "partial", home_color)
        called_ids = {c[0] for c in self.calls}
        self.assertIn("light.desk_lamp", called_ids)
        self.assertNotIn("light.living_1", called_ids)
        skipped_rows = [r for r in home_color["results"] if r.get("status") == "skipped"]
        self.assertTrue(any(r["entity_id"] == "light.living_1" for r in skipped_rows), skipped_rows)

    async def test_extended_compact_schema_help_and_context(self):
        from local_first_ai_gateway.dynamic_entities.contract import (
            COMPACT_DESCRIPTIONS,
            DESCRIPTIONS,
            TOOL_HELP_TOPICS,
            compact_specs,
        )

        # Config resolution: extended_compact enables v2 and disables v1 parallel light actions.
        cfg = scope_mod.DynamicEntitiesConfig.from_options(
            {"dynamic_tool_schema": "extended_compact", "dynamic_parallel_light_actions": True, "dynamic_history_enabled": True}
        )
        self.assertTrue(cfg.v2)
        self.assertEqual(cfg.tool_schema, "extended_compact")
        self.assertFalse(cfg.parallel_light_actions)

        # Full extended does NOT expose get_tool_help.
        self.assertNotIn("get_tool_help", self.engine.names())
        unavail = await self.call("get_tool_help", topic="control_advanced")
        self.assertFalse(unavail["ok"])
        self.assertEqual(unavail["error"], "tool_unavailable")

        # Build a compact v2 fixture.
        compact_suite, compact_reader, compact_exec, *_ = make_fixture(
            {"dynamic_tool_schema": "extended_compact", "dynamic_action_target_limit": 100, "dynamic_history_enabled": True},
            now=lambda: self.now,
            extra=[
                device("fan.air"),
                device("binary_sensor.front_door", "hall", device_class="door"),
            ],
        )
        compact_reader.states["fan.air"] = tools_mod.LiveEntityState("fan.air", "off")
        compact_reader.states["binary_sensor.front_door"] = tools_mod.LiveEntityState("binary_sensor.front_door", "off")
        compact_calls = []

        async def compact_execute(eid, domain, action, params, *, user_id=None):
            compact_calls.append((eid, action, params))
            return act_mod.ActionInvocationOutcome(True, True, "on" if action == "turn_on" else "off")

        compact_exec.execute = compact_execute
        compact_engine = EntityAPI(compact_suite, storage=Store())
        await compact_engine.open()

        self.assertIn("get_tool_help", compact_engine.names())
        self.assertEqual(set(compact_engine.names()), set(compact_specs()))
        self.assertEqual(set(compact_engine.names()), set(COMPACT_DESCRIPTIONS))
        self.assertTrue({"state", "at"} <= compact_specs()["get_history"].keys())
        self.assertTrue({"device_class", "group_by"} <= compact_specs()["summarize_states"].keys())
        self.assertTrue({"scope", "reference", "transition", "condition", "actions"} <= compact_specs()["control"].keys())
        self.assertTrue({"delay_seconds", "execute_at"} <= compact_specs()["manage_schedules"].keys())
        self.assertTrue({"snapshot_id", "name", "target"} <= compact_specs()["undo"].keys())

        # Verify compact specs are substantially smaller than full extended specs.
        full_specs = contract()[1]
        full_param_count = sum(len(full_specs[n]) for n in DESCRIPTIONS)
        compact_param_count = sum(len(compact_specs()[n]) for n in compact_engine.names())
        self.assertLess(compact_param_count, full_param_count * 0.4)

        # All official topics and forgiving aliases succeed without tainting.
        for topic in TOOL_HELP_TOPICS:
            res = await compact_suite.call_tool("get_tool_help", {"topic": topic}, self.caller)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["topic"], topic)
            self.assertNotIn(TAINT_KEY, res)

        for alias, expected in (
            ("condition", "control_advanced"),
            ("batch", "control_advanced"),
            ("get_history", "history"),
            ("snapshot", "undo"),
            ("manage_schedules", "schedules"),
            ("selectors", "filters"),
        ):
            res = await compact_suite.call_tool("get_tool_help", {"topic": alias}, self.caller)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["topic"], expected)

        fallback = await compact_suite.call_tool("get_tool_help", {"topic": "something_else"}, self.caller)
        self.assertTrue(fallback["ok"])
        self.assertEqual(set(fallback["available_topics"]), set(TOOL_HELP_TOPICS))

        # Static instructions for extended_compact are shorter than extended and point to get_tool_help.
        snap = compact_suite.index.snapshot
        visible = lambda _r: True
        for lang in ("en", "de"):
            ext_prompt, _ = ctx_mod.build_static_instructions(
                snap, self.s.policy.config, self.s.scope, is_visible=visible, language=lang
            )
            cmp_prompt, _ = ctx_mod.build_static_instructions(
                snap, compact_suite.policy.config, compact_suite.scope, is_visible=visible, language=lang
            )
            self.assertIn("get_tool_help", cmp_prompt)
            self.assertNotIn("get_tool_help", ext_prompt)
            self.assertLess(len(cmp_prompt), len(ext_prompt))

        # Advanced conditional control still works seamlessly via dict passthrough on extended_compact.
        cond_res = await compact_suite.call_tool(
            "control",
            {
                "entity_id": "fan.air",
                "action": "turn_on",
                "condition": {"entity_id": "binary_sensor.front_door", "state": "open", "trigger": "on_crossing"},
            },
            self.caller,
            invocation_id="cmp-cond-1",
        )
        self.assertTrue(cond_res["ok"], cond_res)
        self.assertIn("job_id", cond_res)

    async def test_lenient_canonicalization_and_self_healing_hints(self):
        # 1. Selector & command aliases: room -> area, service -> action, brightness -> brightness_pct, params hoisting.
        res = await self.call(
            "control",
            room="office",
            domain="light",
            service="light.turn_on",
            params={"brightness_pct": "65"},
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.calls[-1][0], "light.desk_lamp")
        self.assertEqual(self.calls[-1][2].get("brightness_pct"), 65)

        delayed_res = await self.call(
            "control",
            entity="fan.air",
            service="fan.turn_on",
            params={"delay_seconds": "30"},
        )
        self.assertTrue(delayed_res["ok"], delayed_res)
        self.assertIn("job_id", delayed_res)

        # 2. Condition aliases + hoisting for_seconds out of condition.
        self.set("sensor.heat", "21", unit_of_measurement="°C")
        cond_res = await self.call(
            "control",
            entity="fan.air",
            action="turn_on",
            condition={"sensor": "sensor.heat", "above": "25", "unit": "°C", "for_seconds": "10", "count": "1"},
        )
        self.assertTrue(cond_res["ok"], cond_res)
        job_id = cond_res["job_id"]

        # 3. manage_schedules aliases: action="delete", id=job_id -> operation="cancel", job_id=job_id.
        cancel_res = await self.call("manage_schedules", action="delete", id=job_id)
        self.assertTrue(cancel_res["ok"], cancel_res)

        # 4. Single dict passed to actions is wrapped into a list.
        batch_res = await self.call(
            "control",
            actions={"entity_id": "fan.air", "service": "turn_on"},
        )
        self.assertTrue(batch_res["ok"], batch_res)
        self.assertEqual(self.calls[-1][0], "fan.air")

        # 5. summarize_states aliases: metric="avg" -> aggregation="average".
        sum_res = await self.call("summarize_states", metric="avg", domain="sensor", device_class="temperature")
        self.assertTrue(sum_res["ok"], sum_res)

        # 6. undo aliases: action="save" + flat selector wrapped into target, then action="rollback".
        cap_res = await self.call("undo", action="save", name="Desk", entity_id="fan.air")
        self.assertTrue(cap_res["ok"], cap_res)
        self.assertIn("snapshot_id", cap_res)
        disc_res = await self.call("undo", action="remove", id=cap_res["snapshot_id"])
        self.assertTrue(disc_res["ok"], disc_res)

        # 7. get_history aliases: range -> period (including space/hyphen normalization), metric -> aggregation.
        from local_first_ai_gateway.dynamic_entities.contract import canonicalize_arguments

        self.assertEqual(
            canonicalize_arguments("get_history", {"entity": "sensor.heat", "range": "last week"})["period"],
            "last_week",
        )
        hist_res = await self.call("get_history", entity="sensor.heat", lookback_hours="6", metric="summary")
        self.assertEqual(hist_res["aggregation"], "summary")
        self.assertEqual(hist_res["interval_hours"], 6.0)
        self.assertEqual(hist_res["entities"][0]["entity_id"], "sensor.heat")

        # 8. Self-healing corrective hints on genuinely missing/invalid arguments.
        bad_hist = await self.call("get_history", period="today")
        self.assertFalse(bad_hist["ok"])
        self.assertIn("selector", bad_hist.get("hint", ""))

        bad_sum = await self.call("summarize_states", domain="light")
        self.assertFalse(bad_sum["ok"])
        self.assertIn("aggregation", bad_sum.get("hint", ""))

        bad_sched = await self.call("manage_schedules", operation="reschedule", job_id="x")
        self.assertFalse(bad_sched["ok"])
        self.assertIn("delay_seconds", bad_sched.get("hint", ""))

        bad_undo = await self.call("undo", operation="capture", name="NoTarget")
        self.assertFalse(bad_undo["ok"])
        self.assertIn("target", bad_undo.get("hint", ""))

        bad_for = await self.call("control", entity_id="fan.air", action="turn_on", for_seconds=10)
        self.assertFalse(bad_for["ok"])
        self.assertIn("condition", bad_for.get("hint", ""))

        bad_extra = await self.call("control", entity_id="fan.air", action="turn_on", bogus_field=123)
        self.assertFalse(bad_extra["ok"])
        self.assertIn("get_tool_help", bad_extra.get("hint", ""))

    async def test_per_profile_tool_schema_overrides(self):
        # Global extended, voice & interactive -> extended_compact, background -> simple, eventually -> inherit (extended).
        suite, reader, executor, *_ = make_fixture(
            {
                "dynamic_tool_schema": "extended",
                "dynamic_tool_schema_voice": "extended_compact",
                "dynamic_tool_schema_balanced": "extended_compact",
                "dynamic_tool_schema_background": "simple",
                "dynamic_tool_schema_eventually": "inherit",
                "dynamic_history_enabled": True,
            },
            now=lambda: self.now,
            extra=[device("fan.air")],
        )
        reader.states["fan.air"] = tools_mod.LiveEntityState("fan.air", "off")
        engine = EntityAPI(suite, storage=Store())
        await engine.open()

        cfg = suite.policy.config
        self.assertTrue(cfg.v2)
        self.assertEqual(cfg.profile_tool_schemas["voice"], "extended_compact")
        self.assertEqual(cfg.profile_tool_schemas["interactive"], "extended_compact")
        self.assertEqual(cfg.profile_tool_schemas["background"], "simple")
        self.assertNotIn("eventually", cfg.profile_tool_schemas)

        voice_caller = replace(self.caller, agent_model="gateway-voice:latest")
        balanced_caller = replace(self.caller, agent_model="gateway-balanced:latest")
        eventually_caller = replace(self.caller, agent_model="gateway-eventually:latest")
        bg_caller = replace(self.caller, agent_model="gateway-background:latest")

        self.assertEqual(cfg.tool_schema_for_caller(voice_caller), "extended_compact")
        self.assertEqual(cfg.tool_schema_for_caller(balanced_caller), "extended_compact")
        self.assertEqual(cfg.tool_schema_for_caller(eventually_caller), "extended")
        self.assertEqual(cfg.tool_schema_for_caller(bg_caller), "simple")

        # Tool visibility per profile: voice gets get_tool_help, eventually gets full v2 without get_tool_help, background gets v1.
        self.assertIn("get_tool_help", suite.available_tool_names(voice_caller))
        self.assertNotIn("get_tool_help", suite.available_tool_names(eventually_caller))
        self.assertIn("control", suite.available_tool_names(eventually_caller))
        self.assertIn("control_entities", suite.available_tool_names(bg_caller))
        self.assertNotIn("control", suite.available_tool_names(bg_caller))

        # get_tool_help works for voice/balanced (extended_compact) and is unavailable for eventually (extended).
        voice_help = await suite.call_tool("get_tool_help", {"topic": "control_advanced"}, voice_caller)
        self.assertTrue(voice_help["ok"], voice_help)
        ev_help = await suite.call_tool("get_tool_help", {"topic": "control_advanced"}, eventually_caller)
        self.assertFalse(ev_help["ok"])
        self.assertEqual(ev_help["error"], "tool_unavailable")

        # Mixed v1 + v2: background caller (simple v1) can call search_entities on the same suite.
        bg_search = await suite.call_tool("search_entities", {"query": "air"}, bg_caller)
        self.assertTrue(bg_search["ok"], bg_search)
        self.assertTrue(any(m["entity_id"] == "fan.air" for m in bg_search["matches"]))

    async def test_extra_lenient_canonicalizations(self):
        # 1. Unwrap {"arguments": {...}}, parse "%", "K", "m" durations, German domain word, and implicit turn_on.
        res = await self.call(
            "control",
            arguments={
                "room": "office",
                "domain": "Lichter",
                "brightness": "40%",
                "kelvin": "2700K",
            },
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.calls[-1][0], "light.desk_lamp")
        self.assertEqual(self.calls[-1][1], "turn_on")
        self.assertEqual(self.calls[-1][2].get("brightness_pct"), 40)
        self.assertEqual(self.calls[-1][2].get("color_temp_kelvin"), 2700)

        # 2. Implicit action on dim / relative_brightness_pct with "%" and "5m" delay.
        rel = await self.call(
            "control",
            entity_id="fan.air",
            action="on",
            delay="5m",
            off_after_seconds="10 min",
        )
        self.assertTrue(rel["ok"], rel)
        self.assertIn("job_id", rel)

        # 3. Cover verb synonym: "close" -> "close_cover" on cover target.
        cov = await self.call("control", entity_id="cover.blind", action="close")
        self.assertTrue(cov["ok"], cov)
        self.assertEqual(self.calls[-1][1], "close_cover")

        # 4. Operator-style numeric condition + trigger synonym ("crossing").
        op_cond = await self.call(
            "control",
            entity_id="fan.air",
            action="turn_on",
            condition={"entity_id": "sensor.heat", "operator": ">", "value": "24", "unit": "°C", "trigger": "crossing"},
        )
        self.assertTrue(op_cond["ok"], op_cond)

        # 5. Scalar & list exclude on scope='home' light turn_off.
        self.calls.clear()
        excl = await self.call(
            "control",
            domain="lights",
            scope="home",
            exclude=["light.desk_lamp", "light.living_1"],
            action="off",
        )
        self.assertTrue(excl["ok"], excl)
        self.assertEqual({c[0] for c in self.calls}, {"light.kitchen_ceil", "light.living_2"})

        # 6. Boolean state + order synonym on get_states.
        st = await self.call("get_states", domain="lights", state=False, order="descending")
        self.assertTrue(st["ok"], st)


if __name__ == "__main__":
    unittest.main(verbosity=2)
