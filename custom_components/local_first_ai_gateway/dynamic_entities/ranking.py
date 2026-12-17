"""Deterministic multilingual retrieval and ambiguity resolution for dynamic entities."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata

from .index import EntityRecord, IndexSnapshot

MAX_QUERY_CHARS = 256
MAX_QUERY_TOKENS = 16
MAX_FILTER_CHARS = 96

# Multilingual German + English domain / device-class synonyms mapped to canonical tokens.
# Core Home Assistant domain & device-class multilingual equivalents only (DE/EN).
SYNONYM_GROUPS: dict[str, tuple[str, ...]] = {
    "light": ("light", "lights", "lamp", "lamps", "lampe", "lampen", "licht", "lichter", "beleuchtung", "leuchte", "leuchten"),
    "switch": ("switch", "switches", "plug", "plugs", "outlet", "schalter", "steckdose", "steckdosen"),
    "climate": ("climate", "thermostat", "thermostate", "heater", "heating", "hvac", "heizung", "temperaturregler", "klimaanlage"),
    "cover": ("cover", "covers", "blind", "blinds", "shutter", "shutters", "rollladen", "rollo", "rollos", "jalousie", "jalousien", "markise"),
    "fan": ("fan", "fans", "ventilator", "ventilatoren", "luefter", "lufter"),
    "sensor": ("sensor", "sensors", "sensoren", "fuehler", "messer"),
    "binary_sensor": ("binary_sensor", "window", "windows", "fenster", "door", "doors", "tuer", "tuere", "motion", "bewegung", "contact", "kontakt", "open", "offen"),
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

# Minimal syntactic stopwords (articles, prepositions, pronouns, conjunctions — never domain nouns).
STOPWORDS = frozenset({
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem", "einer",
    "im", "in", "am", "an", "auf", "bei", "mit", "zu", "zum", "zur", "von",
    "welche", "welcher", "welches", "wie", "wo", "was", "ist", "sind", "war",
    "es", "oder", "und", "auch", "aber", "denn", "the", "a", "an", "is", "are",
    "were", "what", "which", "where", "on", "at", "to", "for", "of", "my", "all",
    "and", "or", "alle",
})

_UNASSIGNED_AREA_TOKENS = frozenset({"unassigned", "ohne bereich", "none", "unzugewiesen", "kein bereich"})
_GLOBAL_AREA_TOKENS = frozenset({"all", "alle", "home", "zuhause", "haus", "house", "*"})
_GLOBAL_DOMAIN_TOKENS = frozenset({"all", "any", "alle", "*"})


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


def fold_de_ascii(value: str) -> str:
    return normalize_text(value)


def tokenize(value: str, *, max_tokens: int = MAX_QUERY_TOKENS, strip_stopwords: bool = False) -> tuple[str, ...]:
    norm = normalize_text(value)
    raw = _NON_WORD_RE.sub(" ", norm).split()
    tokens = [tok for tok in raw if tok and (not strip_stopwords or tok not in STOPWORDS)]
    if not tokens and raw:
        tokens = [tok for tok in raw if tok]
    return tuple(tokens)[:max_tokens]


def _edit_distance_bounded(a: str, b: str, limit: int) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr.append(val)
            if val < row_min:
                row_min = val
        if row_min > limit:
            return limit + 1
        prev = curr
    return prev[-1]


def _fuzzy_token_match(query_tok: str, cand_tokens: tuple[str, ...]) -> bool:
    qlen = len(query_tok)
    if qlen < 4:
        return False
    max_dist = 1 if qlen <= 6 else 2
    for ct in cand_tokens:
        if ct.startswith(query_tok) or query_tok.startswith(ct):
            if len(ct) >= 3:
                return True
        if abs(len(ct) - qlen) <= max_dist and _edit_distance_bounded(query_tok, ct, max_dist) <= max_dist:
            return True
    return False


@dataclass(frozen=True, slots=True)
class RankedEntity:
    record: EntityRecord
    score: float
    match_kind: str
    fuzzy_used: bool


@dataclass(frozen=True, slots=True)
class SearchResult:
    matches: tuple[RankedEntity, ...]
    ambiguous: bool
    has_more: bool
    next_cursor: str | None
    total_visible_matched: int

    def page(self, limit: int, cursor: str | None) -> SearchResult:
        try:
            size = max(1, min(20, int(limit)))
        except (TypeError, ValueError):
            size = 8
        offset = cursor_offset(cursor)
        end = offset + size
        more = end < len(self.matches)
        return SearchResult(
            self.matches[offset:end], self.ambiguous, more,
            str(end) if more else None, self.total_visible_matched,
        )


def cursor_offset(cursor: str | None) -> int:
    try:
        return max(0, int(cursor or 0))
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True, slots=True)
class TargetResolution:
    resolved: tuple[EntityRecord, ...]
    ambiguous: bool
    candidates: tuple[EntityRecord, ...]
    error: str | None
    used_group: bool = False


def has_specific_area(area: str | None) -> bool:
    norm = normalize_text((area or "")[:MAX_FILTER_CHARS])
    return bool(norm) and norm not in _GLOBAL_AREA_TOKENS


def has_specific_domain(domain: str | None) -> bool:
    """Reject filters that would match every domain."""
    norm = normalize_text((domain or "")[:MAX_FILTER_CHARS])
    return bool(norm) and norm not in _GLOBAL_DOMAIN_TOKENS


def _matches_domain_filter(rec: EntityRecord, domain_filter: str | None) -> bool:
    if not domain_filter:
        return True
    norm = normalize_text(domain_filter[:MAX_FILTER_CHARS])
    if not norm or norm in _GLOBAL_DOMAIN_TOKENS:
        return True
    canon = _TOKEN_TO_CANONICAL.get(norm, norm)
    return normalize_text(rec.domain) == canon or normalize_text(rec.domain) == norm


def _matches_device_class_filter(rec: EntityRecord, dc_filter: str | None) -> bool:
    if not dc_filter:
        return True
    norm = normalize_text(dc_filter[:MAX_FILTER_CHARS])
    if not norm or norm in _GLOBAL_DOMAIN_TOKENS:
        return True
    canon = _TOKEN_TO_CANONICAL.get(norm, norm)
    dc = normalize_text(rec.device_class or "")
    return bool(dc) and (dc == norm or dc == canon)


def _matches_area_filter(rec: EntityRecord, area_filter: str | None) -> bool:
    if not area_filter:
        return True
    norm = normalize_text(area_filter[:MAX_FILTER_CHARS])
    if not norm or norm in _GLOBAL_AREA_TOKENS:
        return True
    if norm in _UNASSIGNED_AREA_TOKENS:
        return not (rec.area_id or rec.area_name)
    candidates = [rec.area_id or "", rec.area_name or "", *rec.area_aliases]
    return any(normalize_text(c) == norm or (norm and norm in normalize_text(c)) for c in candidates if c)


def _matches_floor_filter(rec: EntityRecord, floor_filter: str | None) -> bool:
    if not floor_filter:
        return True
    norm = normalize_text(floor_filter[:MAX_FILTER_CHARS])
    candidates = [rec.floor_id or "", rec.floor_name or "", *rec.floor_aliases]
    return any(normalize_text(c) == norm or (norm and norm in normalize_text(c)) for c in candidates if c)


def _trigram_set(text: str) -> set[str]:
    cleaned = f" {normalize_text(text)} "
    if len(cleaned) < 3:
        return set()
    return {cleaned[i : i + 3] for i in range(len(cleaned) - 2)}


def _trigram_similarity(query_grams: set[str], rec: EntityRecord) -> float:
    if not query_grams:
        return 0.0
    cand_text = " ".join(
        part
        for part in (
            rec.name,
            rec.device_name or "",
            *rec.aliases,
            rec.area_name or "",
            rec.platform or "",
            rec.translation_key or "",
            rec.entity_id.replace(".", " ").replace("_", " "),
        )
        if part
    )
    cand_grams = _trigram_set(cand_text)
    if not cand_grams:
        return 0.0
    overlap = len(query_grams & cand_grams)
    if overlap == 0:
        return 0.0
    return overlap / max(1, min(len(query_grams), len(cand_grams)))


def _score_record(
    rec: EntityRecord,
    norm_query: str,
    query_tokens: tuple[str, ...],
    *,
    field_tokens: Callable[[str], tuple[str, ...]],
    satellite_area_id: str | None,
    presence_area_id: str | None,
    allow_partial: bool = True,
) -> RankedEntity | None:
    if not norm_query:
        # Filter-only listing (e.g. "all lights in kitchen")
        score = 10.0
        if satellite_area_id and rec.area_id == satellite_area_id:
            score += 2.0
        elif presence_area_id and rec.area_id == presence_area_id:
            score += 1.0
        return RankedEntity(rec, score, "filter", False)

    eid_norm = normalize_text(rec.entity_id)
    name_norm = normalize_text(rec.name)
    alias_norms = tuple(normalize_text(a) for a in rec.aliases if a)

    # Exact entity ID / exact name / exact alias
    if norm_query == eid_norm:
        return RankedEntity(rec, 1000.0, "exact_id", False)
    exact_text = False
    match_kind = "token"
    base = 0.0
    if norm_query == name_norm:
        base = 800.0
        exact_text = True
        match_kind = "exact_name"
    elif norm_query in alias_norms:
        base = 760.0
        exact_text = True
        match_kind = "exact_alias"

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
    cand_tokens = tuple(dict.fromkeys(tok for text in field_texts if text for tok in field_tokens(text)))
    cand_canons = {_TOKEN_TO_CANONICAL[ct] for ct in cand_tokens if ct in _TOKEN_TO_CANONICAL}
    name_tokens = {token for text in (rec.name, rec.device_name, *rec.aliases) if text
                   for token in field_tokens(text)[:MAX_QUERY_TOKENS]}
    area_tokens = {token for text in (rec.area_name, *rec.area_aliases) if text
                   for token in field_tokens(text)[:MAX_QUERY_TOKENS]}

    if not exact_text:
        matched = 0
        fuzzy_used = False
        name_hits = 0
        area_hits = 0
        for qt in query_tokens:
            q_canon = _TOKEN_TO_CANONICAL.get(qt)
            if qt in name_tokens or (q_canon and q_canon in name_tokens):
                matched += 1
                name_hits += 1
            elif qt in area_tokens or (q_canon and q_canon == normalize_text(rec.domain)):
                matched += 1
                if qt in area_tokens:
                    area_hits += 1
            elif qt in cand_tokens or (q_canon and q_canon in cand_canons) or (
                len(qt) >= 3 and (qt in eid_norm or any(qt in ct or (len(ct) >= 5 and (qt.startswith(ct) or qt.endswith(ct))) for ct in cand_tokens))
            ):
                matched += 1
            elif q_canon and (
                normalize_text(rec.domain) == q_canon
                or normalize_text(rec.device_class or "") == q_canon
            ):
                matched += 1
            elif _fuzzy_token_match(qt, cand_tokens):
                matched += 1
                fuzzy_used = True

        if matched == 0:
            return None
        if allow_partial:
            min_required = 1
        else:
            # A room or domain token alone cannot authorize a different named target.
            min_required = len(query_tokens)
        if matched < min_required:
            return None

        coverage = matched / max(1, len(query_tokens))
        base = 300.0 * coverage + 40.0 * name_hits + 25.0 * area_hits
        if coverage == 1.0:
            base += 100.0
        if fuzzy_used:
            base -= 40.0
            match_kind = "fuzzy"
        if norm_query in name_norm:
            base += 60.0
            match_kind = "partial_name" if not fuzzy_used else match_kind
    else:
        fuzzy_used = False

    # Contextual room hints remain strictly secondary to explicit name/area matches.
    if satellite_area_id and rec.area_id == satellite_area_id:
        base += 12.0
    elif presence_area_id and rec.area_id == presence_area_id:
        base += 6.0

    if rec.available:
        base += 1.0

    return RankedEntity(rec, base, match_kind, fuzzy_used)


def search_entities(
    snapshot: IndexSnapshot,
    *,
    is_visible: Callable[[EntityRecord], bool],
    query: str = "",
    area: str | None = None,
    floor: str | None = None,
    domain: str | None = None,
    device_class: str | None = None,
    limit: int = 8,
    cursor: str | None = None,
    satellite_area_id: str | None = None,
    presence_area_id: str | None = None,
    allow_partial: bool = True,
) -> SearchResult:
    """Rank the visible entities, then return a bounded page."""
    ranked = rank_entities(
        snapshot, is_visible=is_visible, query=query, area=area, floor=floor,
        domain=domain, device_class=device_class, satellite_area_id=satellite_area_id,
        presence_area_id=presence_area_id, allow_partial=allow_partial,
    )
    return ranked.page(limit, cursor)


def rank_entities(
    snapshot: IndexSnapshot,
    *,
    is_visible: Callable[[EntityRecord], bool],
    query: str = "",
    area: str | None = None,
    floor: str | None = None,
    domain: str | None = None,
    device_class: str | None = None,
    satellite_area_id: str | None = None,
    presence_area_id: str | None = None,
    allow_partial: bool = True,
    strict_device_class: bool = False,
) -> SearchResult:
    """Rank once so callers can apply authorization and live filters before paging."""
    norm_query = normalize_text(query)
    query_tokens = tokenize(query, strip_stopwords=True)

    # Ignore ungrounded device_class (e.g. LLM guessing device_class="ping") when query exists.
    effective_dc = device_class
    if effective_dc and norm_query and not strict_device_class:
        if not any(_matches_device_class_filter(rec, effective_dc) for rec in snapshot.sorted_records if is_visible(rec)):
            effective_dc = None

    # Reuse repeated area, device and domain tokens only within this lookup.
    @lru_cache(maxsize=256)
    def field_tokens(value: str) -> tuple[str, ...]:
        return tokenize(value, max_tokens=32)

    scored: list[RankedEntity] = []
    filtered: list[EntityRecord] = []
    # Pre-filter strictly by live visibility and structural constraints before scoring/counting.
    for rec in snapshot.sorted_records:
        if not is_visible(rec):
            continue
        if not _matches_domain_filter(rec, domain):
            continue
        if not _matches_device_class_filter(rec, effective_dc):
            continue
        if not _matches_area_filter(rec, area):
            continue
        if not _matches_floor_filter(rec, floor):
            continue
        filtered.append(rec)
        ranked = _score_record(
            rec,
            norm_query,
            query_tokens,
            field_tokens=field_tokens,
            satellite_area_id=satellite_area_id,
            presence_area_id=presence_area_id,
            allow_partial=allow_partial,
        )
        if ranked is not None:
            scored.append(ranked)

    # Zero-hit morphological fallback via character trigrams on read-only queries.
    if not scored and allow_partial and norm_query and len(norm_query) >= 4:
        q_grams = _trigram_set(" ".join(query_tokens) or norm_query)
        for rec in filtered:
            sim = _trigram_similarity(q_grams, rec)
            if sim >= 0.35:
                bonus = 12.0 if (satellite_area_id and rec.area_id == satellite_area_id) else (6.0 if (presence_area_id and rec.area_id == presence_area_id) else 0.0)
                avail_bonus = 1.0 if rec.available else 0.0
                scored.append(RankedEntity(rec, 120.0 * sim + bonus + avail_bonus, "trigram", True))

    scored.sort(key=lambda item: (-item.score, item.record.name.casefold(), item.record.entity_id))

    ambiguous = False
    if len(scored) > 1 and norm_query:
        first, second = scored[0], scored[1]
        if first.match_kind in ("exact_id",):
            ambiguous = False
        elif abs(first.score - second.score) <= 20.0:
            ambiguous = True
        elif first.match_kind == "exact_name" and second.match_kind == "exact_name":
            # Same-named devices in different rooms stay ambiguous unless explicit area was given.
            ambiguous = not bool(area or floor)

    return SearchResult(tuple(scored), ambiguous, False, None, len(scored))


_SLUG_STRIP_RE = re.compile(r"[^a-z0-9]+")


def _entity_id_slug(entity_id: str) -> tuple[str, str] | None:
    """Return ``(domain, alphanumeric_slug)`` for a well-formed entity_id."""
    parts = normalize_text(entity_id).split(".", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    slug = _SLUG_STRIP_RE.sub("", parts[1])
    return (parts[0], slug) if slug else None


def resolve_entity_id_relaxed(
    snapshot: IndexSnapshot,
    eid: str,
    *,
    is_visible: Callable[[EntityRecord], bool],
) -> EntityRecord | None:
    """Resolve an explicit entity_id strictly first, then by unique visible same-domain slug.

    Recovers underscore/separator typos (e.g. ``light.living_room_floor`` ->
    ``light.livingroom_floor``) without crossing domains, leaking private/hidden
    entities, or guessing when multiple visible entities share a normalized slug.
    """
    exact = snapshot.records_by_id.get(eid)
    if exact is not None:
        return exact if is_visible(exact) else None
    parsed = _entity_id_slug(eid)
    if parsed is None:
        return None
    domain, slug = parsed
    matched: EntityRecord | None = None
    for rec in snapshot.sorted_records:
        if rec.domain != domain or not is_visible(rec):
            continue
        rec_parsed = _entity_id_slug(rec.entity_id)
        if rec_parsed is not None and rec_parsed[1] == slug:
            if matched is not None:
                return None
            matched = rec
    return matched


def resolve_action_targets(
    snapshot: IndexSnapshot,
    *,
    is_visible: Callable[[EntityRecord], bool],
    is_private_or_unauthorized_id: Callable[[str], bool],
    target_ids: tuple[str, ...] = (),
    query: str | None = None,
    area: str | None = None,
    floor: str | None = None,
    domain: str | None = None,
    group_intent: bool = False,
    target_limit: int = 20,
    satellite_area_id: str | None = None,
    presence_area_id: str | None = None,
) -> TargetResolution:
    """Resolve explicit IDs or selector safely for a mutating command."""
    if target_ids:
        resolved: list[EntityRecord] = []
        seen: set[str] = set()
        for raw_id in target_ids:
            eid = str(raw_id).strip()
            rec = resolve_entity_id_relaxed(snapshot, eid, is_visible=is_visible)
            if rec is None:
                return TargetResolution((), False, (), "not_found_or_unauthorized")
            if rec.entity_id in seen:
                continue
            seen.add(rec.entity_id)
            if rec.is_group and any(is_private_or_unauthorized_id(mid) for mid in rec.group_member_ids):
                return TargetResolution((), False, (), "not_found_or_unauthorized")
            resolved.append(rec)
        if len(resolved) > target_limit:
            return TargetResolution((), False, tuple(resolved[:target_limit]), "target_limit_exceeded", used_group=len(resolved) > 1)
        return TargetResolution(tuple(resolved), False, tuple(resolved), None, used_group=len(resolved) > 1)

    if group_intent:
        if not area and not floor and not (domain and (query or "").strip()):
            return TargetResolution((), False, (), "group_scope_too_broad", used_group=True)
        ranked = rank_entities(
            snapshot,
            is_visible=is_visible,
            query=query or "",
            area=area,
            floor=floor,
            domain=domain,
            satellite_area_id=satellite_area_id,
            presence_area_id=presence_area_id,
            allow_partial=False,
        )
        targets = tuple(m.record for m in ranked.matches)
        if any(m.fuzzy_used for m in ranked.matches):
            return TargetResolution(
                (), True, targets[:target_limit], "ambiguous_or_fuzzy_clarification_required", used_group=True
            )
        if not targets:
            return TargetResolution((), False, (), "not_found_or_unauthorized", used_group=True)
        if len(targets) > target_limit:
            return TargetResolution((), False, targets[:target_limit], "target_limit_exceeded", used_group=True)
        for rec in targets:
            if rec.is_group and any(is_private_or_unauthorized_id(mid) for mid in rec.group_member_ids):
                return TargetResolution((), False, (), "not_found_or_unauthorized", used_group=True)
        return TargetResolution(targets, False, targets, None, used_group=True)

    # Singular selector: reject fuzzy or presence-only disambiguation for mutations.
    if not (query or "").strip():
        return TargetResolution((), False, (), "missing_target_selector")
    res = search_entities(
        snapshot,
        is_visible=is_visible,
        query=query or "",
        area=area,
        floor=floor,
        domain=domain,
        limit=8,
        satellite_area_id=satellite_area_id,
        presence_area_id=presence_area_id,
        allow_partial=False,
    )
    if not res.matches:
        return TargetResolution((), False, (), "not_found_or_unauthorized")
    top = res.matches[0]
    if top.fuzzy_used:
        return TargetResolution((), True, tuple(m.record for m in res.matches), "ambiguous_or_fuzzy_clarification_required")
    if res.ambiguous or (len(res.matches) > 1 and abs(res.matches[0].score - res.matches[1].score) <= 20.0):
        return TargetResolution((), True, tuple(m.record for m in res.matches), "ambiguous_clarification_required")
    rec = top.record
    if rec.is_group and any(is_private_or_unauthorized_id(mid) for mid in rec.group_member_ids):
        return TargetResolution((), False, (), "not_found_or_unauthorized")
    return TargetResolution((rec,), False, (rec,), None, used_group=False)
