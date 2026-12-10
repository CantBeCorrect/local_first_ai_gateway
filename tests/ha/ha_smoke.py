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
        assert add_url.call_count == 4
        assert module.MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.PROVIDERS_MODULE_URL.endswith("?v=" + manifest["version"])
        add_url.assert_any_call(hass, module.MODULE_URL)
        add_url.assert_any_call(hass, module.PROVIDERS_MODULE_URL)
        add_url.assert_any_call(hass, module.MODELS_MODULE_URL)
        add_url.assert_any_call(hass, module.DYNAMIC_ENTITIES_MODULE_URL)
        assert module.MODELS_MODULE_URL.endswith("?v=" + manifest["version"])
        assert module.DYNAMIC_ENTITIES_MODULE_URL.endswith("?v=" + manifest["version"])
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/history-card.js").is_file()
        assert (ROOT / "custom_components/local_first_ai_gateway/frontend/dynamic-entities-card.js").is_file()

asyncio.run(validate_frontend_registration())
print("Home Assistant class imports, script schema and dashboard coverage passed.")
