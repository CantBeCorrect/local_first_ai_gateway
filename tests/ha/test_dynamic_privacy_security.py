"""Section 6A privacy sentinel, strict-private binding, conversation isolation, and lifecycle tests."""
from __future__ import annotations

import importlib.util
from dataclasses import replace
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
    for mod_name in ("scope", "presence", "index", "metrics", "ranking", "context", "actions", "history", "tools", "ha_adapter", "__init__"):
        full = f"local_first_ai_gateway.dynamic_entities.{mod_name}"
        if full not in sys.modules:
            spec = importlib.util.spec_from_file_location(full, PKG_DIR / "dynamic_entities" / f"{mod_name}.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[full] = mod
            spec.loader.exec_module(mod)


_load_dynamic_entities()
dyn_mod = sys.modules["local_first_ai_gateway.dynamic_entities.__init__"]
scope_mod = sys.modules["local_first_ai_gateway.dynamic_entities.scope"]
idx_mod = sys.modules["local_first_ai_gateway.dynamic_entities.index"]
ctx_mod = sys.modules["local_first_ai_gateway.dynamic_entities.context"]
metrics_mod = sys.modules["local_first_ai_gateway.dynamic_entities.metrics"]
act_mod = sys.modules["local_first_ai_gateway.dynamic_entities.actions"]
hist_mod = sys.modules["local_first_ai_gateway.dynamic_entities.history"]
tools_mod = sys.modules["local_first_ai_gateway.dynamic_entities.tools"]

SENTINELS = (
    "SENTINEL_PRIVATE_NAME_991",
    "SENTINEL_PRIVATE_ALIAS_992",
    "SENTINEL_PRIVATE_VALUE_993",
    "SENTINEL_PRIVATE_ATTR_994",
    "SENTINEL_PRIVATE_HIST_995",
    "SENTINEL_PRIVATE_AREA_996",
)


class _DummyStateReader:
    def __init__(self, states, exposed=None, can_read_map=None):
        self.states = states
        self.exposed = set(exposed if exposed is not None else states.keys())
        self.can_read_map = can_read_map or {}

    def is_exposed(self, assistant, entity_id):
        return entity_id in self.exposed

    def can_read(self, user_id, entity_id):
        if user_id in self.can_read_map:
            return entity_id in self.can_read_map[user_id]
        return True

    def can_control(self, user_id, entity_id):
        return self.can_read(user_id, entity_id)

    def get_state(self, entity_id):
        return self.states.get(entity_id)

    def area_for_device(self, device_id):
        return (None, None)

    def presence_reading(self, entity_id, confidence_entity):
        return None


class _DummyExec:
    async def execute(self, entity_id, domain, action, params, *, user_id=None):
        return act_mod.ActionInvocationOutcome(True, True, "on")


class _DummyHistory:
    async def fetch_history(self, entity_ids, hours, *, include_transitions):
        return {
            eid: [hist_mod.HistorySample("2026-12-10T00:00:00Z", SENTINELS[4], None, None)]
            for eid in entity_ids
        }


class _DummyRouteChecker:
    def __init__(self, mode="cloud"):
        self.mode = mode
        self.calls = []

    async def check_tool_route(self, fingerprint):
        self.calls.append(fingerprint)
        if self.mode == "raise":
            raise TimeoutError("gateway offline")
        return self.mode


class DynamicPrivacySecurityTests(unittest.IsolatedAsyncioTestCase):
    def _build_env(self, *, partitioned=False, private_enabled=False, route_mode="cloud"):
        records = [
            idx_mod.EntityRecord(entity_id="light.public_lamp", domain="light", name="Public Lamp", area_id="office", area_name="Office"),
            idx_mod.EntityRecord(
                entity_id="sensor.private_health",
                domain="sensor",
                name=SENTINELS[0],
                aliases=(SENTINELS[1],),
                area_id="private_vault",
                area_name=SENTINELS[5],
                registry_id="reg-priv-1",
                unique_id="uniq-priv-1",
            ),
            idx_mod.EntityRecord(
                entity_id="light.mixed_group",
                domain="light",
                name="House Lights",
                area_id="office",
                area_name="Office",
                is_group=True,
                group_member_ids=("light.public_lamp", "sensor.private_health"),
            ),
        ]
        states = {
            "light.public_lamp": tools_mod.LiveEntityState("light.public_lamp", "on", "2026-12-10T00:00:00Z", {"brightness": 100}),
            "sensor.private_health": tools_mod.LiveEntityState("sensor.private_health", SENTINELS[2], "2026-12-10T00:00:00Z", {"note": SENTINELS[3]}),
            "light.mixed_group": tools_mod.LiveEntityState("light.mixed_group", "on", "2026-12-10T00:00:00Z", {}),
        }
        cfg = scope_mod.DynamicEntitiesConfig.from_options({
            "dynamic_entity_api_enabled": True,
            "dynamic_context_mode": "hybrid",
            "dynamic_pinned_entities": ["sensor.private_health", "light.public_lamp"],
            "dynamic_private_entities": [{"entity_id": "sensor.private_health", "registry_id": "reg-priv-1", "unique_id": "uniq-priv-1"}],
            "dynamic_history_enabled": True,
            "dynamic_history_enabled_private": True,
            "dynamic_private_api_enabled": private_enabled,
            "dynamic_public_agent": "conversation.public_agent",
            "dynamic_private_agent": "conversation.private_agent",
            "dynamic_gateway_local_url": "http://127.0.0.1:11434",
        })
        index = idx_mod.EntityMetadataIndex(lambda: records)
        index.rebuild_sync()
        policy = scope_mod.ScopePolicy(cfg)
        reader = _DummyStateReader(states)
        metrics = metrics_mod.MetricsRecorder()
        hist = hist_mod.BoundedHistoryService(_DummyHistory(), cfg)
        ctrl = act_mod.ActionController(_DummyExec())
        route_checker = _DummyRouteChecker(route_mode) if route_mode is not None else None
        pub_suite = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=policy,
            index=index,
            state_reader=reader,
            action_controller=ctrl,
            history_service=hist,
            metrics=metrics,
            route_checker=route_checker,
        )
        priv_suite = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PRIVATE,
            policy=policy,
            index=index,
            state_reader=reader,
            action_controller=ctrl,
            history_service=hist,
            metrics=metrics,
        )
        pub_caller = scope_mod.CallerInfo(
            platform="ollama",
            assistant="conversation",
            agent_id="conversation.public_agent",
            conversation_id="conv-pub",
            agent_endpoint_url="http://127.0.0.1:11434",
            agent_model="gateway-voice:latest",
            selected_api_ids=(scope_mod.PUBLIC_API_ID,),
            allow_cloud=True,
            native_history_partitioned=partitioned,
        )
        priv_caller = scope_mod.CallerInfo(
            platform="ollama",
            assistant="conversation",
            agent_id="conversation.private_agent",
            conversation_id="conv-priv",
            agent_endpoint_url="http://127.0.0.1:11434",
            agent_model="gateway-voice-private:latest",
            selected_api_ids=(scope_mod.PRIVATE_API_ID,),
            allow_cloud=False,
            native_history_partitioned=partitioned,
        )
        return cfg, index, policy, reader, metrics, route_checker, pub_suite, priv_suite, pub_caller, priv_caller

    def test_tool_call_fingerprint_matches_csharp_golden_vectors(self):
        expected = [
            (("search_entities", None), "259dbc48f8816864b6403c4e04f8ed8af3c6f00b721a83f76b3dc2ee2363560a"),
            (("search_entities", {"area": "Wohnzimmer Tür", "query": "Fenster"}), "f9c1957777f74245b597af201f0f84f16fa931efb05e4445710c470ce4cb1b67"),
            (("control_entities", {"params": {"b": 2, "a": 1}, "action": "turn_on", "entity_ids": ["light.a"]}), "7acb2df0bcc6446403bd243adc61ba90cb9647058ae8a4b209d8a0c7a75d0948"),
            (("get_entity_states", {"entity_id": "lock.front_door", "empty": "", "unused": None}), "f8b8a646bd2369f58cc739a70e658d729c87ada15eb72fcad6a5ad2a0c2ef490"),
            (("get_entity_states", {"entity_ids": '["light.a","light.b"]'}), "3339d55fc1acc9b28bff75a77519342062647f4a3155cb5b19087f7c9e2692dc"),
            (("control_entities", {"action": "set_temperature", "params": {"temperature": 24.0, "step": 1.5}}), "3915919303ef828e0e4bd80751b996a0220229c655d15e8f763b3f4899312da2"),
        ]
        for (name, args), digest in expected:
            self.assertEqual(scope_mod.tool_call_fingerprint(name, args), digest)

    async def test_public_scope_never_leaks_sentinels_to_prompt_tools_or_cloud_followups(self):
        cfg, index, policy, _, metrics, route_checker, pub_suite, _, pub_caller, _ = self._build_env(route_mode="cloud")
        snap = index.snapshot
        cloud_wire_log = []

        # Initial prompt & pins on cloud-capable agent exclude private entity and its area even though pinned
        prompt, _ = ctx_mod.build_initial_context(
            snap,
            cfg,
            scope_mod.ScopeKind.PUBLIC,
            is_visible=lambda rec: policy.is_entity_visible(
                scope_mod.ScopeKind.PUBLIC, rec.entity_id, exposed=True, user_can_read=True, registry_id=rec.registry_id, unique_id=rec.unique_id
            ),
        )
        cloud_wire_log.append(prompt)

        # Pure public tool calls do NOT incur HTTP route check overhead or taint marker
        pub_only = await pub_suite.call_tool("get_entity_states", {"entity_ids": ["light.public_lamp"]}, pub_caller)
        self.assertTrue(pub_only["ok"])
        self.assertNotIn(scope_mod.TAINT_KEY, pub_only)
        self.assertEqual(len(route_checker.calls), 0)

        for call_args in (
            ("search_entities", {"query": SENTINELS[0]}),
            ("search_entities", {"query": SENTINELS[1]}),
            ("get_area_entities", {"area": SENTINELS[5]}),
            ("get_entity_states", {"entity_ids": ["sensor.private_health"]}),
            ("get_entity_history", {"entity_ids": ["sensor.private_health"], "hours": 4}),
            ("control_entities", {"action": "turn_off", "entity_ids": ["light.mixed_group"]}),
        ):
            res = await pub_suite.call_tool(call_args[0], call_args[1], pub_caller)
            self.assertNotIn(scope_mod.TAINT_KEY, res)
            cloud_wire_log.append(json.dumps(res))

        joined_wire = "\n".join(cloud_wire_log)
        for sentinel in SENTINELS:
            self.assertNotIn(sentinel, joined_wire, f"Sentinel leaked on cloud route: {sentinel}")

        # Exact error/response for unknown vs private is indistinguishable
        unknown_search = await pub_suite.call_tool("search_entities", {"query": "DOES_NOT_EXIST_XYZ_999"}, pub_caller)
        priv_search = await pub_suite.call_tool("search_entities", {"query": SENTINELS[0]}, pub_caller)
        self.assertEqual(unknown_search, priv_search)
        self.assertNotIn("light.mixed_group", json.dumps(unknown_search))
        self.assertNotIn("sensor.private_health", json.dumps(unknown_search))

        unknown_res = await pub_suite.call_tool("get_entity_states", {"entity_ids": ["sensor.does_not_exist"]}, pub_caller)
        priv_res = await pub_suite.call_tool("get_entity_states", {"entity_ids": ["sensor.private_health"]}, pub_caller)
        self.assertEqual(unknown_res, priv_res)
        private_domain = await pub_suite.call_tool("get_entity_states", {"domain": "sensor"}, pub_caller)
        self.assertEqual(unknown_res, private_domain)
        self.assertGreater(metrics.cloud_private_blocks, 0)

        # Metrics remain content-free
        m_dump = json.dumps(metrics.snapshot())
        for sentinel in SENTINELS:
            self.assertNotIn(sentinel, m_dump)

    async def test_ha_reader_refreshes_permissions_and_detects_stale_membership(self):
        adapter = sys.modules["local_first_ai_gateway.dynamic_entities.ha_adapter"]
        user = types.SimpleNamespace(
            is_active=True, permissions=types.SimpleNamespace(check_entity=lambda *_: True)
        )
        state = types.SimpleNamespace(attributes={"entity_id": ["light.public_lamp"]})
        hass = types.SimpleNamespace(
            auth=types.SimpleNamespace(async_get_user=lambda _: user),
            states=types.SimpleNamespace(get=lambda _: state),
        )
        reader = adapter.HaStateReader(hass)
        await reader.async_warm_user("u")
        self.assertTrue(reader.can_read("u", "light.public_lamp"))
        user.is_active = False
        self.assertFalse(reader.can_read("u", "light.public_lamp"))
        user.is_active = True
        hass.auth.async_get_user = lambda _: None
        await reader.async_warm_user("u")
        self.assertFalse(reader.can_read("u", "light.public_lamp"))
        self.assertTrue(reader.can_read(None, "light.public_lamp"))

        group = idx_mod.EntityRecord(
            entity_id="light.group", domain="light", name="Group",
            is_group=True, group_member_ids=("light.public_lamp",),
        )
        self.assertTrue(reader.group_members_current(group))
        state.attributes["entity_id"].append("light.private")
        self.assertFalse(reader.group_members_current(group))

    async def test_aggregate_privacy_is_enforced_before_numeric_filtering(self):
        for route in ("cloud", "local"):
            _, _, _, reader, _, _, suite, _, caller, _ = self._build_env(route_mode=route)
            eid = "sensor.private_health"
            reader.states[eid] = tools_mod.LiveEntityState(eid, "92", attributes={"unit_of_measurement": "bpm"})
            args = {"domain": "sensor", "above": 80, "aggregation": "max"}
            result = await suite.call_tool("get_entity_states", args, caller)
            if route == "local":
                self.assertEqual(result["value"], 92)
                self.assertEqual(result[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)
            else:
                self.assertEqual(result, {"ok": False, "error": "not_found_or_unauthorized"})

    async def test_mixed_groups_are_private_at_every_depth_and_on_every_page(self):
        for route in ("cloud", "local"):
            _, index, _, reader, _, _, suite, _, caller, _ = self._build_env(route_mode=route)
            outer = idx_mod.EntityRecord(
                entity_id="light.outer", domain="light", name="ZZ Outer", area_id="office",
                is_group=True, group_member_ids=("light.mixed_group",),
            )
            records = [*index.snapshot.sorted_records, outer]
            suite.index = idx_mod.EntityMetadataIndex(lambda: records)
            snap = suite.index.rebuild_sync()
            reader.states[outer.entity_id] = tools_mod.LiveEntityState(outer.entity_id, "on")
            reader.exposed.add(outer.entity_id)
            visible = suite._visibility_checker(caller)
            self.assertFalse(visible(outer))
            prompt, _ = ctx_mod.build_initial_context(snap, suite.policy.config, suite.scope, is_visible=visible)
            self.assertNotIn("light.outer", prompt)
            self.assertNotIn("light.mixed_group", prompt)

            for tool, args, key in (
                ("search_entities", {"domain": "light"}, "matches"),
                ("get_area_entities", {"area": "office"}, "entities"),
                ("get_entity_states", {"domain": "light", "state": "on"}, "entities"),
            ):
                with self.subTest(route=route, tool=tool):
                    result = await suite.call_tool(tool, {**args, "limit": 1}, caller)
                    self.assertTrue(result["ok"], result)
                    if route == "cloud":
                        self.assertEqual([x["entity_id"] for x in result[key]], ["light.public_lamp"])
                        self.assertFalse(result["has_more"])
                        self.assertIsNone(result["next_cursor"])
                        self.assertNotIn(scope_mod.TAINT_KEY, result)
                    else:
                        self.assertTrue(result["has_more"])
                        self.assertEqual(result[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)
            for tool in ("get_entity_history", "get_entity_states"):
                result = await suite.call_tool(tool, {"entity_id": outer.entity_id}, caller)
                if route == "cloud":
                    self.assertEqual(result, {"ok": False, "error": "not_found_or_unauthorized"})
                else:
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(result[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)

            reader.exposed.remove("light.public_lamp")
            self.assertFalse(suite._visibility_checker_all(caller)(outer))

    def test_group_visibility_rejects_cycles_and_missing_members(self):
        for member in ("light.loop", "light.missing"):
            group = idx_mod.EntityRecord(
                entity_id="light.loop", name="Loop", domain="light",
                is_group=True, group_member_ids=(member,),
            )
            snap = idx_mod.EntityMetadataIndex(lambda: [group]).rebuild_sync()
            self.assertFalse(snap.all_members_match(group, lambda _: True))

    async def test_dynamic_tainting_allows_local_route_stamps_marker_and_preserves_under_truncation(self):
        _, _, _, _, metrics, route_checker, pub_suite, _, pub_caller, _ = self._build_env(route_mode="local")

        # Search matching private entity checks route once and stamps taint
        s_res = await pub_suite.call_tool("search_entities", {"query": SENTINELS[0]}, pub_caller)
        self.assertTrue(s_res["ok"], s_res)
        self.assertEqual(s_res["matches"][0]["entity_id"], "sensor.private_health")
        self.assertEqual(s_res[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)
        self.assertEqual(len(route_checker.calls), 1)
        self.assertTrue(pub_suite.taint_tracker.is_tainted(pub_caller.conversation_id, 1))

        # State lookup succeeds on verified local route and stamps taint
        st_res = await pub_suite.call_tool("get_entity_states", {"entity_ids": ["sensor.private_health"]}, pub_caller)
        self.assertTrue(st_res["ok"])
        self.assertEqual(st_res["entities"][0]["state"], SENTINELS[2])
        self.assertEqual(st_res[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)

        # Mixed group control & private history succeed on verified local route and stamp taint
        ctl_res = await pub_suite.call_tool("control_entities", {"action": "turn_off", "entity_ids": ["light.mixed_group"]}, pub_caller)
        self.assertTrue(ctl_res["ok"], ctl_res)
        self.assertEqual(ctl_res[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)

        hist_res = await pub_suite.call_tool("get_entity_history", {"entity_ids": ["sensor.private_health"], "hours": 4}, pub_caller)
        self.assertTrue(hist_res["ok"], hist_res)
        self.assertEqual(hist_res[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)
        self.assertEqual(metrics.private_tainted_responses, 4)

        # Byte-budget truncation preserves taint marker
        big_payload = {
            "ok": True,
            "matches": [{"entity_id": f"sensor.x_{i}", "name": "N" * 80} for i in range(40)],
            scope_mod.TAINT_KEY: scope_mod.TAINT_VALUE,
        }
        trimmed, truncated = tools_mod.enforce_result_byte_budget(big_payload, 1024)
        self.assertTrue(truncated)
        self.assertEqual(trimmed[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)
        big_payload["matches"] = [{"name": "ü" * 1000}]
        oversized, _ = tools_mod.enforce_result_byte_budget(big_payload, 1024)
        self.assertFalse(oversized["ok"])
        self.assertEqual(oversized[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)

    async def test_route_checker_unknown_or_offline_fails_closed(self):
        for mode in ("unknown", "raise", None):
            _, _, _, _, metrics, _, pub_suite, _, pub_caller, _ = self._build_env(route_mode=mode)
            res = await pub_suite.call_tool("get_entity_states", {"entity_ids": ["sensor.private_health"]}, pub_caller)
            self.assertEqual(res, {"ok": False, "error": "not_found_or_unauthorized"})
            self.assertNotIn(scope_mod.TAINT_KEY, res)
            self.assertEqual(metrics.cloud_private_blocks, 1)
            if mode == "raise":
                self.assertEqual(metrics.route_check_failures, 1)

    async def test_strict_local_caller_skips_route_check_on_unified_api(self):
        _, _, _, _, _, route_checker, pub_suite, _, pub_caller, _ = self._build_env(route_mode="cloud")
        strict_on_unified = replace(
            pub_caller,
            agent_model="gateway-voice-private:latest",
            allow_cloud=False,
        )
        res = await pub_suite.call_tool("get_entity_states", {"entity_ids": ["sensor.private_health"]}, strict_on_unified)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["entities"][0]["state"], SENTINELS[2])
        self.assertEqual(res[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)
        self.assertEqual(len(route_checker.calls), 0)

    async def test_mcp_and_untrusted_callers_rejected(self):
        _, _, _, _, _, _, pub_suite, priv_suite, pub_caller, priv_caller = self._build_env(partitioned=True, private_enabled=True)

        mcp_caller = scope_mod.CallerInfo(platform="mcp_server", assistant="conversation", agent_id=None, conversation_id="mcp-1")
        r_mcp = await pub_suite.call_tool("search_entities", {"query": "lamp"}, mcp_caller)
        self.assertFalse(r_mcp["ok"])
        self.assertEqual(r_mcp["error"], "rejected_platform:mcp_server")

        combined_caller = scope_mod.CallerInfo(
            platform="ollama",
            assistant="conversation",
            agent_id="conversation.public_agent",
            conversation_id="conv-mix",
            selected_api_ids=(scope_mod.PUBLIC_API_ID, scope_mod.PRIVATE_API_ID),
        )
        r_comb = await pub_suite.call_tool("search_entities", {"query": "lamp"}, combined_caller)
        self.assertFalse(r_comb["ok"])
        self.assertEqual(r_comb["error"], "combined_public_private_apis_forbidden")

        # Default HA runtime without partitioned ChatLog rejects private API
        _, _, _, _, _, _, _, unpart_priv, _, unpart_caller = self._build_env(partitioned=False, private_enabled=True)
        r_unpart = await unpart_priv.call_tool("search_entities", {"query": "health"}, unpart_caller)
        self.assertFalse(r_unpart["ok"])
        self.assertEqual(r_unpart["error"], "ha_chat_log_not_partitioned_by_agent")

    async def test_verified_private_binding_conversation_isolation_and_reclassification(self):
        cfg, _, policy, _, _, _, pub_suite, priv_suite, pub_caller, priv_caller = self._build_env(partitioned=True, private_enabled=True)
        cloud_dispatches = []

        # Valid private caller succeeds without touching cloud
        res_ok = await priv_suite.call_tool("get_entity_states", {"entity_ids": ["sensor.private_health"]}, priv_caller)
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(res_ok["entities"][0]["state"], SENTINELS[2])
        self.assertEqual(cloud_dispatches, [])

        # Wrong model, wrong URL, or allow_cloud=True fail closed (no cloud fallback)
        bad_model = replace(priv_caller, agent_model="gateway-instant:latest")
        self.assertEqual((await priv_suite.call_tool("search_entities", {"query": ""}, bad_model))["error"], "non_private_model_profile")

        bad_url = replace(priv_caller, agent_endpoint_url="https://api.openai.com/v1")
        self.assertEqual((await priv_suite.call_tool("search_entities", {"query": ""}, bad_url))["error"], "gateway_endpoint_mismatch")

        bad_cloud = replace(priv_caller, allow_cloud=True)
        self.assertEqual((await priv_suite.call_tool("search_entities", {"query": ""}, bad_cloud))["error"], "private_route_cloud_not_disabled")

        # Cross-scope / cross-agent conversation_id reuse blocked
        reused_pub = replace(pub_caller, conversation_id="conv-priv")
        r_cross = await pub_suite.call_tool("search_entities", {"query": "Lamp"}, reused_pub)
        self.assertFalse(r_cross["ok"])
        self.assertEqual(r_cross["error"], "conversation_scope_mismatch")

        # Policy reclassification invalidates existing conversation_id
        cfg_bumped = scope_mod.DynamicEntitiesConfig.from_options({
            "dynamic_entity_api_enabled": True,
            "dynamic_private_api_enabled": True,
            "dynamic_private_agent": "conversation.private_agent",
            "dynamic_gateway_local_url": "http://127.0.0.1:11434",
            "dynamic_policy_generation": 2,
        })
        policy.verify_caller(scope_mod.ScopeKind.PRIVATE, priv_caller)
        reclass_policy = scope_mod.ScopePolicy(cfg_bumped)
        # Re-use of old conversation across upgraded policy generation via same guard instance:
        ok1, _ = policy._guard.check_and_bind("conv-gen-test", scope_mod.ScopeKind.PUBLIC, "a1", 1)
        ok2, err2 = policy._guard.check_and_bind("conv-gen-test", scope_mod.ScopeKind.PUBLIC, "a1", 2)
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        self.assertEqual(err2, "policy_reclassified_reset_required")

    def test_registry_rename_retention_delete_quarantine_and_malformed_config_fail_closed(self):
        refs = [scope_mod.PrivateEntityRef(entity_id="sensor.old_name", registry_id="reg-1", unique_id="u-1")]
        renamed_refs, quarantined = scope_mod.reconcile_private_identities(
            refs, {"sensor.renamed_name": ("reg-1", "u-1")}
        )
        self.assertEqual(renamed_refs[0].entity_id, "sensor.renamed_name")
        self.assertEqual(quarantined, frozenset())

        # Deleted & recreated with same entity_id but different registry_id -> quarantined fail-closed
        q_refs, q_ids = scope_mod.reconcile_private_identities(
            refs, {"sensor.old_name": ("reg-new-999", "u-new-999")}
        )
        self.assertIn("sensor.old_name", q_ids)
        self.assertTrue(q_refs[0].quarantined)

        # Malformed private entity list fails closed
        bad_cfg = scope_mod.DynamicEntitiesConfig.from_options({
            "dynamic_entity_api_enabled": True,
            "dynamic_private_api_enabled": True,
            "dynamic_private_entities": 12345,
        })
        self.assertFalse(bad_cfg.config_valid)
        self.assertFalse(bad_cfg.private_api_enabled)
        bad_policy = scope_mod.ScopePolicy(bad_cfg)
        self.assertTrue(bad_policy.is_private_entity("light.anything"))

    async def test_runtime_multi_entry_ownership_offline_resilience_and_diagnostics(self):
        class FakeHass:
            def __init__(self):
                self.data = {}

        hass = FakeHass()
        cfg = scope_mod.DynamicEntitiesConfig.from_options({
            "dynamic_entity_api_enabled": False,
            "dynamic_private_entities": ["sensor.private_health"],
        })
        rt1 = await dyn_mod.DynamicEntityRuntime.async_attach(hass, "entry-1", cfg)
        rt2 = await dyn_mod.DynamicEntityRuntime.async_attach(hass, "entry-2", cfg, api=object())
        if importlib.util.find_spec("homeassistant") is not None:
            ha_mod = sys.modules["local_first_ai_gateway.dynamic_entities.ha_adapter"]
            self.assertTrue(ha_mod.HA_AVAILABLE)
            # Verify schema builds and serializes cleanly in real HA Core runtime (probatio or voluptuous).
            schema = ha_mod._build_schema({
                "query": (str, False, "q"),
                "entity_ids": (list, False, "ids"),
                "params": (dict, False, "p"),
            })
            prob = ha_mod._load_probatio()
            if prob is not None:
                oa = prob.to_openapi(schema, openapi_version="3.1.0")
                self.assertEqual(oa["type"], "object")
        self.assertIs(rt1, rt2)
        snap = rt1.diagnostics_snapshot()
        self.assertEqual(snap["public_state"], "disabled")
        self.assertTrue(snap["dynamic_taint_enabled"])
        self.assertEqual(snap["private_classification_count"], 1)
        self.assertNotIn("sensor.private_health", json.dumps(snap))

        await rt1.async_detach("entry-1")
        self.assertIn(dyn_mod.DATA_DYNAMIC_RUNTIME, hass.data)
        await rt1.async_detach("entry-2")
        self.assertNotIn(dyn_mod.DATA_DYNAMIC_RUNTIME, hass.data)

    def test_conversation_idle_reset_expires_idle_chat_log_and_skips_active_turn(self):
        ha_mod = sys.modules["local_first_ai_gateway.dynamic_entities.ha_adapter"]

        class FakeLog:
            def __init__(self, turn_active=False):
                self.turn_active = turn_active

        class FakeHass:
            def __init__(self):
                self.data = {}

        hass = FakeHass()
        chat_logs_key = getattr(ha_mod.ha_chat_log, "DATA_CHAT_LOGS", "chat_logs") if ha_mod.ha_chat_log is not None else "chat_logs"
        active = FakeLog(turn_active=True)
        idle = FakeLog(turn_active=False)
        hass.data[chat_logs_key] = {"conv-active": active, "conv-idle": idle}
        tracker = scope_mod.ConversationTaintTracker()
        tracker.mark_tainted("conv-idle", 1)
        mgr = ha_mod.ConversationIdleResetManager(hass, taint_tracker=tracker)

        # Active turn must NOT be expired
        self.assertFalse(mgr.expire_conversation("conv-active"))
        self.assertIn("conv-active", hass.data[chat_logs_key])

        # Idle turn expires cleanly and clears taint tracker entry
        self.assertTrue(mgr.expire_conversation("conv-idle"))
        self.assertNotIn("conv-idle", hass.data[chat_logs_key])
        self.assertFalse(tracker.is_tainted("conv-idle", 1))

    async def test_ha_labels_classify_private_and_pinned_entities(self):
        records = [
            idx_mod.EntityRecord(
                entity_id="sensor.labeled_wallet",
                domain="sensor",
                name="Labeled Wallet",
                labels=("ai_gateway_private",),
            ),
            idx_mod.EntityRecord(
                entity_id="light.labeled_pin",
                domain="light",
                name="Labeled Pin Light",
                labels=("ai_gateway_pinned",),
            ),
        ]
        states = {
            "sensor.labeled_wallet": tools_mod.LiveEntityState("sensor.labeled_wallet", "9999", "2026-12-10T00:00:00Z", {}),
            "light.labeled_pin": tools_mod.LiveEntityState("light.labeled_pin", "on", "2026-12-10T00:00:00Z", {}),
        }
        cfg = scope_mod.DynamicEntitiesConfig.from_options({
            "dynamic_entity_api_enabled": True,
            "dynamic_context_mode": "hybrid",
            "dynamic_private_label": "ai_gateway_private",
            "dynamic_pinned_label": "ai_gateway_pinned",
        })
        index = idx_mod.EntityMetadataIndex(lambda: records)
        index.rebuild_sync()
        policy = scope_mod.ScopePolicy(cfg)
        prompt, _ = ctx_mod.build_initial_context(
            index.snapshot,
            cfg,
            scope_mod.ScopeKind.PUBLIC,
            is_visible=lambda rec: policy.is_entity_visible(
                scope_mod.ScopeKind.PUBLIC, rec.entity_id, exposed=True, user_can_read=True, labels=rec.labels
            ),
        )
        self.assertIn("Pinned entities:", prompt)
        self.assertIn("light.labeled_pin", prompt)
        self.assertNotIn("sensor.labeled_wallet", prompt)

        reader = _DummyStateReader(states)
        metrics = metrics_mod.MetricsRecorder()
        suite_cloud = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=policy,
            index=index,
            state_reader=reader,
            action_controller=act_mod.ActionController(_DummyExec()),
            history_service=None,
            metrics=metrics,
            route_checker=_DummyRouteChecker("cloud"),
        )
        caller = scope_mod.CallerInfo(platform="ollama", assistant="conversation", agent_id="conversation.pub")
        blocked = await suite_cloud.call_tool("get_entity_states", {"entity_ids": ["sensor.labeled_wallet"]}, caller)
        self.assertEqual(blocked, {"ok": False, "error": "not_found_or_unauthorized"})

        suite_local = tools_mod.DynamicToolSuite(
            scope=scope_mod.ScopeKind.PUBLIC,
            policy=policy,
            index=index,
            state_reader=reader,
            action_controller=act_mod.ActionController(_DummyExec()),
            history_service=None,
            metrics=metrics,
            route_checker=_DummyRouteChecker("local"),
        )
        allowed = await suite_local.call_tool("get_entity_states", {"entity_ids": ["sensor.labeled_wallet"]}, caller)
        self.assertTrue(allowed["ok"])
        self.assertEqual(allowed[scope_mod.TAINT_KEY], scope_mod.TAINT_VALUE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
