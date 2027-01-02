"""Resolve v2 selectors against a single authorized view of the HA registry."""

from __future__ import annotations

import hashlib
import json
from enum import IntEnum

from .actions import resolve_white_color_temp_kelvin, validate_action_params
from .contract import Rejected, require
from .index import _TOKEN_TO_CANONICAL
from .ranking import normalize_text, rank_entities, resolve_entity_id_relaxed, tokenize
from .state_query import _capabilities, read_states

LIVE = ("state", "unit", "above", "below", "attribute", "attribute_value")
IDENTIFIERS = ("entity_id", "entity_ids", "query", "reference")
POLICY_LABELS = (
    "ai_gateway_explicit_only",
    "ai_gateway_protected",
    "ai_gateway_read_only",
    "ai_gateway_hidden",
)


class Policy(IntEnum):
    NORMAL = 0
    EXPLICIT = 1
    PROTECTED = 2
    READ_ONLY = 3
    HIDDEN = 4


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def identity(rec):
    return digest([rec.entity_id, rec.registry_id, rec.unique_id, rec.platform, sorted(rec.group_member_ids)])


def inherited_policies(snapshot, labels=POLICY_LABELS):
    result = {}
    stack = []
    for rec in snapshot.sorted_records:
        ids = rec.labels if rec.label_ids is None else rec.label_ids
        level = max((i for i, key in enumerate(labels, 1) if key in ids), default=0)
        if level:
            stack.append((rec.entity_id, Policy(level)))
    while stack:
        eid, policy = stack.pop()
        if result.get(eid, 0) >= policy:
            continue
        result[eid] = policy
        rec = snapshot.records_by_id.get(eid)
        if rec and rec.is_group:
            stack.extend((child, policy) for child in rec.group_member_ids)
    return result


def describe(rec):
    return {
        "entity_id": rec.entity_id,
        "name": rec.name,
        "area": rec.area_name or rec.area_id,
        "domain": rec.domain,
        "available": rec.available,
    }


def matches_live(rec, get_state, args):
    if not any(k in args for k in LIVE):
        return True
    payload = read_states(
        [rec],
        get_state,
        lambda _: True,
        compact=True,
        offset=0,
        limit=1,
        aggregation=None,
        **{k: args.get(k) for k in LIVE},
    )
    if not payload.get("ok"):
        raise Rejected(payload["error"], "correct_parameters")
    return bool(payload["entities"])


class View:
    """A view never offers inaccessible records, even as suggestions."""

    def __init__(self, suite, caller, local, memory):
        self.suite = suite
        self.reader = suite.state_reader
        self.caller = caller
        self.cfg = suite.policy.config
        self.snap = suite.index.snapshot
        self.local = local
        self.memory = memory
        self.private = False
        self.used = {}
        self.explicit = set()
        self.area = None
        self.matches = {}
        self.label_recovery = None
        self.capability_recovery = None
        self.policies = inherited_policies(self.snap, self.cfg.protection_labels)
        self.public = suite._visibility_checker(caller)
        self.visible = suite._visibility_checker_all(caller) if local else self.public
        self.records = {r.entity_id: r for r in self.snap.sorted_records if self.visible(r)}
        self.satellite, self.presence = suite._contextual_areas(caller)

    def use(self, rec):
        if not rec or rec.entity_id not in self.records:
            raise Rejected()
        self.used[rec.entity_id] = rec
        if self.local and not self.public(rec):
            self.private = True
        return rec

    def lookup(self, eid):
        return self.use(self.records.get(eid))

    def current(self):
        index = self.suite.index
        return (
            not index._dirty
            and index.snapshot is self.snap
            and all(self.visible(r) for r in self.used.values())
        )

    def policy(self, rec):
        return self.policies.get(rec.entity_id, Policy.NORMAL)

    def can_control(self, rec):
        return self.policy(rec) < Policy.READ_ONLY and self.reader.can_control(
            self.caller.user_id, rec.entity_id
        )

    def capabilities(self, rec):
        state = self.reader.get_state(rec.entity_id)
        caps = _capabilities(rec, (state.attributes or {}) if state else {}, self.can_control(rec))
        services = getattr(self.reader, "has_service", None)
        actions = caps["actions"]
        for action in list(actions):
            if action == "cancel_scheduled" or (
                services
                and not services(rec.domain, "turn_on" if action == "rainbow" else action)
                and action != "stop_light_effect"
            ):
                del actions[action]
            else:
                actions[action] = [p for p in actions[action] if p not in ("delay_seconds", "off_after_seconds")]
        required = {}
        for action in actions:
            _, err = validate_action_params(rec.domain, action, {})
            if err and err.startswith("missing_parameter:"):
                required[action] = [err.split(":", 1)[1]]
        caps["required_params"] = required
        caps["policy"] = self.policy(rec).name.lower()
        return caps

    def checked_params(self, rec, action, params):
        if not self.can_control(rec):
            raise Rejected()
        caps = self.capabilities(rec)
        if (
            rec.domain == "light"
            and action == "turn_on"
            and isinstance(params, dict)
            and "color_name" in params
            and "color_temp_kelvin" not in params
        ):
            ct_kelvin = resolve_white_color_temp_kelvin(
                params.get("color_name"),
                caps.get("supported_color_modes"),
                caps.get("min_color_temp_kelvin"),
                caps.get("max_color_temp_kelvin"),
            )
            if ct_kelvin is not None:
                params = {k: v for k, v in params.items() if k != "color_name"}
                params["color_temp_kelvin"] = ct_kelvin
        clean, error = validate_action_params(rec.domain, action, params)
        allowed = caps["actions"].get(action)
        if error or allowed is None or clean.keys() - set(allowed):
            raise Rejected(
                error or "unsupported_capability", "correct_parameters", allowed_params=allowed or []
            )
        for key, options in (
            ("option", "options"),
            ("preset_mode", "preset_modes"),
            ("source", "source_list"),
            ("hvac_mode", "hvac_modes"),
            ("fan_mode", "fan_modes"),
            ("effect", "effect_list"),
            ("swing_mode", "swing_modes"),
            ("fan_speed", "fan_speed_list"),
            ("sound_mode", "sound_mode_list"),
        ):
            if key in clean:
                if caps.get(options):
                    choices = list(caps[options])
                    require(
                        clean[key] in choices,
                        "invalid_choice",
                        field=key,
                        allowed_values=choices[:24],
                    )
                elif key == "effect" and rec.domain == "light":
                    raise Rejected(
                        "unsupported_capability",
                        "correct_parameters",
                        allowed_params=[p for p in allowed if p != "effect"],
                    )
        for key, suffix in (
            ("temperature", "_temp"),
            ("target_temp_low", "_temp"),
            ("target_temp_high", "_temp"),
            ("humidity", "_humidity"),
            ("value", ""),
            ("color_temp_kelvin", "_color_temp_kelvin"),
        ):
            if isinstance(clean.get(key), (int, float)):
                lo, hi = caps.get("min" + suffix), caps.get("max" + suffix)
                require(
                    (lo is None or clean[key] >= lo) and (hi is None or clean[key] <= hi),
                    "invalid_range",
                    field=key,
                )
        return clean

    def location(self, field, value):
        key = normalize_text(value)
        matches = {}
        for r in self.records.values():
            rid = getattr(r, field + "_id")
            if rid and key in {
                normalize_text(s)
                for s in (rid, getattr(r, field + "_name"), *getattr(r, field + "_aliases"))
                if s
            }:
                matches[rid] = r
        if not matches and field == "area" and isinstance(value, str):
            raw = value.strip()
            if raw.endswith(")") and "(" in raw:
                base, paren = raw[:-1].rsplit("(", 1)
                base_key = normalize_text(base)
                floor_key = normalize_text(paren)
                if base_key and floor_key:
                    for r in self.records.values():
                        if not r.area_id:
                            continue
                        area_keys = {
                            normalize_text(s)
                            for s in (r.area_id, r.area_name, *r.area_aliases)
                            if s
                        }
                        floor_keys = {
                            normalize_text(s)
                            for s in (r.floor_id, r.floor_name, *r.floor_aliases)
                            if s
                        }
                        if base_key in area_keys and floor_key in floor_keys:
                            matches[r.area_id] = r
        if len(matches) != 1:
            raise Rejected("location_required", "ask_user")
        return next(iter(matches))

    def leaves(self, records, check_control=False):
        result = {}
        seen = set()
        pending = list(records)
        while pending:
            r = self.use(pending.pop())
            if r.entity_id in seen:
                continue
            seen.add(r.entity_id)
            if r.is_group:
                if not r.group_member_ids or (check_control and not self.can_control(r)):
                    raise Rejected()
                pending.extend(self.lookup(eid) for eid in r.group_member_ids)
            else:
                result[r.entity_id] = r
        return result

    def resolve(self, args, *, write=False, discovery=False, excluding=False):
        a = dict(args)
        ref = a.get("reference")
        if ref in ("current_area", "last_area"):
            require(not (a.keys() & {"area", "floor", "scope"}), "conflicting_selectors")
            if ref == "last_area":
                if not self.memory.get(ref):
                    raise Rejected("reference_unavailable", "ask_user")
                a["area"] = self.memory[ref]
            else:
                a["scope"] = ref
            del a["reference"]
            ref = None
        ids = a.get("entity_ids") or ([a["entity_id"]] if "entity_id" in a else [])
        named = bool(ids or ref or a.get("query"))
        if self.snap.truncated and (not ids or excluding or a.get("exclude")):
            raise Rejected("incomplete_selection", "refine_search")
        if a.get("scope") == "current_area" or (
            write and not named and not (a.keys() & {"scope", "area", "floor"})
        ):
            a["area"] = self.satellite or self.presence
            if not a["area"]:
                raise Rejected("location_required", "ask_user")
        area = self.location("area", a["area"]) if a.get("area") else None
        floor = self.location("floor", a["floor"]) if a.get("floor") else None
        if area and floor:
            require(
                any(r.area_id == area and r.floor_id == floor for r in self.records.values()),
                "conflicting_selectors",
            )
        if "area" in args and not excluding:
            self.area = area

        def structural(r, *, check_label=True, check_capability=True):
            return (
                (not area or r.area_id == area)
                and (not floor or r.floor_id == floor)
                and all(not a.get(k) or getattr(r, k) == a[k] for k in ("domain", "device_class"))
                and (
                    not check_label
                    or not a.get("label")
                    or a["label"] in (r.labels if r.label_ids is None else r.label_ids)
                )
                and (not a.get("exclude_groups") or not r.is_group)
                and (not check_capability or not a.get("capability") or a["capability"] in self.capabilities(r)["actions"])
            )

        if ref:
            saved = self.memory.get(ref)
            if not saved or (ref == "remaining_candidates" and len(saved) != 1):
                raise Rejected("reference_unavailable", "ask_user")
            rows = [self.lookup(eid) for eid in saved]
            if any(identity(r) != saved[r.entity_id] for r in rows):
                raise Rejected("reference_unavailable", "ask_user")
            if len(rows) == 1 and self.memory.get("explicit_id") == rows[0].entity_id:
                self.explicit.add(rows[0].entity_id)
            rows = [r for r in rows if structural(r)]
        elif ids:
            rows = []
            for eid in ids:
                r = self.records.get(eid)
                if r is None and not excluding and not self.snap.truncated:
                    r = resolve_entity_id_relaxed(self.snap, eid, is_visible=self.visible)
                    if r and structural(r) and write:
                        self.use(r)
                        raise Rejected(
                            "entity_id_correction",
                            "correct_parameters",
                            suggested_entity_id=r.entity_id,
                            field="entity_id" if len(ids) == 1 else "entity_ids",
                            dispatched=False,
                        )
                self.use(r)
                require(structural(r), "conflicting_selectors")
                rows.append(r)
                if not discovery:
                    self.explicit.add(r.entity_id)
        else:
            rows = [r for r in self.records.values() if structural(r)]
            if discovery:
                pool = {r.entity_id for r in rows}
                ranked = rank_entities(
                    self.snap,
                    is_visible=lambda r: r.entity_id in pool,
                    query=a.get("query", ""),
                    satellite_area_id=self.satellite,
                    presence_area_id=self.presence,
                )
                self.matches = {m.record.entity_id: m.match_kind for m in ranked.matches}
                self.ambiguous = ranked.ambiguous
                rows = [m.record for m in ranked.matches]
            elif a.get("query"):
                q = normalize_text(a["query"])
                structural_rows = rows
                matched_category = False
                rows = [
                    r for r in structural_rows if any(normalize_text(s) == q for s in (r.name, r.entity_id, *r.aliases))
                ]
                if not rows and structural_rows:
                    query_tokens = tokenize(a["query"], strip_stopwords=True)
                    active_categories = {
                        normalize_text(v) for v in (a.get("device_class"), a.get("domain")) if v
                    }
                    if (
                        query_tokens
                        and active_categories
                        and all(_TOKEN_TO_CANONICAL.get(tok, tok) in active_categories for tok in query_tokens)
                        and (not write or bool(area or floor or a.get("scope")))
                    ):
                        # Redundant category noun alongside an already-active device_class/domain filter
                        # (e.g. device_class="window", query="Fenster"): keep all structurally matched entities.
                        rows = structural_rows
                        matched_category = True
                    elif not write and not active_categories and query_tokens:
                        canon_tokens = {_TOKEN_TO_CANONICAL.get(tok, tok) for tok in query_tokens}
                        if len(canon_tokens) == 1:
                            canon = next(iter(canon_tokens))
                            cat_rows = [
                                r
                                for r in structural_rows
                                if normalize_text(r.device_class or "") == canon
                                or normalize_text(r.domain) == canon
                            ]
                            if cat_rows:
                                rows = cat_rows
                                matched_category = True
                if not matched_category and len(rows) > 1 and write and all(r.device_id and r.device_id == rows[0].device_id for r in rows):
                    # Single physical device exposing both a primary controllable entity and a companion
                    # remote entity (e.g. media_player.google_tv_streamer + remote.google_tv_streamer):
                    # prefer the single non-remote primary entity over asking the user to disambiguate one TV.
                    non_remote = [r for r in rows if r.domain != "remote"]
                    if len(non_remote) == 1:
                        rows = non_remote
                    else:
                        for pref_domain in ("media_player", "light", "climate", "cover", "fan", "switch"):
                            pref = [r for r in rows if r.domain == pref_domain]
                            if len(pref) == 1:
                                rows = pref
                                break
                if not matched_category and len(rows) > 1:
                    candidates = [describe(self.use(r)) for r in rows[: self.cfg.search_limit]]
                    raise Rejected("ambiguous_target", "ask_user", candidates=candidates)
                if not rows:
                    if not area and not floor and not a.get("scope"):
                        try:
                            matched_area_id = self.location("area", a["query"])
                        except Rejected:
                            matched_area_id = None
                        if matched_area_id:
                            area_label = next(
                                (
                                    r.area_name
                                    for r in self.records.values()
                                    if r.area_id == matched_area_id and r.area_name
                                ),
                                matched_area_id,
                            )
                            raise Rejected(
                                "invalid_arguments",
                                "correct_parameters",
                                field="query",
                                suggested_parameter="area",
                                suggested_area=area_label,
                                hint=(
                                    f"'{a['query']}' matches area '{area_label}', not an entity name. "
                                    f"Retry with area='{area_label}' (and domain='light' for lights, or the desired domain) instead of query."
                                ),
                            )
                    raise Rejected()
                if not matched_category:
                    self.explicit.add(rows[0].entity_id)
        if write:
            if not named and not a.get("domain"):
                require(args.keys() & {"area", "floor", "scope", "reference"}, "location_required")
                require(a.get("action") == "turn_off", "domain_required")
                rows = [r for r in rows if r.domain in self.cfg.broad_off]
            rows = list(self.leaves(rows, True).values())
            rows = [
                r
                for r in rows
                if (not area or area == r.area_id)
                and (not floor or floor == r.floor_id)
                and (not a.get("domain") or r.domain == a["domain"])
                and (named or a.get("domain") or r.domain in self.cfg.broad_off)
            ]
        if excluding:
            rows = [r for r in rows if matches_live(r, self.reader.get_state, a)]
            if not rows and (
                any(k in a for k in ("label", "domain", "device_class", "capability"))
                or (area and any(k in a for k in LIVE))
            ):
                raise Rejected("invalid_exclusion", "ask_user")
        excluded_ids = set()
        if a.get("exclude"):
            original_explicit = self.explicit.copy()
            excluded = self.resolve(a["exclude"], excluding=True)
            self.explicit = original_explicit
            excluded_ids = {r.entity_id for r in excluded} | self.leaves(excluded).keys()
            rows = [r for r in rows if r.entity_id not in excluded_ids]
        if (
            discovery
            and not write
            and not excluding
            and not rows
            and a.get("label")
            and not a.get("query")
            and not ids
            and not ref
        ):
            raw_label = str(a["label"]).strip()
            candidate_rows = [
                r
                for r in self.records.values()
                if r.entity_id not in excluded_ids and structural(r, check_label=False)
            ]
            recovery_pool = {r.entity_id for r in candidate_rows}
            ranked = rank_entities(
                self.snap,
                is_visible=lambda r: r.entity_id in recovery_pool,
                query=raw_label,
                satellite_area_id=self.satellite,
                presence_area_id=self.presence,
            )
            suggestions = []
            for match in ranked.matches[: self.cfg.search_limit]:
                rec = self.use(match.record)
                suggestions.append(
                    dict(describe(rec), match_kind=match.match_kind, is_suggestion=True)
                )
            has_visible_label = any(
                raw_label in (r.labels if r.label_ids is None else r.label_ids)
                for r in self.records.values()
            )
            if suggestions or not has_visible_label:
                self.label_recovery = {
                    "hint": (
                        f"No entities matched registry label '{raw_label}'. "
                        "Use 'query' instead of 'label' when searching by spoken name or alias."
                    ),
                    "suggested_parameter": "query",
                    "suggestions": suggestions,
                }
        elif (
            discovery
            and not write
            and not excluding
            and not rows
            and a.get("capability")
            and not ids
            and not ref
        ):
            raw_cap = str(a["capability"]).strip()
            candidate_rows = [
                r
                for r in self.records.values()
                if r.entity_id not in excluded_ids and structural(r, check_capability=False)
            ]
            recovery_pool = {r.entity_id for r in candidate_rows}
            ranked = rank_entities(
                self.snap,
                is_visible=lambda r: r.entity_id in recovery_pool,
                query=a.get("query", ""),
                satellite_area_id=self.satellite,
                presence_area_id=self.presence,
            )
            suggestions = []
            for match in ranked.matches[: self.cfg.search_limit]:
                rec = self.use(match.record)
                suggestions.append(
                    dict(describe(rec), match_kind=match.match_kind, is_suggestion=True)
                )
            if suggestions:
                self.capability_recovery = {
                    "hint": (
                        f"No entities have controllable action capability '{raw_cap}'. "
                        "Read-only sensors (such as window/door binary_sensors) have no action capabilities; "
                        "omit 'capability' to discover them (use state='on'/'off' in get_states or get_history)."
                    ),
                    "suggested_parameter": "omit capability",
                    "suggestions": suggestions,
                }
        return list({r.entity_id: self.use(r) for r in rows}.values())
