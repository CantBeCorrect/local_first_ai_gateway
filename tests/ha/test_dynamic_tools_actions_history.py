"""Pure tests for dynamic tools, safe native action delegation, replay guard, history, and presence."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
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
    for mod_name in ("scope", "presence", "index", "metrics", "ranking", "context", "actions", "history", "tools"):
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

    async def fetch_history(self, entity_ids, hours, *, include_transitions):
        self.calls.append((entity_ids, hours, include_transitions))
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        if self.fail == "unavailable":
            raise hist_mod.RecorderUnavailableError("down")
        return {eid: self.data.get(eid, []) for eid in entity_ids}


def make_fixture(options=None, history_provider=None, executor=None, now=None):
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
                self.assertIn("„In/nach“ setzt delay_seconds", prompt)
                self.assertIn("„Um 10 % dimmen“ setzt relative_brightness_pct=-10", prompt)
                self.assertIn("„auf 10 % dimmen“ brightness_pct=10", prompt)
                self.assertLessEqual(len(prompt.encode("utf-8")), suite.policy.config.initial_context_bytes)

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
        samples = {
            "sensor.office_temp": [hist_mod.HistorySample(f"t{i}", str(20.0 + i * 0.5), 20.0 + i * 0.5, "°C") for i in range(5)],
            "sensor.energy_kwh": [
                hist_mod.HistorySample("t0", "10.0", 10.0, "kWh", "total_increasing"),
                hist_mod.HistorySample("t1", "12.5", 12.5, "kWh", "total_increasing"),
                hist_mod.HistorySample("t2", "1.0", 1.0, "kWh", "total_increasing"),
            ],
            "binary_sensor.window_office": [hist_mod.HistorySample(f"w{i}", "open" if i % 2 == 0 else "closed") for i in range(130)],
        }
        hp = FakeHistoryProvider(data=samples)
        suite_on, _, _, _, _ = make_fixture(options={"dynamic_history_enabled": True, "dynamic_history_max_hours": 24}, history_provider=hp)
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

        # >24h rejected, >4 entities rejected
        over_hr = await suite_on.call_tool("get_entity_history", {"entity_ids": ["sensor.office_temp"], "hours": 48}, caller)
        self.assertEqual(over_hr["error"], "interval_exceeds_limit")
        over_ent = await suite_on.call_tool("get_entity_history", {"entity_ids": ["a", "b", "c", "d", "e"], "hours": 4}, caller)
        self.assertEqual(over_ent["error"], "entity_limit_exceeded")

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
