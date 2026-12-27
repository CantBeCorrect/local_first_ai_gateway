"""Unit and async integration tests for Learned Home Assistant Assist Sentences."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dynamic_tools_actions_history import (  # noqa: E402
    FakeExecutor,
    FakeStateReader,
    act_mod,
    idx_mod,
    metrics_mod,
    scope_mod,
    tools_mod,
)
from local_first_ai_gateway.dynamic_entities.resolver import identity  # noqa: E402
from local_first_ai_gateway.dynamic_entities.v2 import EntityAPI  # noqa: E402
from local_first_ai_gateway.learned_sentences.generalizer import build_recommendations  # noqa: E402
from local_first_ai_gateway.learned_sentences.intent_handler import (  # noqa: E402
    GatewayLearnedActionIntent,
    resolve_step_params,
)
from local_first_ai_gateway.learned_sentences.manager import LearnedSentencesManager  # noqa: E402
from local_first_ai_gateway.learned_sentences.models import LearnedActionStep  # noqa: E402
from local_first_ai_gateway.learned_sentences.safety import (  # noqa: E402
    check_turn_tools_safety,
    check_utterance_safety,
    extract_verified_steps,
    normalize_utterance,
)
from local_first_ai_gateway.learned_sentences.yaml_writer import (  # noqa: E402
    INTENT_TYPE,
    custom_sentence_path,
    render_yaml,
)


class _MemStore:
    def __init__(self) -> None:
        self.data = None

    async def async_load(self):
        return deepcopy(self.data)

    async def async_save(self, data):
        self.data = deepcopy(data)

    async def async_remove(self):
        self.data = None


class _FakeServices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def has_service(self, domain: str, service: str) -> bool:
        return (domain, service) == ("conversation", "reload")

    async def async_call(self, domain: str, service: str, data: dict, blocking: bool = False):
        self.calls.append((domain, service, dict(data)))


class _FakeHass:
    def __init__(self, config_dir: str) -> None:
        self.config = SimpleNamespace(config_dir=config_dir, language="en")
        self.services = _FakeServices()

    async def async_add_executor_job(self, func, *args):
        return func(*args)


class _FakeResponse:
    def __init__(self) -> None:
        self.speech = None
        self.error_code = None
        self.error_message = None

    def async_set_speech(self, text: str) -> None:
        self.speech = text

    def async_set_error(self, code, message: str) -> None:
        self.error_code = code
        self.error_message = message


def _make_intent(rule_id: str, extra_slots: dict | None = None, *, language: str = "en", user_id: str | None = "u1"):
    resp = _FakeResponse()
    slots = {"rule_id": {"value": rule_id}}
    for k, v in (extra_slots or {}).items():
        slots[k] = {"value": v}
    obj = SimpleNamespace(
        platform="conversation",
        assistant="conversation",
        language=language,
        slots=slots,
        device_id="dev1",
        conversation_id="conv-learned-1",
        context=SimpleNamespace(id="ctx-1", user_id=user_id),
        create_response=lambda: resp,
    )
    return obj, resp


def _build_env(*, v2: bool = False, extra_records=None, config_overrides=None):
    records = [
        idx_mod.EntityRecord(
            entity_id="light.desk_lamp",
            domain="light",
            name="Desk Lamp",
            area_id="office",
            area_name="Office",
            registry_id="reg-desk",
            capabilities=("turn_on", "turn_off", "toggle", "rainbow", "stop_light_effect"),
        ),
        idx_mod.EntityRecord(
            entity_id="light.floor_lamp",
            domain="light",
            name="Floor Lamp",
            area_id="living",
            area_name="Living Room",
            registry_id="reg-floor",
            capabilities=("turn_on", "turn_off", "toggle"),
        ),
        idx_mod.EntityRecord(
            entity_id="switch.bias_light",
            domain="switch",
            name="Bias Light",
            area_id="living",
            area_name="Living Room",
            registry_id="reg-bias",
            capabilities=("turn_on", "turn_off", "toggle"),
        ),
        idx_mod.EntityRecord(
            entity_id="climate.office",
            domain="climate",
            name="Office Heater",
            area_id="office",
            area_name="Office",
            registry_id="reg-climate",
            capabilities=("set_temperature", "set_hvac_mode", "turn_on", "turn_off"),
        ),
        idx_mod.EntityRecord(
            entity_id="media_player.living_tv",
            domain="media_player",
            name="Living TV",
            area_id="living",
            area_name="Living Room",
            registry_id="reg-tv",
            capabilities=("turn_on", "turn_off", "volume_set", "media_play_pause"),
        ),
        idx_mod.EntityRecord(
            entity_id="scene.good_night",
            domain="scene",
            name="Good Night",
            registry_id="reg-scene-gn",
            capabilities=("turn_on",),
        ),
        idx_mod.EntityRecord(
            entity_id="lock.front_door",
            domain="lock",
            name="Front Door",
            registry_id="reg-lock",
        ),
        idx_mod.EntityRecord(
            entity_id="light.safe_box",
            domain="light",
            name="Safe Box Light",
            registry_id="reg-protected",
            labels=("ai_gateway_protected",),
            label_ids=("ai_gateway_protected",),
            capabilities=("turn_on", "turn_off"),
        ),
        idx_mod.EntityRecord(
            entity_id="light.private_desk",
            domain="light",
            name="Private Desk",
            registry_id="reg-private",
            labels=("ai_gateway_private",),
            label_ids=("ai_gateway_private",),
            capabilities=("turn_on", "turn_off"),
        ),
        idx_mod.EntityRecord(
            entity_id="todo.shopping",
            domain="todo",
            name="Shopping List",
            registry_id="reg-todo",
            capabilities=("add_item",),
        ),
    ]
    if extra_records:
        records.extend(extra_records)

    states = {
        eid: tools_mod.LiveEntityState(eid, st, "2026-12-27T00:00:00Z", attrs)
        for eid, (st, attrs) in {
            "light.desk_lamp": ("off", {"supported_color_modes": ["rgb"], "brightness": 0}),
            "light.floor_lamp": ("off", {"supported_color_modes": ["brightness"], "brightness": 0}),
            "switch.bias_light": ("off", {}),
            "climate.office": ("heat", {"temperature": 20.0, "min_temp": 10.0, "max_temp": 30.0, "hvac_modes": ["heat", "off"]}),
            "media_player.living_tv": ("on", {"volume_level": 0.3}),
            "scene.good_night": ("scening", {}),
            "lock.front_door": ("locked", {}),
            "light.safe_box": ("off", {}),
            "light.private_desk": ("off", {}),
            "todo.shopping": ("0", {}),
        }.items()
    }
    cfg_kwargs = dict(enabled=True, v2=v2, tool_schema="extended" if v2 else "standard")
    if config_overrides:
        cfg_kwargs.update(config_overrides)
    cfg = scope_mod.DynamicEntitiesConfig(**cfg_kwargs)
    index = idx_mod.EntityMetadataIndex(lambda: records)
    index.rebuild_sync()
    policy = scope_mod.ScopePolicy(cfg)
    reader = FakeStateReader(states)
    executor = FakeExecutor()
    ctrl = act_mod.ActionController(executor, act_mod.ActionReplayGuard())
    suite = tools_mod.DynamicToolSuite(
        scope=scope_mod.ScopeKind.PUBLIC,
        policy=policy,
        index=index,
        state_reader=reader,
        action_controller=ctrl,
        history_service=None,
        metrics=metrics_mod.MetricsRecorder(),
    )
    if v2:
        EntityAPI(suite, storage=_MemStore())
    return suite, executor, reader


class LearnedSentencesSafetyTests(unittest.TestCase):
    def test_utterance_normalization_and_politeness(self):
        norm, pol = normalize_utterance("Please make the desk cozy!", "en")
        self.assertEqual(norm, "make the desk cozy")
        self.assertTrue(pol)

        norm_de, pol_de = normalize_utterance("Kannst du bitte das Bürolicht gemütlich machen?", "de")
        self.assertEqual(norm_de, "das bürolicht gemütlich machen")
        self.assertTrue(pol_de)

    def test_utterance_safety_blocks_unsafe_phrases(self):
        for lang, phrase, expected_reason in (
            ("en", "", "empty_utterance"),
            ("en", "lights", "too_few_words"),
            ("en", "please stop", "utterance_too_short"),
            ("en", "please lights", "too_few_words"),
            ("en", "is the garage open?", "question_utterance"),
            ("en", "what lights are on", "question_utterance"),
            ("de", "welche lichter sind an", "question_utterance"),
            ("en", "turn it off", "context_dependent_pronoun"),
            ("de", "mach es aus", "context_dependent_pronoun"),
            ("en", "turn off the lights here", "deictic_room_reference"),
            ("de", "mach das licht hier aus", "deictic_room_reference"),
            ("en", "set {desk} light on", "unsafe_syntax_characters"),
            ("en", "turn on desk lamp and tell me the temperature", "question_utterance"),
        ):
            ok, reason, _, _ = check_utterance_safety(phrase, lang)
            self.assertFalse(ok, f"Expected rejection for {phrase!r}")
            self.assertEqual(reason, expected_reason, phrase)

        ok, reason, norm, _ = check_utterance_safety("Please make the desk cozy", "en")
        self.assertTrue(ok)
        self.assertIsNone(reason)
        self.assertEqual(norm, "make the desk cozy")

    def test_turn_tool_safety_allows_discovery_blocks_reads(self):
        self.assertEqual(check_turn_tools_safety(["search_entities", "control"]), (True, None))
        self.assertEqual(check_turn_tools_safety(["find_entities", "control"]), (True, None))
        ok, reason = check_turn_tools_safety(["control", "get_entity_states"])
        self.assertFalse(ok)
        self.assertEqual(reason, "disqualifying_tool:get_entity_states")
        ok2, reason2 = check_turn_tools_safety(["control", "search_web"])
        self.assertFalse(ok2)
        self.assertEqual(reason2, "disqualifying_tool:search_web")

    def test_action_eligibility_hard_blocks_and_cautions(self):
        suite, _, _ = _build_env()
        snap = suite.index.snapshot

        # Blocked: sensitive domain (lock)
        steps, _, err = extract_verified_steps(
            "control",
            {"entity_id": "lock.front_door", "action": "unlock"},
            {"ok": True, "status": "completed", "results": [{"entity_id": "lock.front_door", "action": "unlock", "status": "completed", "service_accepted": True, "state_verified": True}]},
            snap, suite.policy,
        )
        self.assertIsNone(steps)
        self.assertEqual(err, "blocked_domain:lock")

        # Blocked: protected label
        steps, _, err = extract_verified_steps(
            "control",
            {"entity_id": "light.safe_box", "action": "turn_on"},
            {"ok": True, "status": "completed", "results": [{"entity_id": "light.safe_box", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]},
            snap, suite.policy,
        )
        self.assertIsNone(steps)
        self.assertEqual(err, "protected_entity:protected")

        # Blocked: private entity
        steps, _, err = extract_verified_steps(
            "control",
            {"entity_id": "light.private_desk", "action": "turn_on"},
            {"ok": True, "status": "completed", "results": [{"entity_id": "light.private_desk", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]},
            snap, suite.policy,
        )
        self.assertIsNone(steps)
        self.assertEqual(err, "private_entity")

        # Blocked: unverified immediate state
        steps, _, err = extract_verified_steps(
            "control",
            {"entity_id": "light.desk_lamp", "action": "turn_on"},
            {"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": False}]},
            snap, suite.policy,
        )
        self.assertIsNone(steps)
        self.assertEqual(err, "state_not_verified")

        # Blocked: conditional schedule
        steps, _, err = extract_verified_steps(
            "control",
            {"entity_id": "light.desk_lamp", "action": "turn_off", "condition": {"entity_id": "sensor.t", "above": 25}},
            {"ok": True, "status": "scheduled", "results": [{"entity_id": "light.desk_lamp", "action": "turn_off", "status": "scheduled", "service_accepted": True}]},
            snap, suite.policy,
        )
        self.assertIsNone(steps)
        self.assertEqual(err, "disallowed_control_argument")

        # Blocked: todo domain
        steps, _, err = extract_verified_steps(
            "control",
            {"entity_id": "todo.shopping", "action": "add_item", "params": {"item": "milk"}},
            {"ok": True, "status": "completed", "results": [{"entity_id": "todo.shopping", "action": "add_item", "status": "completed", "service_accepted": True, "state_verified": True}]},
            snap, suite.policy,
        )
        self.assertIsNone(steps)
        self.assertEqual(err, "blocked_domain:todo")

        # Allowed with caution: scene.turn_on
        steps, cautions, err = extract_verified_steps(
            "control",
            {"entity_id": "scene.good_night", "action": "turn_on"},
            {"ok": True, "status": "completed", "results": [{"entity_id": "scene.good_night", "action": "turn_on", "status": "completed", "service_accepted": True}]},
            snap, suite.policy, allow_scenes_scripts=True,
        )
        self.assertIsNone(err)
        self.assertEqual(len(steps), 1)
        self.assertIn("side_effect_domain", cautions)

        # Disallowed when allow_scenes_scripts=False
        steps, _, err = extract_verified_steps(
            "control",
            {"entity_id": "scene.good_night", "action": "turn_on"},
            {"ok": True, "status": "completed", "results": [{"entity_id": "scene.good_night", "action": "turn_on", "status": "completed", "service_accepted": True}]},
            snap, suite.policy, allow_scenes_scripts=False,
        )
        self.assertIsNone(steps)
        self.assertEqual(err, "scenes_scripts_disabled:scene")


class LearnedSentencesGeneralizerAndLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_phrase_conflicts_and_one_click_approval(self):
        suite, _, _ = _build_env()
        with tempfile.TemporaryDirectory() as tmpdir:
            hass = _FakeHass(tmpdir)
            store = _MemStore()
            clock = [1000.0]
            mgr = LearnedSentencesManager(
                hass, "entry1",
                options={"learned_sentences_min_observations": 2},
                store=store, config_dir=tmpdir, now_fn=lambda: clock[0],
            )
            await mgr.async_load()

            ok_res = {
                "ok": True, "status": "completed",
                "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}],
            }
            args = {"entity_id": "light.desk_lamp", "action": "turn_on", "brightness_pct": 25}

            # Observation 1 -> below threshold
            mgr.observe_tool_call(
                conversation_id="c1", turn_id="t1", utterance="Make the desk cozy", language="en",
                tool_name="control", tool_args=args, result=ok_res,
                snapshot=suite.index.snapshot, scope_policy=suite.policy, commit_immediately=True,
            )
            self.assertEqual(mgr.sensor_value(), 0)

            # Observation 2 with politeness variant -> promoted!
            clock[0] += 10
            mgr.observe_tool_call(
                conversation_id="c2", turn_id="t2", utterance="Please make the desk cozy!", language="en",
                tool_name="control", tool_args=args, result=ok_res,
                snapshot=suite.index.snapshot, scope_policy=suite.policy, commit_immediately=True,
            )
            self.assertEqual(mgr.sensor_value(), 1)
            snap = mgr.snapshot(suite)
            self.assertEqual(len(snap["pending"]), 1)
            rec = snap["pending"][0]
            self.assertEqual(rec["kind"], "exact")
            self.assertEqual(rec["sentences"], ["[please] make the desk cozy"])
            self.assertIn("LocalFirstGatewayLearnedAction", rec["yaml_preview"])

            # Sensor attributes & diagnostics must stay content-free (no utterances or entity IDs).
            self.assertNotIn("cozy", str(mgr.sensor_attributes()))
            self.assertNotIn("desk_lamp", str(mgr.sensor_attributes()))
            self.assertNotIn("cozy", str(mgr.diagnostics_snapshot()))
            self.assertNotIn("desk_lamp", str(mgr.diagnostics_snapshot()))

            # One-click approve -> writes YAML + calls conversation.reload
            approved = await mgr.async_approve(rec["id"], suite=suite)
            self.assertEqual(mgr.sensor_value(), 0)
            self.assertEqual(len(approved["active"]), 1)
            rule_id = approved["approved_rule_id"]
            yaml_path = custom_sentence_path(tmpdir, "en")
            self.assertTrue(yaml_path.is_file())
            yaml_text = yaml_path.read_text(encoding="utf-8")
            self.assertIn("[please] make the desk cozy", yaml_text)
            self.assertIn(rule_id, yaml_text)
            self.assertEqual(hass.services.calls[-1], ("conversation", "reload", {"language": "en"}))

            # Pause removes from active YAML and reloads
            paused = await mgr.async_set_rule_enabled(rule_id, False, suite=suite)
            self.assertFalse(paused["active"][0]["enabled"])
            self.assertFalse(yaml_path.exists())

            # Resume restores YAML
            resumed = await mgr.async_set_rule_enabled(rule_id, True, suite=suite)
            self.assertTrue(resumed["active"][0]["enabled"])
            self.assertTrue(yaml_path.is_file())

            # Reload from persisted store in a fresh manager instance
            mgr2 = LearnedSentencesManager(hass, "entry1", store=store, config_dir=tmpdir)
            await mgr2.async_load()
            self.assertIsNotNone(mgr2.get_active_rule(rule_id))

            # Delete cleans up YAML file
            await mgr2.async_delete_rule(rule_id, suite=suite)
            self.assertFalse(yaml_path.exists())

    async def test_conflicting_phrase_never_recommended(self):
        suite, _, _ = _build_env()
        mgr = LearnedSentencesManager(None, "e1", options={"learned_sentences_min_observations": 2})
        await mgr.async_load()
        res_on = {"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]}
        res_off = {"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_off", "status": "completed", "service_accepted": True, "state_verified": True}]}

        mgr.observe_tool_call(
            conversation_id="c1", turn_id="t1", utterance="desk lamp mode", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on"},
            result=res_on, snapshot=suite.index.snapshot, scope_policy=suite.policy, commit_immediately=True,
        )
        mgr.observe_tool_call(
            conversation_id="c2", turn_id="t2", utterance="desk lamp mode", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_off"},
            result=res_off, snapshot=suite.index.snapshot, scope_policy=suite.policy, commit_immediately=True,
        )
        mgr.observe_tool_call(
            conversation_id="c3", turn_id="t3", utterance="desk lamp mode", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on"},
            result=res_on, snapshot=suite.index.snapshot, scope_policy=suite.policy, commit_immediately=True,
        )
        self.assertEqual(mgr.sensor_value(), 0)

    async def test_mixed_control_and_read_turn_is_disqualified(self):
        suite, _, _ = _build_env()
        mgr = LearnedSentencesManager(None, "e1", options={"learned_sentences_min_observations": 1})
        await mgr.async_load()
        res_on = {"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]}

        # Control followed by get_entity_states in same turn -> disqualified
        mgr.observe_tool_call(
            conversation_id="c1", turn_id="t1", utterance="desk lamp brightness check", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on"},
            result=res_on, snapshot=suite.index.snapshot, scope_policy=suite.policy, commit_immediately=False,
        )
        mgr.observe_tool_call(
            conversation_id="c1", turn_id="t1", utterance="desk lamp brightness check", language="en",
            tool_name="get_entity_states",
        )
        mgr._commit_pending_turn(("c1", "t1"))
        self.assertEqual(mgr.sensor_value(), 0)

    async def test_parameterized_templates_en_and_de(self):
        suite, _, _ = _build_env()
        mgr = LearnedSentencesManager(None, "e1", options={"learned_sentences_min_observations": 2})
        await mgr.async_load()
        snap = suite.index.snapshot

        # 1. Brightness percentage (EN)
        for idx, (phrase, pct) in enumerate((("dim desk lamp to 20 percent", 20), ("dim desk lamp to 60%", 60))):
            mgr.observe_tool_call(
                conversation_id=f"b{idx}", turn_id="t1", utterance=phrase, language="en",
                tool_name="control",
                tool_args={"entity_id": "light.desk_lamp", "action": "turn_on", "brightness_pct": pct},
                result={"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]},
                snapshot=snap, scope_policy=suite.policy, commit_immediately=True,
            )

        # 2. Color (DE)
        for idx, (phrase, color) in enumerate((("mach das bürolicht blau", "blue"), ("mach das bürolicht warmweiß", "antiquewhite"))):
            mgr.observe_tool_call(
                conversation_id=f"c{idx}", turn_id="t1", utterance=phrase, language="de",
                tool_name="control",
                tool_args={"entity_id": "light.desk_lamp", "action": "turn_on", "color_name": color},
                result={"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]},
                snapshot=snap, scope_policy=suite.policy, commit_immediately=True,
            )

        # 3. Temperature with .5 (DE)
        for idx, (phrase, temp) in enumerate((("stelle heizung im büro auf 21,5 grad", 21.5), ("stelle heizung im büro auf 23 grad", 23))):
            mgr.observe_tool_call(
                conversation_id=f"h{idx}", turn_id="t1", utterance=phrase, language="de",
                tool_name="control",
                tool_args={"entity_id": "climate.office", "action": "set_temperature", "params": {"temperature": temp}},
                result={"ok": True, "status": "completed", "results": [{"entity_id": "climate.office", "action": "set_temperature", "status": "completed", "service_accepted": True, "state_verified": True}]},
                snapshot=snap, scope_policy=suite.policy, commit_immediately=True,
            )

        # 4. Volume percentage (EN)
        for idx, (phrase, vol) in enumerate((("set living tv volume to 20 percent", 0.2), ("set living tv volume to 45 percent", 0.45))):
            mgr.observe_tool_call(
                conversation_id=f"v{idx}", turn_id="t1", utterance=phrase, language="en",
                tool_name="control",
                tool_args={"entity_id": "media_player.living_tv", "action": "volume_set", "params": {"volume_level": vol}},
                result={"ok": True, "status": "completed", "results": [{"entity_id": "media_player.living_tv", "action": "volume_set", "status": "completed", "service_accepted": True, "state_verified": True}]},
                snapshot=snap, scope_policy=suite.policy, commit_immediately=True,
            )

        # 5. Duration (EN)
        for idx, (phrase, secs) in enumerate((("desk lamp off in 5 minutes", 300), ("desk lamp off in 2 hours", 7200))):
            mgr.observe_tool_call(
                conversation_id=f"d{idx}", turn_id="t1", utterance=phrase, language="en",
                tool_name="control",
                tool_args={"entity_id": "light.desk_lamp", "action": "turn_off", "delay_seconds": secs},
                result={"ok": True, "status": "scheduled", "results": [{"entity_id": "light.desk_lamp", "action": "turn_off", "status": "scheduled", "service_accepted": True}]},
                snapshot=snap, scope_policy=suite.policy, commit_immediately=True,
            )

        recs = mgr.snapshot(suite)["pending"]
        self.assertEqual(len(recs), 5)
        by_disp = {r["display_pattern"]: r for r in recs}
        self.assertIn("dim desk lamp to {brightness_pct}%", by_disp)
        self.assertIn("mach das bürolicht {color}", by_disp)
        self.assertIn("stelle heizung im büro auf {temperature} grad", by_disp)
        self.assertIn("set living tv volume to {volume_pct}%", by_disp)
        self.assertIn("desk lamp off in {delay_seconds}", by_disp)

        # Verify generated YAML contains the right list definitions.
        en_yaml = render_yaml("en", [r for r in mgr._cached_recommendations if r.language == "en"])
        self.assertIn("lfag_pct:", en_yaml)
        self.assertIn("lfag_dur_amount:", en_yaml)
        self.assertIn("lfag_dur_unit_en:", en_yaml)
        de_yaml = render_yaml("de", [r for r in mgr._cached_recommendations if r.language == "de"])
        self.assertIn("lfag_color_de:", de_yaml)
        self.assertIn("lfag_temp:", de_yaml)
        self.assertIn("fractions: \"halves\"", de_yaml)


class LearnedSentencesIntentExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_intent_handler_executes_parameterized_v1_and_v2_and_tracks_hits(self):
        from importlib.util import find_spec

        modes = (False, True) if find_spec("jsonschema") else (False,)
        for use_v2 in modes:
            with self.subTest(v2=use_v2):
                suite, executor, _ = _build_env(v2=use_v2)
                if use_v2:
                    await suite.v2.open()
                mgr = LearnedSentencesManager(None, "e1", options={"learned_sentences_min_observations": 2})
                await mgr.async_load()
                snap = suite.index.snapshot

                for idx, (phrase, pct) in enumerate((("dim desk lamp to 20 percent", 20), ("dim desk lamp to 50 percent", 50))):
                    mgr.observe_tool_call(
                        conversation_id=f"c{idx}", turn_id="t1", utterance=phrase, language="en",
                        tool_name="control",
                        tool_args={"entity_id": "light.desk_lamp", "action": "turn_on", "brightness_pct": pct},
                        result={"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]},
                        snapshot=snap, scope_policy=suite.policy, commit_immediately=True,
                    )

                rec_id = mgr.snapshot(suite)["pending"][0]["id"]
                approved = await mgr.async_approve(rec_id, suite=suite)
                rule_id = approved["approved_rule_id"]

                handler = GatewayLearnedActionIntent(suite, mgr)
                intent_obj, resp = _make_intent(rule_id, {"brightness_pct": 75})
                await handler.async_handle(intent_obj)
                self.assertIsNone(resp.error_code)
                self.assertEqual(resp.speech, "Done.")
                self.assertEqual(len(executor.calls), 1)
                self.assertEqual(executor.calls[0][0], "light.desk_lamp")
                self.assertEqual(executor.calls[0][2], "turn_on")
                self.assertEqual(executor.calls[0][3].get("brightness_pct"), 75)
                self.assertEqual(mgr.get_active_rule(rule_id).hit_count, 1)

    async def test_live_revocation_blocks_protected_or_changed_entity_with_zero_partial_dispatch(self):
        suite, executor, reader = _build_env(v2=False)
        mgr = LearnedSentencesManager(None, "e1", options={"learned_sentences_min_observations": 1})
        await mgr.async_load()
        snap = suite.index.snapshot

        # Multi-action rule: desk_lamp + bias_light
        mgr.observe_tool_call(
            conversation_id="c1", turn_id="t1", utterance="movie time living room", language="en",
            tool_name="control",
            tool_args={"entity_id": "light.desk_lamp", "action": "turn_off"},
            result={"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_off", "status": "completed", "service_accepted": True, "state_verified": True}]},
            snapshot=snap, scope_policy=suite.policy, commit_immediately=False,
        )
        mgr.observe_tool_call(
            conversation_id="c1", turn_id="t1", utterance="movie time living room", language="en",
            tool_name="control",
            tool_args={"entity_id": "switch.bias_light", "action": "turn_on"},
            result={"ok": True, "status": "completed", "results": [{"entity_id": "switch.bias_light", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]},
            snapshot=snap, scope_policy=suite.policy, commit_immediately=True,
        )

        rec_id = mgr.snapshot(suite)["pending"][0]["id"]
        approved = await mgr.async_approve(rec_id, suite=suite)
        rule_id = approved["approved_rule_id"]

        # Now add ai_gateway_protected label to step 2 (switch.bias_light) in the live index!
        updated_records = [
            replace(r, labels=("ai_gateway_protected",), label_ids=("ai_gateway_protected",))
            if r.entity_id == "switch.bias_light" else r
            for r in snap.sorted_records
        ]
        suite.index._loader = lambda: updated_records
        await suite.index.async_rebuild_now()

        handler = GatewayLearnedActionIntent(suite, mgr)
        intent_obj, resp = _make_intent(rule_id)
        await handler.async_handle(intent_obj)

        # Must block BEFORE executing step 1 -> ZERO calls executed!
        self.assertIsNotNone(resp.error_code)
        self.assertEqual(len(executor.calls), 0)
        self.assertEqual(mgr.get_active_rule(rule_id).stale_reason, "entity_policy:protected")

    async def test_resolve_step_params_validates_bounds(self):
        step = LearnedActionStep(
            entity_id="media_player.living_tv",
            entity_identity="id",
            entity_name="Living TV",
            domain="media_player",
            action="volume_set",
            params={},
            slot_bindings={"volume_level": {"kind": "volume_pct", "slot": "volume_pct"}},
        )
        clean, err = resolve_step_params(step, {"volume_pct": 65})
        self.assertIsNone(err)
        self.assertEqual(clean, {"volume_level": 0.65})

        bad, err2 = resolve_step_params(step, {"volume_pct": 150})
        self.assertIsNone(bad)
        self.assertEqual(err2, "out_of_range:volume_pct")


class LearnedAliasesAdvisorAndRuntimeConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_deterministic_alias_detection_ambiguity_apply_and_undo(self):
        suite, _, _ = _build_env()
        mgr = LearnedSentencesManager(
            None, "e1",
            options={"learned_sentences_min_observations": 2, "learned_sentences_allow_aliases": True},
        )
        await mgr.async_load()
        snap = suite.index.snapshot

        ok_res = {
            "ok": True, "status": "completed",
            "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}],
        }
        # Repeat a standard verb phrase referring to Desk Lamp as "reading sconce"
        for idx in range(2):
            mgr.observe_tool_call(
                conversation_id=f"a{idx}", turn_id="t1", utterance="turn on the reading sconce", language="en",
                tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on"},
                result=ok_res, snapshot=snap, scope_policy=suite.policy, suite=suite, commit_immediately=True,
            )

        view = mgr.snapshot(suite)
        self.assertEqual(len(view["pending_aliases"]), 1)
        ali = view["pending_aliases"][0]
        self.assertEqual(ali["entity_id"], "light.desk_lamp")
        self.assertEqual(ali["alias"], "reading sconce")
        self.assertEqual(ali["source"], "deterministic")
        # Pending sensor includes both sentence + alias count
        self.assertGreaterEqual(mgr.sensor_value(), 1)

        # Apply alias with fake registry applier + verify undo
        applied_calls = []
        removed_calls = []

        async def _fake_apply(_hass, eid, alias):
            applied_calls.append((eid, alias))
            return []

        async def _fake_remove(_hass, eid, alias):
            removed_calls.append((eid, alias))
            return True

        after_apply = await mgr.async_approve_alias(ali["id"], suite=suite, apply_fn=_fake_apply)
        self.assertEqual(applied_calls, [("light.desk_lamp", "reading sconce")])
        self.assertEqual(len(after_apply["applied_aliases"]), 1)
        self.assertEqual(len(after_apply["pending_aliases"]), 0)

        after_undo = await mgr.async_undo_alias(ali["id"], suite=suite, remove_fn=_fake_remove)
        self.assertEqual(removed_calls, [("light.desk_lamp", "reading sconce")])
        self.assertEqual(len(after_undo["applied_aliases"]), 0)

    async def test_alias_rejects_generic_ambiguous_and_private_entities(self):
        from local_first_ai_gateway.learned_sentences.aliases import check_alias_candidate

        suite, _, _ = _build_env()
        snap = suite.index.snapshot

        # Generic stopword rejected
        self.assertEqual(check_alias_candidate("lamp", "light.desk_lamp", snap, suite.policy)[1], "generic_alias_blocked")
        # Ambiguous with another entity name ("Floor Lamp")
        self.assertEqual(check_alias_candidate("floor lamp", "light.desk_lamp", snap, suite.policy)[1], "ambiguous_with:light.floor_lamp")
        # Ambiguous with an area name ("Living Room")
        self.assertTrue(check_alias_candidate("living room", "light.desk_lamp", snap, suite.policy)[1].startswith("ambiguous_with:"))
        # Private entity blocked
        self.assertEqual(check_alias_candidate("secret lamp", "light.private_desk", snap, suite.policy)[1], "private_entity")
        # Protected entity blocked
        self.assertEqual(check_alias_candidate("vault lamp", "light.safe_box", snap, suite.policy)[1], "protected_entity")
        # Length limit respected from runtime config
        self.assertEqual(check_alias_candidate("a very long custom alias name", "light.desk_lamp", snap, suite.policy, max_alias_length=12)[1], "invalid_alias_length")

    async def test_snooze_dismiss_expires_while_never_again_stays_blocked(self):
        suite, _, _ = _build_env()
        clock = [10_000.0]
        mgr = LearnedSentencesManager(
            None, "e1",
            options={"learned_sentences_min_observations": 1, "learned_sentences_dismiss_snooze_days": 7},
            now_fn=lambda: clock[0],
        )
        await mgr.async_load()
        snap = suite.index.snapshot
        ok_res = {"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]}

        mgr.observe_tool_call(
            conversation_id="c1", turn_id="t1", utterance="cozy desk lighting", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on", "brightness_pct": 25},
            result=ok_res, snapshot=snap, scope_policy=suite.policy, suite=suite, commit_immediately=True,
        )
        mgr.observe_tool_call(
            conversation_id="c2", turn_id="t2", utterance="bright desk lighting", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on", "brightness_pct": 100},
            result=ok_res, snapshot=snap, scope_policy=suite.policy, suite=suite, commit_immediately=True,
        )

        # Daily fallback metrics tracked cleanly
        view = mgr.snapshot(suite)
        self.assertEqual(view["status"]["today_fallbacks"], 2)
        self.assertEqual(view["status"]["today_repeated_fallbacks"], 0)

        # Repeating an existing phrase bumps today_repeated_fallbacks
        mgr.observe_tool_call(
            conversation_id="c3", turn_id="t3", utterance="cozy desk lighting", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on", "brightness_pct": 25},
            result=ok_res, snapshot=snap, scope_policy=suite.policy, suite=suite, commit_immediately=True,
        )
        view2 = mgr.snapshot(suite)
        self.assertEqual(view2["status"]["today_fallbacks"], 3)
        self.assertEqual(view2["status"]["today_repeated_fallbacks"], 1)

        rec_cozy = next(r for r in view2["pending"] if "cozy" in r["display_pattern"])
        rec_bright = next(r for r in view2["pending"] if "bright" in r["display_pattern"])

        # Snooze rec_cozy for 7 days; permanently block rec_bright
        await mgr.async_dismiss(rec_cozy["id"], permanent=False, suite=suite)
        await mgr.async_dismiss(rec_bright["id"], permanent=True, suite=suite)
        self.assertEqual(len(mgr.snapshot(suite)["pending"]), 0)

        # Advance 8 days -> snoozed item returns, never_again stays blocked!
        clock[0] += 8 * 86400
        after_8d = mgr.snapshot(suite)
        self.assertEqual([r["id"] for r in after_8d["pending"]], [rec_cozy["id"]])
        self.assertEqual([d["id"] for d in after_8d["never_again"]], [rec_bright["id"]])

        # Unblock restores never_again item
        restored = await mgr.async_restore(rec_bright["id"], suite=suite)
        self.assertEqual(len(restored["pending"]), 2)
        self.assertEqual(len(restored["never_again"]), 0)

    async def test_local_deferred_advisor_strictly_validates_proposals_and_stays_lan_only(self):
        import json

        suite, _, _ = _build_env()
        mgr = LearnedSentencesManager(
            None, "e1",
            options={
                "learned_sentences_min_observations": 1,
                "learned_sentences_advisor_enabled": True,
                "learned_sentences_advisor_wait_seconds": 3600,
                "learned_sentences_advisor_wake_at_deadline": False,
            },
        )
        await mgr.async_load()
        snap = suite.index.snapshot
        ok_res = {"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]}

        mgr.observe_tool_call(
            conversation_id="c1", turn_id="t1", utterance="mach die lesefunzel im büro an", language="de",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on", "brightness_pct": 30},
            result=ok_res, snapshot=snap, scope_policy=suite.policy, suite=suite, commit_immediately=True,
        )
        rec_id = mgr.snapshot(suite)["pending"][0]["id"]

        submitted = []
        deleted = []

        class _FakeDeferredApi:
            async def deferred_submit(self, prompt, **kwargs):
                submitted.append((prompt, kwargs))
                return {"id": "job-adv-1", "state": "waiting"}

            async def deferred_result(self, job_id):
                reply = {
                    "aliases": [
                        # Valid alias literally in phrase
                        {"entity_id": "light.desk_lamp", "alias": "Lesefunzel", "phrase": "mach die lesefunzel im büro an", "reason": "Spoken nickname for Desk Lamp"},
                        # Invalid hallucinated alias not in phrase -> MUST BE REJECTED
                        {"entity_id": "light.desk_lamp", "alias": "Phantom", "phrase": "mach die lesefunzel im büro an", "reason": "Hallucinated"},
                        # Invalid private entity -> MUST BE REJECTED
                        {"entity_id": "light.private_desk", "alias": "lesefunzel", "phrase": "mach die lesefunzel im büro an", "reason": "Private"},
                    ],
                    "variant_merges": [
                        # Valid German variant + invalid question variant (must reject question!)
                        {"recommendation_id": rec_id, "extra_phrases": ["büro lesefunzel einschalten", "ist die lesefunzel an?"], "reason": "Natural phrasing"},
                    ],
                    "tips": [
                        {"title": "Rename Desk Lamp", "detail": "Consider adding German alias Schreibtischlampe.", "phrase": "mach die lesefunzel im büro an"},
                    ],
                }
                return {"job": {"id": job_id, "state": "completed"}, "result": "```json\n" + json.dumps(reply) + "\n```"}

            async def deferred_mutate(self, job_id, action):
                deleted.append((job_id, action))
                return {"deleted": True}

        api = _FakeDeferredApi()
        queued = await mgr.async_run_advisor(api, suite=suite)
        self.assertEqual(queued["advisor"]["pending_job_id"], "job-adv-1")
        # Verify strictly local-only deferred submission!
        self.assertEqual(submitted[0][1]["allow_cloud"], False)
        self.assertEqual(submitted[0][1]["policy"], "eventually")
        self.assertEqual(submitted[0][1]["wake_at_deadline"], False)
        self.assertEqual(submitted[0][1]["wait_seconds"], 3600)
        # Private entity never sent in prompt!
        self.assertNotIn("private_desk", submitted[0][0])

        done = await mgr.async_collect_advisor_job(api, suite=suite)
        self.assertEqual(deleted, [("job-adv-1", "delete")])
        self.assertEqual(done["advisor"]["last_run"]["status"], "ok")
        self.assertEqual(done["advisor"]["last_run"]["accepted_aliases"], 1)
        self.assertEqual(done["advisor"]["last_run"]["accepted_variants"], 1)
        self.assertEqual(done["advisor"]["last_run"]["accepted_tips"], 1)
        self.assertEqual(done["advisor"]["last_run"]["rejected"], 3)

        # Accepted alias, extra variant, and tip appear cleanly in snapshot
        self.assertTrue(any(a["alias"] == "Lesefunzel" and a["source"] == "advisor_llm" for a in done["pending_aliases"]))
        rec_after = next(r for r in done["pending"] if r["id"] == rec_id)
        self.assertIn("[bitte] büro lesefunzel einschalten", rec_after["sentences"])
        self.assertEqual(len(done["tips"]), 1)

    async def test_configurable_runtime_limits_apply_dynamically(self):
        suite, _, _ = _build_env()
        mgr = LearnedSentencesManager(
            None, "e1",
            options={
                "learned_sentences_min_observations": 1,
                "learned_sentences_min_content_words": 3,
                "learned_sentences_temp_min": 15,
                "learned_sentences_temp_max": 26,
            },
        )
        await mgr.async_load()
        snap = suite.index.snapshot
        ok_res = {"ok": True, "status": "completed", "results": [{"entity_id": "light.desk_lamp", "action": "turn_on", "status": "completed", "service_accepted": True, "state_verified": True}]}

        # 2-word phrase blocked when min_content_words=3
        mgr.observe_tool_call(
            conversation_id="c1", turn_id="t1", utterance="desk cozy", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on"},
            result=ok_res, snapshot=snap, scope_policy=suite.policy, suite=suite, commit_immediately=True,
        )
        self.assertEqual(len(mgr.snapshot(suite)["pending"]), 0)

        # Reconfigure live to min_content_words=2 -> now accepted!
        mgr.configure({"learned_sentences_min_observations": 1, "learned_sentences_min_content_words": 2, "learned_sentences_temp_min": 15, "learned_sentences_temp_max": 26})
        mgr.observe_tool_call(
            conversation_id="c2", turn_id="t2", utterance="desk cozy", language="en",
            tool_name="control", tool_args={"entity_id": "light.desk_lamp", "action": "turn_on"},
            result=ok_res, snapshot=snap, scope_policy=suite.policy, suite=suite, commit_immediately=True,
        )
        self.assertEqual(len(mgr.snapshot(suite)["pending"]), 1)

        # Temperature bounds respected in resolve_step_params
        step = LearnedActionStep(
            entity_id="climate.office", entity_identity="id", entity_name="Office Heater",
            domain="climate", action="set_temperature", params={},
            slot_bindings={"temperature": {"kind": "temperature", "slot": "temperature"}},
        )
        self.assertIsNone(resolve_step_params(step, {"temperature": 28}, temp_min=15, temp_max=26)[0])
        self.assertEqual(resolve_step_params(step, {"temperature": 22}, temp_min=15, temp_max=26)[0], {"temperature": 22.0})


if __name__ == "__main__":
    unittest.main()
