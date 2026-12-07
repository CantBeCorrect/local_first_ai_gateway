"""Serve the bundled Lovelace card through Home Assistant, not the gateway."""
from pathlib import Path
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from .const import DOMAIN

URL = "/local_first_ai_gateway/frontend/history-card.js"
# Update this revision whenever the bundled module changes. No manual resource is needed.
MODULE_URL = URL + "?v=1.1.0-stage2"


async def async_register_frontend(hass):
    if "frontend" not in hass.config.components:
        return
    marker = DOMAIN + "_frontend_registered"
    if hass.data.get(marker):
        return
    path = Path(__file__).parent / "frontend" / "history-card.js"
    await hass.http.async_register_static_paths([StaticPathConfig(URL, str(path), False)])
    add_extra_js_url(hass, MODULE_URL)
    hass.data[marker] = True
