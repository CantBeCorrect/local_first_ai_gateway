"""Per-entry pipeline checkpoints. All calls run under the settings coordinator lock."""
from datetime import datetime, timezone
from uuid import uuid4

from .api import GatewayError
from .settings_ops import AUDIO_SETTING_ALIASES, apply_pipeline_changes, is_pipeline_setting, set_model_order

AUTO_LIMIT = 20
NAMED_LIMIT = 10


def capture(settings, specs):
    """Project only pipeline scalars and profile orders, never a management document."""
    values = {}
    orders = {}
    for spec in specs:
        if not is_pipeline_setting(spec.key):
            continue
        node = settings
        for part in spec.path:
            if part == "interactive" and isinstance(node, dict) and part not in node:
                part = "balanced"
            if not isinstance(node, dict) or part not in node:
                break
            if part == "allowCloud" and isinstance(node.get("modelOrder"), list):
                orders[spec.path[1]] = list(node["modelOrder"])
            node = node[part]
        else:
            if type(node) in (str, bool, int):
                values[spec.key] = node
    return {"values": values, "orders": orders}


def restore(settings, specs, snapshot):
    current = capture(settings, specs)
    changes = {key: value for key, value in snapshot["values"].items()
               if current["values"].get(AUDIO_SETTING_ALIASES.get(key, key)) != value}
    if changes:
        apply_pipeline_changes(settings, specs, changes)
    for profile, order in snapshot["orders"].items():
        if order != current["orders"].get(profile):
            set_model_order(settings, profile, order)


def snapshot_store(hass, entry_id):
    from homeassistant.helpers.storage import Store
    from .const import DOMAIN
    return Store(hass, 1, f"{DOMAIN}.snapshots.{entry_id}", private=True, atomic_writes=True)


class Snapshots:
    def __init__(self, store, specs):
        self.store = store
        self.specs = specs

    async def records(self):
        return (await self.store.async_load() or {}).get("records", [])

    async def save(self, doc, name=None):
        data = capture(doc["settings"], self.specs)
        records = await self.records()
        if name is not None:
            name = name.strip()
            if not name or len(name) > 60:
                raise GatewayError("invalid_name")
            if any(r["name"] and r["name"].casefold() == name.casefold() for r in records):
                raise GatewayError("duplicate_name")
            if sum(bool(r["name"]) for r in records) >= NAMED_LIMIT:
                raise GatewayError("snapshot_limit")
        else:
            automatic = [r for r in records if not r["name"]]
            if automatic and automatic[0]["revision"] == doc["revision"] and automatic[0]["data"] == data:
                return
            if len(automatic) >= AUTO_LIMIT:
                records = [r for r in records if r["id"] != automatic[-1]["id"]]
        record = {"id": uuid4().hex, "name": name, "revision": doc["revision"],
                  "created": datetime.now(timezone.utc).isoformat(), "data": data}
        await self.store.async_save({"records": [record, *records]})

    async def find(self, snapshot_id):
        for record in await self.records():
            if record["id"] == snapshot_id:
                return record
        raise GatewayError("snapshot_missing")

    async def delete(self, snapshot_id):
        records = await self.records()
        remaining = [r for r in records if r["id"] != snapshot_id]
        if len(remaining) == len(records):
            raise GatewayError("snapshot_missing")
        await self.store.async_save({"records": remaining})
