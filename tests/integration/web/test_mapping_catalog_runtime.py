"""Focused runtime evidence for bounded mapping-catalogue work."""

from __future__ import annotations

import unittest

from impodo.web.mapping_catalog_runtime import (
    MappingCatalogCapacityError,
    MappingCatalogProjectionCache,
    MappingCatalogSearchCoordinator,
)


class MappingCatalogProjectionCacheTests(unittest.TestCase):
    def test_projection_is_reused_and_the_cache_remains_bounded(self) -> None:
        cache = MappingCatalogProjectionCache[str](maximum_entries=2)
        builds: list[str] = []

        def build(value: str) -> str:
            builds.append(value)
            return value

        first, first_hit = cache.get_or_create("one", lambda: build("one"))
        repeated, repeated_hit = cache.get_or_create(
            "one",
            lambda: build("unexpected"),
        )
        cache.get_or_create("two", lambda: build("two"))
        cache.get_or_create("three", lambda: build("three"))

        self.assertEqual(first, "one")
        self.assertEqual(repeated, "one")
        self.assertFalse(first_hit)
        self.assertTrue(repeated_hit)
        self.assertEqual(builds, ["one", "two", "three"])
        self.assertEqual(cache.entry_count, 2)


class MappingCatalogSearchCoordinatorTests(unittest.TestCase):
    def test_only_latest_generation_is_current_when_a_workspace_turn_arrives(self):
        coordinator = MappingCatalogSearchCoordinator(maximum_editors=4)
        first = coordinator.register("one", 1, work_key="workspace")
        middle = coordinator.register("one", 2, work_key="workspace")
        latest = coordinator.register("one", 3, work_key="workspace")
        other = coordinator.register("two", 1, work_key="workspace")

        self.assertTrue(first.ready.done())
        self.assertFalse(any(ticket.ready.done() for ticket in (middle, latest, other)))
        self.assertIsNone(coordinator.register("one", 1, work_key="workspace"))
        self.assertFalse(coordinator.finish(first))
        self.assertTrue(middle.ready.done())
        self.assertFalse(coordinator.is_current(middle))
        self.assertFalse(coordinator.finish(middle))
        self.assertTrue(latest.ready.done())
        self.assertFalse(other.ready.done())
        self.assertTrue(coordinator.finish(latest))
        self.assertTrue(other.ready.done())
        self.assertTrue(coordinator.finish(other))

    def test_cancelled_waiter_never_releases_the_active_workspace_turn(self):
        coordinator = MappingCatalogSearchCoordinator()
        first = coordinator.register("one", 1, work_key="workspace")
        waiting = coordinator.register("two", 1, work_key="workspace")
        last = coordinator.register("three", 1, work_key="workspace")
        coordinator.finish(waiting)
        self.assertFalse(last.ready.done())
        coordinator.finish(first)
        self.assertTrue(last.ready.done())
        coordinator.finish(last)

    def test_capacity_keeps_active_editors_and_evicts_idle_editors(self):
        coordinator = MappingCatalogSearchCoordinator(maximum_editors=2)
        first = coordinator.register("one", 1, work_key="workspace")
        second = coordinator.register("two", 1, work_key="elsewhere")
        self.assertTrue(first.ready.done())
        self.assertTrue(second.ready.done())
        with self.assertRaises(MappingCatalogCapacityError):
            coordinator.register("three", 1, work_key="third")
        coordinator.finish(second)
        third = coordinator.register("three", 1, work_key="third")
        self.assertTrue(third.ready.done())
        self.assertEqual(coordinator.editor_count, 2)
        coordinator.finish(first)
        coordinator.finish(third)


if __name__ == "__main__":
    unittest.main()
