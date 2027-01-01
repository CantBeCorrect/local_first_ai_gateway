"""Public/private scope policy, fail-closed private classification, and caller trust verification."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import hashlib
import json
import math
import re
from typing import Any
from urllib.parse import urlparse

PUBLIC_API_ID = "local_first_ai_gateway_dynamic"
PUBLIC_API_NAME = "Local First AI Gateway \u2014 Dynamic Home Control"
PRIVATE_API_ID = "local_first_ai_gateway_dynamic_private"
PRIVATE_API_NAME = "Local First AI Gateway \u2014 Private Home Control"

TAINT_KEY = "_gateway_privacy"
TAINT_VALUE = "local_only"

STRICT_PRIVATE_MODELS = frozenset({"gateway-voice-private", "gateway-voice-private:latest"})
ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


class ScopeKind(StrEnum):
    PUBLIC = "public"
    PRIVATE = "private"


class CapabilityState(StrEnum):
    DISABLED = "disabled"
    PUBLIC_READY = "public_ready"
    PRIVATE_UNVERIFIED = "private_unverified"
    PRIVATE_READY = "private_ready"
    BLOCKED = "blocked"


@dataclass(frozen=True, slots=True)
class PrivateEntityRef:
    """Explicit private-only entity designation surviving renames via registry/unique IDs."""

    entity_id: str
    registry_id: str | None = None
    unique_id: str | None = None
    quarantined: bool = False

    def matches(
        self,
        entity_id: str,
        registry_id: str | None = None,
        unique_id: str | None = None,
    ) -> bool:
        if registry_id and self.registry_id and registry_id == self.registry_id:
            return True
        if unique_id and self.unique_id and unique_id == self.unique_id:
            return True
        return entity_id == self.entity_id


PROTECTION_LABELS = ("explicit_only", "protected", "read_only", "hidden")
BROAD_OFF_DOMAINS = ("light", "fan", "media_player", "switch", "input_boolean", "climate", "remote")
DYNAMIC_TOOL_SCHEMAS = ("simple", "standard", "extended", "extended_compact")
PROFILE_DYNAMIC_TOOL_SCHEMAS = ("inherit", *DYNAMIC_TOOL_SCHEMAS)
DEFAULT_DYNAMIC_TOOL_SCHEMA = "standard"
TOOL_SCHEMA_PROFILES = (
    "instant",
    "interactive",
    "voice",
    "voice-private",
    "background",
    "eventually",
    "private",
    "private-interactive",
)


def is_v2_tool_schema(schema: str | None) -> bool:
    """Return True when the active dynamic tool schema uses the v2 engine."""
    return schema in ("extended", "extended_compact")


def profile_from_model(model: str | None) -> str | None:
    """Map a gateway Ollama model alias (e.g. gateway-voice:latest, gateway-balanced) to its profile name."""
    if not isinstance(model, str):
        return None
    base = model.strip().casefold().split(":", 1)[0]
    if base.startswith("gateway-"):
        base = base[len("gateway-"):]
    if base == "balanced":
        return "interactive"
    if base in TOOL_SCHEMA_PROFILES:
        return base
    return None


def effective_profile_tool_schemas(options: Mapping[str, Any] | None) -> dict[str, str]:
    """Extract explicit per-profile tool schema overrides (omitting 'inherit' and invalid values)."""
    raw = options or {}
    overrides: dict[str, str] = {}
    nested = raw.get("dynamic_profile_tool_schemas")
    if isinstance(nested, Mapping):
        for k, v in nested.items():
            prof = "interactive" if str(k).strip().casefold() == "balanced" else str(k).strip().casefold().replace("_", "-")
            schema = str(v or "").strip().casefold()
            if prof in TOOL_SCHEMA_PROFILES and schema in DYNAMIC_TOOL_SCHEMAS:
                overrides[prof] = schema
    for prof in TOOL_SCHEMA_PROFILES:
        opt_keys = [f"dynamic_tool_schema_{prof.replace('-', '_')}"]
        if prof == "interactive":
            opt_keys.append("dynamic_tool_schema_balanced")
        for opt_key in opt_keys:
            if opt_key not in raw:
                continue
            val = str(raw.get(opt_key) or "").strip().casefold()
            if val in DYNAMIC_TOOL_SCHEMAS:
                overrides[prof] = val
            elif val == "inherit":
                overrides.pop(prof, None)
            break
    return overrides


def effective_dynamic_tool_schema(options: Mapping[str, Any] | None) -> str:
    """Resolve the active dynamic tool schema tier, preserving legacy dynamic_api_v2=True as extended."""
    raw = options or {}
    schema = str(raw.get("dynamic_tool_schema", "")).strip().lower()
    if schema in DYNAMIC_TOOL_SCHEMAS:
        return schema
    if raw.get("dynamic_api_v2") is True:
        return "extended"
    return DEFAULT_DYNAMIC_TOOL_SCHEMA


@dataclass(frozen=True, slots=True)
class DynamicEntitiesConfig:
    """Validated HA-local configuration for v1.7.0 dynamic entity discovery."""

    enabled: bool = False
    context_mode: str = "hybrid"
    pinned_entities: tuple[str, ...] = ()
    search_limit: int = 8
    initial_context_bytes: int = 4096
    result_bytes: int = 8192
    action_target_limit: int = 100
    v2: bool = False
    tool_schema: str = DEFAULT_DYNAMIC_TOOL_SCHEMA
    profile_tool_schemas: Mapping[str, str] = field(default_factory=dict)
    protection_labels: tuple[str, ...] = tuple("ai_gateway_" + name for name in PROTECTION_LABELS)
    reference_minutes: int = 20
    broad_off: tuple[str, ...] = ("light", "fan", "media_player")
    area_hints: bool = True
    presence_enabled: bool = False
    presence_entity: str = ""
    presence_area_map: Mapping[str, str] = field(default_factory=dict)
    presence_max_age_seconds: int = 60
    presence_confidence_entity: str = ""
    presence_min_confidence: float = 0.5
    public_presence_text: bool = False
    presence_enabled_public: bool = True
    presence_enabled_private: bool = True
    history_enabled_public: bool = False
    history_enabled_private: bool = False
    history_max_hours: int = 24
    history_max_entities: int = 6
    history_max_transitions: int = 100
    history_max_concurrent: int = 2
    history_timeout_seconds: float = 5.0
    conversation_idle_reset_seconds: int = 60
    group_actions_enabled: bool = True
    parallel_light_actions: bool = False
    parallel_light_max_concurrent: int = 4
    parallel_light_per_bridge: int = 1
    private_entities: tuple[PrivateEntityRef, ...] = ()
    private_label: str = "ai_gateway_private"
    pinned_label: str = "ai_gateway_pinned"
    quarantined_entity_ids: frozenset[str] = field(default_factory=frozenset)
    private_api_enabled: bool = False
    public_agent: str = ""
    private_agent: str = ""
    gateway_local_url: str = ""
    policy_generation: int = 1
    config_valid: bool = True
    validation_error: str | None = None

    @classmethod
    def from_options(cls, options: Mapping[str, Any] | None) -> "DynamicEntitiesConfig":
        """Parse and validate integration options, failing closed on invalid private config."""
        raw = dict(options or {})
        enabled = bool(raw.get("dynamic_entity_api_enabled", False))
        private_api_enabled = bool(raw.get("dynamic_private_api_enabled", False))
        generation = _coerce_int(raw.get("dynamic_policy_generation", 1), 1, 1, 10**9)

        mode = str(raw.get("dynamic_context_mode", "hybrid")).strip().lower()
        if mode not in ("hybrid", "lookup_only"):
            mode = "hybrid"

        pinned_raw = raw.get("dynamic_pinned_entities", ())
        if isinstance(pinned_raw, str):
            pinned_list = [x.strip() for x in pinned_raw.split(",") if x.strip()]
        elif isinstance(pinned_raw, Iterable):
            pinned_list = [str(x).strip() for x in pinned_raw if str(x).strip()]
        else:
            pinned_list = []
        pinned = tuple(dict.fromkeys(e for e in pinned_list if ENTITY_ID_RE.match(e)))[:20]

        search_limit = _coerce_int(raw.get("dynamic_search_limit", 8), 8, 1, 20)
        initial_bytes = _coerce_int(raw.get("dynamic_initial_context_bytes", 4096), 4096, 256, 8192)
        result_bytes = _coerce_int(raw.get("dynamic_result_bytes", 8192), 8192, 1024, 32768)
        target_limit = _coerce_int(raw.get("dynamic_action_target_limit", 100), 100, 1, 100)
        area_hints = bool(raw.get("dynamic_area_hints", True))

        presence_entity = str(raw.get("dynamic_presence_entity", "")).strip()
        if presence_entity and not ENTITY_ID_RE.match(presence_entity):
            presence_entity = ""
        presence_conf = str(raw.get("dynamic_presence_confidence_entity", "")).strip()
        if presence_conf and not ENTITY_ID_RE.match(presence_conf):
            presence_conf = ""
        area_map_raw = raw.get("dynamic_presence_area_map", {})
        area_map: dict[str, str] = {}
        if isinstance(area_map_raw, Mapping):
            for k, v in list(area_map_raw.items())[:128]:
                ks = str(k).strip()
                vs = str(v).strip()
                if ks and vs:
                    area_map[ks] = vs
        presence_enabled = bool(raw.get("dynamic_presence_enabled", bool(presence_entity and area_map))) and bool(presence_entity and area_map)
        presence_age = _coerce_int(raw.get("dynamic_presence_max_age_seconds", 60), 60, 5, 600)
        try:
            min_conf = float(raw.get("dynamic_presence_min_confidence", 0.5))
        except (TypeError, ValueError):
            min_conf = 0.5
        if not 0.0 <= min_conf <= 1.0:
            min_conf = 0.5

        public_presence_text = bool(raw.get("dynamic_public_presence_text", False))
        presence_pub = bool(raw.get("dynamic_presence_enabled_public", True))
        presence_priv = bool(raw.get("dynamic_presence_enabled_private", True))

        hist_pub = bool(raw.get("dynamic_history_enabled", raw.get("dynamic_history_enabled_public", False)))
        hist_priv = bool(raw.get("dynamic_history_enabled_private", hist_pub))
        hist_hours = _coerce_int(raw.get("dynamic_history_max_hours", 24), 24, 1, 8784)
        hist_entities = _coerce_int(raw.get("dynamic_history_max_entities", 6), 6, 1, 20)
        idle_reset_seconds = _coerce_int(raw.get("dynamic_conversation_idle_reset_seconds", 60), 60, 0, 300)

        private_refs, quarantined, priv_err = _parse_private_entities(raw.get("dynamic_private_entities", ()))
        private_label = str(raw.get("dynamic_private_label", "ai_gateway_private") or "").strip()[:64]
        pinned_label = str(raw.get("dynamic_pinned_label", "ai_gateway_pinned") or "").strip()[:64]
        q_raw = raw.get("dynamic_quarantined_entity_ids", ())
        if isinstance(q_raw, Iterable) and not isinstance(q_raw, (str, bytes)):
            quarantined.update(str(x).strip() for x in q_raw if ENTITY_ID_RE.match(str(x).strip()))

        tool_schema = effective_dynamic_tool_schema(raw)
        profile_tool_schemas = effective_profile_tool_schemas(raw)
        any_v2 = is_v2_tool_schema(tool_schema) or any(
            is_v2_tool_schema(s) for s in profile_tool_schemas.values()
        )

        group_actions = bool(raw.get("dynamic_group_actions", True))
        parallel_light_actions = (
            False if is_v2_tool_schema(tool_schema) else bool(raw.get("dynamic_parallel_light_actions", False))
        )
        parallel_light_max_concurrent = _coerce_int(raw.get("dynamic_parallel_light_max_concurrent", 4), 4, 1, 4)
        parallel_light_per_bridge = _coerce_int(raw.get("dynamic_parallel_light_per_bridge", 1), 1, 1, 4)
        public_agent = str(raw.get("dynamic_public_agent", "")).strip()
        private_agent = str(raw.get("dynamic_private_agent", "")).strip()
        gateway_local_url = str(raw.get("dynamic_gateway_local_url", raw.get("url", ""))).strip()

        return cls(
            enabled=enabled,
            context_mode=mode,
            pinned_entities=pinned,
            search_limit=search_limit,
            initial_context_bytes=initial_bytes,
            result_bytes=result_bytes,
            action_target_limit=target_limit,
            protection_labels=tuple(str(raw.get("dynamic_label_" + label) or "ai_gateway_" + label).strip() for label in PROTECTION_LABELS),
            v2=any_v2,
            tool_schema=tool_schema,
            profile_tool_schemas=profile_tool_schemas,
            reference_minutes=_coerce_int(raw.get("dynamic_reference_minutes", 20), 20, 15, 30),
            broad_off=tuple(d for d in BROAD_OFF_DOMAINS if d in raw.get("dynamic_broad_off", BROAD_OFF_DOMAINS[:3])),
            area_hints=area_hints,
            presence_enabled=presence_enabled,
            presence_entity=presence_entity,
            presence_area_map=area_map,
            presence_max_age_seconds=presence_age,
            presence_confidence_entity=presence_conf,
            presence_min_confidence=min_conf,
            public_presence_text=public_presence_text,
            presence_enabled_public=presence_pub,
            presence_enabled_private=presence_priv,
            history_enabled_public=hist_pub,
            history_enabled_private=hist_priv,
            history_max_hours=hist_hours,
            history_max_entities=hist_entities,
            conversation_idle_reset_seconds=idle_reset_seconds,
            group_actions_enabled=group_actions,
            parallel_light_actions=parallel_light_actions,
            parallel_light_max_concurrent=parallel_light_max_concurrent,
            parallel_light_per_bridge=parallel_light_per_bridge,
            private_entities=private_refs,
            private_label=private_label,
            pinned_label=pinned_label,
            quarantined_entity_ids=frozenset(quarantined),
            private_api_enabled=private_api_enabled if priv_err is None else False,
            public_agent=public_agent,
            private_agent=private_agent,
            gateway_local_url=gateway_local_url,
            policy_generation=generation,
            config_valid=priv_err is None,
            validation_error=priv_err,
        )

    def tool_schema_for_caller(
        self,
        caller: "CallerInfo | None" = None,
        *,
        profile: str | None = None,
    ) -> str:
        """Resolve the effective tool schema for a caller's gateway profile, falling back to global tool_schema."""
        prof = profile
        if prof is None and caller is not None:
            prof = profile_from_model(caller.agent_model)
        elif isinstance(prof, str):
            norm = prof.strip().casefold().replace("_", "-")
            prof = "interactive" if norm == "balanced" else norm
        if prof and self.profile_tool_schemas:
            override = self.profile_tool_schemas.get(prof)
            if override in DYNAMIC_TOOL_SCHEMAS:
                return override
        return self.tool_schema


def _coerce_int(value: Any, default: int, low: int, high: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, parsed))


def _parse_private_entities(raw: Any) -> tuple[tuple[PrivateEntityRef, ...], set[str], str | None]:
    if raw is None or raw == () or raw == []:
        return (), set(), None
    if isinstance(raw, str):
        items = [x.strip() for x in raw.split(",") if x.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        # Fail closed on malformed private entity classification.
        return (), set(), "invalid_private_entity_list"

    refs: list[PrivateEntityRef] = []
    quarantined: set[str] = set()
    for item in items:
        if isinstance(item, PrivateEntityRef):
            refs.append(item)
            if item.quarantined:
                quarantined.add(item.entity_id)
        elif isinstance(item, str):
            eid = item.strip()
            if not ENTITY_ID_RE.match(eid):
                return (), set(), f"invalid_private_entity_id:{eid}"
            refs.append(PrivateEntityRef(entity_id=eid))
        elif isinstance(item, Mapping):
            eid = str(item.get("entity_id", "")).strip()
            if not ENTITY_ID_RE.match(eid):
                return (), set(), f"invalid_private_entity_id:{eid}"
            reg_id = item.get("registry_id")
            uniq_id = item.get("unique_id")
            q = bool(item.get("quarantined", False))
            refs.append(
                PrivateEntityRef(
                    entity_id=eid,
                    registry_id=str(reg_id) if reg_id else None,
                    unique_id=str(uniq_id) if uniq_id else None,
                    quarantined=q,
                )
            )
            if q:
                quarantined.add(eid)
        else:
            return (), set(), "invalid_private_entity_entry"
    return tuple(refs), quarantined, None


def normalize_url_origin(url: str) -> str:
    """Normalize an HTTP(S) URL origin for strict equality comparisons."""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return f"{parsed.scheme}://{parsed.hostname.lower()}:{port}"


@dataclass(frozen=True, slots=True)
class CallerInfo:
    """Trusted HA runtime caller metadata inspected from LLMContext and ConfigEntry state."""

    platform: str
    assistant: str
    agent_id: str | None = None
    user_id: str | None = None
    device_id: str | None = None
    language: str | None = None
    conversation_id: str | None = None
    agent_endpoint_url: str | None = None
    agent_model: str | None = None
    selected_api_ids: tuple[str, ...] = ()
    allow_cloud: bool | None = None
    native_history_partitioned: bool = False


@dataclass(frozen=True, slots=True)
class CallerVerificationResult:
    """Decision from trusted caller verification."""

    allowed: bool
    reason: str
    state: CapabilityState


class ConversationIsolationGuard:
    """Reject reuse of a conversation_id across agents, scopes, or policy generations."""

    def __init__(self, max_entries: int = 2048) -> None:
        self._max_entries = max_entries
        self._bindings: OrderedDict[str, tuple[ScopeKind, str, int]] = OrderedDict()

    def check_and_bind(
        self,
        conversation_id: str | None,
        scope: ScopeKind,
        agent_id: str | None,
        policy_generation: int,
    ) -> tuple[bool, str]:
        if scope is ScopeKind.PRIVATE and not conversation_id:
            return False, "missing_conversation_id"
        if not conversation_id:
            return True, "ok"
        actor = agent_id or ""
        if scope is ScopeKind.PRIVATE and not actor:
            return False, "missing_agent_id"
        existing = self._bindings.get(conversation_id)
        current = (scope, actor, policy_generation)
        if existing is not None:
            prev_scope, prev_actor, prev_gen = existing
            if prev_scope != scope:
                return False, "conversation_scope_mismatch"
            if prev_actor != actor:
                return False, "conversation_agent_mismatch"
            if prev_gen != policy_generation:
                return False, "policy_reclassified_reset_required"
            self._bindings.move_to_end(conversation_id)
            return True, "ok"
        self._bindings[conversation_id] = current
        while len(self._bindings) > self._max_entries:
            self._bindings.popitem(last=False)
        return True, "ok"

    def clear(self) -> None:
        self._bindings.clear()


def _canonical_json_value(value: Any, depth: int = 0) -> Any:
    if depth > 32:
        raise ValueError("Tool arguments too deep.")
    if isinstance(value, Mapping):
        return {
            str(k): _canonical_json_value(v, depth + 1)
            for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_json_value(v, depth + 1) for v in value]
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and -9223372036854775808.0 <= value < 9223372036854775808.0:
            return int(value)
        return value
    return value


def tool_call_fingerprint(tool_name: str, args: Mapping[str, Any] | str | None) -> str:
    """Compute canonical SHA-256 hex digest matching Gateway ConversationPrivacy.ToolCallFingerprint."""
    raw_obj: Mapping[str, Any] | None = None
    if isinstance(args, Mapping):
        raw_obj = args
    elif isinstance(args, str):
        trimmed = args.strip()
        if trimmed:
            try:
                parsed = json.loads(trimmed)
                if isinstance(parsed, Mapping):
                    raw_obj = parsed
            except (TypeError, ValueError):
                raw_obj = None

    clean: dict[str, Any] = {}
    if raw_obj is not None:
        for k, v in raw_obj.items():
            if v is None:
                continue
            val = v
            if isinstance(val, str):
                if val == "":
                    continue
                if (val.startswith("{") and val.endswith("}")) or (val.startswith("[") and val.endswith("]")):
                    try:
                        parsed = json.loads(val)
                        if isinstance(parsed, (dict, list)):
                            val = parsed
                    except (TypeError, ValueError):
                        pass
            clean[str(k)] = val

    canon = _canonical_json_value(clean, 0)
    canon_json = json.dumps(canon, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{tool_name}\n{canon_json}".encode("utf-8")).hexdigest()


class ConversationTaintTracker:
    """Bounded LRU tracking conversations dynamically tainted with private entity access."""

    def __init__(self, max_entries: int = 2048) -> None:
        self._max_entries = max(1, max_entries)
        self._tainted: OrderedDict[str, int] = OrderedDict()

    def mark_tainted(self, conversation_id: str | None, policy_generation: int) -> None:
        if not conversation_id:
            return
        self._tainted[conversation_id] = policy_generation
        self._tainted.move_to_end(conversation_id)
        while len(self._tainted) > self._max_entries:
            self._tainted.popitem(last=False)

    def is_tainted(self, conversation_id: str | None, policy_generation: int) -> bool:
        if not conversation_id:
            return False
        gen = self._tainted.get(conversation_id)
        if gen is None or gen != policy_generation:
            return False
        self._tainted.move_to_end(conversation_id)
        return True

    def clear_conversation(self, conversation_id: str | None) -> None:
        if conversation_id:
            self._tainted.pop(conversation_id, None)

    def clear(self) -> None:
        self._tainted.clear()


class ScopePolicy:
    """Authoritative filter + trust verifier enforcing public/private boundaries."""

    def __init__(self, config: DynamicEntitiesConfig) -> None:
        self.config = config
        self._guard = ConversationIsolationGuard()

    def is_strict_local_caller(self, caller: CallerInfo) -> bool:
        """True only when caller uses a verified strict-local profile against the configured gateway."""
        if (caller.agent_model or "").strip() not in STRICT_PRIVATE_MODELS:
            return False
        if caller.allow_cloud is not False:
            return False
        expected_origin = normalize_url_origin(self.config.gateway_local_url)
        if expected_origin:
            actual_origin = normalize_url_origin(caller.agent_endpoint_url or "")
            if actual_origin != expected_origin:
                return False
        return True

    def is_private_entity(
        self,
        entity_id: str,
        registry_id: str | None = None,
        unique_id: str | None = None,
        labels: Iterable[str] = (),
    ) -> bool:
        if not self.config.config_valid:
            return True
        if entity_id in self.config.quarantined_entity_ids:
            return True
        if self.config.private_label:
            needle = self.config.private_label.casefold()
            if any(str(lb).casefold() == needle for lb in labels):
                return True
        return any(
            ref.matches(entity_id, registry_id=registry_id, unique_id=unique_id)
            for ref in self.config.private_entities
        )

    def is_entity_visible(
        self,
        scope: ScopeKind,
        entity_id: str,
        *,
        exposed: bool,
        user_can_read: bool,
        registry_id: str | None = None,
        unique_id: str | None = None,
        labels: Iterable[str] = (),
    ) -> bool:
        if not self.config.config_valid:
            return False
        if not exposed or not user_can_read:
            return False
        if scope is ScopeKind.PUBLIC:
            return not self.is_private_entity(
                entity_id, registry_id=registry_id, unique_id=unique_id, labels=labels
            )
        return True

    def verify_caller(self, scope: ScopeKind, caller: CallerInfo) -> CallerVerificationResult:
        """Validate caller platform, assistant, API selection, endpoint, strict model, and history isolation."""
        if not self.config.config_valid:
            return CallerVerificationResult(False, self.config.validation_error or "invalid_config", CapabilityState.BLOCKED)
        if not self.config.enabled:
            return CallerVerificationResult(False, "dynamic_entities_disabled", CapabilityState.DISABLED)

        # Reject MCP and non-Ollama / non-conversation callers for both public and private scopes.
        if caller.platform != "ollama":
            return CallerVerificationResult(False, f"rejected_platform:{caller.platform}", CapabilityState.BLOCKED)
        if caller.assistant != "conversation":
            return CallerVerificationResult(False, f"rejected_assistant:{caller.assistant}", CapabilityState.BLOCKED)

        if scope is ScopeKind.PUBLIC:
            if PRIVATE_API_ID in caller.selected_api_ids:
                return CallerVerificationResult(False, "combined_public_private_apis_forbidden", CapabilityState.BLOCKED)
            if self.config.public_agent and caller.agent_id != self.config.public_agent:
                return CallerVerificationResult(False, "unapproved_public_agent", CapabilityState.BLOCKED)
            ok, reason = self._guard.check_and_bind(
                caller.conversation_id, ScopeKind.PUBLIC, caller.agent_id, self.config.policy_generation
            )
            if not ok:
                return CallerVerificationResult(False, reason, CapabilityState.BLOCKED)
            return CallerVerificationResult(True, "ok", CapabilityState.PUBLIC_READY)

        # Strict Private Scope gate
        if not self.config.private_api_enabled:
            return CallerVerificationResult(False, "private_api_disabled", CapabilityState.PRIVATE_UNVERIFIED)
        if not caller.agent_id or not self.config.private_agent or caller.agent_id != self.config.private_agent:
            return CallerVerificationResult(False, "untrusted_or_missing_private_agent", CapabilityState.PRIVATE_UNVERIFIED)
        if not caller.selected_api_ids or any(api_id != PRIVATE_API_ID for api_id in caller.selected_api_ids):
            return CallerVerificationResult(False, "private_agent_must_select_only_private_api", CapabilityState.PRIVATE_UNVERIFIED)
        expected_origin = normalize_url_origin(self.config.gateway_local_url)
        actual_origin = normalize_url_origin(caller.agent_endpoint_url or "")
        if not expected_origin or actual_origin != expected_origin:
            return CallerVerificationResult(False, "gateway_endpoint_mismatch", CapabilityState.PRIVATE_UNVERIFIED)
        if (caller.agent_model or "").strip() not in STRICT_PRIVATE_MODELS:
            return CallerVerificationResult(False, "non_private_model_profile", CapabilityState.PRIVATE_UNVERIFIED)
        if caller.allow_cloud is not False:
            return CallerVerificationResult(False, "private_route_cloud_not_disabled", CapabilityState.PRIVATE_UNVERIFIED)
        if not caller.native_history_partitioned:
            return CallerVerificationResult(False, "ha_chat_log_not_partitioned_by_agent", CapabilityState.PRIVATE_UNVERIFIED)

        ok, reason = self._guard.check_and_bind(
            caller.conversation_id, ScopeKind.PRIVATE, caller.agent_id, self.config.policy_generation
        )
        if not ok:
            return CallerVerificationResult(False, reason, CapabilityState.PRIVATE_UNVERIFIED)
        return CallerVerificationResult(True, "ok", CapabilityState.PRIVATE_READY)

    def reset_isolation(self) -> None:
        self._guard.clear()


def reconcile_private_identities(
    refs: Iterable[PrivateEntityRef],
    current_records: Mapping[str, tuple[str | None, str | None]],
) -> tuple[tuple[PrivateEntityRef, ...], frozenset[str]]:
    """Follow renamed registry entities and quarantine disappeared/recreated identities fail-closed.

    ``current_records`` maps ``entity_id -> (registry_id, unique_id)``.
    """
    by_registry: dict[str, str] = {}
    by_unique: dict[str, str] = {}
    for eid, (reg_id, uniq_id) in current_records.items():
        if reg_id:
            by_registry[reg_id] = eid
        if uniq_id:
            by_unique[uniq_id] = eid

    updated: list[PrivateEntityRef] = []
    quarantined: set[str] = set()
    for ref in refs:
        if ref.registry_id:
            matched_eid = by_registry.get(ref.registry_id)
            if matched_eid:
                uniq = current_records[matched_eid][1] or ref.unique_id
                updated.append(PrivateEntityRef(entity_id=matched_eid, registry_id=ref.registry_id, unique_id=uniq, quarantined=False))
            else:
                # Deleted or recreated with same entity_id: quarantine so a recreated entity cannot leak.
                updated.append(PrivateEntityRef(entity_id=ref.entity_id, registry_id=ref.registry_id, unique_id=ref.unique_id, quarantined=True))
                quarantined.add(ref.entity_id)
        elif ref.unique_id:
            matched_eid = by_unique.get(ref.unique_id)
            if matched_eid:
                updated.append(PrivateEntityRef(entity_id=matched_eid, registry_id=current_records[matched_eid][0], unique_id=ref.unique_id, quarantined=False))
            else:
                updated.append(PrivateEntityRef(entity_id=ref.entity_id, registry_id=None, unique_id=ref.unique_id, quarantined=True))
                quarantined.add(ref.entity_id)
        else:
            if ref.entity_id in current_records:
                updated.append(ref)
            else:
                updated.append(PrivateEntityRef(entity_id=ref.entity_id, quarantined=True))
                quarantined.add(ref.entity_id)
    return tuple(updated), frozenset(quarantined)
