"""Import actual HA integration classes in official Home Assistant container."""
import importlib
import json
import re
from pathlib import Path
import sys
import yaml
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
PREFIX = "custom_components.local_first_ai_gateway"
integration = importlib.import_module(PREFIX)
flow = importlib.import_module(PREFIX + ".config_flow")
services = importlib.import_module(PREFIX + ".services")
assert callable(importlib.import_module(PREFIX + ".model_library").register_model_library)
assert callable(services.register_services)
assert set(yaml.safe_load((ROOT / "custom_components/local_first_ai_gateway/services.yaml").read_text())) == {"submit_deferred", "list_deferred", "get_deferred_result", "cancel_deferred", "delete_deferred", "list_history", "delete_history", "manage_waiting_request", "clear_waiting_queue", "get_history_content", "desktop_power", "list_provider_configuration", "set_cloud_target_enabled", "set_profile_model_order", "test_ai_task", "test_conversation", "revalidate_metadata", "load_model", "unload_model", "get_dynamic_entity_lists", "set_dynamic_entity_lists"}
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
from unittest.mock import AsyncMock, Mock, patch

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

print("Home Assistant class imports, script schema, dashboard coverage and light sentences passed.")
