"""Immutable metadata snapshot index with coalesced rebuilds and zero permission/state coupling."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
import re
import time
import unicodedata

MAX_INDEX_ENTITIES = 25_000
MAX_QUERY_CHARS = 256
MAX_QUERY_TOKENS = 16

SYNONYM_GROUPS: dict[str, tuple[str, ...]] = {
    "light": ("light", "lights", "lamp", "lamps", "lampe", "lampen", "licht", "lichter", "beleuchtung", "leuchte", "leuchten"),
    "switch": ("switch", "switches", "plug", "plugs", "outlet", "schalter", "steckdose", "steckdosen"),
    "climate": ("climate", "thermostat", "thermostate", "heater", "heating", "hvac", "heizung", "temperaturregler", "klimaanlage"),
    "cover": ("cover", "covers", "blind", "blinds", "shutter", "shutters", "rollladen", "rollo", "rollos", "jalousie", "jalousien", "markise"),
    "fan": ("fan", "fans", "ventilator", "ventilatoren", "luefter", "lufter"),
    "sensor": ("sensor", "sensors", "sensoren", "fuehler", "messer"),
    "binary_sensor": ("binary_sensor",),
    "window": ("window", "windows", "fenster"),
    "door": ("door", "doors", "tuer", "tuere", "tueren"),
    "motion": ("motion", "bewegung", "bewegungsmelder", "presence", "praesenz", "occupancy", "anwesenheit"),
    "opening": ("opening", "contact", "kontakt", "open", "offen"),
    "temperature": ("temperature", "temp", "temperatur", "warm", "kaelte", "grad"),
    "humidity": ("humidity", "feuchtigkeit", "luftfeuchtigkeit"),
    "battery": ("battery", "batterie", "batterien", "akku", "akkus"),
    "media_player": ("media_player", "media", "tv", "television", "speaker", "fernseher", "lautsprecher", "musik"),
    "scene": ("scene", "scenes", "szene", "szenen"),
    "script": ("script", "scripts", "skript", "skripte"),
    "vacuum": ("vacuum", "staubsauger", "saugroboter"),
}

_TOKEN_TO_CANONICAL: dict[str, str] = {}
for _canon, _words in SYNONYM_GROUPS.items():
    for _w in _words:
        _TOKEN_TO_CANONICAL[_w] = _canon

_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)
_COMPACT_STRIP_RE = re.compile(r"[^a-z0-9]+")
_REPEAT_CHAR_RE = re.compile(r"(.)\1+")

_PHONETIC_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("sch", "s"),
    ("sh", "s"),
    ("ch", "k"),
    ("ck", "k"),
    ("ph", "f"),
    ("th", "t"),
    ("qu", "k"),
    ("gh", ""),
    ("tz", "s"),
    ("ts", "s"),
    ("ae", "e"),
    ("oe", "o"),
    ("ue", "u"),
    ("ou", "u"),
    ("oo", "u"),
    ("ew", "u"),
    ("eu", "o"),
    ("au", "o"),
    ("ie", "i"),
    ("ei", "i"),
    ("ai", "i"),
    ("ee", "i"),
    ("ea", "i"),
    ("yu", "u"),
    ("ju", "u"),
)
_PHONETIC_CHAR_MAP = str.maketrans({
    "h": "",
    "p": "b",
    "d": "t",
    "g": "k",
    "v": "f",
    "w": "f",
    "z": "s",
    "c": "s",
    "y": "i",
    "j": "i",
})


def normalize_text(value: str) -> str:
    """Normalize text deterministically with NFKC, casefold, and German transliteration."""
    clipped = value[:MAX_QUERY_CHARS]
    text = unicodedata.normalize("NFKC", clipped).casefold()
    text = (
        text.replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("ß", "ss")
    )
    return text.strip()


def compact_text(norm: str) -> str:
    """Strip word separators and punctuation from normalized text."""
    return _COMPACT_STRIP_RE.sub("", norm)


def phonetic_key(norm: str) -> str:
    """Compute a conservative German/English phonetic skeleton for ASR matching."""
    text = compact_text(norm)
    if len(text) < 3:
        return ""
    for src, dst in _PHONETIC_REPLACEMENTS:
        if src in text:
            text = text.replace(src, dst)
    text = text.translate(_PHONETIC_CHAR_MAP)
    text = _REPEAT_CHAR_RE.sub(r"\1", text)
    return text


def _tokenize_raw(value: str, max_tokens: int = 32) -> tuple[str, ...]:
    norm = normalize_text(value)
    return tuple(tok for tok in _NON_WORD_RE.sub(" ", norm).split() if tok)[:max_tokens]


def _entity_id_slug_from_norm(eid_norm: str) -> tuple[str, str] | None:
    parts = eid_norm.split(".", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    slug = _COMPACT_STRIP_RE.sub("", parts[1])
    return (parts[0], slug) if slug else None


@dataclass(frozen=True, slots=True)
class RecordSearchMeta:
    """Precomputed, permission-independent normalized metadata for fast lookup."""

    eid_norm: str
    domain_norm: str
    device_class_norm: str
    name_norm: str
    name_compact: str
    name_phonetic: str
    alias_norms: tuple[str, ...]
    alias_compacts: frozenset[str]
    alias_phonetics: tuple[tuple[str, str], ...]
    area_norms: tuple[str, ...]
    floor_norms: tuple[str, ...]
    cand_tokens: tuple[str, ...]
    cand_token_set: frozenset[str]
    cand_canons: frozenset[str]
    name_tokens: frozenset[str]
    area_tokens: frozenset[str]
    entity_id_slug: tuple[str, str] | None


def build_record_search_meta(rec: EntityRecord) -> RecordSearchMeta:
    """Precompute normalized tokens and phonetic keys once per immutable EntityRecord."""
    eid_norm = normalize_text(rec.entity_id)
    domain_norm = normalize_text(rec.domain)
    device_class_norm = normalize_text(rec.device_class or "")
    name_norm = normalize_text(rec.name)
    name_compact = compact_text(name_norm)
    name_phonetic = phonetic_key(name_norm)
    alias_norms = tuple(normalize_text(a) for a in rec.aliases if a)
    alias_compacts_list = [compact_text(a) for a in alias_norms]
    alias_compacts = frozenset(c for c in alias_compacts_list if c)
    alias_phonetics = tuple(
        (ac, ap)
        for a, ac in zip(alias_norms, alias_compacts_list)
        if ac and (ap := phonetic_key(a))
    )
    area_norms = tuple(
        normalize_text(c)
        for c in (rec.area_id or "", rec.area_name or "", *rec.area_aliases)
        if c
    )
    floor_norms = tuple(
        normalize_text(c)
        for c in (rec.floor_id or "", rec.floor_name or "", *rec.floor_aliases)
        if c
    )
    field_texts = (
        rec.name,
        rec.device_name or "",
        *rec.aliases,
        rec.area_name or "",
        *rec.area_aliases,
        rec.floor_name or "",
        *rec.floor_aliases,
        rec.domain,
        rec.device_class or "",
        (rec.platform or "").replace("_", " "),
        (rec.translation_key or "").replace("_", " "),
        *rec.labels,
        rec.entity_id.replace(".", " ").replace("_", " "),
    )
    cand_tokens = tuple(dict.fromkeys(tok for text in field_texts if text for tok in _tokenize_raw(text, 32)))
    cand_token_set = frozenset(cand_tokens)
    cand_canons = frozenset(_TOKEN_TO_CANONICAL[ct] for ct in cand_tokens if ct in _TOKEN_TO_CANONICAL)
    name_tokens = frozenset(
        tok
        for text in (rec.name, rec.device_name, *rec.aliases)
        if text
        for tok in _tokenize_raw(text, MAX_QUERY_TOKENS)
    )
    area_tokens = frozenset(
        tok
        for text in (rec.area_name, *rec.area_aliases)
        if text
        for tok in _tokenize_raw(text, MAX_QUERY_TOKENS)
    )
    return RecordSearchMeta(
        eid_norm=eid_norm,
        domain_norm=domain_norm,
        device_class_norm=device_class_norm,
        name_norm=name_norm,
        name_compact=name_compact,
        name_phonetic=name_phonetic,
        alias_norms=alias_norms,
        alias_compacts=alias_compacts,
        alias_phonetics=alias_phonetics,
        area_norms=area_norms,
        floor_norms=floor_norms,
        cand_tokens=cand_tokens,
        cand_token_set=cand_token_set,
        cand_canons=cand_canons,
        name_tokens=name_tokens,
        area_tokens=area_tokens,
        entity_id_slug=_entity_id_slug_from_norm(eid_norm),
    )


@dataclass(frozen=True, slots=True)
class EntityRecord:
    """Immutable metadata catalog entry for a Home Assistant entity."""

    entity_id: str
    domain: str
    name: str
    aliases: tuple[str, ...] = ()
    device_class: str | None = None
    capabilities: tuple[str, ...] = ()
    area_id: str | None = None
    area_name: str | None = None
    area_aliases: tuple[str, ...] = ()
    floor_id: str | None = None
    floor_name: str | None = None
    floor_aliases: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    available: bool = True
    registry_id: str | None = None
    unique_id: str | None = None
    source: str = "registry"  # "registry" or "state_only"
    is_group: bool = False
    group_member_ids: tuple[str, ...] = ()
    device_id: str | None = None
    device_name: str | None = None
    bridge_id: str | None = None
    platform: str | None = None
    translation_key: str | None = None
    label_ids: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class IndexSnapshot:
    """Atomic immutable catalog snapshot."""

    generation: int
    built_at_monotonic: float
    build_ms: float
    records_by_id: dict[str, EntityRecord]
    sorted_records: tuple[EntityRecord, ...]
    truncated: bool = False
    search_meta: dict[str, RecordSearchMeta] = field(default_factory=dict, repr=False, compare=False)
    slug_index: dict[tuple[str, str], tuple[EntityRecord, ...]] = field(default_factory=dict, repr=False, compare=False)

    def all_members_match(self, root: EntityRecord, check: Callable[[EntityRecord], bool]) -> bool:
        """Check the entity and its nested groups. Reject missing members and cycles."""
        if not root.is_group:
            return check(root)
        pending = [(root, False)]
        active: set[str] = set()
        done: set[str] = set()
        while pending:
            rec, leaving = pending.pop()
            if leaving:
                active.remove(rec.entity_id)
                done.add(rec.entity_id)
                continue
            if rec.entity_id in done:
                continue
            if rec.entity_id in active or not check(rec):
                return False
            active.add(rec.entity_id)
            pending.append((rec, True))
            if rec.is_group:
                for eid in rec.group_member_ids:
                    member = self.records_by_id.get(eid)
                    if member is None:
                        return False
                    pending.append((member, False))
        return True


class EntityMetadataIndex:
    """Thread-safe/event-loop-safe immutable snapshot index with debounced rebuild coalescing."""

    def __init__(
        self,
        loader: Callable[[], Iterable[EntityRecord]],
        *,
        debounce_seconds: float = 0.05,
        max_entities: int = MAX_INDEX_ENTITIES,
    ) -> None:
        self._loader = loader
        self._debounce_seconds = max(0.0, debounce_seconds)
        self._max_entities = max(1, max_entities)
        self._snapshot: IndexSnapshot | None = None
        self._generation = 0
        self._rebuild_lock = asyncio.Lock()
        self._rebuild_failures = 0
        self._last_error: str | None = None
        self._pending_task: asyncio.Task[IndexSnapshot] | None = None
        self._dirty = False

    @property
    def snapshot(self) -> IndexSnapshot | None:
        return self._snapshot

    @property
    def rebuild_failures(self) -> int:
        return self._rebuild_failures

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def age_seconds(self, now_monotonic: float | None = None) -> float | None:
        snap = self._snapshot
        if snap is None:
            return None
        now = time.monotonic() if now_monotonic is None else now_monotonic
        return max(0.0, now - snap.built_at_monotonic)

    def rebuild_sync(self) -> IndexSnapshot:
        """Build and atomically swap a new snapshot synchronously (for pure callers/startup)."""
        started = time.perf_counter()
        try:
            deduped: dict[str, EntityRecord] = {}
            truncated = False
            for rec in self._loader():
                if len(deduped) >= self._max_entities and rec.entity_id not in deduped:
                    truncated = True
                    break
                deduped[rec.entity_id] = rec
            ordered: tuple[EntityRecord, ...] = tuple(
                sorted(deduped.values(), key=lambda r: (r.name.casefold(), r.entity_id))
            )
            prev_snap = self._snapshot
            prev_records = prev_snap.records_by_id if prev_snap is not None else {}
            prev_meta = prev_snap.search_meta if prev_snap is not None else {}
            search_meta: dict[str, RecordSearchMeta] = {}
            slug_buckets: dict[tuple[str, str], list[EntityRecord]] = {}
            for rec in ordered:
                cached = prev_meta.get(rec.entity_id)
                if cached is not None and prev_records.get(rec.entity_id) == rec:
                    meta = cached
                else:
                    meta = build_record_search_meta(rec)
                search_meta[rec.entity_id] = meta
                if meta.entity_id_slug is not None:
                    slug_buckets.setdefault(meta.entity_id_slug, []).append(rec)
            slug_index = {k: tuple(v) for k, v in slug_buckets.items()}
            self._generation += 1
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            snap = IndexSnapshot(
                generation=self._generation,
                built_at_monotonic=time.monotonic(),
                build_ms=elapsed_ms,
                records_by_id=deduped,
                sorted_records=ordered,
                truncated=truncated,
                search_meta=search_meta,
                slug_index=slug_index,
            )
            self._snapshot = snap
            self._last_error = None
            self._dirty = False
            return snap
        except Exception as err:  # noqa: BLE001
            self._rebuild_failures += 1
            self._last_error = type(err).__name__
            raise

    async def async_rebuild_now(self) -> IndexSnapshot:
        """Rebuild and swap snapshot atomically under lock."""
        async with self._rebuild_lock:
            return self.rebuild_sync()

    def schedule_rebuild(self, loop: asyncio.AbstractEventLoop | None = None) -> asyncio.Task[IndexSnapshot] | None:
        """Mark dirty and coalesce overlapping registry/exposure invalidation events."""
        self._dirty = True
        if self._pending_task is not None and not self._pending_task.done():
            return self._pending_task
        target_loop = loop
        if target_loop is None:
            try:
                target_loop = asyncio.get_running_loop()
            except RuntimeError:
                return None
        self._pending_task = target_loop.create_task(self._debounced_rebuild())
        return self._pending_task

    async def _debounced_rebuild(self) -> IndexSnapshot:
        if self._debounce_seconds > 0:
            await asyncio.sleep(self._debounce_seconds)
        return await self.async_rebuild_now()

    def invalidate(self) -> None:
        self._dirty = True
        self._snapshot = None

    def known_area_ids(self) -> frozenset[str]:
        snap = self._snapshot
        if snap is None:
            return frozenset()
        return frozenset(r.area_id for r in snap.sorted_records if r.area_id)
