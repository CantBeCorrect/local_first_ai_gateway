"""Pure helpers shared by options flows and tests."""
from .api import GatewayError


def provider_by_id(settings, provider_id):
    for p in settings["providers"]:
        if p["id"] == provider_id:
            return p
    raise GatewayError("not_found")


def model_by_id(settings, provider_id, model_id):
    for m in provider_by_id(settings, provider_id)["models"]:
        if m["id"] == model_id:
            return m
    raise GatewayError("not_found")


def update_field(settings, path, value):
    target = settings
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    # Disabling cloud permission must remove the incompatible model order, deliberately.
    if len(path) == 3 and path[0] == "profiles" and path[-1] == "allowCloud" and not value:
        target["modelOrder"] = []


def referenced(settings, provider_id, model_id=None):
    prefix = provider_id + "/"
    return any(any(ref.startswith(prefix) if model_id is None else ref == prefix + model_id
                   for ref in p["modelOrder"]) for p in settings["profiles"].values())


def remove_provider(settings, provider_id):
    p = provider_by_id(settings, provider_id)
    if referenced(settings, provider_id):
        raise GatewayError("model_referenced")
    settings["providers"].remove(p)


def remove_model(settings, provider_id, model_id):
    m = model_by_id(settings, provider_id, model_id)
    if referenced(settings, provider_id, model_id):
        raise GatewayError("model_referenced")
    provider_by_id(settings, provider_id)["models"].remove(m)


def set_model_order(settings, profile, order):
    profiles = settings["profiles"]
    if profile == "balanced" and "interactive" in profiles:
        profile = "interactive"
    elif profile == "interactive" and "interactive" not in profiles and "balanced" in profiles:
        profile = "balanced"
    if profile not in profiles:
        raise GatewayError("not_found")
    if not profiles[profile]["allowCloud"] and order:
        raise GatewayError("private_profile")
    valid = {f'{p["id"]}/{m["id"]}' for p in settings["providers"] for m in p["models"]}
    if len(order) != len(set(order)) or any(ref not in valid for ref in order):
        raise GatewayError("invalid_order")
    settings["profiles"][profile]["modelOrder"] = order


def apply_pipeline_changes(settings, specs, changes):
    """Only allow the typed entity settings, never arbitrary paths or credentials."""
    allowed = {spec.key: spec for spec in specs if not spec.key.startswith("history_")}
    if not changes or not changes.keys() <= allowed.keys():
        raise GatewayError("invalid_value")
    for key, value in changes.items():
        spec = allowed[key]
        valid = (
            (spec.kind == "number" and type(value) is int and spec.minimum <= value <= spec.maximum)
            or (spec.kind == "switch" and type(value) is bool)
            or (spec.kind == "select" and isinstance(value, str) and value in spec.choices)
            or (spec.kind == "text" and isinstance(value, str) and len(value) <= 255)
        )
        if not valid:
            raise GatewayError("invalid_value")
        path = spec.path
        if path[:2] == ("profiles", "interactive") and "interactive" not in settings["profiles"]:
            path = ("profiles", "balanced", *path[2:])
        node = settings
        for part in path:
            if not isinstance(node, dict) or part not in node:
                raise GatewayError("unsupported_version")
            node = node[part]
        update_field(settings, path, value.strip() if isinstance(value, str) else value)
