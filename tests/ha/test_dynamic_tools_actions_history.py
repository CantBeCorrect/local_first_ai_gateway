"""Pure tests for dynamic tools, safe native action delegation, replay guard, history, and presence."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG_DIR = ROOT / "custom_components" / "local_first_ai_gateway"


def _load_dynamic_entities():
    top = sys.modules.setdefault("local_first_ai_gateway", types.ModuleType("local_first_ai_gateway"))
    top.__path__ = [str(PKG_DIR)]
    sub = sys.modules.setdefault("local_first_ai_gateway.dynamic_entities", types.ModuleType("local_first_ai_gateway.dynamic_entities"))
    sub.__path__ = [str(PKG_DIR / "dynamic_entities")]
    for mod_name in ("scope", "presence", "index", "metrics", "ranking", "context", "actions", "schedules", "history", "tools"):
        full = f"local_first_ai_gateway.dynamic_entities.{mod_name}"
        if full not in sys.modules:
            spec = importlib.util.spec_from_file_location(full, PKG_DIR / "dynamic_entities" / f"{mod_name}.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[full] = mod
            spec.loader.exec_module(mod)


_load_dynamic_entities()
scope_mod = sys.modules["local_first_ai_gateway.dynamic_entities.scope"]
pres_mod = sys.modules["local_first_ai_gateway.dynamic_entities.presence"]
idx_mod = sys.modules["local_first_ai_gateway.dynamic_entities.index"]
metrics_mod = sys.modules["local_first_ai_gateway.dynamic_entities.metrics"]
act_mod = sys.modules["local_first_ai_gateway.dynamic_entities.actions"]
hist_mod = sys.modules["local_first_ai_gateway.dynamic_entities.history"]
tools_mod = sys.modules["local_first_ai_gateway.dynamic_entities.tools"]
ctx_mod = sys.modules["local_first_ai_gateway.dynamic_entities.context"]
from local_first_ai_gateway.dynamic_entities.lights import LightPrograms
from local_first_ai_gateway.dynamic_entities.schedules import ScheduledActions


class FakeStateReader:
    def __init__(self, states, exposed=None, readable=None, controllable=None, device_areas=None, presence=None):
        self.states = states
        self.exposed = set(exposed if exposed is not None else states.keys())
        self.readable = readable
        self.controllable = controllable
        self.device_areas = device_areas or {}
        self.presence = presence

    def is_exposed(self, assistant, entity_id):
        return entity_id in self.exposed

    def can_read(self, user_id, entity_id):
        if self.readable is None:
            return True
        return entity_id in self.readable

    def can_control(self, user_id, entity_id):
        if self.controllable is None:
            return True
        return entity_id in self.controllable

    def get_state(self, entity_id):
        return self.states.get(entity_id)

    def area_for_device(self, device_id):
        return self.device_areas.get(device_id, (None, None))

    def presence_reading(self, entity_id, confidence_entity):
        return self.presence


class FakeExecutor:
    def __init__(self, fail_mode=None):
        self.calls = []
        self.fail_mode = fail_mode

    async def execute(self, entity_id, domain, action, params, *, user_id=None):
        self.calls.append((entity_id, domain, action, params, user_id))
        if self.fail_mode == "raise":
            raise RuntimeError("upstream service timeout")
        if self.fail_mode == "cancel":
            raise asyncio.CancelledError()
        if self.fail_mode == "unverified":
            return act_mod.ActionInvocationOutcome(True, False, None)
        return act_mod.ActionInvocationOutcome(True, True, "on")


class FakeHistoryProvider:
    def __init__(self, data=None, fail=None, delay=0.0):
        self.data = data or {}
        self.fail = fail
        self.delay = delay
        self.calls = []

    async def fetch_history(self, entity_ids, start, end, *, attribute):
        self.calls.append((entity_ids, start, end, attribute))
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        if self.fail == "unavailable":
            raise hist_mod.RecorderUnavailableError("down")
        return {eid: self.data.get(eid, []) for eid in entity_ids}


def make_fixture(options=None, history_provider=None, executor=None, now=None, extra=()):
    records = [
        idx_mod.EntityRecord(entity_id="light.desk_lamp", domain="light", name="Schreibtischlampe", area_id="office", area_name="Büro"),
        idx_mod.EntityRecord(entity_id="light.living_1", domain="light", name="Stehlampe", area_id="living", area_name="Wohnzimmer"),
        idx_mod.EntityRecord(entity_id="light.living_2", domain="light", name="Deckenlampe", area_id="living", area_name="Wohnzimmer"),
        idx_mod.EntityRecord(entity_id="light.kitchen_ceil", domain="light", name="Deckenlampe", area_id="kitchen", area_name="Küche"),
        idx_mod.EntityRecord(entity_id="binary_sensor.window_office", domain="binary_sensor", name="Bürofenster", device_class="window", area_id="office", area_name="Büro"),
        idx_mod.EntityRecord(entity_id="sensor.office_temp", domain="sensor", name="Temperatur Büro", device_class="temperature", area_id="office", area_name="Büro"),
        idx_mod.EntityRecord(entity_id="sensor.energy_kwh", domain="sensor", name="Hausverbrauch", device_class="energy", area_id="office", area_name="Büro"),
        idx_mod.EntityRecord(entity_id="lock.front_door", domain="lock", name="Haustür", area_id="hall", area_name="Flur"),
        idx_mod.EntityRecord(entity_id="script.evening_routine", domain="script", name="Abendroutine", area_id="living", area_name="Wohnzimmer"),
        idx_mod.EntityRecord(
            entity_id="light.all_group",
            domain="light",
            name="Mixed Group",
            area_id="hall",
            area_name="Flur",
            is_group=True,
            group_member_ids=("light.living_1", "light.priv_member"),
        ),
        idx_mod.EntityRecord(entity_id="light.priv_member", domain="light", name="Geheimes Schlafzimmerlicht", area_id="bedroom"),
    ]
    records.extend(extra)
    states = {
        r.entity_id: tools_mod.LiveEntityState(
            r.entity_id,
            "21.5" if r.entity_id == "sensor.office_temp" else ("on" if r.domain == "light" else "open"),
            "2026-12-10T00:00:00Z",
            {"unit_of_measurement": "°C", "access_token": "SECRET_ATTR_MUST_NOT_LEAK", "brightness": 128},
        )
        for r in records
    }
    cfg = scope_mod.DynamicEntitiesConfig.from_options({
        "dynamic_entity_api_enabled": True,
        "dynamic_private_entities": ["light.priv_member"],
        "dynamic_action_target_limit": 2,
        **(options or {}),
    })
    index = idx_mod.EntityMetadataIndex(lambda: records)
    index.rebuild_sync()
    policy = scope_mod.ScopePolicy(cfg)
    reader = FakeStateReader(states, device_areas={"dev-office": ("office", "Büro")})
    exec_obj = executor or FakeExecutor()
    guard = act_mod.ActionReplayGuard()
    ctrl = act_mod.ActionController(exec_obj, guard)
    hist = hist_mod.BoundedHistoryService(history_provider or FakeHistoryProvider(), cfg)
    metrics = metrics_mod.MetricsRecorder()
    suite = tools_mod.DynamicToolSuite(
        scope=scope_mod.ScopeKind.PUBLIC,
        policy=policy,
        index=index,
        state_reader=reader,
        action_controller=ctrl,
        history_service=hist,
        metrics=metrics,
        now_provider=now,
    )
    return suite, reader, exec_obj, hist, metrics


class TimedLightTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.suite, self.reader, self.executor, _, _ = make_fixture()
        self.tasks = []
        self.entity_id = "light.desk_lamp"
        self.reader.states[self.entity_id] = tools_mod.LiveEntityState(
            self.entity_id, "on",
            attributes={"brightness": 200, "rgb_color": [255, 0, 0], "supported_color_modes": ["rgb"]},
        )
        self.caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", user_id="ha-test")

        def create_task(coro, name):
            task = asyncio.create_task(coro, name=name)
            self.tasks.append(task)
            return task

        self.programs = LightPrograms(
            self.executor, self.reader.get_state, lambda key, value: tuple(value), create_task
        )
        self.suite.action_controller = act_mod.ActionController(self.executor, light_programs=self.programs)

    async def asyncTearDown(self):
        self.programs.close()
        await asyncio.gather(*self.tasks)

    async def control(self, action, **args):
        return await self.suite.call_tool(
            "control_entities", {"action": action, "entity_id": self.entity_id, **args}, self.caller
        )

    async def test_fades_end_at_level_color_and_off(self):
        result = await self.control("turn_on", brightness_pct=20, transition=0.65)
        self.assertEqual(result["results"][0]["status"], "running")
        await asyncio.wait_for(self.tasks[-1], 2)
        calls = self.executor.calls
        self.assertTrue(any(51 < call[3].get("brightness", 0) < 200 for call in calls[:-1]))
        self.assertEqual(calls[-1][3], {"brightness_pct": 20, "transition": 0})

        self.executor.calls.clear()
        await self.control("turn_on", params={"rgb_color": [0, 0, 255], "transition": 0.65})
        await asyncio.wait_for(self.tasks[-1], 2)
        self.assertTrue(any(0 < call[3]["rgb_color"][2] < 255 for call in calls[:-1]))
        self.assertEqual(calls[-1][3], {"rgb_color": [0, 0, 255], "transition": 0})

        self.executor.calls.clear()
        await self.control("turn_off", transition=0.65)
        await asyncio.wait_for(self.tasks[-1], 2)
        self.assertTrue(any(call[2] == "turn_on" and 0 < call[3]["brightness"] < 200 for call in calls[:-1]))
        self.assertEqual(calls[-1], (self.entity_id, "light", "turn_off", {"transition": 0}, "ha-test"))

    async def test_delays_and_hold_send_instant_services(self):
        result = await self.control("turn_on", delay_seconds=0.03, off_after_seconds=0.03)
        self.assertEqual(result["results"][0]["status"], "scheduled")
        self.assertEqual(self.executor.calls, [])
        await asyncio.wait_for(self.tasks[-1], 2)
        self.assertEqual([(call[2], call[3]) for call in self.executor.calls], [
            ("turn_on", {"transition": 0}), ("turn_off", {"transition": 0}),
        ])

        self.executor.calls.clear()
        await self.control("turn_on", params='{"rgb_color":[0,0,255],"delay_seconds":0.03}')
        self.assertEqual(self.executor.calls, [])
        await asyncio.wait_for(self.tasks[-1], 2)
        self.assertEqual([call[3] for call in self.executor.calls], [{"rgb_color": [0, 0, 255], "transition": 0}])

    async def test_delayed_german_color_name_uses_home_assistant_color(self):
        result = await self.suite.call_tool("control_entities", {
            "action": "turn_on", "query": "Schreibtischlampe", "domain": "light",
            "color_name": "Türkis", "delay_seconds": 0.03,
        }, self.caller)
        self.assertEqual(result["results"][0]["status"], "scheduled")
        await asyncio.wait_for(self.tasks[-1], 2)
        self.assertEqual(self.executor.calls[-1][3], {"color_name": "turquoise", "transition": 0})

    async def test_delayed_fade_on_starts_low_and_reaches_the_requested_level(self):
        self.reader.states[self.entity_id] = tools_mod.LiveEntityState(
            self.entity_id, "off", attributes={"supported_color_modes": ["rgb"]},
        )
        result = await self.control("turn_on", brightness_pct=20, transition=0.36, delay_seconds=0.03)
        self.assertEqual(result["results"][0]["status"], "scheduled")
        self.assertEqual(self.executor.calls, [])
        await asyncio.wait_for(self.tasks[-1], 2)
        self.assertEqual(self.executor.calls[0][3], {"brightness": 1, "transition": 0})
        self.assertEqual(self.executor.calls[-1][3], {"brightness": 51, "transition": 0})

    async def test_pending_action_survives_immediate_action_and_stop_cancels_pending(self):
        result = await self.control("turn_off", delay_seconds=3600)
        self.assertEqual(result["results"][0]["status"], "scheduled")
        scheduled = self.tasks[-1]
        immediate = await self.control("turn_on")
        self.assertTrue(immediate["ok"])
        self.assertFalse(scheduled.done())
        stopped = await self.control("stop_light_effect")
        self.assertEqual(stopped["results"][0]["status"], "cancelled")
        await asyncio.wait_for(scheduled, 2)
        self.assertEqual([call[2] for call in self.executor.calls], ["turn_on"])

    async def test_delayed_action_rechecks_live_permissions(self):
        await self.control("turn_off", delay_seconds=0.03)
        self.reader.controllable = set()
        await asyncio.wait_for(self.tasks[-1], 2)
        self.assertEqual(self.executor.calls, [])

    async def test_delayed_relative_fade_and_earlier_rainbow_share_a_light(self):
        fade = await self.control("turn_on", delay_seconds=0.35, transition=0.55, relative_brightness_pct=-10)
        rainbow = await self.control("rainbow", delay_seconds=0.03, cycle_seconds=1.1)
        self.assertEqual(fade["results"][0]["status"], "scheduled")
        self.assertEqual(rainbow["results"][0]["status"], "scheduled")
        self.assertEqual(self.executor.calls, [])

        await asyncio.sleep(.2)
        self.assertEqual(self.executor.calls[0][3]["hs_color"], [0, 100])
        self.reader.states[self.entity_id] = tools_mod.LiveEntityState(
            self.entity_id, "on",
            attributes={"brightness": 100, "rgb_color": [255, 0, 0], "supported_color_modes": ["rgb"]},
        )
        await asyncio.wait_for(self.tasks[0], 2)
        brightness_frames = [call[3] for call in self.executor.calls if "brightness" in call[3]]
        self.assertEqual(brightness_frames[-1], {"brightness": 90, "transition": 0})
        self.assertTrue(all("hs_color" not in frame for frame in brightness_frames))

        hue_writes = sum("hs_color" in call[3] for call in self.executor.calls)
        await asyncio.sleep(.25)
        self.assertGreater(sum("hs_color" in call[3] for call in self.executor.calls), hue_writes)
        self.assertFalse(self.tasks[1].done())

    async def test_delayed_actions_on_the_same_channel_wait_until_their_start(self):
        await self.control("turn_on", delay_seconds=0.12, brightness_pct=20)
        await self.control("turn_on", delay_seconds=0.03, brightness_pct=50)
        await asyncio.wait_for(asyncio.gather(*self.tasks), 2)
        self.assertEqual([call[3]["brightness_pct"] for call in self.executor.calls], [50, 20])

    async def test_delayed_toggle_and_scheduled_stop(self):
        await self.control("toggle", delay_seconds=0.03)
        await self.control("stop_light_effect", delay_seconds=0.13)
        await self.control("rainbow", delay_seconds=1, cycle_seconds=27 * 60)
        await asyncio.wait_for(asyncio.gather(*self.tasks), 2)
        self.assertEqual([call[2] for call in self.executor.calls], ["toggle"])

    async def test_rainbow_repeats_and_can_be_stopped(self):
        started = await self.control("rainbow", cycle_seconds=1.1)
        self.assertEqual(started["results"][0]["status"], "running")
        await asyncio.sleep(1.35)
        hues = [call[3]["hs_color"][0] for call in self.executor.calls]
        self.assertEqual(hues[0], 0)
        self.assertTrue(any(hue > 270 for hue in hues))
        self.assertTrue(any(next_hue < hue for hue, next_hue in zip(hues, hues[1:])))
        result = await self.control("stop_light_effect")
        self.assertEqual(result["results"][0]["status"], "cancelled")
        await asyncio.wait_for(self.tasks[-1], 2)
        self.assertEqual(len(self.executor.calls), len(hues))

    async def test_invalid_timing_cannot_fall_back_to_immediate_power(self):
        for action, args in (
            ("turn_off", {"delay_seconds": -1}),
            ("turn_off", {"transition": float("inf")}),
            ("turn_off", {"params": "{bad json}"}),
            ("turn_off", {"transition": 10, "params": {"transition": 5}}),
            ("rainbow", {}),
            ("turn_on", {"relative_brightness_pct": -101}),
            ("turn_on", {"brightness_pct": 20, "relative_brightness_pct": -10}),
        ):
            with self.subTest(action=action, args=args):
                result = await self.control(action, **args)
                self.assertFalse(result["ok"])
        self.assertEqual(self.executor.calls, [])


class DynamicToolsActionsHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_german_assist_context_explains_relative_and_absolute_light_actions(self):
        suite, _, _, _, _ = make_fixture()
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation")
        for language in ("de", "de-DE", "de_AT"):
            with self.subTest(language=language):
                prompt, _ = ctx_mod.build_initial_context(
                    suite.index.snapshot, suite.policy.config, suite.scope,
                    is_visible=suite._visibility_checker(caller), language=language,
                )
                self.assertIn("If a lookup fails with invalid arguments, fix the arguments once; otherwise say you could not check", prompt)
                self.assertIn("plain text (no Markdown)", prompt)
                self.assertIn("„In/nach“ setzt delay_seconds", prompt)
                self.assertIn("„Um 10 % dimmen“ setzt relative_brightness_pct=-10", prompt)
                self.assertIn("„auf 10 % dimmen“ brightness_pct=10", prompt)
                self.assertLessEqual(len(prompt.encode("utf-8")), suite.policy.config.initial_context_bytes)

    async def test_domain_state_lookup(self):
        suite, reader, *_ = make_fixture({"dynamic_search_limit": 1})
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.pub", user_id="user")
        args = {"domain": "sensor"}
        result = await suite.call_tool("get_entity_states", args, caller)
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["entities"]), 1)

        reader.readable = {"sensor.office_temp"}
        result = await suite.call_tool("get_entity_states", args, caller)
        self.assertFalse(result["truncated"])
        self.assertEqual([e["entity_id"] for e in result["entities"]], ["sensor.office_temp"])
        self.assertEqual(result["entities"][0]["state"], "21.5")
        self.assertNotIn("access_token", result["entities"][0]["attributes"])
        for domain in (" ", "*", "all", "missing"):
            result = await suite.call_tool("get_entity_states", {"domain": domain}, caller)
            self.assertFalse(result["ok"])
        reader.exposed.remove("sensor.office_temp")
        result = await suite.call_tool("get_entity_states", args, caller)
        self.assertEqual(result["error"], "not_found_or_unauthorized")

    async def test_live_filters_precede_paging_and_preserve_unavailable(self):
        suite, reader, *_ = make_fixture({"dynamic_search_limit": 1})
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation")
        async def lookup(**filters):
            return await suite.call_tool("get_entity_states", filters, caller)

        for eid in ("light.living_2", "light.kitchen_ceil"):
            reader.states[eid] = tools_mod.LiveEntityState(eid, "off")
        first = await lookup(domain="light", state="on")
        self.assertEqual([x["entity_id"] for x in first["entities"]], ["light.desk_lamp"])
        self.assertEqual(first["next_cursor"], "1")
        second = await lookup(domain="light", state="on", cursor=first["next_cursor"])
        self.assertEqual([x["entity_id"] for x in second["entities"]], ["light.living_1"])
        self.assertFalse(second["has_more"])
        self.assertFalse(second["truncated"])
        area = await lookup(area="Wohnzimmer", limit=20)
        lights = {"light.living_1", "light.living_2"}
        self.assertEqual({x["entity_id"] for x in area["entities"]}, lights | {"script.evening_routine"})
        area_lights = await lookup(area="Wohnzimmer", domain="light", limit=20)
        self.assertEqual({x["entity_id"] for x in area_lights["entities"]}, lights)
        empty = await lookup(domain="light", state="unavailable")
        self.assertTrue(empty["ok"])
        self.assertEqual(empty["entities"], [])
        self.assertFalse(empty["truncated"])
        reader.states["light.desk_lamp"] = tools_mod.LiveEntityState("light.desk_lamp", "unavailable")
        unavailable = await lookup(state="unavailable")
        self.assertEqual(unavailable["entities"][0]["entity_id"], "light.desk_lamp")
        self.assertFalse(unavailable["entities"][0]["available"])
        window = "binary_sensor.window_office"
        reader.states[window] = tools_mod.LiveEntityState(window, "on")
        result = await lookup(domain="binary_sensor", device_class="window", state="on")
        self.assertEqual(result["entities"][0]["entity_id"], window)
        self.assertFalse((await lookup(query="Bürofenster", device_class="door"))["ok"])
        self.assertFalse((await lookup(area="*"))["ok"])

    async def test_aggregate_all_authorized_states_before_paging(self):
        suite, reader, *_ = make_fixture({"dynamic_search_limit": 1})
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation")
        args = {"domain": "light", "state": "on", "aggregation": "count", "limit": 1, "cursor": "2"}
        result = await suite.call_tool("get_entity_states", args, caller)
        self.assertEqual(result["value"], 4)  # No private lamp or mixed group
        self.assertFalse(result["truncated"])
        self.assertNotIn("entities", result)
        reader.readable = {"light.desk_lamp"}
        result = await suite.call_tool("get_entity_states", args, caller)
        self.assertEqual(result["count"], 1)
        result = await suite.call_tool("get_entity_states", {**args, "state": "off"}, caller)
        self.assertEqual(result["value"], 0)

    async def test_numeric_filters_aggregation_units_and_compact_pages(self):
        sensors = [
            idx_mod.EntityRecord(entity_id=f"sensor.batt_{i}", domain="sensor", name=f"Battery {i}",
                                 device_class="battery", area_name=f"Room {i}")
            for i in range(7)
        ]
        suite, reader, *_ = make_fixture({"dynamic_search_limit": 1}, extra=sensors)
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation")
        for rec, value in zip(sensors, ("10", "15.5", "18", "20", "unknown", "nan", "unavailable")):
            reader.states[rec.entity_id] = tools_mod.LiveEntityState(
                rec.entity_id, value, attributes={"unit_of_measurement": "%", "secret": "excluded"}
            )

        async def lookup(**kwargs):
            return await suite.call_tool("get_entity_states", {
                "domain": "sensor", "device_class": "battery", **kwargs,
            }, caller)

        first = await lookup(above=10, below=20, compact=True)
        self.assertEqual(first["entities"], [{
            "entity_id": "sensor.batt_1", "name": "Battery 1", "area": "Room 1", "state": "15.5", "unit": "%",
        }])
        self.assertEqual(first["skipped"], 3)
        second = await lookup(above=10, below=20, compact=True, cursor=first["next_cursor"])
        self.assertEqual(second["entities"][0]["entity_id"], "sensor.batt_2")
        self.assertFalse(second["has_more"])
        for agg, expected in (("min", 15.5), ("max", 18), ("average", 16.75), ("sum", 33.5), ("count", 2)):
            result = await lookup(aggregation=agg, above=10, below=20)
            self.assertEqual(result["value"], expected)
            self.assertEqual(result["count"], 2)
            self.assertEqual(result["skipped"], 3)
            if agg != "count":
                self.assertEqual(result["unit"], "%")
            if agg in ("min", "max"):
                self.assertEqual(result["entity"]["area"], "Room 1" if agg == "min" else "Room 2")
        self.assertEqual((await lookup(above=100, aggregation="average"))["error"], "no_numeric_matches")
        for invalid in ({"above": True}, {"below": "NaN"}, {"above": float("inf")}, {"above": 5, "below": 4},
                        {"aggregation": "median"}, {"compact": "false"}):
            self.assertFalse((await lookup(**invalid))["ok"])
        reader.states["sensor.batt_3"] = tools_mod.LiveEntityState(
            "sensor.batt_3", "100", attributes={"unit_of_measurement": "V"}
        )
        self.assertEqual((await lookup(aggregation="sum"))["error"], "incompatible_units")
        self.assertEqual((await lookup(below=20))["error"], "incompatible_units")
        self.assertEqual((await lookup(aggregation="sum", unit="%"))["value"], 43.5)

    async def test_verification_cancellation_unsubscribes(self):
        from local_first_ai_gateway.dynamic_entities.verification import VerificationWindow
        removed = asyncio.Event()
        executor = types.SimpleNamespace(subscribe_updates=lambda targets, notify: removed.set)

        async def verify():
            window = VerificationWindow()
            window.start(executor, {"switch.pump"})
            try:
                await window.verify([lambda: False])
            finally:
                window.close()

        task = asyncio.create_task(verify())
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(removed.is_set())

    def test_ack_requires_a_complete_simple_verified_command(self):
        from local_first_ai_gateway.dynamic_entities.ha_adapter import verified_reply
        suite, *_ = make_fixture()
        args = dict(entity_id="light.desk_lamp", action="turn_on")
        row = dict(status="completed", entity_id="light.desk_lamp", service_accepted=True, state_verified=True)
        result = dict(ok=True, results=[row])
        text = "Schalte die Schreibtischlampe an"

        def reply(data, phrase=text):
            return verified_reply(suite, "control_entities", args, data, phrase, "de-DE")

        self.assertEqual(reply(result), "Erledigt.")
        self.assertIsNone(reply(result, text + " und die Küche aus"))
        self.assertIsNone(reply(dict(result, truncated=True)))
        self.assertIsNone(reply(dict(result, status="pending_confirmation")))
        self.assertIsNone(reply(dict(result, results=[row, row])))
        self.assertIsNone(reply(dict(result, results=[dict(row, state_verified=False)])))

    async def test_ha_verification_waits_for_reports_without_reissuing_commands(self):
        from unittest.mock import AsyncMock, Mock, patch
        from local_first_ai_gateway.dynamic_entities import ha_adapter

        service = AsyncMock()
        hass = types.SimpleNamespace(services=types.SimpleNamespace(async_call=service), states=Mock())
        suite, *_ = make_fixture(executor=ha_adapter.HaActionExecutor(hass))
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation")

        unsubscribed = []
        def subscribe(ids, notify):
            self.assertEqual(ids, {"light.desk_lamp"})
            # Two actual events arrive after the initial state reads.
            for delay in (0.01, 0.02):
                asyncio.get_running_loop().call_later(delay, notify)
            return lambda: unsubscribed.append(True)
        suite.action_controller._executor.subscribe_updates = subscribe

        async def run(action, readings, **params):
            service.reset_mock()
            hass.states.get.reset_mock()
            hass.states.get.side_effect = readings
            with patch.object(ha_adapter, "Context", types.SimpleNamespace, create=True):
                result = await suite.call_tool("control_entities", {
                    "entity_id": "light.desk_lamp", "action": action, "params": params,
                }, caller)
            service.assert_awaited_once()
            self.assertTrue(result["ok"], result)
            return result["results"][0]

        on = types.SimpleNamespace(state="on", attributes={"brightness": 255})
        off = types.SimpleNamespace(state="off", attributes={})
        mismatch = await run("turn_off", [on] * 5)
        self.assertEqual(mismatch["status"], "accepted_unverified")
        self.assertTrue(mismatch["service_accepted"])
        self.assertFalse(mismatch["state_verified"])
        self.assertEqual(mismatch["state"], "on")
        delayed = await run("turn_off", [on, None, RuntimeError("read failed"), off])
        self.assertEqual(delayed["status"], "completed")
        self.assertTrue(delayed["state_verified"])
        self.assertEqual(len(unsubscribed), 2)
        self.assertEqual(delayed["state"], "off")
        toggle = await run("toggle", [off, on])
        self.assertTrue(toggle["state_verified"])
        dimmed = types.SimpleNamespace(state="on", attributes={"brightness": 127})
        level = await run("turn_on", [on, dimmed], brightness_pct=50)
        self.assertTrue(level["state_verified"])
        self.assertEqual(hass.states.get.call_count, 2)

    def test_verification_requires_requested_state_and_attributes(self):
        from local_first_ai_gateway.dynamic_entities.verification import expected_outcome

        for domain, action, params, state, matching, wrong in (
            ("climate", "set_temperature", {"temperature": 22}, "heat", {"temperature": 22}, {"current_temperature": 22}),
            ("cover", "set_cover_position", {"position": 50}, "open", {"current_position": 50}, {"current_position": 25}),
            ("media_player", "volume_set", {"volume_level": 0.4}, "playing", {"volume_level": 0.4}, {"volume_level": 0.8}),
            ("fan", "oscillate", {"oscillating": True}, "on", {"oscillating": True}, {"oscillating": False}),
        ):
            check = expected_outcome(domain, action, params, None)
            self.assertTrue(check(state, matching))
            self.assertFalse(check(state, wrong))
        check = expected_outcome("select", "select_option", {"option": "Eco"}, None)
        self.assertTrue(check("Eco", {}))
        self.assertFalse(check("Normal", {}))
        louder = expected_outcome("media_player", "volume_up", {}, "playing", {"volume_level": 0.4})
        self.assertFalse(louder("playing", {"volume_level": 0.4}))
        self.assertTrue(louder("playing", {"volume_level": 0.5}))
        self.assertIsNone(expected_outcome("button", "press", {}, None))
        self.assertIsNone(expected_outcome("scene", "turn_on", {}, None))
        self.assertIsNone(expected_outcome("switch", "toggle", {}, "unknown"))

    async def test_paged_byte_budget_never_skips_or_claims_empty_success(self):
        suite, reader, *_ = make_fixture({"dynamic_result_bytes": 1024})
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation")
        records = [
            idx_mod.EntityRecord(entity_id=f"light.test_{i:02}", domain="light", name=f"{i:02} " + "ü" * 75, area_id="office")
            for i in range(13)
        ]
        suite.index = idx_mod.EntityMetadataIndex(lambda: records)
        suite.index.rebuild_sync()
        for rec in records:
            reader.exposed.add(rec.entity_id)
            reader.states[rec.entity_id] = tools_mod.LiveEntityState(rec.entity_id, "on")
        for tool, key in (("search_entities", "matches"), ("get_area_entities", "entities"), ("get_entity_states", "entities")):
            args = {"area": "office", "limit": 10}
            if tool == "get_entity_states":
                args["state"] = "on"
            seen = []
            for _ in range(len(records)):
                page = await suite.call_tool(tool, args, caller)
                self.assertTrue(page["ok"], page)
                self.assertLessEqual(len(json.dumps(page, separators=(",", ":"), ensure_ascii=False).encode()), 1024)
                self.assertTrue(page[key])
                seen.extend(item["entity_id"] for item in page[key])
                if not page["has_more"]:
                    self.assertIsNone(page["next_cursor"])
                    break
                self.assertTrue(page["truncated"])
                self.assertEqual(page["next_cursor"], str(len(seen)))
                args["cursor"] = page["next_cursor"]
            self.assertEqual(seen, [rec.entity_id for rec in records])
        eid = records[0].entity_id
        reader.states[eid] = tools_mod.LiveEntityState(eid, "on", attributes={"effect_list": ["a" * 2000]})
        result = await suite.call_tool("get_entity_states", {"entity_id": eid}, caller)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "result_too_large")

    async def test_group_typos_require_clarification_but_discovery_is_fuzzy(self):
        suite, _, executor, *_ = make_fixture()
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation")
        args = {"domain": "light", "area": "living", "query": "Stehlamxe"}
        discovery = await suite.call_tool("search_entities", args, caller)
        self.assertEqual(discovery["matches"][0]["entity_id"], "light.living_1")
        for group, query in ((False, "Stehlamxe"), (True, "Stehlamxe"), (True, "alle Stehlamxen")):
            result = await suite.call_tool("control_entities", {
                **args, "query": query, "action": "turn_off", "group_intent": group,
            }, caller)
            self.assertEqual(result["error"], "ambiguous_or_fuzzy_clarification_required")
            self.assertTrue(result["ambiguous"])
        self.assertFalse(executor.calls)
        exact = await suite.call_tool("control_entities", {
            "domain": "light", "area": "living", "query": "alle Lichter", "action": "turn_off", "group_intent": True,
        }, caller)
        self.assertTrue(exact["ok"], exact)
        self.assertEqual(len(executor.calls), 2)

    async def test_list_reads_check_completeness_limits_and_access_after_await(self):
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", user_id="user")
        for domain, tool, key in (("todo", "get_todo_items", "items"), ("calendar", "get_calendar_events", "events")):
            suite, reader, *_ = make_fixture({"dynamic_search_limit": 1})
            records = [idx_mod.EntityRecord(entity_id=f"{domain}.list_{i}", domain=domain, name=str(i)) for i in range(21)]
            suite.index = idx_mod.EntityMetadataIndex(lambda: records)
            suite.index.rebuild_sync()
            ids = [r.entity_id for r in records]
            reader.exposed.update(ids)

            async def fetch(entity_ids, **kwargs):
                if mode == "missing":
                    return {}
                if mode == "empty":
                    return {eid: [] for eid in entity_ids}
                if mode == "revoked":
                    reader.readable = set()
                return {eid: [{"summary": "example"}] for eid in entity_ids}

            setattr(reader, "async_" + tool, fetch)
            mode = "missing"
            failure = await suite.call_tool(tool, {}, caller)
            self.assertFalse(failure["ok"])
            self.assertIn("incomplete_response", failure["error"])
            mode = "empty"
            empty = await suite.call_tool(tool, {"entity_id": ids[0]}, caller)
            self.assertTrue(empty["ok"])
            self.assertEqual(empty[key], [])
            self.assertFalse(empty["truncated"])
            mode = "partial"
            for args, count in (({}, 1), ({"entity_ids": ids}, 20)):
                result = await suite.call_tool(tool, args, caller)
                self.assertTrue(result["truncated"])
                self.assertEqual(len(result[key]), count)
            mode = "revoked"
            denied = await suite.call_tool(tool, {}, caller)
            self.assertEqual(denied, {"ok": False, "error": "not_found_or_unauthorized"})

    async def test_forecast_home_assistant_service(self):
        from unittest.mock import AsyncMock, Mock, patch
        from local_first_ai_gateway.dynamic_entities import ha_adapter

        service = AsyncMock(return_value={"weather.home": {"forecast": [
            {"datetime": "2026-12-16T12:00:00Z", "temperature": 10, "condition": "cloudy"}
        ]}})
        hass = types.SimpleNamespace(services=types.SimpleNamespace(async_call=service), states=Mock())
        hass.states.get.return_value = types.SimpleNamespace(state="sunny", attributes={"temperature_unit": "°C"})
        clock = types.SimpleNamespace(now=lambda: datetime(2026, 12, 15, 18, tzinfo=timezone.utc))
        with patch.dict(sys.modules, {"homeassistant.util": types.SimpleNamespace(dt=clock)}), patch.object(
            ha_adapter, "Context", types.SimpleNamespace, create=True
        ):
            reader = ha_adapter.HaStateReader(hass)
            result = await reader.async_daily_forecast("weather.home", "tomorrow", "user")
        self.assertEqual(result["condition"], "cloudy")
        self.assertEqual(result["temperature"], 10)
        service.assert_awaited_once_with(
            "weather", "get_forecasts", {"entity_id": "weather.home", "type": "daily"},
            blocking=True, return_response=True, context=types.SimpleNamespace(user_id="user"),
        )

    async def test_weather_forecast(self):
        from datetime import date
        from zoneinfo import ZoneInfo
        from unittest.mock import AsyncMock
        from local_first_ai_gateway.dynamic_entities.forecast import daily_forecast, forecast_day

        target = forecast_day("tomorrow", date(2026, 12, 31))
        self.assertEqual(target, date(2027, 1, 1))
        with self.assertRaises(ValueError):
            forecast_day("yesterday", target)
        rows = [{"datetime": "bad"}, {"datetime": "2026-12-31T12:00:00Z", "temperature": 42},
                {"datetime": "2026-12-31T23:00:00Z", "temperature": 6, "templow": 0,
                 "precipitation_probability": 0, "secret": "hidden"}]
        zone = ZoneInfo("Europe/Berlin")
        forecast = daily_forecast(rows, target, zone, {"temperature_unit": "°C"})
        self.assertEqual(forecast, {"date": "2027-01-01", "temperature": 6, "templow": 0,
                                    "precipitation_probability": 0, "temperature_unit": "°C"})
        self.assertIsNone(daily_forecast(rows, date(2027, 1, 2), zone, {}))
        weather = idx_mod.EntityRecord(entity_id="weather.home", domain="weather", name="Home")
        suite, reader, *_ = make_fixture(extra=[weather])
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.pub")
        args = {"entity_id": weather.entity_id, "day": "tomorrow"}
        reader.async_daily_forecast = AsyncMock(return_value=forecast)
        result = await suite.call_tool("get_weather_forecast", args, caller)
        self.assertEqual(result["temperature"], 6)
        reader.async_daily_forecast.assert_awaited_once_with("weather.home", "tomorrow", caller.user_id)
        reader.async_daily_forecast.return_value = None
        self.assertEqual((await suite.call_tool("get_weather_forecast", args, caller))["error"], "forecast_unavailable")
        reader.exposed.clear()
        self.assertFalse((await suite.call_tool("get_weather_forecast", args, caller))["ok"])
        self.assertEqual(reader.async_daily_forecast.await_count, 2)
        suite, reader, *_ = make_fixture({"dynamic_private_entities": ["weather.home"]}, extra=[weather])
        reader.async_daily_forecast = AsyncMock(return_value=forecast)
        self.assertFalse((await suite.call_tool("get_weather_forecast", args, caller))["ok"])
        reader.async_daily_forecast.assert_not_awaited()

    async def test_state_attribute_allowlist_and_search_tools(self):
        suite, _, _, _, _ = make_fixture()
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.pub", device_id="dev-office")

        st = await suite.call_tool("get_entity_states", {"entity_ids": ["sensor.office_temp"]}, caller)
        self.assertTrue(st["ok"])
        attrs = st["entities"][0]["attributes"]
        self.assertEqual(attrs["unit_of_measurement"], "°C")
        self.assertNotIn("access_token", attrs)

        win = await suite.call_tool("search_entities", {"query": "Welche Fenster sind offen", "domain": "binary_sensor"}, caller)
        self.assertTrue(win["ok"])
        self.assertEqual(win["matches"][0]["entity_id"], "binary_sensor.window_office")

        area_res = await suite.call_tool("get_area_entities", {"area": "Wohnzimmer", "domain": "light"}, caller)
        self.assertTrue(area_res["ok"])
        self.assertGreaterEqual(len(area_res["entities"]), 2)

        null_args = await suite.call_tool("search_entities", {"query": None, "domain": "sensor", "limit": None}, caller)
        self.assertTrue(null_args["ok"], null_args)
        self.assertGreaterEqual(len(null_args["matches"]), 2)

    async def test_actions_ambiguity_groups_sensitivity_side_effects_and_replay(self):
        executor = FakeExecutor()
        now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        suite, _, _, _, metrics = make_fixture(
            options={
                "dynamic_presence_enabled": True,
                "dynamic_presence_entity": "sensor.presence",
                "dynamic_presence_area_map": {"kitchen_zone": "kitchen"},
                "dynamic_presence_max_age_seconds": 60,
            },
            executor=executor,
            now=lambda: now,
        )
        suite.state_reader.presence = pres_mod.PresenceReading(
            state="kitchen_zone",
            source_timestamp=now - timedelta(seconds=10),
            confidence=0.95,
        )
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.pub", conversation_id="conv-1")

        # Ambiguous singular ("Deckenlampe" in living & kitchen): presence MUST NOT silently mutate!
        amb = await suite.call_tool("control_entities", {"action": "turn_off", "query": "Deckenlampe"}, caller, invocation_id="inv-amb")
        self.assertFalse(amb["ok"])
        self.assertTrue(amb["ambiguous"])
        self.assertEqual(len(executor.calls), 0)

        # Explicit group command within cap=2 succeeds
        grp_ok = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "area": "Wohnzimmer", "domain": "light", "query": "Lampe", "group_intent": True, "params": {"brightness_pct": 30}},
            caller,
            invocation_id="inv-grp-ok",
        )
        self.assertTrue(grp_ok["ok"], grp_ok)
        self.assertEqual(grp_ok["target_count"], 2)

        # Group exceeding cap=2 rejected before any partial execution
        before = len(executor.calls)
        grp_big = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "domain": "light", "query": "light", "group_intent": True},
            caller,
            invocation_id="inv-grp-big",
        )
        self.assertFalse(grp_big["ok"])
        self.assertEqual(grp_big["error"], "target_limit_exceeded")
        self.assertEqual(len(executor.calls), before)

        # Mixed native group containing private member rejected without leaking member name
        grp_priv = await suite.call_tool("control_entities", {"action": "turn_off", "entity_ids": ["light.all_group"]}, caller, invocation_id="inv-priv-grp")
        self.assertFalse(grp_priv["ok"])
        self.assertEqual(grp_priv["error"], "not_found_or_unauthorized")
        self.assertNotIn("priv_member", str(grp_priv))
        self.assertNotIn("Schlafzimmer", str(grp_priv))

        # Sensitive domain & out-of-range numeric rejected
        sens = await suite.call_tool("control_entities", {"action": "turn_on", "entity_ids": ["lock.front_door"]}, caller, invocation_id="inv-lock")
        self.assertFalse(sens["ok"])
        self.assertEqual(sens["error"], "unsupported_sensitive_domain")
        bad_range = await suite.call_tool("control_entities", {"action": "turn_on", "entity_ids": ["light.desk_lamp"], "params": {"brightness_pct": 150}}, caller, invocation_id="inv-range")
        self.assertFalse(bad_range["ok"])
        self.assertEqual(bad_range["error"], "invalid_range:brightness_pct")

        # Script execution includes side-effect disclosure; replay blocks duplicate toggle/script
        scr = await suite.call_tool("control_entities", {"action": "turn_on", "entity_ids": ["script.evening_routine"]}, caller, invocation_id="inv-script-1")
        self.assertTrue(scr["ok"])
        self.assertIn("side_effect_disclosure", scr)
        replay_dup = await suite.call_tool("control_entities", {"action": "turn_on", "entity_ids": ["script.evening_routine"]}, caller, invocation_id="inv-script-1")
        self.assertFalse(replay_dup["ok"])
        self.assertEqual(replay_dup["error"], "duplicate_non_idempotent_blocked")
        self.assertEqual(metrics.replay_blocks, 1)

        # Unknown outcome on exception/cancellation never auto-retried
        executor.fail_mode = "raise"
        unk = await suite.call_tool("control_entities", {"action": "toggle", "entity_ids": ["light.desk_lamp"]}, caller, invocation_id="inv-unk")
        self.assertFalse(unk["ok"])
        executor.fail_mode = None
        no_retry = await suite.call_tool("control_entities", {"action": "toggle", "entity_ids": ["light.desk_lamp"]}, caller, invocation_id="inv-unk")
        self.assertFalse(no_retry["ok"])
        self.assertEqual(no_retry["error"], "unknown_outcome_do_not_retry")

    async def test_bounded_history_and_cumulative_delta(self):
        # Opt-out by default
        suite_off, _, _, _, _ = make_fixture()
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.pub")
        self.assertNotIn("get_entity_history", suite_off.available_tool_names())
        denied = await suite_off.call_tool("get_entity_history", {"entity_ids": ["sensor.office_temp"]}, caller)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"], "history_disabled_for_scope")

        # Enabled public history: cumulative counter reset, 4-entity cap, interval cap, 100-transition cap
        now = datetime(2026, 6, 8, 12, tzinfo=timezone.utc)

        def stamp(i):
            return (now - timedelta(hours=6) + timedelta(minutes=i)).isoformat()

        samples = {
            "sensor.office_temp": [hist_mod.HistorySample(stamp(i), str(20.0 + i * 0.5), 20.0 + i * 0.5, "°C") for i in range(5)],
            "sensor.energy_kwh": [
                hist_mod.HistorySample(stamp(0), "10.0", 10.0, "kWh", "total_increasing"),
                hist_mod.HistorySample(stamp(1), "12.5", 12.5, "kWh", "total_increasing"),
                hist_mod.HistorySample(stamp(2), "1.0", 1.0, "kWh", "total_increasing"),
            ],
            "binary_sensor.window_office": [hist_mod.HistorySample(stamp(i), "open" if i % 2 == 0 else "closed") for i in range(130)],
        }
        hp = FakeHistoryProvider(data=samples)
        suite_on, _, _, _, _ = make_fixture(options={"dynamic_history_enabled": True, "dynamic_history_max_hours": 24}, history_provider=hp, now=lambda: now)
        self.assertIn("get_entity_history", suite_on.available_tool_names())

        # Cumulative summary refused; delta computes 2.5 + 1.0 = 3.5 cleanly
        cum_sum = await suite_on.call_tool("get_entity_history", {"entity_ids": ["sensor.energy_kwh"], "hours": 6, "aggregation": "summary"}, caller)
        self.assertEqual(cum_sum["entities"][0]["error"], "unsupported_cumulative_summary_use_delta")
        cum_delta = await suite_on.call_tool("get_entity_history", {"entity_ids": ["sensor.energy_kwh"], "hours": 6, "aggregation": "delta"}, caller)
        self.assertEqual(cum_delta["entities"][0]["delta"], 3.5)

        # Transition cap = 100
        trans = await suite_on.call_tool("get_entity_history", {"entity_ids": ["binary_sensor.window_office"], "hours": 6, "aggregation": "transitions"}, caller)
        self.assertTrue(trans["truncated"])
        self.assertEqual(len(trans["entities"][0]["transitions"]), 100)
        self.assertEqual(trans["entities"][0]["transitions"][-1]["at"], stamp(129))

        # >24h rejected, >6 entities (default) rejected, configurable via dynamic_history_max_entities
        over_hr = await suite_on.call_tool("get_entity_history", {"entity_ids": ["sensor.office_temp"], "hours": 48}, caller)
        self.assertEqual(over_hr["error"], "interval_exceeds_limit")
        over_ent = await suite_on.call_tool("get_entity_history", {"entity_ids": ["a", "b", "c", "d", "e", "f", "g"], "hours": 4}, caller)
        self.assertEqual(over_ent["error"], "entity_limit_exceeded")
        self.assertEqual(over_ent["max_entities"], 6)
        suite_cap2, _, _, _, _ = make_fixture(options={"dynamic_history_enabled": True, "dynamic_history_max_entities": 2}, history_provider=hp, now=lambda: now)
        over_cap2 = await suite_cap2.call_tool("get_entity_history", {"entity_ids": ["a", "b", "c"], "hours": 4}, caller)
        self.assertEqual(over_cap2["error"], "entity_limit_exceeded")
        self.assertEqual(over_cap2["max_entities"], 2)

        # Recorder unavailable explicit error
        hp_down = FakeHistoryProvider(fail="unavailable")
        suite_down, _, _, _, _ = make_fixture(options={"dynamic_history_enabled": True}, history_provider=hp_down)
        down_res = await suite_down.call_tool("get_entity_history", {"entity_ids": ["sensor.office_temp"], "hours": 4}, caller)
        self.assertEqual(down_res["error"], "recorder_unavailable")

    def test_presence_freshness_and_public_prompt_suppression(self):
        now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        cfg = scope_mod.DynamicEntitiesConfig.from_options({
            "dynamic_entity_api_enabled": True,
            "dynamic_presence_enabled": True,
            "dynamic_presence_entity": "sensor.pres",
            "dynamic_presence_area_map": {"office_zone": "office"},
            "dynamic_presence_max_age_seconds": 60,
            "dynamic_public_presence_text": False,
        })
        # Missing source_timestamp (only last_changed present) MUST NOT be treated as fresh
        stale_only_changed = pres_mod.PresenceReading(state="office_zone", source_timestamp=None, last_changed=now)
        self.assertIsNone(pres_mod.resolve_presence_hint(cfg, scope_mod.ScopeKind.PUBLIC, stale_only_changed, now=now, known_area_ids={"office"}))
        # Expired timestamp rejected
        expired = pres_mod.PresenceReading(state="office_zone", source_timestamp=now - timedelta(seconds=61), confidence=0.9)
        self.assertIsNone(pres_mod.resolve_presence_hint(cfg, scope_mod.ScopeKind.PUBLIC, expired, now=now, known_area_ids={"office"}))
        # Fresh reading accepted for ranking, suppressed in public prompt text by default
        fresh = pres_mod.PresenceReading(state="office_zone", source_timestamp=now - timedelta(seconds=5), confidence=0.9)
        hint_pub = pres_mod.resolve_presence_hint(cfg, scope_mod.ScopeKind.PUBLIC, fresh, now=now, known_area_ids={"office"})
        self.assertIsNotNone(hint_pub)
        self.assertFalse(hint_pub.expose_text_in_prompt)
        hint_priv = pres_mod.resolve_presence_hint(cfg, scope_mod.ScopeKind.PRIVATE, fresh, now=now, known_area_ids={"office"})
        self.assertTrue(hint_priv.expose_text_in_prompt)

    async def test_search_zero_hit_returns_public_browse_hint_without_private_entities(self):
        suite, _, _, _, _ = make_fixture()
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.pub")
        res = await suite.call_tool("search_entities", {"query": "Internetgeschwindigkeit"}, caller)
        self.assertTrue(res["ok"])
        self.assertEqual(res["matches"], [])
        hint = res.get("public_browse_hint")
        self.assertIsInstance(hint, dict)
        self.assertIn("sensor", hint["available_domains"])
        sample_ids = {item["entity_id"] for item in hint["sample_entities"]}
        self.assertNotIn("light.priv_member", sample_ids)
        self.assertNotIn("light.all_group", sample_ids)

        sensor_res = await suite.call_tool(
            "search_entities",
            {"query": "Internetgeschwindigkeit", "domain": "sensor"},
            caller,
        )
        sensor_hint = sensor_res["public_browse_hint"]
        self.assertIn("sensor.office_temp", {item["entity_id"] for item in sensor_hint["sample_entities"]})

        # Comma-separated entity_id string works cleanly without forcing an extra tool retry
        comma_res = await suite.call_tool(
            "get_entity_states",
            {"entity_id": "light.desk_lamp, sensor.office_temp"},
            caller,
        )
        self.assertTrue(comma_res["ok"])
        self.assertEqual({e["entity_id"] for e in comma_res["entities"]}, {"light.desk_lamp", "sensor.office_temp"})

    async def test_light_color_params_state_attributes_and_json_params(self):
        executor = FakeExecutor()
        suite, reader, _, _, _ = make_fixture(executor=executor)
        reader.states["light.desk_lamp"] = tools_mod.LiveEntityState(
            "light.desk_lamp",
            "off",
            "2026-12-10T00:00:00Z",
            {
                "supported_color_modes": ["color_temp", "xy"],
                "color_mode": None,
                "min_color_temp_kelvin": 2000,
                "max_color_temp_kelvin": 6500,
                "hs_color": [240.0, 100.0],
                "xy_color": [0.15, 0.06],
                "access_token": "SECRET_MUST_NOT_LEAK",
            },
        )
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.pub")

        # State lookup exposes colour capability attributes even when off, without leaking secrets.
        st = await suite.call_tool("get_entity_states", {"entity_id": "light.desk_lamp"}, caller)
        self.assertTrue(st["ok"])
        attrs = st["entities"][0]["attributes"]
        self.assertEqual(attrs["supported_color_modes"], ["color_temp", "xy"])
        self.assertEqual(attrs["min_color_temp_kelvin"], 2000)
        self.assertEqual(attrs["max_color_temp_kelvin"], 6500)
        self.assertEqual(attrs["hs_color"], [240.0, 100.0])
        self.assertEqual(attrs["xy_color"], [0.15, 0.06])
        self.assertNotIn("access_token", attrs)

        # color_name, hs_color, xy_color, brightness, transition accepted.
        res_name = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "entity_id": "light.desk_lamp", "params": {"color_name": "blue", "brightness": 200, "transition": 1.5}},
            caller,
        )
        self.assertTrue(res_name["ok"], res_name)
        self.assertEqual(executor.calls[-1][3], {"color_name": "blue", "brightness": 200, "transition": 1.5})

        res_hs = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "entity_id": "light.desk_lamp", "params": {"hs_color": [120, 80]}},
            caller,
        )
        self.assertTrue(res_hs["ok"], res_hs)
        self.assertEqual(executor.calls[-1][3], {"hs_color": [120.0, 80.0]})

        res_xy = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "entity_id": "light.desk_lamp", "params": {"xy_color": [0.3, 0.4]}},
            caller,
        )
        self.assertTrue(res_xy["ok"], res_xy)
        self.assertEqual(executor.calls[-1][3], {"xy_color": [0.3, 0.4]})

        # JSON-encoded params string is parsed instead of silently dropped.
        res_json = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "entity_id": "light.desk_lamp", "params": '{"rgb_color": [255, 0, 128]}'},
            caller,
        )
        self.assertTrue(res_json["ok"], res_json)
        self.assertEqual(executor.calls[-1][3], {"rgb_color": [255, 0, 128]})

        # Out-of-range colour params are rejected.
        bad_hs = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "entity_id": "light.desk_lamp", "params": {"hs_color": [400, 50]}},
            caller,
        )
        self.assertFalse(bad_hs["ok"])
        self.assertEqual(bad_hs["error"], "invalid_range:hs_color")

        bad_xy = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "entity_id": "light.desk_lamp", "params": {"xy_color": [1.5, 0.2]}},
            caller,
        )
        self.assertFalse(bad_xy["ok"])
        self.assertEqual(bad_xy["error"], "invalid_range:xy_color")

        # Unsupported param returns allowed_params hint so the model can self-correct.
        bad_key = await suite.call_tool(
            "control_entities",
            {"action": "turn_on", "entity_id": "light.desk_lamp", "params": {"color": "red"}},
            caller,
        )
        self.assertFalse(bad_key["ok"])
        self.assertEqual(bad_key["error"], "unsupported_action_parameters")
        self.assertIn("rgb_color", bad_key["allowed_params"])
        self.assertIn("color_name", bad_key["allowed_params"])

    async def test_expanded_domain_actions_attributes_and_validation(self):
        """Verify all new actions, parameters, and state attributes across existing and new domains."""
        records = [
            idx_mod.EntityRecord(entity_id="media_player.living_tv", domain="media_player", name="Living TV", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="climate.living_trv", domain="climate", name="Heizung", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="cover.living_blinds", domain="cover", name="Raffstore", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="fan.bedroom_fan", domain="fan", name="Ventilator", area_id="bedroom", area_name="Schlafzimmer"),
            idx_mod.EntityRecord(entity_id="vacuum.roborock", domain="vacuum", name="Staubsauger", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="light.wled_strip", domain="light", name="LED Strip", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="script.goodnight", domain="script", name="Gute Nacht", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="select.scene_mode", domain="select", name="Modus", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="input_number.brightness_target", domain="input_number", name="Zielwert", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="button.espresso", domain="button", name="Kaffeemaschine", area_id="kitchen", area_name="Küche"),
            idx_mod.EntityRecord(entity_id="input_button.doorbell_test", domain="input_button", name="Klingeltest", area_id="hall", area_name="Flur"),
            idx_mod.EntityRecord(entity_id="timer.pasta", domain="timer", name="Nudeltimer", area_id="kitchen", area_name="Küche"),
            idx_mod.EntityRecord(entity_id="counter.coffee", domain="counter", name="Kaffeezähler", area_id="kitchen", area_name="Küche"),
            idx_mod.EntityRecord(entity_id="input_text.note", domain="input_text", name="Notiz", area_id="office", area_name="Büro"),
            idx_mod.EntityRecord(entity_id="text.display_msg", domain="text", name="Display", area_id="office", area_name="Büro"),
            idx_mod.EntityRecord(entity_id="input_datetime.alarm", domain="input_datetime", name="Wecker", area_id="bedroom", area_name="Schlafzimmer"),
            idx_mod.EntityRecord(entity_id="datetime.next_check", domain="datetime", name="Check", area_id="office", area_name="Büro"),
            idx_mod.EntityRecord(entity_id="date.vacation_start", domain="date", name="Urlaub", area_id="office", area_name="Büro"),
            idx_mod.EntityRecord(entity_id="time.quiet_hours", domain="time", name="Ruhezeit", area_id="office", area_name="Büro"),
            idx_mod.EntityRecord(entity_id="remote.apple_tv", domain="remote", name="Apple TV", area_id="living", area_name="Wohnzimmer"),
            idx_mod.EntityRecord(entity_id="todo.shopping_list", domain="todo", name="Einkaufsliste", area_id="kitchen", area_name="Küche"),
            idx_mod.EntityRecord(entity_id="calendar.family", domain="calendar", name="Familie", area_id="living", area_name="Wohnzimmer"),
        ]
        states = {
            "media_player.living_tv": tools_mod.LiveEntityState("media_player.living_tv", "playing", attributes={
                "source": "Spotify", "source_list": ["HDMI 1", "Spotify"], "sound_mode": "Movie", "sound_mode_list": ["Movie", "Music"],
                "shuffle": False, "repeat": "off", "volume_level": 0.4, "secret_token": "strip-me",
            }),
            "climate.living_trv": tools_mod.LiveEntityState("climate.living_trv", "heat", attributes={
                "hvac_modes": ["off", "heat", "auto"], "preset_mode": "comfort", "preset_modes": ["eco", "comfort", "boost"],
                "fan_mode": "auto", "fan_modes": ["auto", "low", "high"], "swing_mode": "off", "swing_modes": ["off", "vertical"],
                "min_temp": 5.0, "max_temp": 30.0, "target_temp_high": 23.0, "target_temp_low": 19.0,
            }),
            "cover.living_blinds": tools_mod.LiveEntityState("cover.living_blinds", "open", attributes={"current_position": 80, "current_tilt_position": 45}),
            "fan.bedroom_fan": tools_mod.LiveEntityState("fan.bedroom_fan", "on", attributes={"percentage": 50, "oscillating": True, "direction": "forward", "preset_mode": "sleep", "preset_modes": ["sleep", "turbo"]}),
            "vacuum.roborock": tools_mod.LiveEntityState("vacuum.roborock", "docked", attributes={"battery_level": 92, "fan_speed": "Balanced", "fan_speed_list": ["Quiet", "Balanced", "Turbo"]}),
            "light.wled_strip": tools_mod.LiveEntityState("light.wled_strip", "on", attributes={"effect": "Solid", "effect_list": ["Solid", "Fireplace", "Candle"]}),
            "select.scene_mode": tools_mod.LiveEntityState("select.scene_mode", "Day", attributes={"options": ["Day", "Night", "Cinema"]}),
            "input_number.brightness_target": tools_mod.LiveEntityState("input_number.brightness_target", "50", attributes={"min": 0, "max": 100, "step": 5}),
            "calendar.family": tools_mod.LiveEntityState("calendar.family", "off", attributes={"message": "Dentist", "start_time": "2026-12-14 10:00:00", "end_time": "2026-12-14 11:00:00", "all_day": False, "location": "Berlin"}),
        }
        for r in records:
            states.setdefault(r.entity_id, tools_mod.LiveEntityState(r.entity_id, "on", attributes={}))

        class ExtendedStateReader(FakeStateReader):
            async def async_get_todo_items(self, entity_ids, *, status="needs_action", user_id=None):
                return {eid: [{"summary": "Milch", "status": "needs_action"}, {"summary": "Brot", "status": "needs_action"}] for eid in entity_ids}

            async def async_get_calendar_events(self, entity_ids, *, start_date_time=None, end_date_time=None, hours=24.0, user_id=None):
                return {eid: [{"summary": "Arzttermin", "start": "2026-12-14T10:00:00+01:00", "end": "2026-12-14T11:00:00+01:00", "location": "Praxis"}] for eid in entity_ids}

        cfg = scope_mod.DynamicEntitiesConfig(enabled=True, result_bytes=16384)
        policy = scope_mod.ScopePolicy(cfg)
        index = idx_mod.EntityMetadataIndex(lambda: records)
        await index.async_rebuild_now()
        reader = ExtendedStateReader(states)
        executor = FakeExecutor()
        suite = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=policy,
            index=index,
            state_reader=reader,
            action_controller=act_mod.ActionController(executor),
            history_service=None,
            metrics=metrics_mod.MetricsRecorder(),
        )
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.ollama_public", user_id="u1", conversation_id="c-ext")

        # 1. Verify all new state attributes are surfaced and non-allowlisted ones are stripped.
        st_res = await suite.call_tool(
            "get_entity_states",
            {"entity_ids": [
                "media_player.living_tv", "climate.living_trv", "cover.living_blinds", "fan.bedroom_fan",
                "vacuum.roborock", "light.wled_strip", "select.scene_mode", "input_number.brightness_target",
            ]},
            caller,
        )
        self.assertTrue(st_res["ok"], st_res)
        by_id = {e["entity_id"]: e["attributes"] for e in st_res["entities"]}
        self.assertEqual(by_id["select.scene_mode"]["options"], ["Day", "Night", "Cinema"])
        self.assertEqual(by_id["climate.living_trv"]["preset_modes"], ["eco", "comfort", "boost"])
        self.assertEqual(by_id["climate.living_trv"]["hvac_modes"], ["off", "heat", "auto"])
        self.assertEqual(by_id["climate.living_trv"]["target_temp_high"], 23.0)
        self.assertEqual(by_id["media_player.living_tv"]["source_list"], ["HDMI 1", "Spotify"])
        self.assertEqual(by_id["media_player.living_tv"]["sound_mode"], "Movie")
        self.assertNotIn("secret_token", by_id["media_player.living_tv"])
        self.assertEqual(by_id["light.wled_strip"]["effect_list"], ["Solid", "Fireplace", "Candle"])
        self.assertEqual(by_id["cover.living_blinds"]["current_tilt_position"], 45)
        self.assertEqual(by_id["input_number.brightness_target"]["step"], 5)
        self.assertEqual(by_id["fan.bedroom_fan"]["oscillating"], True)
        self.assertEqual(by_id["fan.bedroom_fan"]["direction"], "forward")
        self.assertEqual(by_id["vacuum.roborock"]["battery_level"], 92)
        self.assertEqual(by_id["vacuum.roborock"]["fan_speed_list"], ["Quiet", "Balanced", "Turbo"])

        # 2. Verify all newly added actions across every domain succeed and forward clean params.
        action_cases = [
            ("media_player.living_tv", "media_next_track", {}),
            ("media_player.living_tv", "media_previous_track", {}),
            ("media_player.living_tv", "media_play_pause", {}),
            ("media_player.living_tv", "volume_up", {}),
            ("media_player.living_tv", "volume_down", {}),
            ("media_player.living_tv", "select_source", {"source": "HDMI 1"}),
            ("media_player.living_tv", "select_sound_mode", {"sound_mode": "Music"}),
            ("media_player.living_tv", "shuffle_set", {"shuffle": True}),
            ("media_player.living_tv", "repeat_set", {"repeat": "all"}),
            ("climate.living_trv", "set_preset_mode", {"preset_mode": "boost"}),
            ("climate.living_trv", "set_fan_mode", {"fan_mode": "high"}),
            ("climate.living_trv", "set_swing_mode", {"swing_mode": "vertical"}),
            ("climate.living_trv", "set_humidity", {"humidity": 55}),
            ("climate.living_trv", "set_temperature", {"target_temp_low": 19.5, "target_temp_high": 23.5}),
            ("cover.living_blinds", "toggle", {}),
            ("cover.living_blinds", "open_cover_tilt", {}),
            ("cover.living_blinds", "close_cover_tilt", {}),
            ("cover.living_blinds", "stop_cover_tilt", {}),
            ("cover.living_blinds", "set_cover_tilt_position", {"tilt_position": 60}),
            ("fan.bedroom_fan", "oscillate", {"oscillating": True}),
            ("fan.bedroom_fan", "set_direction", {"direction": "reverse"}),
            ("fan.bedroom_fan", "set_preset_mode", {"preset_mode": "turbo"}),
            ("fan.bedroom_fan", "increase_speed", {"percentage_step": 20}),
            ("fan.bedroom_fan", "decrease_speed", {}),
            ("vacuum.roborock", "stop", {}),
            ("vacuum.roborock", "locate", {}),
            ("vacuum.roborock", "clean_spot", {}),
            ("vacuum.roborock", "set_fan_speed", {"fan_speed": "Turbo"}),
            ("light.wled_strip", "turn_on", {"effect": "Fireplace", "flash": "short"}),
            ("script.goodnight", "turn_off", {}),
            ("button.espresso", "press", {}),
            ("input_button.doorbell_test", "press", {}),
            ("timer.pasta", "start", {"duration": 600}),
            ("timer.pasta", "pause", {}),
            ("timer.pasta", "cancel", {}),
            ("timer.pasta", "finish", {}),
            ("counter.coffee", "increment", {}),
            ("counter.coffee", "decrement", {}),
            ("counter.coffee", "reset", {}),
            ("counter.coffee", "set_value", {"value": 3}),
            ("input_text.note", "set_value", {"value": "Buy milk"}),
            ("text.display_msg", "set_value", {"value": "Hello"}),
            ("input_datetime.alarm", "set_datetime", {"time": "07:30:00"}),
            ("datetime.next_check", "set_value", {"datetime": "2026-12-14T09:00:00+01:00"}),
            ("date.vacation_start", "set_value", {"date": "2026-12-20"}),
            ("time.quiet_hours", "set_value", {"time": "22:00:00"}),
            ("remote.apple_tv", "turn_on", {"activity": "Netflix"}),
            ("remote.apple_tv", "turn_off", {}),
            ("remote.apple_tv", "toggle", {}),
            ("todo.shopping_list", "add_item", {"item": "Milch", "due_date": "2026-12-14"}),
            ("todo.shopping_list", "update_item", {"item": "Milch", "status": "completed"}),
            ("todo.shopping_list", "remove_item", {"item": "Milch"}),
            ("todo.shopping_list", "remove_completed_items", {}),
        ]
        for eid, action, params in action_cases:
            res = await suite.call_tool("control_entities", {"entity_id": eid, "action": action, "params": params}, caller)
            self.assertTrue(res["ok"], f"{eid}.{action}({params}) failed: {res}")

        # 3. Verify validation rejections for invalid params.
        bad_temp = await suite.call_tool("control_entities", {"entity_id": "climate.living_trv", "action": "set_temperature", "params": {"target_temp_low": 25, "target_temp_high": 20}}, caller)
        self.assertFalse(bad_temp["ok"])
        self.assertEqual(bad_temp["error"], "invalid_range:temperature_range")

        bad_repeat = await suite.call_tool("control_entities", {"entity_id": "media_player.living_tv", "action": "repeat_set", "params": {"repeat": "forever"}}, caller)
        self.assertFalse(bad_repeat["ok"])

        bad_todo_upd = await suite.call_tool("control_entities", {"entity_id": "todo.shopping_list", "action": "update_item", "params": {"item": "Milch"}}, caller)
        self.assertFalse(bad_todo_upd["ok"])
        self.assertEqual(bad_todo_upd["error"], "missing_parameter:update_fields")

        # 4. Verify get_todo_items and get_calendar_events read tools.
        todo_res = await suite.call_tool("get_todo_items", {"entity_id": "todo.shopping_list"}, caller)
        self.assertTrue(todo_res["ok"], todo_res)
        self.assertEqual([i["summary"] for i in todo_res["items"]], ["Milch", "Brot"])

        cal_res = await suite.call_tool("get_calendar_events", {"entity_id": "calendar.family", "hours": 48}, caller)
        self.assertTrue(cal_res["ok"], cal_res)
        self.assertEqual(cal_res["events"][0]["summary"], "Arzttermin")

        # 5. Verify private todo/calendar dynamic tainting & cloud fail-closed enforcement.
        priv_cfg = scope_mod.DynamicEntitiesConfig(
            enabled=True,
            private_entities=(
                scope_mod.PrivateEntityRef(entity_id="todo.shopping_list"),
                scope_mod.PrivateEntityRef(entity_id="calendar.family"),
            ),
        )

        class RouteCheckerStub:
            def __init__(self, route):
                self.route = route

            async def check_tool_route(self, _fp):
                return self.route

        cloud_suite = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=scope_mod.ScopePolicy(priv_cfg),
            index=index,
            state_reader=reader,
            action_controller=act_mod.ActionController(executor),
            history_service=None,
            metrics=metrics_mod.MetricsRecorder(),
            route_checker=RouteCheckerStub("cloud"),
        )
        local_suite = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=scope_mod.ScopePolicy(priv_cfg),
            index=index,
            state_reader=reader,
            action_controller=act_mod.ActionController(executor),
            history_service=None,
            metrics=metrics_mod.MetricsRecorder(),
            route_checker=RouteCheckerStub("local"),
        )
        self.assertFalse((await cloud_suite.call_tool("get_todo_items", {"entity_id": "todo.shopping_list"}, caller))["ok"])
        self.assertFalse((await cloud_suite.call_tool("get_calendar_events", {"entity_id": "calendar.family"}, caller))["ok"])
        loc_todo = await local_suite.call_tool("get_todo_items", {"entity_id": "todo.shopping_list"}, caller)
        loc_cal = await local_suite.call_tool("get_calendar_events", {"entity_id": "calendar.family"}, caller)
        self.assertTrue(loc_todo["ok"] and loc_todo.get(scope_mod.TAINT_KEY) == scope_mod.TAINT_VALUE)
        self.assertTrue(loc_cal["ok"] and loc_cal.get(scope_mod.TAINT_KEY) == scope_mod.TAINT_VALUE)

    async def test_non_light_scheduled_delay_auto_off_and_cancel(self):
        """Verify delay_seconds, off_after_seconds, cancel_scheduled, and live re-auth on non-light domains."""
        records = [
            idx_mod.EntityRecord(entity_id="fan.bedroom_fan", domain="fan", name="Ventilator", area_id="bedroom", area_name="Schlafzimmer"),
            idx_mod.EntityRecord(entity_id="switch.coffee", domain="switch", name="Kaffeemaschine", area_id="kitchen", area_name="Küche"),
        ]
        states = {
            "fan.bedroom_fan": tools_mod.LiveEntityState("fan.bedroom_fan", "off", attributes={"percentage": 0}),
            "switch.coffee": tools_mod.LiveEntityState("switch.coffee", "off", attributes={}),
        }
        cfg = scope_mod.DynamicEntitiesConfig(enabled=True)
        policy = scope_mod.ScopePolicy(cfg)
        index = idx_mod.EntityMetadataIndex(lambda: records)
        await index.async_rebuild_now()
        reader = FakeStateReader(states)
        executor = FakeExecutor()
        tasks: list[asyncio.Task] = []

        def _spawn(coro, name):
            t = asyncio.create_task(coro, name=name)
            tasks.append(t)
            return t

        scheduler = ScheduledActions(executor, _spawn)
        suite = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=policy,
            index=index,
            state_reader=reader,
            action_controller=act_mod.ActionController(executor, scheduled_actions=scheduler),
            history_service=None,
            metrics=metrics_mod.MetricsRecorder(),
        )
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.ollama_public", user_id="u1", conversation_id="c-sched")

        try:
            # 1. Immediate turn_on with off_after_seconds on fan -> turns on immediately, then turns off!
            r1 = await suite.call_tool(
                "control_entities",
                {"entity_id": "fan.bedroom_fan", "action": "turn_on", "off_after_seconds": 0.03, "params": {"percentage": 75}},
                caller,
            )
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["results"][0]["status"], "scheduled_off")
            self.assertEqual(executor.calls[-1][:4], ("fan.bedroom_fan", "fan", "turn_on", {"percentage": 75}))
            await asyncio.sleep(0.08)
            self.assertEqual(executor.calls[-1][:4], ("fan.bedroom_fan", "fan", "turn_off", {}))

            # 2. Delayed turn_on on switch -> waits, executes after delay!
            calls_before = len(executor.calls)
            r2 = await suite.call_tool(
                "control_entities",
                {"entity_id": "switch.coffee", "action": "turn_on", "delay_seconds": 0.03},
                caller,
            )
            self.assertTrue(r2["ok"], r2)
            self.assertEqual(r2["results"][0]["status"], "scheduled")
            self.assertFalse(r2["results"][0]["state_verified"])
            self.assertEqual(len(executor.calls), calls_before)
            await asyncio.sleep(0.08)
            self.assertEqual(executor.calls[-1][:4], ("switch.coffee", "switch", "turn_on", {}))

            # 3. Cancel pending scheduled action before it fires
            calls_before = len(executor.calls)
            r3 = await suite.call_tool(
                "control_entities",
                {"entity_id": "switch.coffee", "action": "turn_off", "delay_seconds": 0.2},
                caller,
            )
            self.assertTrue(r3["ok"], r3)
            r_cancel = await suite.call_tool(
                "control_entities",
                {"entity_id": "switch.coffee", "action": "cancel_scheduled"},
                caller,
            )
            self.assertTrue(r_cancel["ok"], r_cancel)
            self.assertEqual(r_cancel["results"][0]["status"], "cancelled")
            await asyncio.sleep(0.25)
            self.assertEqual(len(executor.calls), calls_before)

            # 4. Live re-authorization: if entity becomes unexposed before delay elapses, it does NOT fire!
            r4 = await suite.call_tool(
                "control_entities",
                {"entity_id": "switch.coffee", "action": "turn_off", "delay_seconds": 0.04},
                caller,
            )
            self.assertTrue(r4["ok"], r4)
            reader.exposed.discard("switch.coffee")
            await asyncio.sleep(0.08)
            self.assertEqual(len(executor.calls), calls_before)
        finally:
            scheduler.close()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def test_relaxed_entity_id_slug_resolution_and_privacy_isolation(self):
        """Underscore/separator typos on explicit entity_id resolve uniquely within domain without leaking private entities."""
        records = [
            idx_mod.EntityRecord(entity_id="light.livingroom_floor", domain="light", name="Livingroom Floor", area_id="living", area_name="Livingroom"),
            idx_mod.EntityRecord(entity_id="light.secret_room", domain="light", name="Secret Room", area_id="office", area_name="Office"),
            idx_mod.EntityRecord(entity_id="light.bed_lamp", domain="light", name="Bed Lamp", area_id="bed", area_name="Bedroom"),
            idx_mod.EntityRecord(entity_id="light.bedlamp", domain="light", name="Bedlamp", area_id="bed", area_name="Bedroom"),
        ]
        states = {
            "light.livingroom_floor": tools_mod.LiveEntityState("light.livingroom_floor", "on", attributes={"brightness": 122}),
            "light.secret_room": tools_mod.LiveEntityState("light.secret_room", "on", attributes={"brightness": 200}),
            "light.bed_lamp": tools_mod.LiveEntityState("light.bed_lamp", "off", attributes={}),
            "light.bedlamp": tools_mod.LiveEntityState("light.bedlamp", "off", attributes={}),
        }
        priv_cfg = scope_mod.DynamicEntitiesConfig(
            enabled=True,
            private_entities=(scope_mod.PrivateEntityRef(entity_id="light.secret_room"),),
        )
        index = idx_mod.EntityMetadataIndex(lambda: records)
        await index.async_rebuild_now()
        reader = FakeStateReader(states)
        executor = FakeExecutor()

        class RouteCheckerStub:
            def __init__(self, route):
                self.route = route

            async def check_tool_route(self, _fp):
                return self.route

        cloud_suite = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=scope_mod.ScopePolicy(priv_cfg),
            index=index,
            state_reader=reader,
            action_controller=act_mod.ActionController(executor),
            history_service=None,
            metrics=metrics_mod.MetricsRecorder(),
            route_checker=RouteCheckerStub("cloud"),
        )
        local_suite = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=scope_mod.ScopePolicy(priv_cfg),
            index=index,
            state_reader=reader,
            action_controller=act_mod.ActionController(executor),
            history_service=None,
            metrics=metrics_mod.MetricsRecorder(),
            route_checker=RouteCheckerStub("local"),
        )
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.ollama_public", user_id="u1", conversation_id="c-slug")

        # 1. Public typo light.living_room_floor -> light.livingroom_floor works on both control_entities & get_entity_states.
        ctrl = await cloud_suite.call_tool("control_entities", {"entity_id": "light.living_room_floor", "action": "turn_off"}, caller)
        self.assertTrue(ctrl["ok"], ctrl)
        self.assertEqual(ctrl["results"][0]["entity_id"], "light.livingroom_floor")
        self.assertEqual(executor.calls[-1][:3], ("light.livingroom_floor", "light", "turn_off"))

        st = await cloud_suite.call_tool("get_entity_states", {"entity_id": "light.living_room_floor"}, caller)
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["entities"][0]["entity_id"], "light.livingroom_floor")

        # 2. Cross-domain typo (switch.living_room_floor) does NOT match light.livingroom_floor.
        wrong_dom = await cloud_suite.call_tool("control_entities", {"entity_id": "switch.living_room_floor", "action": "turn_off"}, caller)
        self.assertFalse(wrong_dom["ok"])
        self.assertEqual(wrong_dom["error"], "not_found_or_unauthorized")

        # 3. Ambiguous normalized slug (light.bed_lamp vs light.bedlamp) refuses to guess on light.bed__lamp.
        ambig = await cloud_suite.call_tool("control_entities", {"entity_id": "light.bed__lamp", "action": "turn_on"}, caller)
        self.assertFalse(ambig["ok"])
        self.assertEqual(ambig["error"], "not_found_or_unauthorized")

        # 4. Private entity typo NEVER leaks on cloud route, but authorizes & taints on local route.
        cloud_priv_ctrl = await cloud_suite.call_tool("control_entities", {"entity_id": "light.secretroom", "action": "turn_off"}, caller)
        self.assertFalse(cloud_priv_ctrl["ok"])
        self.assertEqual(cloud_priv_ctrl["error"], "not_found_or_unauthorized")

        cloud_priv_st = await cloud_suite.call_tool("get_entity_states", {"entity_id": "light.secretroom"}, caller)
        self.assertFalse(cloud_priv_st["ok"])
        self.assertEqual(cloud_priv_st["error"], "not_found_or_unauthorized")

        local_priv_ctrl = await local_suite.call_tool("control_entities", {"entity_id": "light.secretroom", "action": "turn_off"}, caller)
        self.assertTrue(local_priv_ctrl["ok"], local_priv_ctrl)
        self.assertEqual(local_priv_ctrl["results"][0]["entity_id"], "light.secret_room")
        self.assertEqual(local_priv_ctrl.get(scope_mod.TAINT_KEY), scope_mod.TAINT_VALUE)

        local_priv_st = await local_suite.call_tool("get_entity_states", {"entity_id": "light.secretroom"}, caller)
        self.assertTrue(local_priv_st["ok"], local_priv_st)
        self.assertEqual(local_priv_st["entities"][0]["entity_id"], "light.secret_room")
        self.assertEqual(local_priv_st.get(scope_mod.TAINT_KEY), scope_mod.TAINT_VALUE)

        # 5. Context prompt clarifies relative brightening and forbids pre-tool narration in DE and EN.
        de_prompt, _ = ctx_mod.build_initial_context(
            index.snapshot, priv_cfg, scope_mod.ScopeKind.PUBLIC, is_visible=lambda r: r.entity_id != "light.secret_room", language="de-DE"
        )
        en_prompt, _ = ctx_mod.build_initial_context(
            index.snapshot, priv_cfg, scope_mod.ScopeKind.PUBLIC, is_visible=lambda r: r.entity_id != "light.secret_room", language="en-US"
        )
        web_prompt, _ = ctx_mod.build_initial_context(
            index.snapshot, priv_cfg, scope_mod.ScopeKind.PUBLIC, is_visible=lambda r: False,
            language="de-DE", web_search_enabled=True,
        )
        self.assertIn("Name sources only if explicitly asked", web_prompt)
        self.assertIn("Never read URLs aloud", web_prompt)
        self.assertIn("without asking permission", web_prompt)
        self.assertIn("sofort search_web auf", web_prompt)
        self.assertNotIn("Briefly name the source", web_prompt)
        self.assertIn("relative_brightness_pct=50", de_prompt)
        self.assertIn("keinen Vorabtext", de_prompt)
        self.assertIn("relative_brightness_pct", en_prompt)
        self.assertIn("without spoken narration or preamble", en_prompt)


class EntityAnalyticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = datetime(2026, 4, 6, 12, tzinfo=timezone.utc)
        self.hp = FakeHistoryProvider()
        self.suite, self.reader, *_ = make_fixture(
            {"dynamic_history_enabled": True, "dynamic_history_max_hours": 8784},
            history_provider=self.hp, now=lambda: self.now,
        )
        self.suite.history_service = hist_mod.BoundedHistoryService(
            self.hp, self.suite.policy.config, timezone_name="Europe/Berlin"
        )
        self.caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation")
        self.eid = "binary_sensor.window_office"

    async def history(self, **args):
        return await self.suite.call_tool("get_entity_history", {"entity_id": self.eid, **args}, self.caller)

    async def live(self, **args):
        return await self.suite.call_tool("get_entity_states", args, self.caller)

    async def test_daily_duration_entries_and_state_at(self):
        self.hp.data[self.eid] = [
            hist_mod.HistorySample(f"2026-04-0{day}T{hour:02}:00:00+02:00", state)
            for day, hour, state in (
                (4, 21, "on"), (5, 1, "on"), (5, 2, "off"), (5, 4, "on"),
                (5, 5, "on"), (5, 6, "off"), (6, 0, "on"),
            )
        ]
        for agg, field, expected in (("duration", "duration_seconds", 14400), ("count", "count", 1)):
            res = await self.history(period="yesterday", state="on", aggregation=agg)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["entities"][0][field], expected)

        # Omitting state for aggregation="duration" on a discrete entity returns per-state durations.
        by_state = await self.history(period="yesterday", aggregation="duration")
        self.assertTrue(by_state["ok"], by_state)
        ent = by_state["entities"][0]
        self.assertEqual(ent["durations_by_state"], {"off": 72000.0, "on": 14400.0})
        self.assertEqual(ent["latest"], "off")

        last = await self.history(period="yesterday", state="on", aggregation="last_occurrence")
        self.assertEqual(last["entities"][0]["last_occurrence"]["at"], "2026-04-05T02:00:00+00:00")
        changes = await self.history(period="yesterday", aggregation="transitions")
        self.assertEqual([x["state"] for x in changes["entities"][0]["transitions"]], ["off", "on", "off"])
        point = await self.history(aggregation="state_at", at="2026-04-05T04:00")
        self.assertEqual(point["entities"][0]["state"], "on")
        today = await self.history(period="today", aggregation="count", state="on")
        self.assertEqual(today["entities"][0]["count"], 1)

        # High-cardinality sensors (>10 distinct states) ask for an explicit state.
        self.hp.data[self.eid] = [
            hist_mod.HistorySample(f"2026-04-05T{h:02}:00:00+02:00", f"{18 + h}.0")
            for h in range(12)
        ]
        too_many = await self.history(period="yesterday", aggregation="duration")
        self.assertEqual(too_many["entities"][0]["error"], "too_many_states_for_duration")

    def test_calendar_boundaries_dst_week_month_and_absolute_times(self):
        from zoneinfo import ZoneInfo
        from local_first_ai_gateway.dynamic_entities.history_time import resolve_windows

        def resolve(now, **args):
            return resolve_windows(now=now, zone=ZoneInfo("Europe/Berlin"),
                                   max_hours=8784, aggregation="summary", **args)[0]

        for month, day, expected in ((3, 30, 23), (10, 26, 25)):
            now = datetime(2026, month, day, 9, tzinfo=timezone.utc)
            self.assertEqual(resolve(now, period="yesterday").hours, expected)
        self.assertEqual(resolve(self.now, period="last_month").hours, 743)
        self.assertEqual(resolve(self.now, period="last_week").hours, 168)
        self.assertEqual(resolve(self.now, period="this_week").hours, 14)
        self.assertEqual(resolve(self.now, period="this_month").hours, 134)
        for invalid in ("2026-03-29T02:30", "2025-10-26T02:30"):
            with self.assertRaises(ValueError):
                resolve(self.now, start=invalid)
        self.assertEqual(resolve(self.now, start="2025-10-26T02:30+02:00", end="2025-10-26T02:30+01:00").hours, 1)

    async def test_weighted_summary_comparison_units_and_errors(self):
        self.eid = "sensor.office_temp"
        self.hp.data[self.eid] = [
            hist_mod.HistorySample(f"2026-04-06T{hour:02}:00:00Z", str(value), value, "°C")
            for hour, value in ((4, 15), (8, 20), (11, 24))
        ]
        res = await self.history(start="2026-04-06T08:00Z", end="2026-04-06T12:00Z", compare_to="previous_period")
        row = res["entities"][0]
        self.assertEqual(row["mean"], 21)
        self.assertEqual(row["comparison"]["difference"]["mean"], 6)
        self.hp.data[self.eid].append(hist_mod.HistorySample("2026-04-06T11:30Z", "68", 68, "°F"))
        bad = await self.history(hours=4)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "incompatible_units")
        self.hp.data[self.eid].clear()
        self.assertEqual((await self.history(hours=1))["error"], "no_history")

    async def test_unknown_gaps_and_all_missing_reads_are_not_silent_zeroes(self):
        self.hp.data[self.eid] = [
            hist_mod.HistorySample("2026-04-06T09:00Z", "on"),
            hist_mod.HistorySample("2026-04-06T10:00Z", "unavailable"),
            hist_mod.HistorySample("2026-04-06T11:00Z", "on"),
        ]
        duration = await self.history(hours=4, state="on", aggregation="duration")
        self.assertTrue(duration["partial"])
        self.assertEqual(duration["entities"][0]["duration_seconds"], 7200)
        count = await self.history(hours=4, state="on", aggregation="count")
        self.assertEqual(count["entities"][0]["count"], 0)
        self.assertTrue(count["partial"])
        unavailable = await self.history(start="2026-04-06T10:00Z", end="2026-04-06T11:00Z",
                                         state="on", aggregation="duration")
        self.assertFalse(unavailable["ok"])

    async def test_history_default_interval_and_response_budget(self):
        suite, *_ = make_fixture({"dynamic_history_enabled": True, "dynamic_history_max_hours": 6,
                                  "dynamic_result_bytes": 1024}, history_provider=self.hp, now=lambda: self.now)
        self.hp.data[self.eid] = [
            hist_mod.HistorySample((self.now - timedelta(minutes=101-i)).isoformat(), str(i % 2))
            for i in range(101)
        ]
        result = await suite.call_tool("get_entity_history", {
            "entity_id": self.eid, "aggregation": "transitions",
        }, self.caller)
        self.assertEqual(result["interval_hours"], 6)
        self.assertTrue(result["truncated"])
        self.assertTrue(result["ok"])
        self.assertLessEqual(len(json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode()), 1024)
        self.assertEqual(result["entities"][0]["transitions"][-1]["at"], self.hp.data[self.eid][-1].timestamp)

    async def test_invalid_queries_and_privacy_fail_before_recorder(self):
        for args in (
            {"hours": float("nan")}, {"period": "today", "hours": 3},
            {"period": "next_week"}, {"at": "2027-01-01", "aggregation": "state_at"},
            {"attribute": "access_token"},
            {"compare_start": "2026-03-01"}, {"aggregation": "count", "period": "last_month"},
            {"aggregation": "duration", "source": "statistics", "state": "on"},
            {"entity_id": "light.priv_member", "period": "today"},
        ):
            self.assertFalse((await self.history(**args))["ok"], args)
        self.assertEqual(self.hp.calls, [])

    async def test_statistics_selection_comparison_and_permission_changes(self):
        from unittest.mock import AsyncMock
        self.eid = "sensor.energy_kwh"
        self.hp.fetch_statistics = AsyncMock(side_effect=[
            {self.eid: {"unit": "kWh", "delta": 20}},
            {self.eid: {"unit": "kWh", "delta": 15}},
        ])
        result = await self.history(period="last_month", aggregation="delta",
                                    compare_start="2026-02-01", compare_end="2026-03-01")
        self.assertEqual(result["source"], "home_assistant_statistics")
        self.assertEqual(result["entities"][0]["comparison"]["difference"]["delta"], 5)
        self.assertEqual(self.hp.fetch_statistics.await_count, 2)
        self.assertFalse(self.hp.calls)

        async def revoke(*args, **kwargs):
            self.reader.exposed.clear()
            return {self.eid: {"delta": 42}}

        self.hp.fetch_statistics = AsyncMock(side_effect=revoke)
        self.hp.retention_days = lambda: 10
        result = await self.history(start="2026-03-01", end="2026-03-02", aggregation="delta")
        self.assertEqual(result, {"ok": False, "error": "not_found_or_unauthorized"})
        self.hp.fetch_statistics.assert_awaited_once()

    async def test_native_recorder_attribute_and_statistics_bridge(self):
        from unittest.mock import Mock, patch
        from local_first_ai_gateway.dynamic_entities.ha_adapter import HaHistoryProvider

        async def job(fn):
            return fn()

        self.eid = "sensor.office_temp"
        report = types.SimpleNamespace(state="heat", last_updated=self.now - timedelta(hours=4),
                                       attributes={"current_temperature": 21.5, "secret": "hidden"})
        raw = Mock(return_value={self.eid: [report]})
        stats = Mock(return_value={"change": 12, "secret": "hidden"})
        hass = types.SimpleNamespace(
            states=types.SimpleNamespace(get=lambda _: report),
            config=types.SimpleNamespace(units=types.SimpleNamespace(temperature_unit="°C")),
        )
        self.suite.history_service = hist_mod.BoundedHistoryService(HaHistoryProvider(hass), self.suite.policy.config)
        recorder = types.SimpleNamespace(async_add_executor_job=job)
        with patch.dict(sys.modules, {
            "homeassistant.components.recorder": types.SimpleNamespace(get_instance=lambda _: recorder),
            "homeassistant.components.recorder.history": types.SimpleNamespace(get_significant_states=raw),
            "homeassistant.components.recorder.statistics": types.SimpleNamespace(statistic_during_period=stats),
        }):
            result = await self.history(hours=4, attribute="current_temperature")
            self.assertEqual(result["entities"][0]["mean"], 21.5)
            self.assertEqual(result["entities"][0]["unit"], "°C")
            self.assertFalse(raw.call_args.kwargs["significant_changes_only"])
            delta = await self.history(source="statistics", aggregation="delta")
            self.assertEqual(delta["entities"][0]["delta"], 12)
            self.assertEqual(stats.call_args.args[4], {"change"})
            self.assertNotIn("hidden", str((delta, result)))

    async def test_grouping_sorting_and_attribute_readout(self):
        lights = ["light.living_1", "light.living_2", "light.desk_lamp", "light.kitchen_ceil"]
        for eid, value in zip(lights, (10, 40, 100, 150)):
            self.reader.states[eid] = tools_mod.LiveEntityState(
                eid, "on", last_updated="2026-01-02T00:00Z", last_changed="2026-01-01T00:00Z",
                attributes={"brightness": value, "supported_color_modes": ["brightness"], "access_token": "hidden"}
            )
        result = await self.live(domain="light", group_by="area", attribute="brightness",
                                 aggregation="average", sort_by="value", order="desc")
        self.assertEqual([(g["area"], g["value"]) for g in result["groups"]],
                         [("Küche", 150), ("Büro", 100), ("Wohnzimmer", 25)])
        args = dict(domain="light", attribute="brightness_pct", below=50, sort_by="value", order="desc", limit=1)
        first = await self.live(**args)
        second = await self.live(**args, cursor=first["next_cursor"])
        self.assertEqual(first["entities"][0]["entity_id"], "light.desk_lamp")
        self.assertEqual(second["entities"][0]["entity_id"], "light.living_2")
        self.assertEqual(first["entities"][0]["unit"], "%")
        self.assertNotEqual(first["entities"][0]["last_changed"], first["entities"][0]["last_updated"])
        self.assertFalse((await self.live(domain="light", attribute="access_token"))["ok"])
        capabilities = await self.live(entity_id=lights[0], include_capabilities=True)
        actions = capabilities["entities"][0]["capabilities"]["actions"]
        self.assertIn("turn_on", actions)
        self.assertNotIn("rainbow", actions)
        self.assertNotIn("color_name", actions["turn_on"])
        self.assertNotIn("hidden", str(capabilities))
        self.reader.controllable = set()
        denied = await self.live(entity_id=lights[0], include_capabilities=True)
        self.assertEqual(denied["entities"][0]["capabilities"]["actions"], {})

    async def test_attribute_equality_and_group_pagination(self):
        lights = ["light.living_1", "light.living_2", "light.desk_lamp"]
        for i, eid in enumerate(lights):
            self.reader.states[eid] = tools_mod.LiveEntityState(
                eid, "on", attributes={"effect": "pulse" if i else "steady"}
            )
        selection = await self.live(domain="light", attribute="effect", attribute_value="pulse")
        self.assertEqual({row["entity_id"] for row in selection["entities"]}, set(lights[1:]))
        args = dict(domain="light", group_by="area", limit=1, sort_by="count", order="desc")
        page = await self.live(**args)
        self.assertEqual(page["groups"], [{"area": "Wohnzimmer", "count": 2, "value": 2}])
        self.assertTrue(page["has_more"])
        next_page = await self.live(**args, cursor=page["next_cursor"])
        self.assertEqual(next_page["groups"][0]["count"], 1)
        for option in ({"sort_by": "secret"}, {"group_by": "invalid"}, {"order": "invalid"},
                       {"exclude_groups": "false"}, {"include_capabilities": 1}):
            self.assertFalse((await self.live(domain="light", **option))["ok"])

    async def test_exclude_groups_before_counting(self):
        suite, *_ = make_fixture({"dynamic_private_entities": []})
        args = {"domain": "light", "aggregation": "count"}
        all_lights = await suite.call_tool("get_entity_states", args, self.caller)
        individual = await suite.call_tool("get_entity_states", {**args, "exclude_groups": True}, self.caller)
        self.assertEqual(all_lights["count"], individual["count"] + 1)

    async def test_history_aliases_area_filter_and_error_hints(self):
        self.hp.data["sensor.office_temp"] = [
            hist_mod.HistorySample((self.now - timedelta(hours=20)).isoformat(), "20.5", 20.5, "°C"),
            hist_mod.HistorySample((self.now - timedelta(hours=18)).isoformat(), "22.1", 22.1, "°C"),
        ]
        # Aggregation aliases (max/min/mean/avg/average) normalize to summary and include area
        for alias in ("max", "MIN", "mean", "avg", "average"):
            res = await self.suite.call_tool("get_entity_history", {
                "entity_id": "sensor.office_temp", "period": "Yesterday", "aggregation": alias,
            }, self.caller)
            self.assertTrue(res["ok"], alias)
            self.assertEqual(res["aggregation"], "summary")
            self.assertEqual(res["entities"][0]["max"], 22.1)
            self.assertEqual(res["entities"][0]["area"], "Büro")

        # Filter-based discovery (area + domain + device_class) works on get_entity_history
        by_area = await self.suite.call_tool("get_entity_history", {
            "area": "Büro", "domain": "sensor", "device_class": "temperature", "period": "yesterday", "aggregation": "max",
        }, self.caller)
        self.assertTrue(by_area["ok"])
        self.assertEqual(by_area["entities"][0]["entity_id"], "sensor.office_temp")
        self.assertEqual(by_area["entities"][0]["max"], 22.1)

        # Invalid aggregation and period return allowed values for self-correction
        bad_agg = await self.history(aggregation="median")
        self.assertFalse(bad_agg["ok"])
        self.assertEqual(bad_agg["error"], "unsupported_aggregation")
        self.assertIn("summary", bad_agg["allowed_aggregations"])

        bad_period = await self.history(period="next_week")
        self.assertFalse(bad_period["ok"])
        self.assertEqual(bad_period["error"], "invalid_period")
        self.assertIn("yesterday", bad_period["allowed_periods"])

        # State query avg/mean aliases and error hints
        self.reader.states["sensor.office_temp"] = tools_mod.LiveEntityState(
            "sensor.office_temp", "21.0", attributes={"unit_of_measurement": "°C"}
        )
        avg_state = await self.live(entity_id="sensor.office_temp", aggregation="avg")
        self.assertTrue(avg_state["ok"])
        self.assertEqual(avg_state["aggregation"], "average")
        self.assertEqual(avg_state["value"], 21.0)
        bad_state_agg = await self.live(entity_id="sensor.office_temp", aggregation="median")
        self.assertFalse(bad_state_agg["ok"])
        self.assertIn("average", bad_state_agg["allowed_aggregations"])


class ToolSchemaModeTests(unittest.TestCase):
    def test_effective_tool_schema_defaults_and_migration(self):
        cfg_default = scope_mod.DynamicEntitiesConfig.from_options({})
        self.assertEqual(cfg_default.tool_schema, "standard")
        self.assertFalse(cfg_default.v2)

        cfg_legacy_v2 = scope_mod.DynamicEntitiesConfig.from_options({"dynamic_api_v2": True})
        self.assertEqual(cfg_legacy_v2.tool_schema, "extended")
        self.assertTrue(cfg_legacy_v2.v2)

        cfg_simple = scope_mod.DynamicEntitiesConfig.from_options({"dynamic_tool_schema": "simple"})
        self.assertEqual(cfg_simple.tool_schema, "simple")
        self.assertFalse(cfg_simple.v2)

        cfg_override = scope_mod.DynamicEntitiesConfig.from_options(
            {"dynamic_tool_schema": "simple", "dynamic_api_v2": True}
        )
        self.assertEqual(cfg_override.tool_schema, "simple")
        self.assertFalse(cfg_override.v2)

        cfg_extended = scope_mod.DynamicEntitiesConfig.from_options({"dynamic_tool_schema": "extended"})
        self.assertEqual(cfg_extended.tool_schema, "extended")
        self.assertTrue(cfg_extended.v2)

        cfg_invalid = scope_mod.DynamicEntitiesConfig.from_options({"dynamic_tool_schema": "unknown"})
        self.assertEqual(cfg_invalid.tool_schema, "standard")
        self.assertFalse(cfg_invalid.v2)

    def test_v1_simple_vs_standard_tool_specs(self):
        from local_first_ai_gateway.dynamic_entities import ha_adapter as adapter_mod
        cfg = scope_mod.DynamicEntitiesConfig.from_options({"dynamic_tool_schema": "simple"})

        simple_states_desc, simple_states_spec = adapter_mod._v1_states_tool_spec(True)
        std_states_desc, std_states_spec = adapter_mod._v1_states_tool_spec(False)
        self.assertEqual(set(simple_states_spec), {"entity_ids", "entity_id", "query", "area", "domain"})
        self.assertGreater(len(std_states_spec), len(simple_states_spec))
        self.assertIn("aggregation", std_states_spec)
        self.assertNotIn("aggregation", simple_states_desc)
        self.assertIn("window/door 'on'=open, 'off'=closed", simple_states_desc)
        self.assertIn("window/door 'on'=open, 'off'=closed", std_states_desc)

        simple_hist_desc, simple_hist_spec = adapter_mod._v1_history_tool_spec(cfg, True)
        std_hist_desc, std_hist_spec = adapter_mod._v1_history_tool_spec(cfg, False)
        self.assertEqual(set(simple_hist_spec), {"entity_ids", "entity_id", "hours", "aggregation"})
        self.assertGreater(len(std_hist_spec), len(simple_hist_spec))
        self.assertIn("compare_to", std_hist_spec)
        self.assertNotIn("min/max/mean", simple_hist_desc)

    def test_v1_control_tool_spec_domain_scoping_and_prompt_accuracy(self):
        from local_first_ai_gateway.dynamic_entities import ha_adapter as adapter_mod

        all_desc_en, all_spec = adapter_mod._v1_control_tool_spec(set(), "en", False)
        scoped_desc_de, scoped_spec = adapter_mod._v1_control_tool_spec({"light", "climate"}, "de", True)
        self.assertEqual(set(all_spec), set(scoped_spec))
        self.assertEqual(len(scoped_spec), 16)
        self.assertIn("Light:", scoped_spec["params"][2])
        self.assertIn("Climate:", scoped_spec["params"][2])
        self.assertNotIn("Todo:", scoped_spec["params"][2])
        self.assertNotIn("Vacuum:", scoped_spec["params"][2])
        self.assertNotIn("add_item", scoped_spec["action"][2])
        self.assertLess(len(scoped_spec["params"][2]), len(all_spec["params"][2]))
        self.assertLess(len(scoped_desc_de), 260)
        self.assertIn("Control exposed devices", all_desc_en)

        # Verify v2 control spec domain-scoping and _build_fields enum handling
        base_v2_spec = {
            "action": (str, True, "HA action"),
            "params": (dict, False, "Extra params"),
            "scope": (("current_area", "home"), False, "Scope"),
        }
        scoped_v2 = adapter_mod._v2_scoped_control_spec(base_v2_spec, {"light"})
        self.assertIn("Light:", scoped_v2["params"][2])
        self.assertNotIn("Todo:", scoped_v2["params"][2])
        self.assertEqual(base_v2_spec["params"][2], "Extra params")

        class _FakeLib:
            Required = staticmethod(lambda name, description="": ("req", name, description))
            Optional = staticmethod(lambda name, description="": ("opt", name, description))
            In = staticmethod(lambda choices: ("in", tuple(choices)))
            Any = staticmethod(lambda *types: ("any", types))
            Schema = staticmethod(lambda fields: fields)

        built = adapter_mod._build_fields(_FakeLib, base_v2_spec)
        self.assertEqual(built[("opt", "scope", "Scope")], ("in", ("current_area", "home")))

        snap = asyncio.run(idx_mod.EntityMetadataIndex(lambda: [
            idx_mod.EntityRecord("light.desk", "light", "Desk Light", area_id="office", area_name="Office"),
        ]).async_rebuild_now())
        for schema_mode in ("simple", "standard"):
            cfg_mode = scope_mod.DynamicEntitiesConfig.from_options({"dynamic_tool_schema": schema_mode})
            for lang in ("en", "de"):
                prompt, has_ents = ctx_mod.build_static_instructions(
                    snap, cfg_mode, scope_mod.ScopeKind.PUBLIC, is_visible=lambda _r: True, language=lang
                )
                self.assertTrue(has_ents)
                self.assertNotIn("never label", prompt)
                self.assertNotIn("nie label", prompt)
                self.assertIn("After search_entities, call control_entities immediately", prompt)
                if schema_mode == "simple":
                    self.assertNotIn("next_cursor", prompt)
                else:
                    self.assertIn("next_cursor", prompt)

    def test_v1_error_hints_and_active_tool_tracking(self):
        async def _run():
            suite, _, executor, _, _ = make_fixture()
            caller = scope_mod.CallerInfo(
                platform="ollama",
                assistant="conversation",
                agent_id="conversation.gateway_public",
                agent_model="gateway-voice:latest",
                agent_endpoint_url="http://127.0.0.1:8000",
                conversation_id="conv-hints",
                device_id="dev-sat-1",
            )

            bad_action = await suite.call_tool(
                "control_entities", {"entity_id": "light.desk_lamp", "action": "open_cover"}, caller
            )
            self.assertFalse(bad_action["ok"])
            self.assertEqual(bad_action["error"], "unsupported_action")
            self.assertIn("turn_on", bad_action["allowed_actions"])

            no_target = await suite.call_tool("control_entities", {"action": "turn_on"}, caller)
            self.assertFalse(no_target["ok"])
            self.assertIn("search_entities", no_target["hint"])

            dup_params = await suite.call_tool(
                "control_entities",
                {"entity_id": "light.desk_lamp", "action": "turn_on", "brightness_pct": 50, "params": {"brightness_pct": 40}},
                caller,
            )
            self.assertFalse(dup_params["ok"])
            self.assertEqual(dup_params["error"], "duplicate_action_parameters")
            self.assertEqual(dup_params["duplicate_params"], ["brightness_pct"])
            self.assertIn("hint", dup_params)

            empty_states = await suite.call_tool("get_entity_states", {}, caller)
            self.assertFalse(empty_states["ok"])
            self.assertEqual(empty_states["error"], "not_found_or_unauthorized")
            self.assertIn("hint", empty_states)

            # Verify active tool tracking during in-flight v1 execution
            observed_active = []
            orig_execute = executor.execute

            async def _slow_execute(entity_id, domain, action, params, *, user_id=None):
                observed_active.append(suite.has_active_tool_for_device("dev-sat-1"))
                return await orig_execute(entity_id, domain, action, params, user_id=user_id)

            executor.execute = _slow_execute
            self.assertFalse(suite.has_active_tool_for_device("dev-sat-1"))
            res = await suite.call_tool(
                "control_entities", {"entity_id": "light.desk_lamp", "action": "turn_on"}, caller
            )
            self.assertTrue(res["ok"])
            self.assertEqual(observed_active, [True])
            self.assertFalse(suite.has_active_tool_for_device("dev-sat-1"))

        asyncio.run(_run())


class ParallelLightActionsPilotTests(unittest.IsolatedAsyncioTestCase):
    def _make_lights(self, count: int, bridges: int):
        recs = []
        for i in range(count):
            bridge = f"bridge-{i % bridges}" if bridges > 0 else None
            recs.append(idx_mod.EntityRecord(
                entity_id=f"light.room_{i}",
                domain="light",
                name=f"Room Light {i}",
                area_id="room",
                area_name="Room",
                registry_id=f"reg-room-{i}",
                device_id=f"dev-room-{i}",
                bridge_id=bridge,
                source="registry",
                capabilities=("turn_on", "turn_off", "toggle"),
            ))
        return recs

    async def test_d_opt_in_bounds_per_bridge_reverse_order_and_slow_bridge(self):
        """D: opt-in parallel light writes respect max 4 total, 1 per bridge, input order, and slow-bridge isolation."""
        recs = self._make_lights(8, bridges=4)
        eids = [r.entity_id for r in recs]
        bridge_of = {r.entity_id: r.bridge_id for r in recs}

        # Controlled event-based executor (zero wall-clock flakiness)
        active_total = 0
        max_total = 0
        active_by_bridge: dict[str, int] = {}
        max_by_bridge: dict[str, int] = {}
        gates = {eid: asyncio.Event() for eid in eids}
        entered = {eid: asyncio.Event() for eid in eids}
        listeners = []

        class ControlledExecutor:
            def __init__(self):
                self.calls = []
                self.unsubscribed = 0

            def subscribe_updates(self, _ids, notify):
                listeners.append(notify)
                def _unsub():
                    self.unsubscribed += 1
                    if notify in listeners:
                        listeners.remove(notify)
                return _unsub

            async def execute(self, entity_id, domain, action, params, *, user_id=None):
                nonlocal active_total, max_total
                self.calls.append((entity_id, action))
                active_total += 1
                max_total = max(max_total, active_total)
                b = bridge_of[entity_id]
                active_by_bridge[b] = active_by_bridge.get(b, 0) + 1
                max_by_bridge[b] = max(max_by_bridge.get(b, 0), active_by_bridge[b])
                entered[entity_id].set()
                try:
                    await gates[entity_id].wait()
                finally:
                    active_total -= 1
                    active_by_bridge[b] -= 1
                return act_mod.ActionInvocationOutcome(True, True, "off")

        exec_obj = ControlledExecutor()
        suite, reader, _, _, _ = make_fixture(
            {
                "dynamic_action_target_limit": 20,
                "dynamic_parallel_light_actions": True,
                "dynamic_parallel_light_max_concurrent": 4,
                "dynamic_parallel_light_per_bridge": 1,
            },
            executor=exec_obj,
            extra=recs,
        )
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", user_id="u1")

        task = asyncio.create_task(suite.call_tool(
            "control_entities",
            {"action": "turn_off", "entity_ids": eids, "group_intent": True},
            caller,
            invocation_id="inv-par-8",
        ))

        # Wave 1: first 4 lights (bridges 0..3) enter concurrently; bridges 0..3 second wave must wait.
        await asyncio.wait_for(asyncio.gather(*(entered[e].wait() for e in eids[:4])), timeout=1.0)
        await asyncio.sleep(0)
        self.assertEqual(max_total, 4)
        self.assertTrue(all(not entered[e].is_set() for e in eids[4:]))

        # Slow bridge-0 stays blocked while bridges 1, 2, 3 finish in REVERSE order and run their 2nd wave!
        for eid in ("light.room_3", "light.room_2", "light.room_1"):
            gates[eid].set()
        await asyncio.wait_for(asyncio.gather(*(entered[e].wait() for e in ("light.room_5", "light.room_6", "light.room_7"))), timeout=1.0)
        # Bridge 0's second light (light.room_4) must STILL be blocked while light.room_0 holds bridge-0!
        self.assertFalse(entered["light.room_4"].is_set())
        for eid in ("light.room_7", "light.room_6", "light.room_5"):
            gates[eid].set()

        # Now release slow bridge-0 wave 1 -> wave 2 enters and finishes
        gates["light.room_0"].set()
        await asyncio.wait_for(entered["light.room_4"].wait(), timeout=1.0)
        gates["light.room_4"].set()

        res = await asyncio.wait_for(task, timeout=1.0)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(max_total, 4)
        self.assertEqual(max(max_by_bridge.values()), 1)
        # Input order strictly preserved despite reverse-order completion!
        self.assertEqual([r["entity_id"] for r in res["results"]], eids)
        self.assertEqual(len(exec_obj.calls), 8)
        self.assertEqual(listeners, [])
        self.assertEqual(exec_obj.unsubscribed, 1)

    async def test_d_one_bridge_limit_one_unknown_topology_and_ineligible_stay_serial(self):
        """1-bridge fixture caps concurrency at 1; default-off, unknown topology, toggle, schedule stay serial."""
        for label, opts, bridge_count, action, extra_args in (
            ("default_off", {"dynamic_parallel_light_actions": False}, 4, "turn_off", {}),
            ("one_bridge_limit_1", {"dynamic_parallel_light_actions": True, "dynamic_parallel_light_per_bridge": 1}, 1, "turn_off", {}),
            ("unknown_topology", {"dynamic_parallel_light_actions": True}, 0, "turn_off", {}),
            ("toggle_serial", {"dynamic_parallel_light_actions": True}, 4, "toggle", {}),
            ("relative_serial", {"dynamic_parallel_light_actions": True}, 4, "turn_on", {"relative_brightness_pct": -10}),
        ):
            with self.subTest(case=label):
                recs = self._make_lights(4, bridges=bridge_count)
                eids = [r.entity_id for r in recs]
                active = 0
                peak = 0

                class CountingExec:
                    async def execute(self, entity_id, domain, act, params, *, user_id=None):
                        nonlocal active, peak
                        active += 1
                        peak = max(peak, active)
                        await asyncio.sleep(0.005)
                        active -= 1
                        return act_mod.ActionInvocationOutcome(True, True, "off")

                suite, *_ = make_fixture(
                    {"dynamic_action_target_limit": 10, **opts},
                    executor=CountingExec(),
                    extra=recs,
                )
                caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", user_id="u1")
                res = await suite.call_tool(
                    "control_entities",
                    {"action": action, "entity_ids": eids, "group_intent": True, **extra_args},
                    caller,
                )
                self.assertTrue(res["ok"], (label, res))
                self.assertEqual(peak, 1, f"Expected serial peak=1 for {label}, got {peak}")

    async def test_d_overlapping_requests_admission_order_mid_queue_permission_loss_and_cancellation(self):
        """Overlapping requests serialize per target in admission order; mid-queue revocation & cancellation fail safely."""
        recs = self._make_lights(4, bridges=4)
        eids = [r.entity_id for r in recs]
        order = []
        gate0 = asyncio.Event()
        entered0 = asyncio.Event()

        class OverlapExec:
            async def execute(self, entity_id, domain, action, params, *, user_id=None):
                order.append((entity_id, action))
                if entity_id == "light.room_0" and action == "turn_on":
                    entered0.set()
                    await gate0.wait()
                return act_mod.ActionInvocationOutcome(True, True, "on" if action == "turn_on" else "off")

        suite, reader, _, _, _ = make_fixture(
            {"dynamic_action_target_limit": 10, "dynamic_parallel_light_actions": True},
            executor=OverlapExec(),
            extra=recs,
        )
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", user_id="u1")

        # Request 1 (parallel turn_on) and Request 2 (serial single-target turn_off on light.room_0)
        t1 = asyncio.create_task(suite.call_tool(
            "control_entities", {"action": "turn_on", "entity_ids": eids[:2], "group_intent": True}, caller, invocation_id="ov-1"
        ))
        await asyncio.wait_for(entered0.wait(), timeout=1.0)
        t2 = asyncio.create_task(suite.call_tool(
            "control_entities", {"action": "turn_off", "entity_id": "light.room_0"}, caller, invocation_id="ov-2"
        ))
        await asyncio.sleep(0)
        # Request 2 on light.room_0 must NOT run until Request 1 finishes light.room_0!
        self.assertNotIn(("light.room_0", "turn_off"), order)
        gate0.set()
        r1, r2 = await asyncio.gather(t1, t2)
        self.assertTrue(r1["ok"] and r2["ok"])
        idx_on = order.index(("light.room_0", "turn_on"))
        idx_off = order.index(("light.room_0", "turn_off"))
        self.assertLess(idx_on, idx_off)

        # Mid-queue permission loss on bridge-0 wave 2 (light.room_4 queued behind light.room_0)
        recs8 = self._make_lights(8, bridges=4)
        eids8 = [r.entity_id for r in recs8]
        gate_perm = asyncio.Event()
        entered_perm = asyncio.Event()
        dispatched = []

        class PermExec:
            async def execute(self, entity_id, domain, action, params, *, user_id=None):
                dispatched.append(entity_id)
                if entity_id == "light.room_0":
                    entered_perm.set()
                    await gate_perm.wait()
                return act_mod.ActionInvocationOutcome(True, True, "off")

        suite_p, reader_p, _, _, _ = make_fixture(
            {"dynamic_action_target_limit": 10, "dynamic_parallel_light_actions": True},
            executor=PermExec(),
            extra=recs8,
        )
        reader_p.controllable = set(eids8)
        tp = asyncio.create_task(suite_p.call_tool(
            "control_entities", {"action": "turn_off", "entity_ids": eids8, "group_intent": True}, caller, invocation_id="perm-1"
        ))
        await asyncio.wait_for(entered_perm.wait(), timeout=1.0)
        # Revoke control on light.room_4 while it is queued behind light.room_0 on bridge-0!
        reader_p.controllable.discard("light.room_4")
        gate_perm.set()
        rp = await asyncio.wait_for(tp, timeout=1.0)
        self.assertFalse(rp["ok"])
        self.assertEqual(rp["status"], "partial")
        self.assertNotIn("light.room_4", dispatched)
        row4 = next(r for r in rp["results"] if r["entity_id"] == "light.room_4")
        self.assertEqual(row4["status"], "not_authorized")

        # Cancellation mid-batch stops queued work, drains workers, releases locks, and marks guard unknown
        gate_c = asyncio.Event()
        entered_c = asyncio.Event()
        dispatched_c = []
        listeners_c = []

        class CancelExec:
            def subscribe_updates(self, _ids, notify):
                listeners_c.append(notify)
                return lambda: listeners_c.remove(notify) if notify in listeners_c else None

            async def execute(self, entity_id, domain, action, params, *, user_id=None):
                dispatched_c.append(entity_id)
                entered_c.set()
                await gate_c.wait()
                return act_mod.ActionInvocationOutcome(True, True, "off")

        suite_c, *_ = make_fixture(
            {"dynamic_action_target_limit": 10, "dynamic_parallel_light_actions": True},
            executor=CancelExec(),
            extra=recs8,
        )
        tc = asyncio.create_task(suite_c.call_tool(
            "control_entities", {"action": "turn_off", "entity_ids": eids8, "group_intent": True}, caller, invocation_id="cancel-1"
        ))
        await asyncio.wait_for(entered_c.wait(), timeout=1.0)
        tc.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await tc
        # Queued wave-2 lights never started, listeners & target locks cleaned up, replay guard blocks retry!
        self.assertLessEqual(len(dispatched_c), 4)
        self.assertEqual(listeners_c, [])
        self.assertEqual(suite_c.action_controller._target_tails, {})
        self.assertEqual(suite_c.action_controller._controller_slots.active, 0)
        retry = await suite_c.call_tool(
            "control_entities", {"action": "turn_off", "entity_ids": eids8, "group_intent": True}, caller, invocation_id="cancel-1"
        )
        self.assertFalse(retry["ok"])
        self.assertEqual(retry["error"], "unknown_outcome_do_not_retry")

    async def test_d_shared_verification_window_and_accepted_unverified(self):
        """One shared 750ms window handles reverse-order events and preserves accepted_unverified for missing reports."""
        recs = self._make_lights(4, bridges=4)
        eids = [r.entity_id for r in recs]
        verified_set: set[str] = set()
        callbacks = []

        class DelayedVerifyExec:
            def subscribe_updates(self, _ids, notify):
                callbacks.append(notify)
                return lambda: callbacks.remove(notify) if notify in callbacks else None

            async def execute(self, entity_id, domain, action, params, *, user_id=None):
                def _recheck(eid=entity_id):
                    return (eid in verified_set, "off" if eid in verified_set else "on")
                return act_mod.ActionInvocationOutcome(True, False, "on", recheck=_recheck)

        suite, *_ = make_fixture(
            {"dynamic_action_target_limit": 10, "dynamic_parallel_light_actions": True},
            executor=DelayedVerifyExec(),
            extra=recs,
        )
        suite.action_controller._verification_timeout = 0.08
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", user_id="u1")

        async def _emit_partial():
            await asyncio.sleep(0.01)
            for eid in ("light.room_3", "light.room_2", "light.room_0"):
                verified_set.add(eid)
                for cb in list(callbacks):
                    cb()

        emitter = asyncio.create_task(_emit_partial())
        res = await suite.call_tool(
            "control_entities", {"action": "turn_off", "entity_ids": eids, "group_intent": True}, caller, invocation_id="ver-1"
        )
        await emitter
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "accepted_unverified")
        by_id = {r["entity_id"]: r for r in res["results"]}
        self.assertEqual(by_id["light.room_0"]["status"], "completed")
        self.assertEqual(by_id["light.room_1"]["status"], "accepted_unverified")
        self.assertEqual(by_id["light.room_2"]["status"], "completed")
        self.assertEqual(by_id["light.room_3"]["status"], "completed")
        self.assertEqual(callbacks, [])

    def test_d_parallel_light_option_forced_off_on_extended_schema(self):
        """Extended (v2) schema forces the v1 parallel_light_actions config off while simple/standard keep opt-in."""
        cfg_std = scope_mod.DynamicEntitiesConfig.from_options(
            {"dynamic_tool_schema": "standard", "dynamic_parallel_light_actions": True}
        )
        cfg_simple = scope_mod.DynamicEntitiesConfig.from_options(
            {"dynamic_tool_schema": "simple", "dynamic_parallel_light_actions": True}
        )
        cfg_ext = scope_mod.DynamicEntitiesConfig.from_options(
            {"dynamic_tool_schema": "extended", "dynamic_parallel_light_actions": True}
        )
        cfg_legacy_v2 = scope_mod.DynamicEntitiesConfig.from_options(
            {"dynamic_api_v2": True, "dynamic_parallel_light_actions": True}
        )
        self.assertTrue(cfg_std.parallel_light_actions)
        self.assertTrue(cfg_simple.parallel_light_actions)
        self.assertFalse(cfg_ext.parallel_light_actions)
        self.assertFalse(cfg_legacy_v2.parallel_light_actions)


if __name__ == "__main__":
    unittest.main(verbosity=2)
