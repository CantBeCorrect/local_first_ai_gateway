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
            (dict(aggregation="duration"), "state"),
            (dict(aggregation="state_at", period="today"), "at"),
            (dict(aggregation="transitions", end="2026-12-01T00:00:00Z"), "end"),
            (dict(aggregation="summary", compare_end="2026-12-01T00:00:00Z"), "compare_start"),
            (dict(aggregation="overview"), "aggregation"),
            (dict(aggregation="last_occurrence", hours=-1), "hours"),
        ]:
            out = await self.call("get_history", entity_id="light.desk_lamp", **args)
            self.assertEqual(out["field"], field, out)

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
                self.assertGreater(counts[-1], 70)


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

        bad_batch = await self.call("control", actions=[{"entity_id": "fan.air", "action": "turn_on"}])
        self.assertFalse(bad_batch["ok"])
        self.assertIn("target:{...}", bad_batch.get("hint", ""))

        # Natural voice confirmation phrases succeed while caveats/negations remain rejected
        self.turn = ("t1", "Turn off safe switch", None)
        pending = await self.call(action="turn_off", entity_id="switch.safe")
        self.assertEqual(pending.get("status"), "pending_confirmation")
        self.turn = ("t2", "Ja, mach das!", "t1")
        approved = await self.call(action="turn_off", entity_id="switch.safe")
        self.assertTrue(approved["ok"])

        self.turn = ("t3", "Turn on safe switch", "t2")
        pending2 = await self.call(action="turn_on", entity_id="switch.safe")
        self.assertEqual(pending2.get("status"), "pending_confirmation")
        self.turn = ("t4", "Ja, aber mach es nicht", "t3")
        rejected = await self.call(action="turn_on", entity_id="switch.safe")
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error"], "confirmation_cancelled")

        # Active schedule count appears in context() hint when pending schedules exist
        _, hint_before = self.engine.context(self.caller, "office", False, lambda _r: True)
        self.assertNotIn("pending_schedules", hint_before)
        sched = await self.call(action="turn_on", entity_id="fan.air", delay_seconds=120)
        self.assertTrue(sched["ok"])
        _, hint_after = self.engine.context(self.caller, "office", False, lambda _r: True)
        self.assertIn("pending_schedules: 1", hint_after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
