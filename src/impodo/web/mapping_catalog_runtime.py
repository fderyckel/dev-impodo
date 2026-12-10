"""Bound mapping-catalogue projection work and obsolete browser searches."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Hashable
from concurrent.futures import Future
from dataclasses import dataclass, field
from threading import Lock
from typing import TypeVar

ResultT = TypeVar("ResultT")


class MappingCatalogCapacityError(RuntimeError):
    """Raised when every bounded catalogue scheduler slot is active."""


class MappingCatalogProjectionCache[ResultT]:
    """Share bounded immutable projections identified by saved evidence."""

    def __init__(self, *, maximum_entries: int = 64) -> None:
        if maximum_entries < 1:
            raise ValueError("maximum_entries must be positive")
        self.maximum_entries = maximum_entries
        self._lock = Lock()
        self._entries: OrderedDict[Hashable, ResultT] = OrderedDict()
        self._inflight: dict[Hashable, Future[ResultT]] = {}

    def get_or_create(
        self,
        key: Hashable,
        factory: Callable[[], ResultT],
    ) -> tuple[ResultT, bool]:
        """Return one projection and whether existing work supplied it."""

        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached, True
            pending = self._inflight.get(key)
            if pending is None:
                pending = Future()
                self._inflight[key] = pending
                builds_projection = True
            else:
                builds_projection = False

        if not builds_projection:
            return pending.result(), True

        try:
            created = factory()
        except BaseException as error:
            with self._lock:
                self._inflight.pop(key, None)
                pending.set_exception(error)
            raise

        with self._lock:
            self._inflight.pop(key, None)
            self._entries[key] = created
            self._entries.move_to_end(key)
            while len(self._entries) > self.maximum_entries:
                self._entries.popitem(last=False)
            pending.set_result(created)
        return created, False

    @property
    def entry_count(self) -> int:
        """Return the bounded number of completed cached projections."""

        with self._lock:
            return len(self._entries)


@dataclass(slots=True)
class _EditorSearchState:
    latest_generation: int
    pending: int = 0


@dataclass(eq=False, slots=True)
class MappingCatalogSearch:
    """One authorized search. Its turn can be awaited without a database owner."""

    editor: _EditorSearchState
    generation: int
    work_key: Hashable
    ready: Future[None] = field(default_factory=Future)


class MappingCatalogSearchCoordinator:
    """Coalesce authorized editor searches and serialize each workspace queue."""

    def __init__(self, *, maximum_editors: int = 256) -> None:
        if maximum_editors < 1:
            raise ValueError("maximum_editors must be positive")
        self.maximum_editors = maximum_editors
        self._lock = Lock()
        self._states: OrderedDict[Hashable, _EditorSearchState] = OrderedDict()
        self._queues: dict[Hashable, dict[MappingCatalogSearch, None]] = {}

    def register(
        self, key: Hashable, generation: int, *, work_key: Hashable,
    ) -> MappingCatalogSearch | None:
        """Reserve a turn after access checks. An obsolete request needs no turn."""

        if generation < 1:
            raise ValueError("generation must be positive")
        with self._lock:
            state = self._states.get(key)
            if state is None:
                if len(self._states) >= self.maximum_editors:
                    for editor, candidate in self._states.items():
                        if candidate.pending == 0:
                            del self._states[editor]
                            break
                    else:
                        raise MappingCatalogCapacityError("Every catalogue editor slot is active")
                state = _EditorSearchState(generation)
                self._states[key] = state
            self._states.move_to_end(key)
            if generation < state.latest_generation:
                return None
            state.latest_generation = generation
            state.pending += 1
            search = MappingCatalogSearch(state, generation, work_key)
            queue = self._queues.setdefault(work_key, {})
            if not queue:
                search.ready.set_result(None)
            queue[search] = None
            return search

    def is_current(self, search: MappingCatalogSearch) -> bool:
        with self._lock:
            return search.generation == search.editor.latest_generation

    def finish(self, search: MappingCatalogSearch) -> bool:
        """Release a completed or cancelled turn and report its final authority."""

        with self._lock:
            queue = self._queues[search.work_key]
            first = next(iter(queue)) is search
            del queue[search]
            search.editor.pending -= 1
            if not queue:
                del self._queues[search.work_key]
            elif first:
                next(iter(queue)).ready.set_result(None)
            return search.editor.latest_generation == search.generation

    @property
    def editor_count(self) -> int:
        with self._lock:
            return len(self._states)
