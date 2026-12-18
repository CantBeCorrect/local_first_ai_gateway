"""One set of list rules for device entities, dashboard actions and options."""
from collections.abc import Mapping

from .const import (
    CONF_ARBITRATION_PREFERRED_SATELLITES, CONF_DYNAMIC_PINNED_ENTITIES,
    CONF_DYNAMIC_PRIVATE_ENTITIES,
)
from .dynamic_entities.scope import ENTITY_ID_RE

SATELLITES = "voice_satellites"
SUBSETS = ("voice_estimate_only", CONF_ARBITRATION_PREFERRED_SATELLITES)
LIST_KEYS = (CONF_DYNAMIC_PINNED_ENTITIES, CONF_DYNAMIC_PRIVATE_ENTITIES, SATELLITES, *SUBSETS)


def entity_ids(raw):
    if isinstance(raw, str):
        raw = raw.split(",")
    if not isinstance(raw, (list, tuple, set)):
        return []
    ids = (item.get("entity_id") if isinstance(item, Mapping) else item for item in raw)
    return list(dict.fromkeys(item.strip() for item in ids if isinstance(item, str) and item.strip()))


def members(options, key):
    ids = entity_ids(options.get(key))
    if key in SUBSETS:
        participants = members(options, SATELLITES)
        return [s for s in ids if s in participants]
    return ids


def _validate_ids(raw):
    if not isinstance(raw, (list, tuple)) or not all(
        isinstance(s, str) and len(s.strip()) <= 255 and ENTITY_ID_RE.fullmatch(s.strip()) for s in raw
    ):
        raise ValueError("Enter valid entity IDs.")
    return entity_ids(raw)


def update_lists(options, changes):
    """Validate a whole edit before writing. Retain private registry references."""
    updated = dict(options)
    for key, raw in changes.items():
        if key not in LIST_KEYS:
            raise ValueError("Unknown entity list.")
        ids = _validate_ids(raw)
        if key == CONF_DYNAMIC_PINNED_ENTITIES and len(ids) > 20:
            raise ValueError("Choose at most 20 pinned entities.")
        if key == SATELLITES and (len(ids) > 64 or any(not s.startswith("assist_satellite.") for s in ids)):
            raise ValueError("Choose at most 64 Assist satellites.")
        if key == CONF_DYNAMIC_PRIVATE_ENTITIES:
            existing = options.get(key)
            refs = {ref.get("entity_id"): ref for ref in existing if isinstance(ref, Mapping)} if isinstance(existing, (list, tuple)) else {}
            updated[key] = [refs.get(s, s) for s in ids]
        else:
            updated[key] = ids
    for key in SUBSETS:
        if key in changes and updated[key] != members(updated, key):
            raise ValueError("Choose only participating voice satellites.")
        if SATELLITES in changes and key in updated:
            updated[key] = members(updated, key)
    return updated


def edit_list(options, key, operation, selected):
    ids = _validate_ids(selected)
    if operation == "add":
        ids = members(options, key) + ids
    elif operation == "remove":
        ids = [s for s in members(options, key) if s not in ids]
    elif operation != "replace":
        raise ValueError("Unknown list operation.")
    return update_lists(options, {key: ids})
