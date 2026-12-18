"""Deterministic multilingual retrieval and ambiguity resolution for dynamic entities."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re

from .index import (
    EntityRecord,
    IndexSnapshot,
    MAX_QUERY_CHARS,
    MAX_QUERY_TOKENS,
    RecordSearchMeta,
    SYNONYM_GROUPS,
    _NON_WORD_RE,
    _TOKEN_TO_CANONICAL,
    build_record_search_meta,
    compact_text,
    normalize_text,
    phonetic_key,
)

MAX_FILTER_CHARS = 96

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


def _parse_domain_filter(domain_filter: str | None) -> tuple[str, str] | None:
    if not domain_filter:
        return None
    norm = normalize_text(domain_filter[:MAX_FILTER_CHARS])
    if not norm or norm in _GLOBAL_DOMAIN_TOKENS:
        return None
    return norm, _TOKEN_TO_CANONICAL.get(norm, norm)


def _parse_dc_filter(dc_filter: str | None) -> tuple[str, str] | None:
    if not dc_filter:
        return None
    norm = normalize_text(dc_filter[:MAX_FILTER_CHARS])
    if not norm or norm in _GLOBAL_DOMAIN_TOKENS:
        return None
    return norm, _TOKEN_TO_CANONICAL.get(norm, norm)


def _parse_area_filter(area_filter: str | None) -> tuple[str, bool] | None:
    if not area_filter:
        return None
    norm = normalize_text(area_filter[:MAX_FILTER_CHARS])
    if not norm or norm in _GLOBAL_AREA_TOKENS:
        return None
    return norm, norm in _UNASSIGNED_AREA_TOKENS


def _parse_floor_filter(floor_filter: str | None) -> str | None:
    if not floor_filter:
        return None
    norm = normalize_text(floor_filter[:MAX_FILTER_CHARS])
    return norm or None


def _matches_domain_filter(rec: EntityRecord, domain_filter: str | None, meta: RecordSearchMeta | None = None) -> bool:
    parsed = _parse_domain_filter(domain_filter)
    if parsed is None:
        return True
    norm, canon = parsed
    rec_dom = meta.domain_norm if meta is not None else normalize_text(rec.domain)
    return rec_dom == canon or rec_dom == norm


def _matches_device_class_filter(rec: EntityRecord, dc_filter: str | None, meta: RecordSearchMeta | None = None) -> bool:
    parsed = _parse_dc_filter(dc_filter)
    if parsed is None:
        return True
    norm, canon = parsed
    dc = meta.device_class_norm if meta is not None else normalize_text(rec.device_class or "")
    return bool(dc) and (dc == norm or dc == canon)


def _matches_area_filter(rec: EntityRecord, area_filter: str | None, meta: RecordSearchMeta | None = None) -> bool:
    parsed = _parse_area_filter(area_filter)
    if parsed is None:
        return True
    norm, unassigned = parsed
    if unassigned:
        return not (rec.area_id or rec.area_name)
    candidates = meta.area_norms if meta is not None else tuple(
        normalize_text(c) for c in (rec.area_id or "", rec.area_name or "", *rec.area_aliases) if c
    )
    return any(c == norm or norm in c for c in candidates)


def _matches_floor_filter(rec: EntityRecord, floor_filter: str | None, meta: RecordSearchMeta | None = None) -> bool:
    norm = _parse_floor_filter(floor_filter)
    if norm is None:
        return True
    candidates = meta.floor_norms if meta is not None else tuple(
        normalize_text(c) for c in (rec.floor_id or "", rec.floor_name or "", *rec.floor_aliases) if c
    )
    return any(c == norm or norm in c for c in candidates)


def _phonetic_similarity_score(
    query_compact: str,
    query_phonetic: str,
    meta: RecordSearchMeta,
) -> float:
    """Return conservative phonetic similarity score (0.0 when no match)."""
    if len(query_phonetic) < 3 or len(query_compact) < 4:
        return 0.0

    best = 0.0
    candidates: list[tuple[str, str, float]] = []
    if meta.name_phonetic:
        candidates.append((meta.name_compact, meta.name_phonetic, 240.0))
    for ac, ap in meta.alias_phonetics:
        candidates.append((ac, ap, 230.0))

    for cand_compact, cand_phon, base_score in candidates:
        if len(cand_phon) < 3 or len(cand_compact) < 4:
            continue
        max_len_diff = max(2, min(len(query_compact), len(cand_compact)) // 2)
        if abs(len(query_compact) - len(cand_compact)) > max_len_diff:
            continue
        if query_phonetic == cand_phon:
            # Guard short 3-char keys with minimum character overlap to prevent unrelated collisions.
            if len(query_phonetic) == 3 and len(set(query_compact) & set(cand_compact)) < 2:
                continue
            if base_score > best:
                best = base_score
        elif (
            len(query_phonetic) >= 5
            and len(cand_phon) >= 5
            and abs(len(query_phonetic) - len(cand_phon)) <= 1
            and _edit_distance_bounded(query_phonetic, cand_phon, 1) == 1
        ):
            near_score = base_score - 35.0
            if near_score > best:
                best = near_score
    return best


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


def _score_record_fast(
    rec: EntityRecord,
    meta: RecordSearchMeta,
    norm_query: str,
    query_compact: str,
    query_tokens: tuple[str, ...],
    query_canons: tuple[str | None, ...],
    *,
    satellite_area_id: str | None,
    presence_area_id: str | None,
    allow_partial: bool = True,
) -> RankedEntity | None:
    if not norm_query:
        score = 10.0
        if satellite_area_id and rec.area_id == satellite_area_id:
            score += 2.0
        elif presence_area_id and rec.area_id == presence_area_id:
            score += 1.0
        return RankedEntity(rec, score, "filter", False)

    if norm_query == meta.eid_norm:
        return RankedEntity(rec, 1000.0, "exact_id", False)

    base = 0.0
    match_kind = "token"
    exact_text = False
    if norm_query == meta.name_norm:
        base = 800.0
        exact_text = True
        match_kind = "exact_name"
    elif norm_query in meta.alias_norms:
        base = 760.0
        exact_text = True
        match_kind = "exact_alias"
    elif len(query_compact) >= 4 and query_compact == meta.name_compact:
        base = 720.0
        exact_text = True
        match_kind = "normalized_compact"
    elif len(query_compact) >= 4 and query_compact in meta.alias_compacts:
        base = 700.0
        exact_text = True
        match_kind = "normalized_compact"

    if not exact_text:
        matched = 0
        name_hits = 0
        area_hits = 0
        name_tokens = meta.name_tokens
        area_tokens = meta.area_tokens
        cand_token_set = meta.cand_token_set
        cand_tokens = meta.cand_tokens
        cand_canons = meta.cand_canons
        domain_norm = meta.domain_norm
        dc_norm = meta.device_class_norm
        eid_norm = meta.eid_norm

        for qt, q_canon in zip(query_tokens, query_canons):
            if qt in name_tokens or (q_canon and q_canon in name_tokens):
                matched += 1
                name_hits += 1
            elif qt in area_tokens or (q_canon and q_canon == domain_norm):
                matched += 1
                if qt in area_tokens:
                    area_hits += 1
            elif qt in cand_token_set or (q_canon and q_canon in cand_canons) or (
                len(qt) >= 3
                and (
                    qt in eid_norm
                    or any(
                        qt in ct or (len(ct) >= 5 and (qt.startswith(ct) or qt.endswith(ct)))
                        for ct in cand_tokens
                    )
                )
            ):
                matched += 1
            elif q_canon and (domain_norm == q_canon or dc_norm == q_canon):
                matched += 1

        if matched == 0:
            if len(query_compact) >= 5 and (
                query_compact in meta.name_compact
                or any(query_compact in ac for ac in meta.alias_compacts)
            ):
                base = 340.0
                match_kind = "normalized_compact"
            else:
                return None
        else:
            min_required = 1 if allow_partial else len(query_tokens)
            if matched < min_required:
                return None
            coverage = matched / max(1, len(query_tokens))
            base = 300.0 * coverage + 40.0 * name_hits + 25.0 * area_hits
            if coverage == 1.0:
                base += 100.0
            if norm_query in meta.name_norm:
                base += 60.0
                match_kind = "partial_name"

    if satellite_area_id and rec.area_id == satellite_area_id:
        base += 12.0
    elif presence_area_id and rec.area_id == presence_area_id:
        base += 6.0
    if rec.available:
        base += 1.0
    return RankedEntity(rec, base, match_kind, False)


def _score_record_fuzzy(
    rec: EntityRecord,
    meta: RecordSearchMeta,
    norm_query: str,
    query_tokens: tuple[str, ...],
    query_canons: tuple[str | None, ...],
    *,
    satellite_area_id: str | None,
    presence_area_id: str | None,
    allow_partial: bool = True,
) -> RankedEntity | None:
    matched = 0
    fuzzy_used = False
    name_hits = 0
    area_hits = 0
    name_tokens = meta.name_tokens
    area_tokens = meta.area_tokens
    cand_token_set = meta.cand_token_set
    cand_tokens = meta.cand_tokens
    cand_canons = meta.cand_canons
    domain_norm = meta.domain_norm
    dc_norm = meta.device_class_norm
    eid_norm = meta.eid_norm

    for qt, q_canon in zip(query_tokens, query_canons):
        if qt in name_tokens or (q_canon and q_canon in name_tokens):
            matched += 1
            name_hits += 1
        elif qt in area_tokens or (q_canon and q_canon == domain_norm):
            matched += 1
            if qt in area_tokens:
                area_hits += 1
        elif qt in cand_token_set or (q_canon and q_canon in cand_canons) or (
            len(qt) >= 3
            and (
                qt in eid_norm
                or any(
                    qt in ct or (len(ct) >= 5 and (qt.startswith(ct) or qt.endswith(ct)))
                    for ct in cand_tokens
                )
            )
        ):
            matched += 1
        elif q_canon and (domain_norm == q_canon or dc_norm == q_canon):
            matched += 1
        elif _fuzzy_token_match(qt, cand_tokens):
            matched += 1
            fuzzy_used = True

    if not fuzzy_used or matched == 0:
        return None
    min_required = 1 if allow_partial else len(query_tokens)
    if matched < min_required:
        return None
    coverage = matched / max(1, len(query_tokens))
    base = 300.0 * coverage + 40.0 * name_hits + 25.0 * area_hits
    if coverage == 1.0:
        base += 100.0
    base -= 40.0
    if norm_query in meta.name_norm:
        base += 60.0
    if satellite_area_id and rec.area_id == satellite_area_id:
        base += 12.0
    elif presence_area_id and rec.area_id == presence_area_id:
        base += 6.0
    if rec.available:
        base += 1.0
    return RankedEntity(rec, base, "fuzzy", True)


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
    query_compact = compact_text(norm_query)
    query_tokens = tokenize(query, strip_stopwords=True)
    query_canons = tuple(_TOKEN_TO_CANONICAL.get(qt) for qt in query_tokens)
    meta_map = snapshot.search_meta

    dom_parsed = _parse_domain_filter(domain)
    dc_parsed = _parse_dc_filter(device_class)
    area_parsed = _parse_area_filter(area)
    floor_norm = _parse_floor_filter(floor)

    def get_meta(rec: EntityRecord) -> RecordSearchMeta:
        m = meta_map.get(rec.entity_id)
        if m is None:
            m = build_record_search_meta(rec)
            meta_map[rec.entity_id] = m
        return m

    # Ignore ungrounded device_class (e.g. LLM guessing device_class="ping") when query exists.
    if dc_parsed is not None and norm_query and not strict_device_class:
        dc_norm, dc_canon = dc_parsed
        if not any(
            is_visible(rec)
            and (m_dc := get_meta(rec).device_class_norm)
            and (m_dc == dc_norm or m_dc == dc_canon)
            for rec in snapshot.sorted_records
        ):
            dc_parsed = None

    scored_by_id: dict[str, RankedEntity] = {}
    filtered: list[tuple[EntityRecord, RecordSearchMeta]] = []
    max_fast_score = 0.0

    # Stage 1: Fast pre-filter + exact / normalized / token scoring (no Levenshtein/regex per record).
    for rec in snapshot.sorted_records:
        if not is_visible(rec):
            continue
        meta = get_meta(rec)
        if dom_parsed is not None:
            d_norm, d_canon = dom_parsed
            if meta.domain_norm != d_canon and meta.domain_norm != d_norm:
                continue
        if dc_parsed is not None:
            c_norm, c_canon = dc_parsed
            if not meta.device_class_norm or (meta.device_class_norm != c_norm and meta.device_class_norm != c_canon):
                continue
        if area_parsed is not None:
            a_norm, unassigned = area_parsed
            if unassigned:
                if rec.area_id or rec.area_name:
                    continue
            elif not any(c == a_norm or a_norm in c for c in meta.area_norms):
                continue
        if floor_norm is not None:
            if not any(c == floor_norm or floor_norm in c for c in meta.floor_norms):
                continue
        filtered.append((rec, meta))
        ranked = _score_record_fast(
            rec,
            meta,
            norm_query,
            query_compact,
            query_tokens,
            query_canons,
            satellite_area_id=satellite_area_id,
            presence_area_id=presence_area_id,
            allow_partial=allow_partial,
        )
        if ranked is not None:
            scored_by_id[rec.entity_id] = ranked
            if ranked.score > max_fast_score:
                max_fast_score = ranked.score

    # Stage 2: Apply fuzzy token & conservative phonetic matching only when simpler matching is insufficient.
    if norm_query and max_fast_score < 260.0:
        for rec, meta in filtered:
            if rec.entity_id in scored_by_id and scored_by_id[rec.entity_id].score >= 300.0:
                continue
            fuzzy_ranked = _score_record_fuzzy(
                rec,
                meta,
                norm_query,
                query_tokens,
                query_canons,
                satellite_area_id=satellite_area_id,
                presence_area_id=presence_area_id,
                allow_partial=allow_partial,
            )
            if fuzzy_ranked is not None:
                prev = scored_by_id.get(rec.entity_id)
                if prev is None or fuzzy_ranked.score > prev.score:
                    scored_by_id[rec.entity_id] = fuzzy_ranked

        # Conservative phonetic / ASR stage (remains a fuzzy suggestion requiring clarification before control).
        query_phon = phonetic_key(norm_query)
        if len(query_phon) >= 3 and len(query_compact) >= 4:
            for rec, meta in filtered:
                pscore = _phonetic_similarity_score(query_compact, query_phon, meta)
                if pscore <= 0.0:
                    continue
                bonus = (
                    12.0 if (satellite_area_id and rec.area_id == satellite_area_id)
                    else (6.0 if (presence_area_id and rec.area_id == presence_area_id) else 0.0)
                )
                avail_bonus = 1.0 if rec.available else 0.0
                cand = RankedEntity(rec, pscore + bonus + avail_bonus, "phonetic", True)
                prev = scored_by_id.get(rec.entity_id)
                if prev is None or cand.score > prev.score:
                    scored_by_id[rec.entity_id] = cand

    scored = list(scored_by_id.values())

    # Stage 3: Zero-hit morphological fallback via character trigrams on read-only queries.
    if not scored and allow_partial and norm_query and len(norm_query) >= 4:
        q_grams = _trigram_set(" ".join(query_tokens) or norm_query)
        for rec, _meta in filtered:
            sim = _trigram_similarity(q_grams, rec)
            if sim >= 0.35:
                bonus = (
                    12.0 if (satellite_area_id and rec.area_id == satellite_area_id)
                    else (6.0 if (presence_area_id and rec.area_id == presence_area_id) else 0.0)
                )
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
    if snapshot.slug_index:
        candidates = [rec for rec in snapshot.slug_index.get(parsed, ()) if is_visible(rec)]
        return candidates[0] if len(candidates) == 1 else None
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
