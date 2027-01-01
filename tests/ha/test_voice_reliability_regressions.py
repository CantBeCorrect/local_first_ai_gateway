"""Regression tests for v1.9.3 Voice Reliability Release (Phases 1-7)."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib.util
from itertools import count
import json
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG_DIR = ROOT / "custom_components" / "local_first_ai_gateway"

from test_dynamic_tools_actions_history import (  # noqa: E402
    act_mod,
    ctx_mod,
    idx_mod,
    make_fixture,
    scope_mod,
    tools_mod,
)
from local_first_ai_gateway.dynamic_entities.contract import DESCRIPTIONS, HINTS, contract  # noqa: E402
from local_first_ai_gateway.dynamic_entities.ranking import search_entities  # noqa: E402
from local_first_ai_gateway.dynamic_entities.v2 import EntityAPI  # noqa: E402


def _load_mod(name: str, rel: str):
    full = f"local_first_ai_gateway.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, PKG_DIR / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


vs_mod = _load_mod("voice_sessions", "voice_sessions.py")
arb_mod = _load_mod("satellite_arbitration", "satellite_arbitration.py")
adapt_mod = _load_mod("satellite_arbitration_adapters", "satellite_arbitration_adapters.py")


class MemoryStore:
    def __init__(self):
        self.data = None

    async def async_save(self, data):
        self.data = json.loads(json.dumps(data))

    async def async_load(self):
        return deepcopy(self.data)


def make_record(
    eid: str,
    name: str,
    *,
    area_id: str | None = "home_office",
    area_name: str | None = "Home Office",
    area_aliases: tuple[str, ...] = ("Homeoffice", "Büro"),
    aliases: tuple[str, ...] = (),
    device_class: str | None = None,
    labels: tuple[str, ...] = (),
    label_ids: tuple[str, ...] | None = None,
    available: bool = True,
):
    domain = eid.split(".", 1)[0]
    return idx_mod.EntityRecord(
        entity_id=eid,
        domain=domain,
        name=name,
        aliases=aliases,
        device_class=device_class,
        area_id=area_id,
        area_name=area_name,
        area_aliases=area_aliases,
        labels=labels,
        label_ids=label_ids if label_ids is not None else labels,
        available=available,
        registry_id=f"reg-{eid}",
        unique_id=f"uniq-{eid}",
    )


class VoiceReliabilityRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
        self.store = MemoryStore()
        self.ids = count(1)
        self.caller = scope_mod.CallerInfo(
            platform="ollama",
            assistant="conversation",
            agent_id="conversation.local_ai_gateway_voice",
            user_id="user-1",
            device_id="dev-home-office",
            conversation_id="01MA4TXQ24XCV6XPD64NEX61AZ",
            language="de",
        )
        self.home_records = [
            make_record("light.hue_go", "Hue Go", aliases=("Hue Go Lampe",)),
            make_record("light.led_strip_desk", "LED Strip Desk"),
            make_record(
                "binary_sensor.window_home_office",
                "Window Home Office",
                device_class="window",
                aliases=("Fenster Office", "Fenster Home Office", "Fenster Büro"),
            ),
            make_record(
                "light.hallway_lamp",
                "Hue Go",
                area_id="hallway",
                area_name="Flur",
                area_aliases=(),
            ),
            make_record(
                "light.secret_vault",
                "Hue Go Secret",
                labels=("ai_gateway_hidden",),
            ),
            make_record(
                "light.private_office",
                "Hue Go Private",
                labels=("ai_gateway_private",),
            ),
            make_record(
                "lock.office_safe",
                "Office Safe",
                labels=("ai_gateway_protected",),
            ),
            make_record(
                "light.kitchen_spot",
                "Küchenspot",
                area_id="kitchen",
                area_name="Küche",
                area_aliases=(),
                aliases=("Licht Küche",),
            ),
        ]
        self.suite, self.reader, self.executor, *_ = make_fixture(
            {
                "dynamic_api_v2": True,
                "dynamic_action_target_limit": 100,
                "dynamic_history_enabled": True,
                "dynamic_private_entities": ["light.private_office"],
                "dynamic_pinned_entities": ["light.kitchen_spot"],
            },
            now=lambda: self.now,
            extra=self.home_records,
        )
        # Map satellite device to Home Office.
        self.reader.device_areas["dev-home-office"] = ("home_office", "Home Office")
        self.states = self.reader.states
        self.set_state(
            "light.hue_go",
            "off",
            supported_color_modes=["xy", "color_temp"],
            supported_features=40,
        )
        self.set_state("light.led_strip_desk", "unavailable")
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        self.set_state("light.hallway_lamp", "off", supported_color_modes=["brightness"])
        self.set_state("light.secret_vault", "off")
        self.set_state("light.private_office", "off")
        self.set_state("lock.office_safe", "locked")
        self.set_state("light.kitchen_spot", "off", supported_color_modes=["brightness"])
        self.calls: list[tuple[str, str, dict]] = []
        self.executor.execute = self._exec
        await self._restart()

    def set_state(self, eid: str, state: str, **attrs):
        self.states[eid] = tools_mod.LiveEntityState(eid, state, attributes=attrs)

    async def _exec(self, eid, domain, action, params, *, user_id=None):
        self.calls.append((eid, action, dict(params)))
        cur = self.states[eid]
        new_state = {"turn_on": "on", "turn_off": "off", "unlock": "unlocked"}.get(action, cur.state)
        self.set_state(eid, new_state, **{**cur.attributes, **params})
        return act_mod.ActionInvocationOutcome(True, True, new_state)

    async def _restart(self):
        self.engine = EntityAPI(self.suite, storage=self.store)
        await self.engine.open()

    async def call(self, name="control", /, *, turn=None, invocation=None, **args):
        return await self.suite.call_tool(
            name, args, self.caller, invocation_id=invocation or str(next(self.ids)), turn=turn
        )

    async def advance(self, seconds: float):
        self.now += timedelta(seconds=seconds)
        await self.engine.journal.tick()

    async def test_phase1_contract_descriptions_and_bilingual_prompt(self):
        _, specs = contract()
        self.assertIn("spoken entity name", specs["find_entities"]["query"][2].lower())
        self.assertIn("never use for entity names or aliases", specs["find_entities"]["label"][2].lower())
        self.assertIn("exact home assistant entity id", specs["find_entities"]["entity_id"][2].lower())
        self.assertIn("room name", specs["find_entities"]["area"][2].lower())
        self.assertIn("light or binary_sensor", specs["find_entities"]["domain"][2].lower())
        self.assertIn("on_crossing", specs["control"]["condition"][2])
        cond_fields = specs["control"]["condition"][0]
        self.assertIsInstance(cond_fields, dict)
        for key in ("entity_id", "state", "above", "below", "unit", "all", "any", "trigger", "occurrence", "after"):
            self.assertIn(key, cond_fields)
        self.assertEqual(cond_fields["occurrence"][0], int)
        self.assertIn("übernächstes", cond_fields["occurrence"][2])
        self.assertEqual(cond_fields["after"][0], str)
        self.assertIn("query (never label)", DESCRIPTIONS["find_entities"])
        self.assertIn("Never use for entity names or aliases", HINTS["label"])

        from dataclasses import replace
        snap = self.suite.index.snapshot
        cfg = replace(self.suite.policy.config, initial_context_bytes=max(self.suite.policy.config.initial_context_bytes, 8192))
        prompt, truncated = ctx_mod.build_initial_context(
            snap,
            cfg,
            scope_mod.ScopeKind.PUBLIC,
            is_visible=self.suite._visibility_checker(self.caller),
            language="de",
            satellite_area_id="home_office",
            satellite_area_name="Home Office",
        )
        self.assertFalse(truncated)
        self.assertIn("Current area: Home Office", prompt)
        self.assertIn("Fenster Office", prompt)
        self.assertIn("Fenster Büro", prompt)
        self.assertIn("query (nie label)", prompt)
        self.assertIn("on_crossing", prompt)
        # Hidden and private entities must never leak in public prompt.
        self.assertNotIn("light.secret_vault", prompt)
        self.assertNotIn("light.private_office", prompt)
        # Shared home-wide catalog appears before the per-satellite Current area block
        # so switching rooms preserves the KV-cached prefix.
        self.assertLess(prompt.index("Areas & domains:"), prompt.index("Current area: Home Office"))
        prompt_other_room, _ = ctx_mod.build_initial_context(
            snap,
            cfg,
            scope_mod.ScopeKind.PUBLIC,
            is_visible=self.suite._visibility_checker(self.caller),
            language="de",
            satellite_area_id="living_room",
            satellite_area_name="Living Room",
        )
        shared_prefix_office = prompt[:prompt.index("Current area: Home Office")]
        shared_prefix_living = prompt_other_room[:prompt_other_room.index("Current area: Living Room")]
        self.assertEqual(shared_prefix_office, shared_prefix_living)

    async def test_phase1_label_misuse_recovery_never_authorizes_control_or_leaks(self):
        # Reproduces Trace 5: find_entities(area="Home Office", label="Fenster Office") & label="You Go"
        res_win = await self.call("find_entities", area="Home Office", label="Fenster Office")
        self.assertTrue(res_win["ok"])
        self.assertEqual(res_win["entities"], [])
        self.assertEqual(res_win.get("suggested_parameter"), "query")
        self.assertIn("label", res_win.get("hint", "").lower())
        sugg_ids = [s["entity_id"] for s in res_win.get("suggestions", [])]
        self.assertIn("binary_sensor.window_home_office", sugg_ids)
        self.assertTrue(all(s.get("is_suggestion") is True for s in res_win["suggestions"]))
        self.assertNotIn("light.secret_vault", sugg_ids)
        self.assertNotIn("light.private_office", sugg_ids)

        res_light = await self.call("find_entities", area="Home Office", label="You Go")
        self.assertTrue(res_light["ok"])
        self.assertEqual(res_light["entities"], [])
        self.assertEqual(res_light.get("suggested_parameter"), "query")
        light_sugg_ids = [s["entity_id"] for s in res_light.get("suggestions", [])]
        self.assertIn("light.hue_go", light_sugg_ids)
        self.assertNotIn("light.secret_vault", light_sugg_ids)
        self.assertNotIn("light.private_office", light_sugg_ids)

        # Recovery suggestions must NEVER populate control references or authorize control.
        ctrl = await self.call("control", reference="last_entity", action="turn_on")
        self.assertFalse(ctrl["ok"])
        self.assertEqual(self.calls, [])

        # Control with wrong label fails closed (no recovery on writes).
        ctrl_label = await self.call("control", area="Home Office", label="Hue Go", action="turn_on")
        self.assertFalse(ctrl_label["ok"])
        self.assertEqual(self.calls, [])

    async def test_phase2_spoken_name_variations_and_exact_aliases(self):
        snap = self.suite.index.snapshot
        vis = self.suite._visibility_checker(self.caller)

        # Exact name
        r1 = search_entities(snap, is_visible=vis, query="Hue Go", area="Home Office", satellite_area_id="home_office")
        self.assertEqual(r1.matches[0].record.entity_id, "light.hue_go")
        self.assertEqual(r1.matches[0].match_kind, "exact_name")

        # Word separation variation ("HueGo")
        r2 = search_entities(snap, is_visible=vis, query="HueGo", area="Home Office", satellite_area_id="home_office")
        self.assertEqual(r2.matches[0].record.entity_id, "light.hue_go")
        self.assertEqual(r2.matches[0].match_kind, "normalized_compact")

        # ASR/phonetic variations ("You Go", "YouGo", "UGO") -> suggestion only (fuzzy_used=True)
        for spoken in ("You Go", "YouGo", "UGO"):
            r = search_entities(snap, is_visible=vis, query=spoken, area="Home Office", satellite_area_id="home_office")
            self.assertGreater(len(r.matches), 0, f"Expected suggestion for {spoken!r}")
            self.assertEqual(r.matches[0].record.entity_id, "light.hue_go")
            self.assertEqual(r.matches[0].match_kind, "phonetic")
            self.assertTrue(r.matches[0].fuzzy_used)

        # query="Fenster" must NOT flood results with unrelated binary_sensors (doors, sleep, presence).
        idx_mixed = idx_mod.EntityMetadataIndex(
            lambda: [
                make_record("binary_sensor.window_home_office_contact", "Window Home Office", area_id=None, area_name=None, device_class="opening"),
                make_record("binary_sensor.door_attic_contact", "Door Attic", area_id="bedroom", area_name="Bedroom", device_class="door"),
                make_record("binary_sensor.personal_sleep_detected", "Personal sleep detected", area_id=None, area_name=None),
                make_record("binary_sensor.presence_main_bath_presence", "Presence Main Bath Occupancy", area_id="main_bath", area_name="Main Bath", device_class="occupancy"),
            ]
        )
        idx_mixed.rebuild_sync()
        r_fenster = search_entities(idx_mixed.snapshot, is_visible=lambda _rec: True, query="Fenster")
        self.assertEqual([m.record.entity_id for m in r_fenster.matches], ["binary_sensor.window_home_office_contact"])

        # Informal German "du" only (never formal "Sie") in both German and non-German prompts.
        de_prompt, _ = ctx_mod.build_static_instructions(
            snap, self.suite.policy.config, scope_mod.ScopeKind.PUBLIC, is_visible=vis, language="de"
        )
        self.assertIn("du", de_prompt.lower())
        self.assertIn("niemals „Sie“", de_prompt)
        en_prompt, _ = ctx_mod.build_static_instructions(
            snap, self.suite.policy.config, scope_mod.ScopeKind.PUBLIC, is_visible=vis, language="en"
        )
        self.assertIn("never formal 'Sie'", en_prompt)

        # Phonetic match must NOT authorize direct control without explicit confirmation / ID.
        ctrl_phonetic = await self.call("control", query="YouGo", area="Home Office", action="turn_on")
        self.assertFalse(ctrl_phonetic["ok"])
        self.assertEqual(self.calls, [])

        # Exact German aliases + compound variation
        for alias, expected_kind in (
            ("Fenster Office", "exact_alias"),
            ("Fenster Büro", "exact_alias"),
            ("Fenster Homeoffice", "normalized_compact"),
        ):
            r = search_entities(snap, is_visible=vis, query=alias, satellite_area_id="home_office")
            self.assertEqual(r.matches[0].record.entity_id, "binary_sensor.window_home_office")
            self.assertEqual(r.matches[0].match_kind, expected_kind)

        # Multiple matching devices across rooms stay ambiguous when no area is given.
        r_multi = search_entities(snap, is_visible=vis, query="Hue Go")
        self.assertTrue(r_multi.ambiguous)
        self.assertEqual({m.record.entity_id for m in r_multi.matches[:2]}, {"light.hue_go", "light.hallway_lamp"})

    async def test_phase2_concurrent_discovery_and_context_truncation(self):
        r_light, r_win = await asyncio.gather(
            self.call("find_entities", query="YouGo", area="Home Office", include_capabilities=True),
            self.call("find_entities", query="Fenster Office", area="Home Office", include_capabilities=True),
        )
        self.assertTrue(r_light["ok"] and r_win["ok"])
        self.assertEqual(r_light["entities"][0]["entity_id"], "light.hue_go")
        self.assertEqual(r_win["entities"][0]["entity_id"], "binary_sensor.window_home_office")

        # Tight byte budget with large synthetic inventory preserves current area & stays strictly bounded.
        from test_dynamic_index_ranking import build_synthetic_home

        big_snap = idx_mod.EntityMetadataIndex(lambda: build_synthetic_home(500)).rebuild_sync()
        tight_cfg = scope_mod.DynamicEntitiesConfig(enabled=True, initial_context_bytes=3200, v2=True)
        prompt, truncated = ctx_mod.build_initial_context(
            big_snap,
            tight_cfg,
            scope_mod.ScopeKind.PUBLIC,
            is_visible=lambda _: True,
            language="de",
            satellite_area_id="office",
            satellite_area_name="Büro",
        )
        self.assertTrue(truncated)
        self.assertLessEqual(len(prompt.encode("utf-8")), 3200)
        self.assertIn("Current area: Büro", prompt)

    async def test_phase3_conditional_light_scheduling_window_already_open_and_restart(self):
        # 1. Window closed -> schedule on_crossing -> open window -> fires once at 80% blue.
        sched = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            brightness_pct=80,
            color_name="blue",
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "trigger": "on_crossing",
            },
        )
        self.assertTrue(sched["ok"], sched)
        self.assertEqual(sched["status"], "scheduled")
        self.assertEqual(self.calls, [])

        # Simulate HA restart before window opens -> observe post-restart closed baseline, then open -> fires once!
        await self._restart()
        await self.advance(1)
        self.assertEqual(self.calls, [])
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(
            self.calls,
            [("light.hue_go", "turn_on", {"brightness_pct": 80, "color_name": "blue"})],
        )
        # Re-closing and re-opening does NOT fire again (strictly one-time semantics).
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(1)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(len(self.calls), 1)

        # 2. Window ALREADY open when scheduling on_crossing -> must wait for close -> next open!
        self.calls.clear()
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        sched2 = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            brightness_pct=80,
            color_name="blue",
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "trigger": "on_crossing",
            },
        )
        self.assertTrue(sched2["ok"])
        self.assertEqual(sched2["status"], "scheduled")
        await self.advance(5)
        self.assertEqual(self.calls, [])
        # Close window (arms crossing), then open -> triggers once.
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(1)
        self.assertEqual(self.calls, [])
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(len(self.calls), 1)

        # 3. Actionable validation hints & capability hygiene (qwen3.8 trace regressions).
        caps_res = await self.call("find_entities", query="Hue Go", area="Home Office", include_capabilities=True)
        self.assertTrue(caps_res["ok"])
        turn_on_params = caps_res["entities"][0]["capabilities"]["actions"]["turn_on"]
        self.assertIn("transition", turn_on_params)
        self.assertNotIn("delay_seconds", turn_on_params)
        self.assertNotIn("off_after_seconds", turn_on_params)

        bad_scope = await self.call("find_entities", query="Hugo", scope="current_area", area="Home Office")
        self.assertFalse(bad_scope["ok"])
        self.assertEqual(bad_scope["field"], "scope")
        self.assertIn("scope", bad_scope.get("hint", "").lower())

        bad_actions = await self.call(
            "control",
            reference="last_selection",
            actions=[{"target": {"entity_id": "light.hue_go"}, "action": "turn_on", "params": {"color_name": "green"}}],
        )
        self.assertFalse(bad_actions["ok"])
        self.assertEqual(bad_actions["field"], "actions")
        self.assertIn("actions[]", bad_actions.get("hint", ""))

        bad_timing = await self.call(
            "control",
            condition={"entity_id": "binary_sensor.window_home_office", "state": "on", "trigger": "on_crossing"},
            actions=[{"target": {"entity_id": "light.hue_go"}, "action": "turn_on", "params": {"color_name": "green", "delay_seconds": 2}}],
        )
        self.assertFalse(bad_timing["ok"])
        self.assertEqual(bad_timing["error"], "invalid_timing")
        self.assertEqual(bad_timing["field"], "params")
        self.assertIn("transition", bad_timing.get("hint", ""))

        bad_cond_top_sensor = await self.call(
            "control",
            entity_id="binary_sensor.window_home_office",
            domain="binary_sensor",
            state="on",
            condition={"trigger": "on_crossing", "occurrence": 2},
            actions=[{"target": {"entity_id": "light.hue_go"}, "action": "turn_on", "params": {"color_name": "weihnachtsrot"}}],
        )
        self.assertFalse(bad_cond_top_sensor["ok"])
        self.assertEqual(bad_cond_top_sensor["field"], "condition")
        self.assertIn("INSIDE condition", bad_cond_top_sensor.get("hint", ""))

        bad_cond_missing_pred = await self.call(
            "control",
            entity_id="light.hue_go",
            action="rainbow",
            cycle_seconds=10,
            condition={"trigger": "on_crossing", "occurrence": 2},
        )
        self.assertFalse(bad_cond_missing_pred["ok"])
        self.assertEqual(bad_cond_missing_pred["field"], "condition")
        self.assertIn("entity_id", bad_cond_missing_pred.get("hint", ""))

        bad_cond_missing_state = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            condition={"entity_id": "binary_sensor.window_home_office", "trigger": "on_crossing"},
        )
        self.assertFalse(bad_cond_missing_state["ok"])
        self.assertEqual(bad_cond_missing_state["field"], "condition")
        self.assertIn("state", bad_cond_missing_state.get("hint", ""))

        # German compound light colors normalize cleanly to valid CSS3 color names or Kelvin.
        for german, expected_css in (("weihnachtsrot", "crimson"), ("weihnachtsgrün", "forestgreen")):
            self.calls.clear()
            res = await self.call("control", entity_id="light.hue_go", action="turn_on", color_name=german)
            self.assertTrue(res["ok"], res)
            self.assertEqual(self.calls[-1][2].get("color_name"), expected_css)
        self.calls.clear()
        res = await self.call("control", entity_id="light.hue_go", action="turn_on", color_name="warmweiß")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.calls[-1][2].get("color_temp_kelvin"), 2700)

    async def test_phase3_condition_occurrence_and_after_time(self):
        # 1. occurrence=2 ("übernächstes Mal") starting closed, with unavailable blip + HA restart.
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        sched = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            brightness_pct=100,
            color_name="hellblau",
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "trigger": "on_crossing",
                "occurrence": 2,
            },
        )
        self.assertTrue(sched["ok"], sched)
        self.assertEqual(sched["status"], "scheduled")
        self.assertEqual(sched["occurrence"], 2)
        self.assertEqual(sched["seen"], 0)
        self.assertEqual(self.calls, [])

        # 1st opening -> seen increments to 1, does NOT fire.
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(self.calls, [])
        listed = await self.call("manage_schedules", operation="list")
        self.assertEqual(listed["jobs"][0]["seen"], 1)
        self.assertEqual(listed["jobs"][0]["occurrence"], 2)
        self.assertEqual(listed["jobs"][0]["targets"][0]["entity_id"], "light.hue_go")
        self.assertEqual(listed["jobs"][0]["targets"][0]["action"], "turn_on")
        self.assertEqual(listed["jobs"][0]["targets"][0]["params"]["color_name"], "lightblue")
        self.assertEqual(listed["jobs"][0]["condition"]["entity_id"], "binary_sensor.window_home_office")
        self.assertEqual(listed["jobs"][0]["condition"]["occurrence"], 2)
        fetched = await self.call("manage_schedules", operation="get", job_id=sched["job_id"])
        self.assertTrue(fetched["ok"], fetched)
        self.assertEqual(fetched["job"]["targets"], listed["jobs"][0]["targets"])
        self.assertEqual(fetched["job"]["condition"], listed["jobs"][0]["condition"])
        # Dashboard stays compact without leaking raw targets/condition details.
        dash_row = next(j for j in self.engine.dashboard() if j["job_id"] == sched["job_id"])
        self.assertNotIn("targets", dash_row)
        self.assertNotIn("condition", dash_row)

        # Staying open or brief unavailable -> on must NOT count as a 2nd opening.
        await self.advance(5)
        self.set_state("binary_sensor.window_home_office", "unavailable", device_class="window")
        await self.advance(1)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(self.calls, [])

        # HA restart between 1st and 2nd opening preserves seen=1.
        await self._restart()
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(1)
        self.assertEqual(self.calls, [])

        # 2nd opening -> fires ONCE with lightblue!
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], "light.hue_go")
        self.assertEqual(self.calls[0][2]["color_name"], "lightblue")

        # 3rd opening must NOT re-fire (one-time semantics).
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(1)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(len(self.calls), 1)

        # 2. occurrence=2 starting ALREADY open + omitted trigger (defaults to on_crossing) + for_seconds=10.
        self.calls.clear()
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        sched2 = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            color_name="blue",
            for_seconds=10,
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "occurrence": 2,
            },
        )
        self.assertTrue(sched2["ok"], sched2)
        await self.advance(15)
        self.assertEqual(self.calls, [])  # initial open never counts
        # Close, then brief 4s open -> should NOT increment seen.
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(0)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(0)  # state-change event starts sustain timer
        await self.advance(4)
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(0)
        # Sustained 10s open #1 -> seen=1, no fire.
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(0)  # state-change event starts sustain timer
        await self.advance(10)
        self.assertEqual(self.calls, [])
        # Staying open past another 10s must NOT double-count!
        await self.advance(15)
        self.assertEqual(self.calls, [])
        # Close, then sustained 10s open #2 -> fires!
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(0)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(0)  # state-change event starts sustain timer
        await self.advance(5)
        self.assertEqual(self.calls, [])
        await self.advance(5)
        self.assertEqual(len(self.calls), 1)

        # 3. condition.after ("after a point in time") with on_crossing.
        self.calls.clear()
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        after_ts = (self.now + timedelta(minutes=10)).isoformat()
        sched3 = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            color_name="hellblau",
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "trigger": "on_crossing",
                "after": after_ts,
            },
        )
        self.assertTrue(sched3["ok"], sched3)
        self.assertIn("active_after", sched3)
        # Opening + closing BEFORE after_ts is ignored.
        await self.advance(120)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(0)
        await self.advance(60)
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(0)
        await self.advance(60)
        self.assertEqual(self.calls, [])
        # Opening BEFORE after_ts and STAYING open past after_ts must NOT fire at after_ts!
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(0)  # state-change event fires while still before after_ts
        await self.advance(420)  # now > after_ts
        self.assertEqual(self.calls, [])
        # Close and open AFTER after_ts -> fires!
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(5)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(len(self.calls), 1)

        # 4. Top-level execute_at + condition compatibility (door stays closed across execute_at, then opens).
        self.calls.clear()
        self.set_state("light.hallway_lamp", "off", supported_color_modes=["xy", "color_temp"])
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        exec_ts = (self.now + timedelta(minutes=10)).isoformat()
        sched4 = await self.call(
            "control",
            entity_ids=["light.hue_go", "light.hallway_lamp"],
            action="turn_on",
            color_name="hellblau",
            brightness_pct=100,
            execute_at=exec_ts,
            expires_in_seconds=1800,
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "trigger": "on_crossing",
            },
        )
        self.assertTrue(sched4["ok"], sched4)
        self.assertIn("active_after", sched4)
        await self.advance(601)  # 1s past execute_at, door stayed closed the whole time
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(len(self.calls), 2)

        # 5. condition.after + when_true fires right at after_ts if already true.
        self.calls.clear()
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        after_ts2 = (self.now + timedelta(minutes=5)).isoformat()
        sched5 = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "trigger": "when_true",
                "after": after_ts2,
            },
        )
        self.assertTrue(sched5["ok"], sched5)
        await self.advance(180)
        self.assertEqual(self.calls, [])
        await self.advance(125)
        self.assertEqual(len(self.calls), 1)

        # 6. Combined condition.after + occurrence=2 + expiry measured from active_after.
        self.calls.clear()
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        after_ts3 = (self.now + timedelta(seconds=3600)).isoformat()
        sched6 = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            expires_in_seconds=1800,
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "trigger": "on_crossing",
                "occurrence": 2,
                "after": after_ts3,
            },
        )
        self.assertTrue(sched6["ok"], sched6)
        # Advance 2000s (> expires_in_seconds from creation, but < after_ts3) -> must NOT expire!
        await self.advance(2000)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(0)
        await self.advance(10)
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(0)
        # Advance past after_ts3 (total 3700s) -> still active!
        await self.advance(1700)
        # 1st opening after after_ts3 -> seen=1, no fire.
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(self.calls, [])
        # 2nd opening after after_ts3 -> fires!
        self.set_state("binary_sensor.window_home_office", "off", device_class="window")
        await self.advance(1)
        self.set_state("binary_sensor.window_home_office", "on", device_class="window")
        await self.advance(1)
        self.assertEqual(len(self.calls), 1)

        # 7. Validation & diagnostic hints for invalid combinations.
        bad_occ = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "trigger": "when_true",
                "occurrence": 2,
            },
        )
        self.assertFalse(bad_occ["ok"])
        self.assertEqual(bad_occ["field"], "condition.occurrence")
        self.assertIn("on_crossing", bad_occ.get("hint", ""))

        bad_delay = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            delay_seconds=60,
            condition={"entity_id": "binary_sensor.window_home_office", "state": "on"},
        )
        self.assertFalse(bad_delay["ok"])
        self.assertEqual(bad_delay["field"], "delay_seconds")
        self.assertIn("after", bad_delay.get("hint", ""))

        bad_dup_after = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            execute_at=(self.now + timedelta(minutes=10)).isoformat(),
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "after": (self.now + timedelta(minutes=10)).isoformat(),
            },
        )
        self.assertFalse(bad_dup_after["ok"])
        self.assertEqual(bad_dup_after["field"], "execute_at")
        self.assertIn("not both", bad_dup_after.get("hint", ""))

        past_after = await self.call(
            "control",
            entity_id="light.hue_go",
            action="turn_on",
            condition={
                "entity_id": "binary_sensor.window_home_office",
                "state": "on",
                "after": (self.now - timedelta(minutes=5)).isoformat(),
            },
        )
        self.assertFalse(past_after["ok"])
        self.assertEqual(past_after["error"], "invalid_timestamp")

    async def test_phase4_interrupted_tool_execution_and_active_processing_cancel_guard(self):
        # 1. Interrupted tool call records incomplete batch without auto-replaying writes.
        started = asyncio.Event()
        gate = asyncio.Event()
        orig_refresh = self.engine.refresh

        async def slow_refresh():
            started.set()
            await gate.wait()
            await orig_refresh()

        self.engine.refresh = slow_refresh
        task = asyncio.create_task(self.call("find_entities", query="Hue Go", area="Home Office"))
        await started.wait()
        self.assertTrue(self.engine.has_active_tool_for_device("dev-home-office"))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.engine.has_active_tool_for_device("dev-home-office"))
        diag = self.engine.tool_lifecycle_diagnostics()
        self.assertGreaterEqual(diag["counters"]["cancelled"], 1)
        self.assertGreaterEqual(diag["counters"]["incomplete_batches"], 1)
        self.assertEqual(self.calls, [])

        # 2. HaActiveSatelliteAdapter refuses to cancel a satellite already in processing or running tools.
        cancelled_called = False

        class FakeSatEntity:
            state = "processing"
            _pipeline_task = types.SimpleNamespace(done=lambda: False, cancel=lambda: None)

            async def _cancel_running_pipeline(self):
                nonlocal cancelled_called
                cancelled_called = True

        fake_entity = FakeSatEntity()
        comp = types.SimpleNamespace(get_entity=lambda eid: fake_entity if eid == "assist_satellite.pe" else None)
        fake_hass = types.SimpleNamespace(data={"entity_components": {"assist_satellite": comp}})
        adapter = adapt_mod.HaActiveSatelliteAdapter(fake_hass, is_tool_active=lambda eid: eid == "assist_satellite.pe")
        cand = arb_mod.ArbitrationCandidate(
            run_id="r-1",
            satellite_key="assist_satellite.pe",
            entity_id="assist_satellite.pe",
            monotonic_arrival=1.0,
            sequence=1,
        )
        await adapter.cancel_run(cand, "default", winner_run_id="r-2")
        self.assertFalse(cancelled_called)
        self.assertEqual(adapter.actions[-1]["action"], "cancel_blocked_active_processing")

        # Even if state were listening, active tool execution still blocks cancellation!
        fake_entity.state = "listening"
        await adapter.cancel_run(cand, "default", winner_run_id="r-2")
        self.assertFalse(cancelled_called)
        self.assertEqual(adapter.actions[-1]["action"], "cancel_blocked_tool_execution")

    async def test_phase4_voice_session_separation_and_deferred_mark_processing(self):
        class FakeHass:
            def __init__(self):
                self.tasks = []

            def async_create_task(self, coro):
                self.tasks.append(asyncio.create_task(coro))

            async def drain(self):
                while self.tasks:
                    batch, self.tasks = self.tasks, []
                    await asyncio.gather(*batch)

        class FakeApi:
            def __init__(self):
                self.calls = []

            async def request(self, path, **kwargs):
                self.calls.append((path, kwargs))
                return {"accepted": True}

        hass = FakeHass()
        api = FakeApi()
        tool_active = True
        bridge = vs_mod.VoiceSessionBridge(
            hass,
            types.SimpleNamespace(entry_id="entry-1"),
            api,
            ["assist_satellite.pe"],
            extended_events=True,
            active_tool_check=lambda _e: tool_active,
        )
        bridge._observe("assist_satellite.pe", "listening")
        bridge._observe("assist_satellite.pe", "processing")
        first_session = bridge.sessions["assist_satellite.pe"][0]
        # Abrupt transition processing -> listening starts a NEW session and logs incomplete tool batch!
        bridge._observe("assist_satellite.pe", "listening")
        second_session = bridge.sessions["assist_satellite.pe"][0]
        await hass.drain()
        self.assertNotEqual(first_session, second_session)
        snap = bridge.diagnostics_snapshot()
        self.assertEqual(snap["counters"]["overlapping_runs"], 1)
        self.assertEqual(snap["counters"]["incomplete_tool_batches"], 1)

        # Deferred mark_processing while candidate is still in COLLECTING locks out late preemption.
        now = 10.0
        cfg = adapt_mod.build_arbitration_config(
            "entry-1",
            ["assist_satellite.pe", "assist_satellite.echo"],
            mode="active",
            collection_window_ms=250,
            preferred_satellites=["assist_satellite.echo"],
        )
        sim_adapter = adapt_mod.SimulatedNativeGateAdapter()
        coord = arb_mod.SatelliteArbitrationCoordinator(cfg, sim_adapter, clock=lambda: now)
        c1 = arb_mod.ArbitrationCandidate(
            run_id="run-pe",
            satellite_key="assist_satellite.pe",
            entity_id="assist_satellite.pe",
            monotonic_arrival=now,
            sequence=1,
            generation=coord.generation,
        )
        self.assertIsNone(await coord.register_candidate(c1))
        # Mark processing BEFORE try_admit finalizes the cluster!
        self.assertTrue(await coord.mark_processing("run-pe"))
        now += 0.3
        dec1 = await coord.try_admit("run-pe")
        self.assertTrue(dec1.admitted)
        # Higher-priority satellite arriving late must NOT preempt already-processing run-pe!
        now += 0.1
        c2 = arb_mod.ArbitrationCandidate(
            run_id="run-echo",
            satellite_key="assist_satellite.echo",
            entity_id="assist_satellite.echo",
            monotonic_arrival=now,
            sequence=1,
            generation=coord.generation,
        )
        dec2 = await coord.register_candidate(c2)
        self.assertIsNotNone(dec2)
        self.assertFalse(dec2.admitted)
        self.assertEqual(dec2.outcome, arb_mod.ArbitrationOutcome.SUPPRESSED_DUPLICATE)
        self.assertEqual(sim_adapter.cancelled_runs, [("run-echo", "run-pe")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
