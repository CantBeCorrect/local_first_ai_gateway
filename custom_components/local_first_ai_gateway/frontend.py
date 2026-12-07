"""Serve the bundled Lovelace card through Home Assistant, not the gateway."""
from pathlib import Path
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from .const import DOMAIN

URL = "/local_first_ai_gateway/frontend/history-card.js"
# Update this revision whenever the bundled module changes. No manual resource is needed.
MODULE_URL = URL + "?v=1.2.0"
PROVIDERS_URL = "/local_first_ai_gateway/frontend/providers-card.js"
PROVIDERS_MODULE_URL = PROVIDERS_URL + "?v=1.2.0"


async def async_register_frontend(hass):
    marker = DOMAIN + "_frontend_registered"
    if hass.data.get(marker):
        return
    path = Path(__file__).parent / "frontend" / "history-card.js"
    await hass.http.async_register_static_paths([StaticPathConfig(URL, str(path), False), StaticPathConfig(PROVIDERS_URL, str(path.with_name("providers-card.js")), False)])
    add_extra_js_url(hass, MODULE_URL)
    add_extra_js_url(hass, PROVIDERS_MODULE_URL)
    hass.data[marker] = True
    import logging
    logging.getLogger(__name__).info("Registered gateway frontend modules: %s, %s", MODULE_URL, PROVIDERS_MODULE_URL)
