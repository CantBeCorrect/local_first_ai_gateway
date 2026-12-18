"""Allowlisted dashboard fields for revision-checked cloud configuration edits."""
import math
import re
from urllib.parse import urlsplit

from .api import GatewayError
from .settings_ops import model_by_id, provider_by_id, remove_model, remove_provider

OPERATIONS = ("add_provider", "edit_provider", "remove_provider", "add_model", "edit_model", "remove_model")
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
COMMON = {
    "enabled": "enabled",
    "daily_budget_cents": "dailyBudgetCents",
    "monthly_budget_cents": "monthlyBudgetCents",
}
PROVIDER_FIELDS = {**COMMON, "endpoint": "endpoint", "concurrency": "concurrency"}
MODEL_FIELDS = {
    **COMMON, "model": "model",
    "supports_tools": "supportsTools", "supports_json": "supportsJson",
    "supports_streaming": "supportsStreaming", "supports_stream_usage": "supportsStreamUsage",
    "reasoning_effort": "reasoningEffort", "temperature": "temperature",
    "max_completion_tokens": "maxCompletionTokens",
    "input_usd_per_million": "inputUsdPerMillion", "output_usd_per_million": "outputUsdPerMillion",
}
EFFORTS = (None, "none", "minimal", "low", "medium", "high", "xhigh")


def valid_endpoint(value):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in value):
        return False
    try:
        url = urlsplit(value)
        return bool(url.hostname and url.username is None and url.port != 0 and (
            url.scheme == "https" or (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))
        ))
    except ValueError:
        return False


def editor_configuration(doc, public):
    """Extend the admin response only. Keep the public sensor unchanged."""
    for row, provider in zip(public["providers"], doc["settings"]["providers"], strict=True):
        endpoint = provider.get("endpoint")
        row["endpoint"] = endpoint if valid_endpoint(endpoint) else None
        for item, model in zip(row["models"], provider["models"], strict=True):
            for name, field in MODEL_FIELDS.items():
                item[name] = model.get(field, True if name.startswith("supports_") else None)
    return {"revision": doc["revision"], **public}


def _validate(name, value):
    if name == "enabled" or name.startswith("supports_"):
        return type(value) is bool
    if name == "endpoint":
        return valid_endpoint(value)
    if name == "model":
        return isinstance(value, str) and 0 < len(value.strip()) <= 256 and all(c.isprintable() for c in value)
    if name == "reasoning_effort":
        return value in EFFORTS
    if name == "concurrency":
        return type(value) is int and 1 <= value <= 64
    if name in ("daily_budget_cents", "monthly_budget_cents"):
        return type(value) is int and 0 <= value <= 10_000_000
    if name == "max_completion_tokens":
        return value is None or (type(value) is int and 1 <= value <= 1_000_000)
    if name in ("temperature", "input_usd_per_million", "output_usd_per_million"):
        limit = 2 if name == "temperature" else 1_000_000
        return value is None or (type(value) in (float, int) and 0 <= value <= limit and math.isfinite(value))
    return False


def edit_cloud_target(settings, data, configured_keys):
    operation = data["operation"]
    provider_id = data["provider_id"]
    model_id = data.get("model_id")
    fields = data.get("fields", {})
    model = operation.endswith("_model")
    if (operation not in OPERATIONS or not IDENTIFIER.fullmatch(provider_id)
            or (model and not IDENTIFIER.fullmatch(model_id or ""))
            or (not model and model_id is not None)):
        raise GatewayError("invalid_value")
    if operation.startswith("remove_"):
        if fields:
            raise GatewayError("invalid_value")
        if model:
            remove_model(settings, provider_id, model_id)
        else:
            remove_provider(settings, provider_id)
        return

    mapping = MODEL_FIELDS if model else PROVIDER_FIELDS
    if not fields or any(k not in mapping or not _validate(k, v) for k, v in fields.items()):
        raise GatewayError("invalid_value")
    values = {mapping[k]: v.strip() if isinstance(v, str) else v for k, v in fields.items()}
    items = provider_by_id(settings, provider_id)["models"] if model else settings["providers"]
    if operation.startswith("add_"):
        target_id = model_id if model else provider_id
        if any(item["id"] == target_id for item in items):
            raise GatewayError("duplicate_id")
        if model:
            if "model" not in values or len(items) >= 128:
                raise GatewayError("invalid_value")
            target = {"id": target_id, "enabled": True, "supportsTools": True, "supportsJson": True,
                      "supportsStreaming": True, "supportsStreamUsage": True}
        else:
            if "endpoint" not in values or len(items) >= 32:
                raise GatewayError("invalid_value")
            target = {"id": target_id, "enabled": False, "concurrency": 4, "apiKey": None, "models": []}
        items.append(target)
    elif model:
        target = model_by_id(settings, provider_id, model_id)
    else:
        target = provider_by_id(settings, provider_id)
        if provider_id in configured_keys and "endpoint" in values and values["endpoint"] != target["endpoint"]:
            raise GatewayError("keyed_endpoint")
    target.update(values)
