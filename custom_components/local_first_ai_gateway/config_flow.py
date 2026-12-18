"""Connection and administrative options forms. Secrets are never defaults."""
import re
import math
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from .api import GatewayApi, GatewayError, normalize_url
from .const import (DOMAIN, CONF_URL, CONF_TOKEN, CONF_BRAVE_SEARCH_KEY, CONF_QUEUE_INTERVAL, CONF_SETTINGS_INTERVAL,
                    CONF_STATUS_INTERVAL, DEFAULT_QUEUE_INTERVAL, DEFAULT_SETTINGS_INTERVAL, DEFAULT_STATUS_INTERVAL, PROFILE_NAMES,
                    CONF_ARBITRATION_DRY_RUN, CONF_ARBITRATION_MODE, CONF_ARBITRATION_WINDOW_MS,
                    CONF_ARBITRATION_PREFERRED_SATELLITES, CONF_ARBITRATION_PRESENCE_MODE,
                    CONF_ARBITRATION_PRESENCE_ENTITY, CONF_ARBITRATION_PRESENCE_MAX_AGE,
                    DEFAULT_ARBITRATION_MODE, DEFAULT_ARBITRATION_WINDOW_MS,
                    DEFAULT_ARBITRATION_PRESENCE_MODE, DEFAULT_ARBITRATION_PRESENCE_MAX_AGE,
                    CONF_DYNAMIC_ENTITY_API_ENABLED, CONF_DYNAMIC_CONTEXT_MODE, CONF_DYNAMIC_PINNED_ENTITIES,
                    CONF_DYNAMIC_SEARCH_LIMIT, CONF_DYNAMIC_INITIAL_CONTEXT_BYTES, CONF_DYNAMIC_RESULT_BYTES,
                    CONF_DYNAMIC_ACTION_TARGET_LIMIT, CONF_DYNAMIC_AREA_HINTS, CONF_DYNAMIC_HISTORY_ENABLED,
                    CONF_DYNAMIC_HISTORY_MAX_HOURS, CONF_DYNAMIC_PRIVATE_ENTITIES, CONF_DYNAMIC_PRESENCE_ENTITY,
                    CONF_DYNAMIC_PRESENCE_MAX_AGE, CONF_DYNAMIC_CONVERSATION_IDLE_RESET_SECONDS)
from .dynamic_entities.scope import BROAD_OFF_DOMAINS, ENTITY_ID_RE, PROTECTION_LABELS, DynamicEntitiesConfig
from .settings_ops import provider_by_id, model_by_id, remove_provider, remove_model, set_model_order

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
MULTILINE = TextSelector(TextSelectorConfig(multiline=True))
ENTITY_MULTI = EntitySelector(EntitySelectorConfig(multiple=True))
ENTITY_SINGLE = EntitySelector(EntitySelectorConfig(multiple=False))
SATELLITE_MULTI = EntitySelector(EntitySelectorConfig(domain="assist_satellite", multiple=True))
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def _parse_entity_selection(raw):
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [x.strip() for x in raw.split(",") if x.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        return []
    return list(dict.fromkeys(items))


def connection_schema(url="http://127.0.0.1:11434"):
    return vol.Schema({vol.Required(CONF_URL, default=url): str, vol.Required(CONF_TOKEN): PASSWORD})


async def validate_connection(hass, values):
    url = normalize_url(values[CONF_URL])
    token = values[CONF_TOKEN].strip()
    if len(token) < 32 or any(c.isspace() for c in token):
        raise GatewayError("invalid_auth")
    api = GatewayApi(async_get_clientsession(hass), url, token)
    await api.settings()
    await api.queue()
    return {CONF_URL: url, CONF_TOKEN: token}


class GatewayConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return GatewayOptionsFlow()

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                data = await validate_connection(self.hass, user_input)
                await self.async_set_unique_id(data[CONF_URL])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title="Local First AI Gateway", data=data)
            except GatewayError as exc:
                errors["base"] = exc.code
        return self.async_show_form(step_id="user", data_schema=connection_schema((user_input or {}).get(CONF_URL, "http://127.0.0.1:11434")), errors=errors)

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        entry = self._get_reauth_entry()
        errors = {}
        if user_input is not None:
            try:
                data = await validate_connection(self.hass, {CONF_URL: entry.data[CONF_URL], **user_input})
                return self.async_update_reload_and_abort(entry, data_updates=data)
            except GatewayError as exc:
                errors["base"] = exc.code
        return self.async_show_form(step_id="reauth_confirm", data_schema=vol.Schema({vol.Required(CONF_TOKEN): PASSWORD}), errors=errors)

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            try:
                data = await validate_connection(self.hass, user_input)
                if any(e.entry_id != entry.entry_id and e.unique_id == data[CONF_URL] for e in self.hass.config_entries.async_entries(DOMAIN)):
                    raise GatewayError("already_configured")
                return self.async_update_reload_and_abort(entry, data_updates=data, unique_id=data[CONF_URL])
            except GatewayError as exc:
                errors["base"] = exc.code
        return self.async_show_form(step_id="reconfigure", data_schema=connection_schema(entry.data[CONF_URL]), errors=errors)


class GatewayOptionsFlow(config_entries.OptionsFlow):
    """Use fresh revision per edit; provider API keys are kept on the gateway, not in config entry options."""
    def __init__(self):
        self.doc = None
        self.provider_id = None
        self.model_id = None
        self.operation = None
        self.profile = None
        self.fx_rate = 1.0

    @property
    def coordinator(self):
        return self.config_entry.runtime_data.settings

    @property
    def settings(self):
        return self.doc["settings"]

    async def load(self):
        self.doc = await self.coordinator.document()
        self.fx_rate = 1.0
        if self.settings.get("currency", "USD") == "EUR":
            status = await self.config_entry.runtime_data.status.api.status()
            rate = status.get("exchangeRate", {}).get("usdToDisplay")
            self.fx_rate = float(rate) if type(rate) in (int, float) and math.isfinite(rate) and 0.01 <= rate <= 10 else None

    async def save(self, change):
        await self.coordinator.mutate(change, self.doc["revision"])
        return self.async_create_entry(title="", data=dict(self.config_entry.options))

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=["polling", "voice_satellites", "dynamic_entities", "web_lookup", "add_provider", "edit_provider", "delete_provider", "add_model", "edit_model", "delete_model", "profile_order"])

    async def async_step_web_lookup(self, user_input=None):
        options = dict(self.config_entry.options)
        errors = {}
        if user_input is not None:
            action = user_input["key_action"]
            key = (user_input.get(CONF_BRAVE_SEARCH_KEY) or "").strip()
            if (action == "replace") != bool(key) or (key and not re.fullmatch(r"[!-~]{1,256}", key)):
                errors[CONF_BRAVE_SEARCH_KEY] = "invalid_key"
            else:
                if action == "replace":
                    options[CONF_BRAVE_SEARCH_KEY] = key
                elif action == "clear":
                    options.pop(CONF_BRAVE_SEARCH_KEY, None)
                return self.async_create_entry(title="", data=options)
        default_action = "keep" if options.get(CONF_BRAVE_SEARCH_KEY) else "replace"
        return self.async_show_form(
            step_id="web_lookup",
            data_schema=vol.Schema({
                vol.Required("key_action", default=default_action): vol.In(["keep", "replace", "clear"]),
                vol.Optional(CONF_BRAVE_SEARCH_KEY): PASSWORD,
            }),
            description_placeholders={"key_status": "configured" if options.get(CONF_BRAVE_SEARCH_KEY) else "not configured"},
            errors=errors,
        )

    async def async_step_dynamic_entities(self, user_input=None):
        errors = {}
        current = DynamicEntitiesConfig.from_options(self.config_entry.options)
        labels = dict(zip(PROTECTION_LABELS, current.protection_labels, strict=True))
        if user_input is not None:
            pinned = _parse_entity_selection(user_input.get(CONF_DYNAMIC_PINNED_ENTITIES))
            priv_raw = _parse_entity_selection(user_input.get(CONF_DYNAMIC_PRIVATE_ENTITIES))
            pres_ent = str(user_input.get(CONF_DYNAMIC_PRESENCE_ENTITY) or "").strip()
            label_values = {}
            valid_labels = True
            for key, label in labels.items():
                raw_label = str(user_input.get("dynamic_label_" + key, label) or "").strip()
                try:
                    slug_label = cv.slug(raw_label) if raw_label else ""
                except vol.Invalid:
                    slug_label = ""
                if not slug_label:
                    valid_labels = False
                    errors["dynamic_label_" + key] = "invalid_value"
                else:
                    label_values["dynamic_label_" + key] = slug_label
            valid_pins = len(pinned) <= 20 and all(ENTITY_ID_RE.match(x) for x in pinned)
            valid_priv = all(ENTITY_ID_RE.match(x) for x in priv_raw)
            valid_pres = (not pres_ent) or bool(ENTITY_ID_RE.match(pres_ent))
            if valid_pins and valid_priv and valid_pres and valid_labels:
                updated = {
                    **self.config_entry.options,
                    **label_values,
                    "dynamic_api_v2": bool(user_input.get("dynamic_api_v2", current.v2)),
                    "dynamic_reference_minutes": int(user_input.get("dynamic_reference_minutes", current.reference_minutes)),
                    "dynamic_broad_off": list(user_input.get("dynamic_broad_off", current.broad_off)),
                    CONF_DYNAMIC_ENTITY_API_ENABLED: bool(user_input[CONF_DYNAMIC_ENTITY_API_ENABLED]),
                    CONF_DYNAMIC_CONTEXT_MODE: user_input[CONF_DYNAMIC_CONTEXT_MODE],
                    CONF_DYNAMIC_CONVERSATION_IDLE_RESET_SECONDS: int(user_input[CONF_DYNAMIC_CONVERSATION_IDLE_RESET_SECONDS]),
                    CONF_DYNAMIC_PINNED_ENTITIES: pinned,
                    CONF_DYNAMIC_SEARCH_LIMIT: int(user_input[CONF_DYNAMIC_SEARCH_LIMIT]),
                    CONF_DYNAMIC_INITIAL_CONTEXT_BYTES: int(user_input[CONF_DYNAMIC_INITIAL_CONTEXT_BYTES]),
                    CONF_DYNAMIC_RESULT_BYTES: int(user_input[CONF_DYNAMIC_RESULT_BYTES]),
                    CONF_DYNAMIC_ACTION_TARGET_LIMIT: int(user_input[CONF_DYNAMIC_ACTION_TARGET_LIMIT]),
                    CONF_DYNAMIC_AREA_HINTS: bool(user_input[CONF_DYNAMIC_AREA_HINTS]),
                    CONF_DYNAMIC_PRESENCE_ENTITY: pres_ent,
                    CONF_DYNAMIC_PRESENCE_MAX_AGE: int(user_input[CONF_DYNAMIC_PRESENCE_MAX_AGE]),
                    CONF_DYNAMIC_HISTORY_ENABLED: bool(user_input[CONF_DYNAMIC_HISTORY_ENABLED]),
                    CONF_DYNAMIC_HISTORY_MAX_HOURS: int(user_input[CONF_DYNAMIC_HISTORY_MAX_HOURS]),
                    CONF_DYNAMIC_PRIVATE_ENTITIES: priv_raw,
                }
                return self.async_create_entry(title="", data=updated)
            if not (valid_pins and valid_priv and valid_pres):
                errors["base"] = "invalid_value"
        priv_default = [ref.entity_id for ref in current.private_entities]
        pins_default = list(current.pinned_entities)
        pres_key = (
            vol.Optional(CONF_DYNAMIC_PRESENCE_ENTITY, description={"suggested_value": current.presence_entity})
            if current.presence_entity
            else vol.Optional(CONF_DYNAMIC_PRESENCE_ENTITY)
        )
        schema = vol.Schema({
            vol.Required(CONF_DYNAMIC_ENTITY_API_ENABLED, default=current.enabled): bool,
            **{vol.Required("dynamic_label_" + key, default=label): str for key, label in labels.items()},
            vol.Required("dynamic_api_v2", default=current.v2): bool,
            vol.Required("dynamic_reference_minutes", default=current.reference_minutes): vol.All(vol.Coerce(int), vol.Range(min=15, max=30)),
            vol.Optional("dynamic_broad_off", default=list(current.broad_off)): cv.multi_select(
                {d: d for d in BROAD_OFF_DOMAINS}
            ),
            vol.Required(CONF_DYNAMIC_CONTEXT_MODE, default=current.context_mode): vol.In(["hybrid", "lookup_only"]),
            vol.Required(CONF_DYNAMIC_CONVERSATION_IDLE_RESET_SECONDS, default=current.conversation_idle_reset_seconds): vol.All(vol.Coerce(int), vol.Range(min=0, max=300)),
            vol.Optional(CONF_DYNAMIC_PINNED_ENTITIES, default=pins_default): ENTITY_MULTI,
            vol.Required(CONF_DYNAMIC_SEARCH_LIMIT, default=current.search_limit): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
            vol.Required(CONF_DYNAMIC_INITIAL_CONTEXT_BYTES, default=current.initial_context_bytes): vol.All(vol.Coerce(int), vol.Range(min=256, max=8192)),
            vol.Required(CONF_DYNAMIC_RESULT_BYTES, default=current.result_bytes): vol.All(vol.Coerce(int), vol.Range(min=1024, max=32768)),
            vol.Required(CONF_DYNAMIC_ACTION_TARGET_LIMIT, default=current.action_target_limit): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
            vol.Required(CONF_DYNAMIC_AREA_HINTS, default=current.area_hints): bool,
            pres_key: ENTITY_SINGLE,
            vol.Required(CONF_DYNAMIC_PRESENCE_MAX_AGE, default=current.presence_max_age_seconds): vol.All(vol.Coerce(int), vol.Range(min=5, max=600)),
            vol.Required(CONF_DYNAMIC_HISTORY_ENABLED, default=current.history_enabled_public): bool,
            vol.Required(CONF_DYNAMIC_HISTORY_MAX_HOURS, default=current.history_max_hours): vol.All(vol.Coerce(int), vol.Range(min=1, max=8784)),
            vol.Optional(CONF_DYNAMIC_PRIVATE_ENTITIES, default=priv_default): ENTITY_MULTI,
        })
        return self.async_show_form(step_id="dynamic_entities", data_schema=schema, errors=errors)

    async def async_step_voice_satellites(self, user_input=None):
        errors = {}
        if user_input is not None:
            ids = _parse_entity_selection(user_input.get("voice_satellites"))
            fallback = _parse_entity_selection(user_input.get("voice_estimate_only"))
            preferred = _parse_entity_selection(user_input.get(CONF_ARBITRATION_PREFERRED_SATELLITES))
            arb_mode = str(user_input.get(CONF_ARBITRATION_MODE, DEFAULT_ARBITRATION_MODE))
            arb_window = int(user_input.get(CONF_ARBITRATION_WINDOW_MS, DEFAULT_ARBITRATION_WINDOW_MS))
            pres_mode = str(user_input.get(CONF_ARBITRATION_PRESENCE_MODE, DEFAULT_ARBITRATION_PRESENCE_MODE))
            pres_ent = str(user_input.get(CONF_ARBITRATION_PRESENCE_ENTITY) or "").strip()
            pres_age = int(user_input.get(CONF_ARBITRATION_PRESENCE_MAX_AGE, DEFAULT_ARBITRATION_PRESENCE_MAX_AGE))
            valid_pres = (not pres_ent) or bool(ENTITY_ID_RE.match(pres_ent))
            if (
                len(set(ids)) <= 64
                and all(re.fullmatch(r"assist_satellite\.[a-z0-9_]+", s) for s in ids)
                and set(fallback) <= set(ids)
                and set(preferred) <= set(ids)
                and arb_mode in ("off", "dry_run", "active")
                and 0 <= arb_window <= 500
                and pres_mode in ("off", "occupancy_then_presence", "presence_only")
                and valid_pres
                and 5 <= pres_age <= 600
            ):
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        "voice_satellites": ids,
                        "voice_estimate_only": fallback,
                        "voice_extended_events": bool(user_input.get("voice_extended_events", False)),
                        CONF_ARBITRATION_MODE: arb_mode,
                        CONF_ARBITRATION_DRY_RUN: arb_mode == "dry_run",
                        CONF_ARBITRATION_WINDOW_MS: arb_window,
                        CONF_ARBITRATION_PREFERRED_SATELLITES: preferred,
                        CONF_ARBITRATION_PRESENCE_MODE: pres_mode,
                        CONF_ARBITRATION_PRESENCE_ENTITY: pres_ent,
                        CONF_ARBITRATION_PRESENCE_MAX_AGE: pres_age,
                    },
                )
            errors["base"] = "invalid_value"
        sat_default = _parse_entity_selection(self.config_entry.options.get("voice_satellites"))
        est_default = _parse_entity_selection(self.config_entry.options.get("voice_estimate_only"))
        pref_default = _parse_entity_selection(self.config_entry.options.get(CONF_ARBITRATION_PREFERRED_SATELLITES))
        raw_mode = self.config_entry.options.get(CONF_ARBITRATION_MODE)
        if raw_mode not in ("off", "dry_run", "active"):
            raw_mode = "dry_run" if self.config_entry.options.get(CONF_ARBITRATION_DRY_RUN) else DEFAULT_ARBITRATION_MODE
        pres_ent_cur = str(self.config_entry.options.get(CONF_ARBITRATION_PRESENCE_ENTITY) or "").strip()
        pres_key = (
            vol.Optional(CONF_ARBITRATION_PRESENCE_ENTITY, description={"suggested_value": pres_ent_cur})
            if pres_ent_cur
            else vol.Optional(CONF_ARBITRATION_PRESENCE_ENTITY)
        )
        return self.async_show_form(
            step_id="voice_satellites",
            data_schema=vol.Schema({
                vol.Optional("voice_satellites", default=sat_default): SATELLITE_MULTI,
                vol.Optional("voice_estimate_only", default=est_default): SATELLITE_MULTI,
                vol.Optional("voice_extended_events", default=bool(self.config_entry.options.get("voice_extended_events", False))): bool,
                vol.Required(CONF_ARBITRATION_MODE, default=raw_mode): vol.In(["off", "dry_run", "active"]),
                vol.Required(CONF_ARBITRATION_WINDOW_MS, default=int(self.config_entry.options.get(CONF_ARBITRATION_WINDOW_MS, DEFAULT_ARBITRATION_WINDOW_MS))): vol.All(vol.Coerce(int), vol.Range(min=0, max=500)),
                vol.Optional(CONF_ARBITRATION_PREFERRED_SATELLITES, default=pref_default): SATELLITE_MULTI,
                vol.Required(CONF_ARBITRATION_PRESENCE_MODE, default=str(self.config_entry.options.get(CONF_ARBITRATION_PRESENCE_MODE, DEFAULT_ARBITRATION_PRESENCE_MODE))): vol.In(["off", "occupancy_then_presence", "presence_only"]),
                pres_key: ENTITY_SINGLE,
                vol.Required(CONF_ARBITRATION_PRESENCE_MAX_AGE, default=int(self.config_entry.options.get(CONF_ARBITRATION_PRESENCE_MAX_AGE, DEFAULT_ARBITRATION_PRESENCE_MAX_AGE))): vol.All(vol.Coerce(int), vol.Range(min=5, max=600)),
            }),
            errors=errors,
        )

    async def async_step_polling(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data={**self.config_entry.options, **user_input})
        schema = {vol.Required(k, default=self.config_entry.options.get(k, default)): vol.All(vol.Coerce(int), vol.Range(min=minimum, max=300))
                  for k, default, minimum in [(CONF_QUEUE_INTERVAL, DEFAULT_QUEUE_INTERVAL, 2), (CONF_SETTINGS_INTERVAL, DEFAULT_SETTINGS_INTERVAL, 5), (CONF_STATUS_INTERVAL, DEFAULT_STATUS_INTERVAL, 5)]}
        return self.async_show_form(step_id="polling", data_schema=vol.Schema(schema))

    async def choose_provider(self, operation):
        self.operation = operation
        try:
            await self.load()
        except GatewayError as exc:
            return self.async_abort(reason=exc.code)
        if not self.settings["providers"]:
            return self.async_abort(reason="no_providers")
        return await self.async_step_choose_provider()

    async def async_step_add_provider(self, user_input=None):
        try:
            await self.load()
        except GatewayError as exc:
            return self.async_abort(reason=exc.code)
        self.provider_id = None
        return await self.async_step_provider_form()

    async def async_step_edit_provider(self, user_input=None):
        return await self.choose_provider("edit_provider")

    async def async_step_delete_provider(self, user_input=None):
        return await self.choose_provider("delete_provider")

    async def async_step_add_model(self, user_input=None):
        return await self.choose_provider("add_model")

    async def async_step_edit_model(self, user_input=None):
        return await self.choose_provider("edit_model")

    async def async_step_delete_model(self, user_input=None):
        return await self.choose_provider("delete_model")

    async def async_step_choose_provider(self, user_input=None):
        if user_input is not None:
            self.provider_id = user_input["provider"]
            if self.operation == "edit_provider":
                return await self.async_step_provider_form()
            if self.operation == "delete_provider":
                return await self.async_step_confirm_delete()
            if self.operation == "add_model":
                self.model_id = None
                return await self.async_step_model_form()
            if not provider_by_id(self.settings, self.provider_id)["models"]:
                return self.async_abort(reason="no_models")
            return await self.async_step_choose_model()
        return self.async_show_form(step_id="choose_provider", data_schema=vol.Schema({vol.Required("provider"): vol.In([p["id"] for p in self.settings["providers"]])}))

    async def async_step_provider_form(self, user_input=None):
        old = provider_by_id(self.settings, self.provider_id) if self.provider_id else {"endpoint": "https://api.openai.com/v1/chat/completions", "enabled": False, "concurrency": 4}
        errors = {}
        if user_input is not None:
            try:
                provider_id = self.provider_id or user_input["id"].strip()
                if not IDENTIFIER.fullmatch(provider_id):
                    raise GatewayError("invalid_value")
                if self.provider_id is None and any(p["id"] == provider_id for p in self.settings["providers"]):
                    raise GatewayError("duplicate_id")
                action = user_input["key_action"]
                key = user_input.get("api_key", "").strip()
                if action == "replace" and (not key or any(c.isspace() for c in key)):
                    raise GatewayError("invalid_key")
                if action != "replace" and key:
                    raise GatewayError("invalid_key")
                replacement = {"id": provider_id, "endpoint": user_input["endpoint"].strip(), "enabled": user_input["enabled"],
                               "concurrency": user_input["concurrency"], "dailyBudgetCents": user_input["daily_budget_cents"], "monthlyBudgetCents": user_input["monthly_budget_cents"], "apiKey": key if action == "replace" else "" if action == "clear" else None}
                def change(settings):
                    if self.provider_id:
                        provider_by_id(settings, provider_id).update(replacement)
                    else:
                        settings["providers"].append({**replacement, "models": []})
                return await self.save(change)
            except GatewayError as exc:
                if exc.code == "conflict":
                    return self.async_abort(reason="conflict")
                errors["base"] = exc.code
        fields = {} if self.provider_id else {vol.Required("id"): str}
        fields.update({vol.Required("endpoint", default=old["endpoint"]): str,
                       vol.Required("enabled", default=old["enabled"]): bool,
                       vol.Required("concurrency", default=old["concurrency"]): vol.All(vol.Coerce(int), vol.Range(min=1, max=64)),
                       vol.Required("daily_budget_cents", default=old.get("dailyBudgetCents", 0)): vol.All(vol.Coerce(int), vol.Range(min=0, max=10000000)),
                       vol.Required("monthly_budget_cents", default=old.get("monthlyBudgetCents", 0)): vol.All(vol.Coerce(int), vol.Range(min=0, max=10000000)),
                       vol.Required("key_action", default="keep"): vol.In(["keep", "replace", "clear"]),
                       vol.Optional("api_key"): PASSWORD})
        return self.async_show_form(step_id="provider_form", data_schema=vol.Schema(fields), errors=errors,
                                    description_placeholders={"provider": self.provider_id or "New", "key_status": "configured" if self.provider_id in self.doc["configuredKeys"] else "not configured", "currency": self.settings.get("currency", "USD")})

    async def async_step_choose_model(self, user_input=None):
        if user_input is not None:
            self.model_id = user_input["model"]
            if self.operation == "delete_model":
                return await self.async_step_confirm_delete()
            return await self.async_step_model_form()
        return self.async_show_form(step_id="choose_model", data_schema=vol.Schema({vol.Required("model"): vol.In([m["id"] for m in provider_by_id(self.settings, self.provider_id)["models"]])}))

    async def async_step_model_form(self, user_input=None):
        old = model_by_id(self.settings, self.provider_id, self.model_id) if self.model_id else {"model": "", "enabled": True, "supportsTools": True, "supportsJson": True, "supportsStreaming": True, "reasoningEffort": None, "temperature": None, "maxCompletionTokens": None}
        if self.fx_rate is None:
            return self.async_abort(reason="currency_rate_unavailable")
        def display_price(key):
            value = old.get(key)
            return "" if value is None else format(value * self.fx_rate, ".12g")
        errors = {}
        if user_input is not None:
            try:
                model_id = self.model_id or user_input["id"].strip()
                if not IDENTIFIER.fullmatch(model_id):
                    raise GatewayError("invalid_value")
                if self.model_id is None and any(m["id"] == model_id for m in provider_by_id(self.settings, self.provider_id)["models"]):
                    raise GatewayError("duplicate_id")
                temp_text = user_input.get("temperature", "").strip()
                max_text = user_input.get("max_completion_tokens", "").strip()
                temperature = float(temp_text) if temp_text else None
                maximum = int(max_text) if max_text else None
                if temperature is not None and (not math.isfinite(temperature) or not 0 <= temperature <= 2):
                    raise ValueError
                if maximum is not None and not 1 <= maximum <= 1000000:
                    raise ValueError
                prices = []
                for name, stored in (("input_usd_per_million", "inputUsdPerMillion"), ("output_usd_per_million", "outputUsdPerMillion")):
                    raw = user_input.get(name, "").strip()
                    # Do not round/reconvert an unchanged manual USD price.
                    price = old.get(stored) if raw == display_price(stored) else float(raw) / self.fx_rate if raw else None
                    if price is not None and (not math.isfinite(price) or not 0 <= price <= 1000000):
                        raise ValueError
                    prices.append(price)
                effort = user_input["reasoning_effort"]
                replacement = {"id": model_id, "model": user_input["model"].strip(), "enabled": user_input["enabled"],
                               "supportsTools": user_input["supports_tools"], "supportsJson": user_input["supports_json"], "supportsStreaming": user_input["supports_streaming"], "supportsStreamUsage": user_input.get("supports_stream_usage", old.get("supportsStreamUsage", True)),
                               "reasoningEffort": None if effort == "provider_default" else effort, "temperature": temperature, "maxCompletionTokens": maximum,
                               "inputUsdPerMillion": prices[0], "outputUsdPerMillion": prices[1],
                               "dailyBudgetCents": user_input["daily_budget_cents"], "monthlyBudgetCents": user_input["monthly_budget_cents"]}
                def change(settings):
                    if self.model_id:
                        model_by_id(settings, self.provider_id, model_id).update(replacement)
                    else:
                        provider_by_id(settings, self.provider_id)["models"].append(replacement)
                return await self.save(change)
            except (ValueError, OverflowError):
                errors["base"] = "invalid_value"
            except GatewayError as exc:
                if exc.code == "conflict":
                    return self.async_abort(reason="conflict")
                errors["base"] = exc.code
        fields = {} if self.model_id else {vol.Required("id"): str}
        fields.update({vol.Required("model", default=old["model"]): str,
                       vol.Required("enabled", default=old["enabled"]): bool,
                       vol.Required("supports_tools", default=old["supportsTools"]): bool,
                       vol.Required("supports_json", default=old["supportsJson"]): bool,
                       vol.Required("supports_streaming", default=old["supportsStreaming"]): bool,
                       vol.Required("supports_stream_usage", default=old.get("supportsStreamUsage", True)): bool,
                       vol.Required("reasoning_effort", default=old["reasoningEffort"] or "provider_default"): vol.In(["provider_default", "none", "minimal", "low", "medium", "high", "xhigh"]),
                       vol.Optional("temperature", default="" if old["temperature"] is None else str(old["temperature"])): str,
                       vol.Optional("max_completion_tokens", default="" if old["maxCompletionTokens"] is None else str(old["maxCompletionTokens"])): str,
                       vol.Optional("input_usd_per_million", default=display_price("inputUsdPerMillion")): str,
                       vol.Optional("output_usd_per_million", default=display_price("outputUsdPerMillion")): str,
                       vol.Required("daily_budget_cents", default=old.get("dailyBudgetCents", 0)): vol.All(vol.Coerce(int), vol.Range(min=0, max=10000000)),
                       vol.Required("monthly_budget_cents", default=old.get("monthlyBudgetCents", 0)): vol.All(vol.Coerce(int), vol.Range(min=0, max=10000000))})
        return self.async_show_form(step_id="model_form", data_schema=vol.Schema(fields), errors=errors,
                                    description_placeholders={"provider": self.provider_id, "model": self.model_id or "New", "currency": self.settings.get("currency", "USD")})

    async def async_step_confirm_delete(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["confirm"]:
                return self.async_abort(reason="cancelled")
            try:
                if self.operation == "delete_provider":
                    return await self.save(lambda s: remove_provider(s, self.provider_id))
                return await self.save(lambda s: remove_model(s, self.provider_id, self.model_id))
            except GatewayError as exc:
                if exc.code == "conflict":
                    return self.async_abort(reason="conflict")
                errors["base"] = exc.code
        target = self.provider_id if self.operation == "delete_provider" else f"{self.provider_id}/{self.model_id}"
        return self.async_show_form(step_id="confirm_delete", data_schema=vol.Schema({vol.Required("confirm", default=False): bool}), errors=errors, description_placeholders={"target": target})

    async def async_step_profile_order(self, user_input=None):
        try:
            await self.load()
        except GatewayError as exc:
            return self.async_abort(reason=exc.code)
        choices = [p for p in (*PROFILE_NAMES, "balanced") if self.settings["profiles"].get(p, {}).get("allowCloud")]
        if not choices:
            return self.async_abort(reason="no_cloud_profiles")
        if user_input is not None:
            self.profile = user_input["profile"]
            if self.profile not in choices:
                return self.async_abort(reason="conflict")
            return await self.async_step_order_form()
        return self.async_show_form(step_id="profile_order", data_schema=vol.Schema({vol.Required("profile"): vol.In(choices)}))

    async def async_step_order_form(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                order = [line.strip() for line in user_input.get("model_order", "").splitlines() if line.strip()]
                return await self.save(lambda s: set_model_order(s, self.profile, order))
            except GatewayError as exc:
                if exc.code == "conflict":
                    return self.async_abort(reason="conflict")
                errors["base"] = exc.code
        choices = ", ".join(f'{p["id"]}/{m["id"]}' for p in self.settings["providers"] for m in p["models"])
        return self.async_show_form(step_id="order_form", data_schema=vol.Schema({vol.Optional("model_order", default="\n".join(self.settings["profiles"][self.profile]["modelOrder"])): MULTILINE}),
                                    errors=errors, description_placeholders={"profile": self.profile, "models": choices or "None"})
