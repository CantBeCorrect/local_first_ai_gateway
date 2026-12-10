"""Serve the bundled Lovelace card through Home Assistant, not the gateway."""
import json
from pathlib import Path
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from .const import DOMAIN

URL = "/local_first_ai_gateway/frontend/history-card.js"
# Derive the cache-busting version from the integration release manifest.
_VERSION = json.loads(Path(__file__).with_name("manifest.json").read_text(encoding="utf-8"))["version"]
MODULE_URL = URL + "?v=" + _VERSION
PROVIDERS_URL = "/local_first_ai_gateway/frontend/providers-card.js"
PROVIDERS_MODULE_URL = PROVIDERS_URL + "?v=" + _VERSION
MODELS_URL = "/local_first_ai_gateway/frontend/models-card.js"
MODELS_MODULE_URL = MODELS_URL + "?v=" + _VERSION
DYNAMIC_ENTITIES_URL = "/local_first_ai_gateway/frontend/dynamic-entities-card.js"
DYNAMIC_ENTITIES_MODULE_URL = DYNAMIC_ENTITIES_URL + "?v=" + _VERSION


async def async_register_frontend(hass):
    marker = DOMAIN + "_frontend_registered"
    if hass.data.get(marker):
        return
    path = Path(__file__).parent / "frontend" / "history-card.js"
    await hass.http.async_register_static_paths([
        StaticPathConfig(URL, str(path), False),
        StaticPathConfig(PROVIDERS_URL, str(path.with_name("providers-card.js")), False),
        StaticPathConfig(MODELS_URL, str(path.with_name("models-card.js")), False),
        StaticPathConfig(DYNAMIC_ENTITIES_URL, str(path.with_name("dynamic-entities-card.js")), False),
    ])
    add_extra_js_url(hass, MODULE_URL)
    add_extra_js_url(hass, PROVIDERS_MODULE_URL)
    add_extra_js_url(hass, MODELS_MODULE_URL)
    add_extra_js_url(hass, DYNAMIC_ENTITIES_MODULE_URL)
    hass.data[marker] = True
    import logging
    logging.getLogger(__name__).info("Registered gateway frontend modules: %s, %s, %s, %s", MODULE_URL, PROVIDERS_MODULE_URL, MODELS_MODULE_URL, DYNAMIC_ENTITIES_MODULE_URL)
