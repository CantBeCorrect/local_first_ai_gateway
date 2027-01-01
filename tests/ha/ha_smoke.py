"""Import actual HA integration classes in official Home Assistant container."""
import importlib
import json
import re
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock, patch
import yaml
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
PREFIX = "custom_components.local_first_ai_gateway"
integration = importlib.import_module(PREFIX)
flow = importlib.import_module(PREFIX + ".config_flow")
services = importlib.import_module(PREFIX + ".services")
assert callable(importlib.import_module(PREFIX + ".model_library").register_model_library)
comparison = importlib.import_module(PREFIX + ".model_library").comparison_settings({
    "revision": 8, "settings": {"localPoolHeadroomMiB": 256, "localModel": "fake",
    "providers": [{"apiKey": "never-expose"}], "profiles": {
        "eventually": {}, "voice-private": {"localModelOverride": "small", "modelOrder": ["never-expose"]},
        "interactive": {"localPool": "small,large"}}}})
assert comparison["profiles"] == {"voice-private": {"override": "small", "pool": ""},
                                  "interactive": {"override": "", "pool": "small,large"}}
assert comparison["revision"] == 8 and "never-expose" not in str(comparison)
assert callable(services.register_services)
service_defs = yaml.safe_load((ROOT / "custom_components/local_first_ai_gateway/services.yaml").read_text())
assert set(service_defs) == {"rate_request", "performance_report", "manage_cloud_target", "manage_entity_list", "pipeline_snapshots", "run_health_check", "apply_pipeline_changes", "submit_deferred", "list_deferred", "get_deferred_result", "cancel_deferred", "delete_deferred", "list_history", "delete_history", "manage_waiting_request", "clear_waiting_queue", "get_history_content", "get_history_audio", "export_conversation_debug", "get_debug_snapshot", "desktop_power", "list_provider_configuration", "set_cloud_target_enabled", "set_profile_model_order", "test_ai_task", "test_conversation", "revalidate_metadata", "load_model", "unload_model", "get_dynamic_entity_lists", "set_dynamic_entity_lists", "list_learned_sentences", "manage_learned_sentence"}
hass = Mock()
services.register_services(hass)
power_schema = next(call.kwargs["schema"] for call in hass.services.async_register.call_args_list
                    if call.args[1] == "desktop_power")
operations = service_defs["desktop_power"]["fields"]["operation"]["selector"]["select"]["options"]
assert set(operations) == {"wake", "sleep", "shutdown", "manual_sleep", "manual_shutdown"}
for operation in operations:
    data = {"operation": operation, "confirm": True}
    assert power_schema(data) == data
for invalid in ({"operation": "manual_sleep"}, {"operation": "unknown", "confirm": True}):
    try:
        power_schema(invalid)
    except services.vol.Invalid:
        continue
    raise AssertionError(f"Unexpectedly accepted {invalid}")
settings = importlib.import_module(PREFIX + ".entities").SETTINGS
from homeassistant.config_entries import OptionsFlow
assert issubclass(flow.GatewayOptionsFlow, OptionsFlow)
assert len({s.key for s in settings}) == len(settings)
assert not any(s.key.startswith("private") and s.path[-1] == "allowCloud" for s in settings)
# Ensure every scalar runtime setting is represented. Complex lists are handled by forms.
source = (ROOT / "Management/RuntimeSettings.cs").read_text()
scalar = set(re.findall(r"public (?:int|string|bool) (\w+) \{ get; init; \}", source))
assert {n[0].lower() + n[1:] for n in scalar} == {s.path[0] for s in settings if len(s.path) == 1}
for platform in integration.PLATFORMS:
    module = importlib.import_module(PREFIX + "." + platform.value)
    assert callable(module.async_setup_entry)
manifest = json.loads((ROOT / "custom_components/local_first_ai_gateway/manifest.json").read_text())
assert "frontend" in manifest["dependencies"]
assert manifest["config_flow"] and re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
view = (ROOT / "home_assistant/dashboard-view.yaml").read_text()
from entity_inventory import inventory, setting_specs
# The delivery test owns the expected inventory count. Compare the real HA
# imports against the same declarations here instead of duplicating that count.
assert [(s.key, s.path, s.kind) for s in settings] == [
    (s.key, s.path, s.kind) for s in setting_specs()
]
ids = set(re.findall(r"\b(?:sensor|binary_sensor|button|switch|number|select|text)\.local_first_ai_gateway_[a-z0-9_]+", view))
assert ids == set(inventory())
assert all(f"{s.kind}.local_first_ai_gateway_{s.key}" in ids for s in settings)
# Validate packaged scripts with the actual Home Assistant script schema.
from homeassistant.components.script.config import SCRIPT_ENTITY_SCHEMA
package = yaml.safe_load((ROOT / "home_assistant/packages/local_first_ai_gateway.yaml").read_text())
import asyncio
from tempfile import TemporaryDirectory
from homeassistant.core import HomeAssistant

async def validate_dashboard_services():
    from types import SimpleNamespace
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.core import Context, ServiceCall

    hass = Mock()
    services.register_services(hass)
    registered = {c.args[1]: (c.args[2], c.kwargs["schema"]) for c in hass.services.async_register.call_args_list}
    api = Mock(status=AsyncMock(return_value={"ollamaReachable": True}),
               queue=AsyncMock(return_value={"localModelReady": True}))
    document = {"revision": 3, "settings": {"cloudTimeoutSeconds": 95, "cloudEnabled": False, "providers": []}}
    coordinator = Mock(document=AsyncMock(return_value=document))

    async def mutate(change, revision):
        assert revision == 3
        change(document["settings"])

    coordinator.mutate = AsyncMock(side_effect=mutate)
    runtime = SimpleNamespace(status=Mock(api=api), settings=coordinator)
    hass.config_entries.async_entries.return_value = [SimpleNamespace(state=ConfigEntryState.LOADED, runtime_data=runtime)]
    hass.auth.async_get_user = AsyncMock(return_value=Mock(is_admin=True))

    async def invoke(name, data, user_id="admin"):
        handler, schema = registered[name]
        return await handler(ServiceCall(hass, services.DOMAIN, name, schema(data), context=Context(user_id=user_id)))

    check = await invoke("run_health_check", {})
    assert check["ready"] and check["ollama"] and check["cloud"] is False
    data = {"revision": 3, "changes": {"cloud_timeout_seconds": 90}, "confirm": True}
    await invoke("apply_pipeline_changes", data)
    assert document["settings"]["cloudTimeoutSeconds"] == 90
    entry = hass.config_entries.async_entries.return_value[0]
    entry.entry_id = "one"
    entry.options = {"arbitration_mode": "active"}
    coordinator.data, coordinator.last_update_success = document, True
    api.request = AsyncMock(return_value={"options": {}, "active": {"revision": 3},
        "evidence": [{"workload": {"profile": "voice"}, "counts": {"heavyLoad": 5, "completed": 12}}]})
    for user in (None, "reader"):
        hass.auth.async_get_user.return_value = Mock(is_admin=False)
        try:
            await invoke("performance_report", {}, user)
        except HomeAssistantError:
            pass
        else:
            raise AssertionError("Performance data disclosed without admin access")
    api.request.assert_not_called()
    hass.auth.async_get_user.return_value = Mock(is_admin=True)
    performance = await invoke("performance_report", {"query": {"groupBy": "release"}})
    assert performance["suggestions"][0]["setting"] == "keep_alive_seconds"
    assert "evidence" not in performance
    assert performance["controls"]["performance_advice_min_samples"] == 10
    api.request.assert_awaited_once_with("/gateway/manage/performance", method="POST",
                                          data={"groupBy": "release", "days": 90}, timeout=30)
    entry.options["performance_report_days"] = 48
    entry.options["performance_advice_enabled"] = False
    api.request.return_value = {"options": {}, "active": {"revision": 3},
        "evidence": [{"workload": {"profile": "voice"}, "counts": {"heavyLoad": 5, "completed": 12}}]}
    report = await invoke("performance_report", {})
    assert api.request.await_args.kwargs["data"]["days"] == 48 and report["suggestions"] == []
    await invoke("performance_report", {"query": {"days": 7}})
    assert api.request.await_args.kwargs["data"]["days"] == 7
    api.deferred_id.side_effect = lambda value: value
    api.request.reset_mock()
    await invoke("rate_request", {"request_id": "test", "rating": "wrong_satellite", "intended": "assist_satellite.one"})
    payload = api.request.await_args.kwargs["data"]
    assert len(payload["intendedKey"]) == 64 and "assist_satellite" not in str(payload)
    assert coordinator.mutate.await_count == 1
    hass.config_entries.async_update_entry.side_effect = lambda entry, options: setattr(entry, "options", options)
    one, two = "assist_satellite.one", "assist_satellite.two"
    preferred = "arbitration_preferred_satellites"
    doc = await invoke("set_dynamic_entity_lists", {
        "voice_satellites": [one, two], preferred: [two], "voice_estimate_only": [one, two],
    })
    assert doc[preferred] == [two]
    doc = await invoke("set_dynamic_entity_lists", {"voice_satellites": [one]})
    assert doc[preferred] == [] and doc["voice_estimate_only"] == [one]
    assert entry.options["arbitration_mode"] == "active"
    try:
        await invoke("set_dynamic_entity_lists", {preferred: [two]})
    except HomeAssistantError:
        pass
    else:
        raise AssertionError("Preferred satellite outside participation list accepted")
    from homeassistant.helpers import entity_registry as er
    registry = Mock()
    registry.async_get.return_value = SimpleNamespace(
        unique_id="one_opt_dynamic_pinned_entities", platform=services.DOMAIN,
        config_entry_id="one", disabled_by=None,
    )
    bulk = {"list_entity_id": "text.renamed_pins", "operation": "replace",
            "members": ["sensor.long_entity_name_" + str(i) for i in range(20)]}
    with patch.object(er, "async_get", return_value=registry):
        assert await invoke("manage_entity_list", bulk) == {"count": 20}
        assert entry.options["dynamic_pinned_entities"] == bulk["members"]
        assert await invoke("manage_entity_list", {**bulk, "members": []}) == {"count": 0}
        registry.async_get.return_value.unique_id = "one_opt_dynamic_presence_entity"
        try:
            await invoke("manage_entity_list", bulk)
        except HomeAssistantError:
            pass
        else:
            raise AssertionError("Accepted a non-list entity")
    coordinator.data = {"configuredKeys": []}
    target = {"operation": "add_provider", "provider_id": "new", "revision": 3, "confirm": True,
              "fields": {"endpoint": "https://example.invalid/chat"}}
    for payload, user in ((target, None), ({**target, "confirm": False}, "admin"),
                          ({**target, "fields": {"apiKey": "forbidden"}}, "admin")):
        try:
            await invoke("manage_cloud_target", payload, user)
        except (HomeAssistantError, services.vol.Invalid):
            pass
        else:
            raise AssertionError("Unconfirmed or unsafe provider change accepted")
        assert not document["settings"]["providers"]
    await invoke("manage_cloud_target", target)
    assert document["settings"]["providers"][0]["apiKey"] is None
    hass.auth.async_get_user.return_value = Mock(is_admin=False)
    for service, payload in (("manage_cloud_target", target), ("manage_entity_list", bulk), ("apply_pipeline_changes", data), ("run_health_check", {}), ("pipeline_snapshots", {"operation": "list"})):
        try:
            await invoke(service, payload)
        except HomeAssistantError:
            continue
        raise AssertionError("Viewer could invoke " + service)
    assert coordinator.mutate.await_count == 2


asyncio.run(validate_dashboard_services())

async def validate_snapshot_storage():
    from types import SimpleNamespace
    from copy import deepcopy
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.core import Context, ServiceCall

    with TemporaryDirectory() as config_dir:
        hass = HomeAssistant(config_dir)
        doc = {"revision": 3, "settings": {"cloudTimeoutSeconds": 90, "providers": [], "profiles": {}}}

        async def replace(revision, values):
            assert doc["revision"] == revision
            doc.update(revision=revision + 1, settings=values)
            return deepcopy(doc)

        api = Mock(settings=AsyncMock(side_effect=lambda: deepcopy(doc)), replace=AsyncMock(side_effect=replace))
        entry = SimpleNamespace(entry_id="snapshot-test", async_on_unload=Mock(), state=ConfigEntryState.LOADED)
        coordinator = integration.GatewayCoordinator(hass, entry, api, "settings", 30)
        coordinator.async_set_updated_data = Mock()
        entry.runtime_data = SimpleNamespace(status=Mock(api=api), settings=coordinator)
        service_hass = Mock()
        service_hass.config_entries.async_entries.return_value = [entry]
        service_hass.auth.async_get_user = AsyncMock(return_value=Mock(is_admin=True))
        services.register_services(service_hass)
        registration = next(c for c in service_hass.services.async_register.call_args_list if c.args[1] == "pipeline_snapshots")

        async def invoke(operation, **params):
            data = registration.kwargs["schema"]({"operation": operation, **params})
            call = ServiceCall(hass, services.DOMAIN, "pipeline_snapshots", data, context=Context(user_id="admin"))
            return await registration.args[2](call)

        named = (await invoke("save", name="Quiet"))["records"][0]
        await coordinator.set_field(("cloudTimeoutSeconds",), 110)
        entry.runtime_data.settings = integration.GatewayCoordinator(hass, entry, api, "settings", 30)
        entry.runtime_data.settings.async_set_updated_data = Mock()
        assert len((await invoke("list"))["records"]) == 2
        for revision, confirm in ((3, True), (4, False)):
            try:
                await invoke("restore", revision=revision, snapshot_id=named["id"], confirm=confirm)
            except HomeAssistantError:
                continue
            raise AssertionError("Unconfirmed or stale rollback succeeded")
        api.replace.assert_awaited_once()
        result = await invoke("restore", revision=4, snapshot_id=named["id"], confirm=True)
        assert result["current"]["values"]["cloud_timeout_seconds"] == 90
        assert result["records"][0]["data"]["values"]["cloud_timeout_seconds"] == 110
        assert len((await invoke("delete", snapshot_id=named["id"], confirm=True))["records"]) == 2
        await integration.async_remove_entry(hass, entry)
        assert not (await invoke("list"))["records"]


asyncio.run(validate_snapshot_storage())

async def validate_package_scripts():
    with TemporaryDirectory() as config_dir:
        hass = HomeAssistant(config_dir)
        for script in package["script"].values():
            SCRIPT_ENTITY_SCHEMA(script)

asyncio.run(validate_package_scripts())

async def validate_frontend_registration():
    module = importlib.import_module(PREFIX + ".frontend")
    hass = Mock()
    # Explicit manifest dependency handles setup ordering; do not silently skip registration.
    hass.config.components = set()
    hass.data = {}
    hass.http.async_register_static_paths = AsyncMock()
    with patch.object(module, "add_extra_js_url") as add_url:
        await module.async_register_frontend(hass)
        await module.async_register_frontend(hass)
        hass.http.async_register_static_paths.assert_awaited_once()
        assert add_url.call_count == 9
        assert module.MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.PROVIDERS_MODULE_URL.endswith("?v=" + manifest["version"])
        add_url.assert_any_call(hass, module.MODULE_URL)
        add_url.assert_any_call(hass, module.PROVIDERS_MODULE_URL)
        add_url.assert_any_call(hass, module.MODELS_MODULE_URL)
        add_url.assert_any_call(hass, module.DYNAMIC_ENTITIES_MODULE_URL)
        add_url.assert_any_call(hass, module.OVERVIEW_MODULE_URL)
        add_url.assert_any_call(hass, module.PIPELINE_MODULE_URL)
        add_url.assert_any_call(hass, module.STATISTICS_MODULE_URL)
        assert module.MODELS_MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.DYNAMIC_ENTITIES_MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.OVERVIEW_MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.PIPELINE_MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.STATISTICS_MODULE_URL.endswith("?v=" + manifest["version"])
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/history-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/dynamic-entities-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/overview-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/pipeline-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/learned-sentences-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/statistics-card.js").is_file()

asyncio.run(validate_frontend_registration())

# Check native Assist slot values as well as the schema seen by the Ollama agent.
from hassil import Intents, TextSlotList, recognize_best
from hassil.util import merge_dict
from home_assistant_intents import get_intents

adapter = importlib.import_module(PREFIX + ".dynamic_entities.ha_adapter")
light_schema = adapter._build_schema({"transition": (float, False, "Duration in seconds")})
assert light_schema({"transition": 1800}) == {"transition": 1800}
assert light_schema({"transition": 0.5}) == {"transition": 0.5}

sentences = yaml.safe_load(
    (ROOT / "custom_components/local_first_ai_gateway/assist_sentences/en.yaml").read_text()
)
english = get_intents("en")
english["intents"] = {}
merge_dict(english, sentences)
light_intents = Intents.from_dict(english)
light_slots = {"name": TextSlotList.from_strings(["desk lamp"]), "area": TextSlotList.from_strings([])}
for phrase, action, timing, slot, value in (
    ("dim the desk lamp to 20% over five seconds", "turn_on", "transition", "brightness_pct", 20),
    ("fade the desk lamp out over half an hour", "turn_off", "transition", "minutes", 30),
    ("change the desk lamp to blue after ten minutes", "turn_on", "delay_seconds", "color_name", "blue"),
    ("turn on the desk lamp for an hour", "turn_on", "off_after_seconds", "hours", 1),
    (
        "cycle the desk lamp through the rainbow colors over half an hour and then start from the beginning",
        "rainbow", "cycle_seconds", "minutes", 30,
    ),
):
    recognized = recognize_best(
        phrase, light_intents, language="en", slot_lists=light_slots,
    )
    assert recognized and recognized.intent.name == "LocalFirstGatewayLight", phrase
    fields = {key: item.value for key, item in recognized.entities.items()}
    assert (fields["action"], fields["timing"], fields[slot]) == (action, timing, value), phrase

compound = (
    "In 10 minutes, start fading the desk lamp over 30 minutes to 10% less than it currently is. "
    "Meanwhile, start in already five minutes in the same lamp a rainbow like cycle "
    "through all colours, each cycle taking 27 minutes"
)
recognized = recognize_best(compound, light_intents, language="en", slot_lists=light_slots)
assert recognized and recognized.intent.name == "LocalFirstGatewayLight", compound
fields = {key: item.value for key, item in recognized.entities.items()}
assert fields["also_rainbow"]
assert fields["relative_brightness_pct"] * fields["brightness_direction"] == -10
assert fields["delay_amount"] * fields["delay_unit"] == 600
assert fields["minutes"] == 30
assert fields["rainbow_delay_amount"] * fields["rainbow_delay_unit"] == 300
assert fields["rainbow_amount"] * fields["rainbow_unit"] == 1620

# Check learned-sentences generated YAML parses cleanly with real hassil across EN & DE.
ls_models = importlib.import_module(PREFIX + ".learned_sentences.models")
ls_gen = importlib.import_module(PREFIX + ".learned_sentences.generalizer")
ls_yaml = importlib.import_module(PREFIX + ".learned_sentences.yaml_writer")

_demo_obs = [
    ls_models.ObservationRecord(
        obs_id="o1", language="en", normalized="dim desk lamp to 20 percent",
        sample_utterances=["dim desk lamp to 20 percent"], action_signature="s1",
        steps=[ls_models.LearnedActionStep("light.desk", "id1", "Desk Lamp", "light", "turn_on", {"brightness_pct": 20})],
        count=1, last_seen=100.0,
    ),
    ls_models.ObservationRecord(
        obs_id="o2", language="en", normalized="dim desk lamp to 50 percent",
        sample_utterances=["dim desk lamp to 50 percent"], action_signature="s2",
        steps=[ls_models.LearnedActionStep("light.desk", "id1", "Desk Lamp", "light", "turn_on", {"brightness_pct": 50})],
        count=1, last_seen=101.0,
    ),
    ls_models.ObservationRecord(
        obs_id="o3", language="de", normalized="heizung im büro auf 21,5 grad",
        sample_utterances=["heizung im büro auf 21,5 grad"], action_signature="s3",
        steps=[ls_models.LearnedActionStep("climate.office", "id2", "Office Heater", "climate", "set_temperature", {"temperature": 21.5})],
        count=1, last_seen=102.0,
    ),
    ls_models.ObservationRecord(
        obs_id="o4", language="de", normalized="heizung im büro auf 23 grad",
        sample_utterances=["heizung im büro auf 23 grad"], action_signature="s4",
        steps=[ls_models.LearnedActionStep("climate.office", "id2", "Office Heater", "climate", "set_temperature", {"temperature": 23})],
        count=1, last_seen=103.0,
    ),
]
_demo_recs = ls_gen.build_recommendations(_demo_obs, [], set(), min_observations=2)
assert len(_demo_recs) == 2 and all(r.kind == "template" for r in _demo_recs), _demo_recs
for _rec in _demo_recs:
    _rendered = ls_yaml.render_yaml(_rec.language, [_rec])
    _parsed = yaml.safe_load(_rendered)
    _compiled = Intents.from_dict(_parsed)
    _probe = "dim desk lamp to 65%" if _rec.language == "en" else "heizung im büro auf 22,5 grad"
    _hit = recognize_best(_probe, _compiled, language=_rec.language)
    assert _hit and _hit.intent.name == ls_yaml.INTENT_TYPE, (_rec.language, _probe, _rendered)
    assert _hit.entities["rule_id"].value == _rec.id

async def validate_web_lookup():
    from types import SimpleNamespace

    from aiohttp import ClientSession, web
    from aiohttp.test_utils import TestServer
    from homeassistant.components.ollama.entity import _format_tool
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers import aiohttp_client, llm

    lookup = importlib.import_module(PREFIX + ".web_lookup")
    dynamic = importlib.import_module(PREFIX + ".dynamic_entities")
    requests = []

    async def search(request):
        requests.append(dict(request.query))
        assert request.headers["X-Subscription-Token"] == "search-secret"
        return web.json_response({"web": {"results": [
            {"title": "Bad URL", "url": "javascript:alert(1)"},
            {"title": "Breaking Bad <b>season 1</b>", "url": "https://example.com/breaking-bad",
             "description": "The first episode premiered on January 20, 2008."},
        ]}})

    async def redirect(_request):
        raise web.HTTPFound("/search")

    app = web.Application()
    app.router.add_get("/search", search)
    app.router.add_get("/redirect", redirect)

    gateway = SimpleNamespace(state=ConfigEntryState.LOADED, data={"url": "http://gateway:11434"}, options={})
    options = {"model": "local-model:latest", "llm_hass_api": [dynamic.PUBLIC_API_ID]}
    ollama = SimpleNamespace(domain="ollama", data={"url": "http://gateway:11434/"},
                             subentries={"agent": SimpleNamespace(data=options)})
    registry = Mock()
    registry.async_get.return_value = SimpleNamespace(config_entry_id="ollama", config_subentry_id="agent")
    context = llm.LLMContext(platform="ollama", assistant="conversation", context=None,
                             language="en", device_id=None, agent_id="conversation.web")
    config = dynamic.DynamicEntitiesConfig(enabled=True, gateway_local_url=gateway.data["url"])
    suite = dynamic.DynamicToolSuite(
        scope=dynamic.ScopeKind.PUBLIC, policy=dynamic.ScopePolicy(config),
        index=dynamic.EntityMetadataIndex(tuple), metrics=dynamic.MetricsRecorder(),
        state_reader=SimpleNamespace(area_for_device=lambda _device_id: (None, None)),
        action_controller=Mock(), history_service=None,
    )
    chat_id = "test-web-conversation"

    async with TestServer(app) as server, ClientSession() as session:
        with TemporaryDirectory() as config_dir:
            hass = HomeAssistant(config_dir)
            hass.config_entries = Mock()
            hass.config_entries.async_entries.return_value = [gateway]
            hass.config_entries.async_get_entry.return_value = ollama
            llm.async_register_api(hass, adapter.DynamicHomeControlAPI(
                hass, api_id=dynamic.PUBLIC_API_ID, name=dynamic.PUBLIC_API_NAME, suite=suite,
            ))

            async def get_api():
                return await llm.async_get_api(hass, dynamic.PUBLIC_API_ID, context)

            with (
                patch.object(adapter.er, "async_get", return_value=registry),
                patch.object(lookup, "BRAVE_SEARCH_URL", str(server.make_url("/search"))),
                patch.object(aiohttp_client, "async_get_clientsession", return_value=session),
                patch.object(adapter.ha_chat_log, "current_chat_log", Mock(get=lambda: SimpleNamespace(conversation_id=chat_id))),
            ):
                home = await get_api()
                home_tools = [tool.name for tool in home.tools]
                assert "control_entities" in home_tools and "search_web" not in home_tools

                # Use HA's real ChatLog and Ollama formatter with the authorized
                # dynamic API. Neither the conversation agent nor a tool should run.
                from contextvars import ContextVar
                from homeassistant.components import conversation, tts
                voice = importlib.import_module(PREFIX + ".voice_benchmark")
                agent = SimpleNamespace(entry=ollama, subentry=SimpleNamespace(
                    data={**options, "prompt": "Synthetic voice check", "num_ctx": 4096}))
                active = ContextVar("benchmark", default=None)
                with (
                    patch.object(voice, "choices", return_value={"agents":["conversation.web"], "speech":["tts.piper"]}),
                    patch.object(adapter.ha_chat_log, "current_chat_log", active),
                    patch.object(conversation, "async_get_agent", return_value=agent),
                    patch.object(llm, "async_get_api", AsyncMock(return_value=home)) as authorize,
                ):
                    data = await voice._prepare(hass, None, "conversation.web", "tts.piper", 750, gateway.data["url"])
                    assert active.get() is None and data["context"] == 4096 and data["synthesize"]
                    assert data["systemPrompt"].startswith("Synthetic voice check") and data["overlapMs"] == 750
                    assert authorize.await_args.args[2].agent_id == "conversation.web"
                    assert any(p["tool"] == "search_entities" for p in data["probes"])
                    assert data["tools"] == [_format_tool(t, home.custom_serializer) for t in home.tools]
                    from homeassistant.core import Context
                    run = SimpleNamespace(context=Context(), device_id="kitchen", satellite_id="assist_satellite.kitchen",
                                          pipeline=SimpleNamespace(conversation_language="en"))
                    live = await voice._prepare(hass, None, "conversation.web", None, 0, gateway.data["url"], run=run)
                    caller = authorize.await_args.args[2]
                    assert caller.context is run.context and caller.device_id == run.device_id
                    assert live["alias"] == options["model"] and live["tools"] == data["tools"]
                    assert set(live) == {"systemPrompt", "tools", "context", "think", "alias"}
                    assert active.get() is None
                    assert not requests
                    async def audio_chunks():
                        yield b"RIFF" + bytes(4) + b"WAVE" + bytes(24) + b"data" + bytes(4)
                        yield b"pcm"
                    stream = Mock()
                    stream.async_stream_result = audio_chunks
                    with patch.object(tts, "async_create_stream", return_value=stream):
                        assert await voice._first_audio(hass, "tts.piper", "Short test")
                        assert not await voice._first_audio(hass, "tts.other", "Short test")
                        assert await anext(stream.async_set_message_stream.call_args.args[0]) == "Short test"

                gateway.options[adapter.CONF_BRAVE_SEARCH_KEY] = "search-secret"
                instance = await get_api()
                assert [tool.name for tool in instance.tools] == [*home_tools, "search_web"]
                assert "Use search_web" in instance.api_prompt
                assert "answer directly without calling tools" not in instance.api_prompt
                _format_tool(instance.tools[-1], instance.custom_serializer)
                result = await instance.async_call_tool(llm.ToolInput(tool_name="search_web", tool_args={}))
                assert result.error and not requests
                search_input = llm.ToolInput(
                    tool_name="search_web", tool_args={"query": "  Breaking Bad  season 1 premiere "},
                )
                result = await instance.async_call_tool(search_input)
                assert result.data == {"ok": True, "results": [{
                    "title": "Breaking Bad season 1", "url": "https://example.com/breaking-bad",
                    "snippet": "The first episode premiered on January 20, 2008.",
                }]}
                assert requests == [{
                    "q": "Breaking Bad season 1 premiere", "count": "6",
                    "text_decorations": "false", "result_filter": "web",
                }]

                with patch.object(lookup, "BRAVE_SEARCH_URL", str(server.make_url("/redirect"))):
                    assert (await instance.async_call_tool(search_input)).error
                for private_model in ("gateway-voice-private:latest", "gateway-private", "gateway-private-interactive:latest"):
                    options["model"] = private_model
                    assert [tool.name for tool in (await get_api()).tools] == home_tools
                    assert (await instance.async_call_tool(search_input)).error
                options["model"] = "local-model:latest"
                suite.taint_tracker.mark_tainted(chat_id, config.policy_generation)
                assert [tool.name for tool in (await get_api()).tools] == home_tools
                assert (await instance.async_call_tool(search_input)).error
                assert len(requests) == 1

                # Use HA's actual LLM tool registry, Ollama serializer, chat user turns and local store.
                from dataclasses import replace
                from homeassistant.components.ollama.entity import _parse_tool_args
                from homeassistant.core import Context
                v2 = importlib.import_module(PREFIX + ".dynamic_entities.v2")
                index = importlib.import_module(PREFIX + ".dynamic_entities.index")
                tools = importlib.import_module(PREFIX + ".dynamic_entities.tools")
                actions = importlib.import_module(PREFIX + ".dynamic_entities.actions")
                rec = index.EntityRecord("switch.pump", "switch", "Pump", registry_id="reg-pump",
                                         labels=("ai_gateway_protected",))
                suite.index = index.EntityMetadataIndex(lambda: [rec])
                suite.policy = dynamic.ScopePolicy(replace(config, v2=True, tool_schema="extended"))
                suite.state_reader = SimpleNamespace(
                    is_exposed=lambda *_: True, can_read=lambda *_: True, can_control=lambda *_: True,
                    get_state=lambda eid: tools.LiveEntityState(eid, "on"),
                    area_for_device=lambda *_: (None, None))
                execute = AsyncMock(return_value=actions.ActionInvocationOutcome(True, False))
                suite.action_controller = actions.ActionController(SimpleNamespace(execute=execute))
                context.context = Context(user_id="user-a")
                chat = SimpleNamespace(conversation_id=chat_id, turn_start=0,
                                       content=[adapter.ha_chat_log.UserContent("Turn off the pump")])
                adapter.ha_chat_log.current_chat_log.get = lambda: chat
                engine = v2.EntityAPI(suite, hass, "test")
                await engine.open()
                try:
                    api_v2 = await get_api()
                    names = {t.name for t in api_v2.tools}
                    assert names == {"control", "manage_schedules", "undo", "get_states", "find_entities", "summarize_states"}, names
                    formatted = {tool.name: _format_tool(tool, api_v2.custom_serializer) for tool in api_v2.tools}
                    cond_schema = formatted["control"]["function"]["parameters"]["properties"]["condition"]
                    assert "properties" in cond_schema and {"occurrence", "after", "trigger", "entity_id", "state"} <= set(cond_schema["properties"]), cond_schema
                    arguments = _parse_tool_args({"actions": json.dumps([
                        {"target": {"entity_id": rec.entity_id}, "action": "turn_off"}])})
                    control = next(tool for tool in api_v2.tools if tool.name == "control")
                    condition = {"entity_id": "sensor.room", "above": 25, "unit": "°C"}
                    parsed = _parse_tool_args({"entity_id": rec.entity_id, "action":"turn_off",
                                               "condition":json.dumps(condition), "for_seconds":30})
                    assert control.parameters(parsed)["condition"] == condition
                    pending = await api_v2.async_call_tool(llm.ToolInput(tool_name="control", tool_args=arguments))
                    assert pending.data["status"] == "pending_confirmation", pending
                    execute.assert_not_awaited()
                    chat.turn_start = 1
                    chat.content.append(adapter.ha_chat_log.UserContent("Yes"))
                    result = await api_v2.async_call_tool(llm.ToolInput(tool_name="control", tool_args=arguments))
                    assert result.data["status"] == "accepted_unverified", result
                    execute.assert_awaited_once()
                    assert await engine.journal.storage.async_load()

                    # The stock HA chat log supplies the utterance. Only a
                    # verified, complete action can register an acknowledgement.
                    options["model"] = "gateway-voice:latest"
                    gateway.entry_id = "entry"
                    gateway.runtime_data = SimpleNamespace(
                        status=SimpleNamespace(data={"assistContextV1": True, "voiceLocalAcknowledgements": True}),
                        voice_options_snapshot=(["assist_satellite.kitchen"],))
                    registry.async_get.return_value.device_id = context.device_id = "kitchen"
                    chat.turn_start = len(chat.content)
                    chat.content.append(adapter.ha_chat_log.UserContent("Turn off the pump"))
                    suite.route_checker = Mock(register_completion=AsyncMock())
                    completed = dict(ok=True, status="completed", results=[dict(
                        entity_id=rec.entity_id, status="completed", service_accepted=True, state_verified=True)])
                    args = {"entity_id": rec.entity_id, "action": "turn_off"}
                    with patch.object(suite, "call_tool", AsyncMock(return_value=completed)):
                        await api_v2.async_call_tool(llm.ToolInput(tool_name="control", tool_args=args))
                    suite.route_checker.register_completion.assert_awaited_once()
                    receipt = suite.route_checker.register_completion.await_args.args[0]
                    assert receipt["reply"] == "Done." and receipt["arguments"] == args
                    assert receipt["result"] == completed and len(receipt["satellite"]) == 64
                finally:
                    await engine.close()


asyncio.run(validate_web_lookup())


async def validate_option_entities():
    from types import SimpleNamespace
    from homeassistant.core import Context
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers import config_validation as cv
    from homeassistant.util import slugify
    from entity_inventory import option_id

    entry = SimpleNamespace(entry_id="gateway", runtime_data=Mock(), options={
        "arbitration_dry_run_enabled": True, "arbitration_window_ms": 400,
        "queue_interval": 14, "dynamic_label_protected": "sensitive",
        "dynamic_broad_off": [], "voice_satellites": ["assist_satellite.one"],
        "arbitration_presence_mode": "presence_only", "brave_search_key": "preserve",
    })
    hass = Mock()
    hass.config_entries.async_update_entry.side_effect = lambda entry, options: setattr(entry, "options", options)
    entities = {}
    for domain in ("select", "number", "switch", "text"):
        platform = importlib.import_module(PREFIX + "." + domain)
        items = []
        await platform.async_setup_entry(hass, entry, items.extend)
        for entity in items:
            if not entity.unique_id.startswith("gateway_opt_"):
                continue
            spec = entity.spec
            assert spec.kind == domain and spec.key not in entities
            assert entity.unique_id == "gateway_opt_" + spec.key
            assert domain + ".local_first_ai_gateway_" + slugify(entity.name) == option_id(spec)
            entity.hass = hass
            entity.async_write_ha_state = Mock()
            entities[spec.key] = entity
    specs = importlib.import_module(PREFIX + ".entities").OPTION_SETTINGS
    assert len(entities) == len(specs) == len({(s.option_key, s.member) for s in specs})
    pins = entities["dynamic_pinned_entities"]
    await pins.async_set_value("+sensor.first,sensor.second")
    assert pins.native_value == "2 selected"
    await pins.async_set_value("-sensor.first")
    assert entry.options["dynamic_pinned_entities"] == ["sensor.second"]
    private = entities["dynamic_private_entities"]
    await private.async_set_value("+sensor.hidden")
    assert private.native_value == "1 selected" and "hidden" not in str(private.extra_state_attributes)
    revision = private.extra_state_attributes["list_revision"]
    ref = {"entity_id": "sensor.other", "registry_id": "secret", "quarantined": True}
    entry.options["dynamic_private_entities"] = [ref]
    await private._options_updated(hass, entry)
    assert private.native_value == "1 selected" and private.extra_state_attributes == {"list_revision": revision + 1}
    await private.async_set_value("+sensor.hidden")
    assert entry.options["dynamic_private_entities"] == [ref, "sensor.hidden"]
    await private.async_set_value("-sensor.other")
    await entities["arbitration_preferred_satellites"].async_set_value("+assist_satellite.one")
    await entities["voice_estimate_only"].async_set_value("+assist_satellite.one")
    await entities["voice_satellites"].async_set_value("-assist_satellite.one")
    assert all(entities[key].native_value == "0 selected" for key in ("voice_satellites", *services.SUBSETS))
    await entities["voice_satellites"].async_set_value("+assist_satellite.one")
    assist_before = flow.DynamicEntitiesConfig.from_options(entry.options)
    voice_before = integration._voice_options_snapshot(entry.options)
    assert entities["performance_report_days"].native_value == 90
    await entities["performance_report_days"].async_set_native_value(48)
    assert entry.options["performance_report_days"] == 48
    assert entities["performance_advice_enabled"].is_on
    await entities["performance_advice_enabled"].async_turn_off()
    assert entry.options["performance_advice_enabled"] is False
    assert flow.DynamicEntitiesConfig.from_options(entry.options) == assist_before
    assert integration._voice_options_snapshot(entry.options) == voice_before
    assert entities["queue_polling_interval"].native_value == 14
    assert entities["arbitration_window_ms"].native_value == 400
    assert entities["arbitration_mode"].current_option == "dry_run"
    await entities["arbitration_mode"].async_select_option("active")
    assert entry.options["arbitration_mode"] == "active" and not entry.options["arbitration_dry_run_enabled"]
    await entities["arbitration_presence_max_age_seconds"].async_set_native_value(30)
    assert entry.options["arbitration_presence_max_age_seconds"] == 30
    assert entities["arbitration_audio_enabled"].is_on is True
    assert entities["arbitration_audio_wait_ms"].native_value == 2000
    assert entities["arbitration_audio_tie_epsilon_db"].native_value == 3
    assert entities["arbitration_audio_snr_weight_percent"].native_value == 125
    assert entities["arbitration_audio_snr_cap_db"].native_value == 36
    assert entities["arbitration_audio_level_weight_percent"].native_value == 35
    assert entities["arbitration_audio_min_speech_ms"].native_value == 320
    assert entities["arbitration_audio_min_quiet_ms"].native_value == 1500
    assert entities["arbitration_audio_monitor_max_ms"].native_value == 1600
    assert entities["arbitration_audio_noise_floor_dbfs"].native_value == -60
    assert entities["arbitration_timing"].current_option == "mid_speech"
    assert entities["arbitration_endpoint_sibling_grace_ms"].native_value == 500
    assert entities["arbitration_endpoint_wait_ms"].native_value == 1200
    assert entities["arbitration_endpoint_prune_losers"].is_on is True
    await entities["arbitration_timing"].async_select_option("first_to_endpoint")
    await entities["arbitration_endpoint_sibling_grace_ms"].async_set_native_value(750)
    await entities["arbitration_endpoint_wait_ms"].async_set_native_value(1500)
    await entities["arbitration_endpoint_prune_losers"].async_turn_off()
    assert entry.options["arbitration_timing"] == "first_to_endpoint"
    assert entry.options["arbitration_endpoint_sibling_grace_ms"] == 750
    assert entry.options["arbitration_endpoint_wait_ms"] == 1500
    assert entry.options["arbitration_endpoint_prune_losers"] is False
    await entities["arbitration_audio_wait_ms"].async_set_native_value(600)
    await entities["arbitration_audio_tie_epsilon_db"].async_set_native_value(5)
    await entities["arbitration_audio_snr_weight_percent"].async_set_native_value(110)
    await entities["arbitration_audio_snr_cap_db"].async_set_native_value(30)
    await entities["arbitration_audio_noise_floor_dbfs"].async_set_native_value(-55)
    await entities["arbitration_audio_enabled"].async_turn_off()
    assert entry.options["arbitration_audio_wait_ms"] == 600
    assert entry.options["arbitration_audio_tie_epsilon_db"] == 5
    assert entry.options["arbitration_audio_snr_weight_percent"] == 110
    assert entry.options["arbitration_audio_snr_cap_db"] == 30
    assert entry.options["arbitration_audio_noise_floor_dbfs"] == -55
    assert entry.options["arbitration_audio_enabled"] is False
    assert integration._voice_options_snapshot(entry.options)[9:16] == (False, 600, 5, "first_to_endpoint", 750, 1500, False)
    await entities["dynamic_presence_entity"].async_set_value("sensor.room")
    assert integration._voice_options_snapshot(entry.options)[7] == "sensor.room"
    await entities["arbitration_presence_entity"].async_set_value("sensor.other")
    assert integration._voice_options_snapshot(entry.options)[7] == "sensor.other"
    await entities["arbitration_presence_entity"].async_set_value("")
    assert integration._voice_options_snapshot(entry.options)[7] == "sensor.room"
    assert not entities["dynamic_broad_off_light"].is_on
    await entities["dynamic_broad_off_light"].async_turn_on()
    await entities["dynamic_broad_off_remote"].async_turn_on()
    await entities["dynamic_broad_off_light"].async_turn_off()
    assert entry.options["dynamic_broad_off"] == ["remote"]
    assert entities["dynamic_label_protected"].native_value == "sensitive"
    await entities["dynamic_label_protected"].async_set_value("protected_zone")
    await entities["dynamic_reference_minutes"].async_set_native_value(23)
    assert entities["dynamic_tool_schema"].current_option == "standard"
    parallel_lights = entities["dynamic_parallel_light_actions"]
    assert parallel_lights.available is True and parallel_lights.is_on is False
    assert parallel_lights.extra_state_attributes["disabled_by_tool_schema"] is False
    await parallel_lights.async_turn_on()
    assert entry.options["dynamic_parallel_light_actions"] is True and parallel_lights.is_on is True
    await entities["dynamic_tool_schema"].async_select_option("simple")
    cfg = flow.DynamicEntitiesConfig.from_options(entry.options)
    assert cfg.tool_schema == "simple" and not cfg.v2 and not entry.options["dynamic_api_v2"]
    assert cfg.parallel_light_actions is True and parallel_lights.available is True and parallel_lights.is_on is True
    await entities["dynamic_tool_schema"].async_select_option("extended")
    cfg = flow.DynamicEntitiesConfig.from_options(entry.options)
    assert cfg.tool_schema == "extended" and cfg.v2 and entry.options["dynamic_api_v2"]
    assert entry.options["dynamic_parallel_light_actions"] is False
    assert cfg.parallel_light_actions is False
    assert parallel_lights.is_on is False and parallel_lights.available is False
    assert parallel_lights.extra_state_attributes["disabled_by_tool_schema"] is True
    try:
        await parallel_lights.async_turn_on()
    except HomeAssistantError:
        pass
    else:
        raise AssertionError("dynamic_parallel_light_actions must reject turn_on on extended tool schema")
    assert cfg.reference_minutes == 23 and cfg.protection_labels[1] == "protected_zone"
    assert cfg.broad_off == ("remote",)
    private.async_set_context(Context(user_id="viewer"))
    entities["dynamic_tool_schema"].async_set_context(Context(user_id="viewer"))
    hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(is_admin=False))
    for key, method, args in (
        ("dynamic_private_entities", "async_set_value", ("-sensor.hidden",)),
        ("dynamic_tool_schema", "async_select_option", ("standard",)),
        ("dynamic_label_protected", "async_set_value", ("Not A Slug!",)),
        ("dynamic_label_hidden", "async_set_value", ("",)),
        ("arbitration_presence_entity", "async_set_value", ("bad id",)),
        ("dynamic_reference_minutes", "async_set_native_value", (31,)),
        ("arbitration_presence_max_age_seconds", "async_set_native_value", (4,)),
        ("arbitration_audio_wait_ms", "async_set_native_value", (5500,)),
        ("arbitration_audio_tie_epsilon_db", "async_set_native_value", (25,)),
        ("arbitration_audio_snr_weight_percent", "async_set_native_value", (250,)),
        ("arbitration_audio_snr_cap_db", "async_set_native_value", (60,)),
        ("arbitration_audio_noise_floor_dbfs", "async_set_native_value", (-20,)),
        ("arbitration_timing", "async_select_option", ("bogus_mode",)),
        ("arbitration_endpoint_sibling_grace_ms", "async_set_native_value", (3500,)),
        ("arbitration_endpoint_wait_ms", "async_set_native_value", (5500,)),
    ):
        before = dict(entry.options)
        try:
            await getattr(entities[key], method)(*args)
        except HomeAssistantError:
            assert entry.options == before
        else:
            raise AssertionError(f"Unexpectedly accepted {key}")
    assert entry.options["brave_search_key"] == "preserve"

    fake = SimpleNamespace(config_entry=entry, async_show_menu=lambda **kw: kw,
                           async_show_form=lambda **kw: kw, async_create_entry=lambda **kw: kw)
    menu = await flow.GatewayOptionsFlow.async_step_init(fake)
    assert "polling" not in menu["menu_options"]
    for step, expected in (
        (flow.GatewayOptionsFlow.async_step_dynamic_entities, {"dynamic_pinned_entities", "dynamic_private_entities"}),
        (flow.GatewayOptionsFlow.async_step_voice_satellites, {"voice_satellites", "voice_estimate_only", "arbitration_preferred_satellites"}),
    ):
        form = await step(fake)
        schema = form["data_schema"]
        prob = adapter._load_probatio()
        if prob is not None:
            fields = prob.to_field_list(schema, custom_serializer=cv.custom_serializer)
        else:
            import voluptuous_serialize
            fields = voluptuous_serialize.convert(schema, custom_serializer=cv.custom_serializer)
        assert {field["name"] for field in fields} == expected
        assert expected <= set(services.LIST_KEYS) and expected <= entities.keys()
        updated = await step(fake, schema({}))
        assert entry.options.items() <= updated["data"].items()


asyncio.run(validate_option_entities())


async def validate_core_satellite_cancel():
    from types import SimpleNamespace
    from homeassistant.components.assist_satellite import AssistSatelliteEntity
    from homeassistant.components.assist_pipeline import PipelineEventType

    adapters = importlib.import_module(PREFIX + ".satellite_arbitration_adapters")
    events = []
    task = asyncio.create_task(asyncio.Event().wait())

    class Satellite:
        _pipeline_task = task
        _cancel_running_pipeline = AssistSatelliteEntity._cancel_running_pipeline
        on_pipeline_event = staticmethod(events.append)

    satellite = Satellite()
    hass = SimpleNamespace(data={})
    adapter = adapters.HaActiveSatelliteAdapter(hass)
    assert not adapter.capabilities.supported_active_arbitration
    hass.data["assist_satellite"] = SimpleNamespace(get_entity=lambda _: satellite)
    assert adapter.capabilities.supported_active_arbitration
    candidate = adapters.ArbitrationCandidate("run", "assist_satellite.other", 1.0, 1)
    await adapter.cancel_run(candidate, "default", winner_run_id="winner")
    assert task.cancelled() and satellite._pipeline_task is None
    assert len(events) == 1 and events[0].type is PipelineEventType.ERROR
    assert events[0].data["code"] == "duplicate_wake_up_detected"


asyncio.run(validate_core_satellite_cancel())


async def validate_export_conversation_debug():
    from types import SimpleNamespace
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.core import Context, ServiceCall
    from homeassistant.exceptions import HomeAssistantError

    conv_debug = importlib.import_module(PREFIX + ".conversation_debug")
    ha_conv_id = "01JSMOKECONV"
    gw_conv_id = conv_debug.gateway_conversation_hash("entry-smoke", ha_conv_id)
    req_id = "11111111-1111-1111-1111-111111111111"
    api = Mock(
        history=AsyncMock(return_value={
            "requests": [{"id": req_id, "conversationId": gw_conv_id, "hasContent": True, "submittedAt": "2026-12-19T12:00:00Z", "completedAt": "2026-12-19T12:00:02Z"}],
            "nextOffset": None,
        }),
        history_content=AsyncMock(return_value={"id": req_id, "hasContent": True, "promptText": "hi", "responseText": "hello"}),
        voice_runs=AsyncMock(return_value={"runs": [{"runKey": "run:ap-1", "gatewayRequestId": req_id}], "nextOffset": None, "summary": {}}),
    )
    runtime = SimpleNamespace(status=Mock(api=api, data={}), settings=Mock(data={}))
    entry = SimpleNamespace(entry_id="entry-smoke", state=ConfigEntryState.LOADED, options={}, runtime_data=runtime)
    hass = Mock()
    hass.data = {
        "assist_pipeline": SimpleNamespace(pipeline_debug={
            "p1": {"ap-1": SimpleNamespace(events=[SimpleNamespace(type="run-start", timestamp="2026-12-19T12:00:00Z", data={"conversation_id": ha_conv_id})])}
        })
    }
    hass.config_entries.async_entries.return_value = [entry]
    hass.auth.async_get_user = AsyncMock(return_value=Mock(is_admin=True))
    services.register_services(hass)
    handler, schema = next((c.args[2], c.kwargs["schema"]) for c in hass.services.async_register.call_args_list if c.args[1] == "export_conversation_debug")
    for payload, uid in (({"conversation_id": gw_conv_id, "confirm": False}, "admin"), ({"conversation_id": gw_conv_id, "confirm": True}, None)):
        try:
            await handler(ServiceCall(hass, services.DOMAIN, "export_conversation_debug", schema(payload), context=Context(user_id=uid)))
        except HomeAssistantError:
            pass
        else:
            raise AssertionError("Unauthorized or unconfirmed export_conversation_debug accepted")
    bundle = await handler(ServiceCall(hass, services.DOMAIN, "export_conversation_debug", schema({"conversation_id": ha_conv_id, "confirm": True}), context=Context(user_id="admin")))
    assert bundle["conversations"][0]["haConversationId"] == ha_conv_id
    assert bundle["conversations"][0]["homeAssistant"]["assistPipelineDebug"]["matchedRuns"][0]["pipelineRunId"] == "ap-1"


asyncio.run(validate_export_conversation_debug())


async def validate_learned_sentences_through_ha_adapter():
    """B & C smoke: real HA _DynamicTool.async_call + ChatLog + hassil + approval + local repeat."""
    from types import SimpleNamespace
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.core import Context
    from homeassistant.helpers import llm

    dynamic = importlib.import_module(PREFIX + ".dynamic_entities")
    index_mod = importlib.import_module(PREFIX + ".dynamic_entities.index")
    tools_mod = importlib.import_module(PREFIX + ".dynamic_entities.tools")
    actions_mod = importlib.import_module(PREFIX + ".dynamic_entities.actions")
    ls_mgr_mod = importlib.import_module(PREFIX + ".learned_sentences.manager")
    ls_intent_mod = importlib.import_module(PREFIX + ".learned_sentences.intent_handler")

    with TemporaryDirectory() as config_dir:
        hass = HomeAssistant(config_dir)
        hass.services.async_register("conversation", "reload", AsyncMock())
        lamp_rec = index_mod.EntityRecord(
            "light.desk_lamp", "light", "Desk Lamp", registry_id="reg-desk-smoke",
            capabilities=("turn_on", "turn_off", "toggle"),
        )
        lamp_state = {"state": "off"}
        calls = []

        async def _exec(entity_id, domain, action, params, *, user_id=None):
            calls.append((entity_id, action))
            lamp_state["state"] = "on" if action == "turn_on" else "off"
            return actions_mod.ActionInvocationOutcome(True, True, lamp_state["state"])

        reader = SimpleNamespace(
            is_exposed=lambda *_: True,
            can_read=lambda *_: True,
            can_control=lambda *_: True,
            get_state=lambda eid: tools_mod.LiveEntityState(eid, lamp_state["state"]),
            area_for_device=lambda *_: (None, None),
        )
        gateway = SimpleNamespace(state=ConfigEntryState.LOADED, data={"url": "http://gateway:11434"}, options={})
        options = {"model": "local-model:latest", "llm_hass_api": [dynamic.PUBLIC_API_ID]}
        ollama = SimpleNamespace(domain="ollama", data={"url": "http://gateway:11434/"},
                                 subentries={"agent": SimpleNamespace(data=options)})
        registry = Mock()
        registry.async_get.return_value = SimpleNamespace(config_entry_id="ollama", config_subentry_id="agent", device_id=None)
        hass.config_entries = Mock()
        hass.config_entries.async_entries.return_value = [gateway]
        hass.config_entries.async_get_entry.return_value = ollama

        cfg = dynamic.DynamicEntitiesConfig(enabled=True, gateway_local_url=gateway.data["url"])
        suite = dynamic.DynamicToolSuite(
            scope=dynamic.ScopeKind.PUBLIC, policy=dynamic.ScopePolicy(cfg),
            index=index_mod.EntityMetadataIndex(lambda: [lamp_rec]),
            state_reader=reader,
            action_controller=actions_mod.ActionController(SimpleNamespace(execute=_exec), actions_mod.ActionReplayGuard()),
            history_service=None, metrics=dynamic.MetricsRecorder(),
        )
        suite.index.rebuild_sync()
        mgr = ls_mgr_mod.LearnedSentencesManager(
            hass, "smoke-ls", options={"learned_sentences_min_observations": 2}, config_dir=config_dir
        )
        await mgr.async_load()
        suite.learned_sentences = mgr
        llm.async_register_api(hass, adapter.DynamicHomeControlAPI(
            hass, api_id=dynamic.PUBLIC_API_ID, name=dynamic.PUBLIC_API_NAME, suite=suite,
        ))
        llm_ctx = llm.LLMContext(
            platform="ollama", assistant="conversation", context=Context(user_id="u1"),
            language="en", device_id=None, agent_id="conversation.smoke",
        )
        with patch.object(adapter.er, "async_get", return_value=registry):
            for idx, phrase in enumerate(("Make the desk cozy", "Please make the desk cozy!"), start=1):
                lamp_state["state"] = "off"
                user_msg = adapter.ha_chat_log.UserContent(phrase)
                chat = SimpleNamespace(
                    conversation_id=f"smoke-conv-{idx}", turn_start=0, turn_active=True, content=[user_msg],
                )
                with patch.object(adapter.ha_chat_log, "current_chat_log", Mock(get=lambda c=chat: c)):
                    api_inst = await llm.async_get_api(hass, dynamic.PUBLIC_API_ID, llm_ctx)
                    res = await api_inst.async_call_tool(llm.ToolInput(
                        id=f"tc-{idx}", tool_name="control_entities",
                        tool_args={"entity_id": "light.desk_lamp", "action": "turn_on"},
                    ))
                    assert not res.error and res.data["ok"], res
                chat.turn_active = False
                assert mgr._commit_pending_turn((mgr.entry_id, f"smoke-conv-{idx}", user_msg.created.isoformat()))

        pending = mgr.snapshot(suite)["pending"]
        assert len(pending) == 1, pending
        approved = await mgr.async_approve(pending[0]["id"], suite=suite)
        rule_id = approved["approved_rule_id"]
        # Parse written managed YAML with real hassil
        yaml_path = ls_yaml.custom_sentence_path(config_dir, "en")
        compiled = Intents.from_dict(yaml.safe_load(yaml_path.read_text(encoding="utf-8")))
        hit = recognize_best("Make the desk cozy", compiled, language="en")
        assert hit and hit.intent.name == ls_yaml.INTENT_TYPE and hit.entities["rule_id"].value == rule_id

        # Execute 3rd turn locally via GatewayLearnedActionIntent (0 LLM calls!)
        calls.clear()
        lamp_state["state"] = "off"
        from homeassistant.helpers import intent as ha_intent
        intent_handler = ls_intent_mod.GatewayLearnedActionIntent(suite, mgr)
        intent_obj = ha_intent.Intent(
            hass, platform="conversation", intent_type=ls_yaml.INTENT_TYPE,
            slots={"rule_id": {"value": rule_id}}, text_input="Make the desk cozy",
            context=Context(user_id="u1"), language="en", assistant="conversation",
        )
        resp = await intent_handler.async_handle(intent_obj)
        assert resp.response_type == ha_intent.IntentResponseType.ACTION_DONE, resp
        assert calls == [("light.desk_lamp", "turn_on")] and lamp_state["state"] == "on"
        await mgr.async_shutdown()


asyncio.run(validate_learned_sentences_through_ha_adapter())
print("Home Assistant imports, schema, dashboard, light sentences, web lookup, option entities, satellite cancellation and learned sentences adapter passed.")
