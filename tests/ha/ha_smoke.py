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
assert set(service_defs) == {"pipeline_snapshots", "run_health_check", "apply_pipeline_changes", "submit_deferred", "list_deferred", "get_deferred_result", "cancel_deferred", "delete_deferred", "list_history", "delete_history", "manage_waiting_request", "clear_waiting_queue", "get_history_content", "desktop_power", "list_provider_configuration", "set_cloud_target_enabled", "set_profile_model_order", "test_ai_task", "test_conversation", "revalidate_metadata", "load_model", "unload_model", "get_dynamic_entity_lists", "set_dynamic_entity_lists"}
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

    async def invoke(name, data):
        handler, schema = registered[name]
        return await handler(ServiceCall(hass, services.DOMAIN, name, schema(data), context=Context(user_id="admin")))

    check = await invoke("run_health_check", {})
    assert check["ready"] and check["ollama"] and check["cloud"] is False
    data = {"revision": 3, "changes": {"cloud_timeout_seconds": 90}, "confirm": True}
    await invoke("apply_pipeline_changes", data)
    assert document["settings"]["cloudTimeoutSeconds"] == 90
    hass.auth.async_get_user.return_value = Mock(is_admin=False)
    for service, payload in (("apply_pipeline_changes", data), ("run_health_check", {}), ("pipeline_snapshots", {"operation": "list"})):
        try:
            await invoke(service, payload)
        except HomeAssistantError:
            continue
        raise AssertionError("Viewer could invoke " + service)
    coordinator.mutate.assert_awaited_once()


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
        assert add_url.call_count == 6
        assert module.MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.PROVIDERS_MODULE_URL.endswith("?v=" + manifest["version"])
        add_url.assert_any_call(hass, module.MODULE_URL)
        add_url.assert_any_call(hass, module.PROVIDERS_MODULE_URL)
        add_url.assert_any_call(hass, module.MODELS_MODULE_URL)
        add_url.assert_any_call(hass, module.DYNAMIC_ENTITIES_MODULE_URL)
        add_url.assert_any_call(hass, module.OVERVIEW_MODULE_URL)
        add_url.assert_any_call(hass, module.PIPELINE_MODULE_URL)
        assert module.MODELS_MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.DYNAMIC_ENTITIES_MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.OVERVIEW_MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.PIPELINE_MODULE_URL.endswith("?v=" + manifest["version"])
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/history-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/dynamic-entities-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/overview-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/pipeline-card.js").is_file()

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
                suite.policy = dynamic.ScopePolicy(replace(config, v2=True))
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
                    for tool in api_v2.tools:
                        _format_tool(tool, api_v2.custom_serializer)
                    arguments = _parse_tool_args({"actions": json.dumps([
                        {"target": {"entity_id": rec.entity_id}, "action": "turn_off"}])})
                    control = next(tool for tool in api_v2.tools if tool.name == "control")
                    condition = {"entity_id": "sensor.room", "above": 25, "unit": "°C"}
                    parsed = _parse_tool_args({"entity_id": rec.entity_id, "action":"turn_off",
                                               "condition":json.dumps(condition), "for_seconds":30})
                    assert control.parameters(parsed)["condition"] == condition
                    from homeassistant.helpers import config_validation as cv
                    flow = importlib.import_module(PREFIX + ".config_flow")
                    fake_flow = SimpleNamespace(config_entry=SimpleNamespace(options={}),
                                                async_show_form=lambda **kw: kw, async_create_entry=lambda **kw: kw)
                    step = flow.GatewayOptionsFlow.async_step_dynamic_entities
                    form = await step(fake_flow)
                    prob = adapter._load_probatio()
                    if prob is not None:
                        fields = prob.to_field_list(form["data_schema"], custom_serializer=cv.custom_serializer)
                    else:
                        import voluptuous_serialize
                        fields = voluptuous_serialize.convert(form["data_schema"], custom_serializer=cv.custom_serializer)
                    assert any(f["name"] == "dynamic_label_protected" for f in fields)
                    values = form["data_schema"]({"dynamic_api_v2":True,"dynamic_label_protected":"sensitive"})
                    updated = await step(fake_flow, values)
                    assert updated["data"]["dynamic_label_protected"] == "sensitive"
                    assert updated["data"]["dynamic_api_v2"]
                    invalid_form = await step(fake_flow, {**values, "dynamic_label_protected": "Not A Slug!"})
                    assert invalid_form["errors"]["dynamic_label_protected"] == "invalid_value"
                    pending = await api_v2.async_call_tool(llm.ToolInput(tool_name="control", tool_args=arguments))
                    assert pending.data["status"] == "pending_confirmation", pending
                    execute.assert_not_awaited()
                    chat.turn_start = 1
                    chat.content.append(adapter.ha_chat_log.UserContent("Yes"))
                    result = await api_v2.async_call_tool(llm.ToolInput(tool_name="control", tool_args=arguments))
                    assert result.data["status"] == "accepted_unverified", result
                    execute.assert_awaited_once()
                    assert await engine.journal.storage.async_load()
                finally:
                    await engine.close()


asyncio.run(validate_web_lookup())

print("Home Assistant class imports, script schema, dashboard coverage, light sentences and web lookup passed.")
