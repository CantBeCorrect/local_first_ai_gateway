"""Immutable metadata snapshot index with coalesced rebuilds and zero permission/state coupling."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
import time

MAX_INDEX_ENTITIES = 25_000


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
            ordered: Sequence[EntityRecord] = tuple(
                sorted(deduped.values(), key=lambda r: (r.name.casefold(), r.entity_id))
            )
            self._generation += 1
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            snap = IndexSnapshot(
                generation=self._generation,
                built_at_monotonic=time.monotonic(),
                build_ms=elapsed_ms,
                records_by_id=deduped,
                sorted_records=tuple(ordered),
                truncated=truncated,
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
