"""Serve the bundled Lovelace cards through Home Assistant, not the gateway."""
import json
from pathlib import Path
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from .const import DOMAIN

PERFORMANCE_URL = "/local_first_ai_gateway/frontend/performance-card.js"
URL = "/local_first_ai_gateway/frontend/history-card.js"
PROVIDERS_URL = "/local_first_ai_gateway/frontend/providers-card.js"
MODELS_URL = "/local_first_ai_gateway/frontend/models-card.js"
DYNAMIC_ENTITIES_URL = "/local_first_ai_gateway/frontend/dynamic-entities-card.js"
OVERVIEW_URL = "/local_first_ai_gateway/frontend/overview-card.js"
PIPELINE_URL = "/local_first_ai_gateway/frontend/pipeline-card.js"
LEARNED_SENTENCES_URL = "/local_first_ai_gateway/frontend/learned-sentences-card.js"
STATISTICS_URL = "/local_first_ai_gateway/frontend/statistics-card.js"

_VERSION: str | None = None
MODULE_URL = URL
PROVIDERS_MODULE_URL = PROVIDERS_URL
MODELS_MODULE_URL = MODELS_URL
DYNAMIC_ENTITIES_MODULE_URL = DYNAMIC_ENTITIES_URL
OVERVIEW_MODULE_URL = OVERVIEW_URL
PIPELINE_MODULE_URL = PIPELINE_URL
LEARNED_SENTENCES_MODULE_URL = LEARNED_SENTENCES_URL
STATISTICS_MODULE_URL = STATISTICS_URL


def _read_manifest_version() -> str:
    return json.loads(Path(__file__).with_name("manifest.json").read_text(encoding="utf-8"))["version"]


def _set_version(version: str) -> str:
    global _VERSION, MODULE_URL, PROVIDERS_MODULE_URL, MODELS_MODULE_URL, DYNAMIC_ENTITIES_MODULE_URL, OVERVIEW_MODULE_URL, PIPELINE_MODULE_URL, LEARNED_SENTENCES_MODULE_URL, STATISTICS_MODULE_URL
    _VERSION = version
    MODULE_URL = URL + "?v=" + version
    PROVIDERS_MODULE_URL = PROVIDERS_URL + "?v=" + version
    MODELS_MODULE_URL = MODELS_URL + "?v=" + version
    DYNAMIC_ENTITIES_MODULE_URL = DYNAMIC_ENTITIES_URL + "?v=" + version
    OVERVIEW_MODULE_URL = OVERVIEW_URL + "?v=" + version
    PIPELINE_MODULE_URL = PIPELINE_URL + "?v=" + version
    LEARNED_SENTENCES_MODULE_URL = LEARNED_SENTENCES_URL + "?v=" + version
    STATISTICS_MODULE_URL = STATISTICS_URL + "?v=" + version
    return version


def get_version() -> str:
    if _VERSION is None:
        return _set_version(_read_manifest_version())
    return _VERSION


async def async_register_frontend(hass):
    if _VERSION is None:
        if isinstance(hass, HomeAssistant):
            version = await hass.async_add_executor_job(_read_manifest_version)
        else:
            version = _read_manifest_version()
        _set_version(version)
    marker = DOMAIN + "_frontend_registered"
    if hass.data.get(marker):
        return
    path = Path(__file__).parent / "frontend" / "history-card.js"
    await hass.http.async_register_static_paths([
        StaticPathConfig(PERFORMANCE_URL, str(path.with_name("performance-card.js")), False),
        StaticPathConfig(URL, str(path), False),
        StaticPathConfig(PROVIDERS_URL, str(path.with_name("providers-card.js")), False),
        StaticPathConfig(MODELS_URL, str(path.with_name("models-card.js")), False),
        StaticPathConfig(DYNAMIC_ENTITIES_URL, str(path.with_name("dynamic-entities-card.js")), False),
        StaticPathConfig(OVERVIEW_URL, str(path.with_name("overview-card.js")), False),
        StaticPathConfig(PIPELINE_URL, str(path.with_name("pipeline-card.js")), False),
        StaticPathConfig(LEARNED_SENTENCES_URL, str(path.with_name("learned-sentences-card.js")), False),
        StaticPathConfig(STATISTICS_URL, str(path.with_name("statistics-card.js")), False),
    ])
    add_extra_js_url(hass, PERFORMANCE_URL + "?v=" + get_version())
    add_extra_js_url(hass, MODULE_URL)
    add_extra_js_url(hass, PROVIDERS_MODULE_URL)
    add_extra_js_url(hass, MODELS_MODULE_URL)
    add_extra_js_url(hass, DYNAMIC_ENTITIES_MODULE_URL)
    add_extra_js_url(hass, OVERVIEW_MODULE_URL)
    add_extra_js_url(hass, PIPELINE_MODULE_URL)
    add_extra_js_url(hass, LEARNED_SENTENCES_MODULE_URL)
    add_extra_js_url(hass, STATISTICS_MODULE_URL)
    hass.data[marker] = True
    import logging
    logging.getLogger(__name__).info(
        "Registered gateway frontend modules: %s, %s, %s, %s, %s, %s, %s",
        MODULE_URL, PROVIDERS_MODULE_URL, MODELS_MODULE_URL, DYNAMIC_ENTITIES_MODULE_URL, OVERVIEW_MODULE_URL, PIPELINE_MODULE_URL, STATISTICS_MODULE_URL,
    )
