"""Bound native ancestor lookups and reject missing or widened parent keys."""

from unittest import TestCase

from impodo.application.workspace.execution.identity_lookups import NestedIdentityLookup
from impodo.application.workspace.execution.identity_resolution import (
    resolve_identity_crosswalk,
)
from impodo.domain.execution.identity import portable_key
from impodo.domain.execution_snapshot import ExecutionDataset, ExecutionRow
from impodo.domain.shared.models import BusinessReference, target_record_binding_hash
from impodo.domain.workspace.errors import WorkspaceError


class NestedIdentityLookupTests(TestCase):
    def _planner(self, lookup, *, parents=("Root",), page_size=20):
        dataset = ExecutionDataset(
            dataset="categories",
            sequence=0,
            target_model="product.category",
            dependencies=(),
            existing_policy="update",
            identity_fields=("name",),
            scope_fields=("parent_id",),
        )
        rows = tuple(
            ExecutionRow(
                row_id=f"row:{index}",
                dataset="categories",
                source_row=index + 2,
                source_trace_id=f"source:{index}",
                source_identity=(f"ROW{index}",),
                target_model="product.category",
                business_identity=("Child",),
                business_scope=(
                    BusinessReference(
                        "product.category",
                        (parent,),
                        (None,),
                        target_fields=("name",),
                        target_scope_fields=("parent_id",),
                    ),
                ),
                disposition="CREATE",
                target_match_count=0,
                proposed_external_id="",
                fields=(),
            )
            for index, parent in enumerate(parents)
        )
        return NestedIdentityLookup(
            rows, {"categories": dataset}, lookup, page_size=page_size
        )

    def test_many_children_share_one_exact_ancestor_read(self):
        calls = []

        def lookup(model, domains):
            calls.append((model, domains))
            self.assertEqual(
                domains, ((("name", "=", "Root"), ("parent_id", "=", None)),)
            )
            return ((101,),)

        planner = self._planner(lookup)
        domains = tuple(
            (
                ("name", "=", f"Child {index}"),
                ("parent_id.name", "=", "Root"),
                ("parent_id.parent_id", "=", None),
            )
            for index in range(1000)
        )
        result = planner.translate("product.category", domains)
        self.assertEqual(len(result), 1000)
        self.assertTrue(all(domain[-1] == ("parent_id", "=", 101) for domain in result))
        self.assertEqual(planner.translate("product.category", domains), result)
        self.assertEqual(len(calls), 1)

    def test_missing_and_ambiguous_ancestors_fail_before_a_child_lookup(self):
        for identifiers in ((), (101, 102)):
            with self.subTest(identifiers=identifiers):
                planner = self._planner(lambda model, domains, matched=identifiers: (matched,))
                with self.assertRaisesRegex(WorkspaceError, "missing or ambiguous"):
                    planner.translate(
                        "product.category",
                        (
                            (
                                ("parent_id.name", "=", "Root"),
                                ("parent_id.parent_id", "=", None),
                            ),
                        ),
                    )

    def test_unknown_relation_path_is_not_an_extra_read_capability(self):
        def forbidden(*args):
            self.fail("An unreviewed path reached the Odoo port")

        with self.assertRaisesRegex(WorkspaceError, "outside the reviewed"):
            self._planner(forbidden).translate(
                "product.category", ((("unreviewed.name", "=", "Root"),),)
            )

    def test_distinct_ancestors_use_bounded_model_pages(self):
        calls = []

        def lookup(model, domains):
            calls.append((model, len(domains)))
            self.assertLessEqual(len(domains), 2)
            self.assertTrue(
                all("." not in field for domain in domains for field, _, _ in domain)
            )
            return tuple((101 + index,) for index, _ in enumerate(domains))

        parents = tuple(f"Root {index}" for index in range(5))
        planner = self._planner(lookup, parents=parents, page_size=2)
        result = planner.translate(
            "product.category",
            tuple(
                (("parent_id.name", "=", parent), ("parent_id.parent_id", "=", None))
                for parent in parents
            ),
        )
        self.assertEqual(len(result), 5)
        self.assertEqual([count for _, count in calls], [2, 2, 1])


    def test_existing_parent_binding_is_checked_once_and_not_reused_after_drift(self):
        parent = ExecutionDataset(
            dataset="parents", sequence=0, target_model="x.parent",
            dependencies=(), existing_policy="reference",
            identity_fields=("name",), scope_fields=(),
        )
        child = ExecutionDataset(
            dataset="children", sequence=1, target_model="x.child",
            dependencies=(), existing_policy="update",
            identity_fields=("name",), scope_fields=("parent_id",),
        )
        parent_row = ExecutionRow(
            row_id="parent", dataset="parents", source_row=1, source_trace_id="parent",
            source_identity=("Parent",), target_model="x.parent",
            business_identity=("Parent",), business_scope=(), disposition="UNCHANGED",
            target_match_count=1, target_binding_hash=target_record_binding_hash("x.parent", 91),
            proposed_external_id="", fields=(),
        )
        child_row = ExecutionRow(
            row_id="child", dataset="children", source_row=1, source_trace_id="child",
            source_identity=("Scoped child",), target_model="x.child",
            business_identity=("Child",),
            business_scope=(BusinessReference("x.parent", ("Parent",), target_fields=("name",)),),
            disposition="UPDATE", target_match_count=1,
            target_binding_hash=target_record_binding_hash("x.child", 101),
            proposed_external_id="", fields=(),
        )
        calls = []

        class Lookup:
            parent_id = 91

            def find_ids_many(self, model, domains):
                calls.append((model, domains))
                return tuple((self.parent_id if model == "x.parent" else 101,) for _ in domains)

        lookup = Lookup()
        by_source = {
            (row.dataset, portable_key(row.source_identity)): row
            for row in (parent_row, child_row)
        }
        metadata = {item.dataset: item for item in (parent, child)}
        resolved = resolve_identity_crosswalk(
            (child_row,), metadata, by_source, lookup, required_identity_rows=(parent_row,),
        )
        self.assertEqual(set(resolved.values()), {91, 101})
        self.assertEqual([model for model, _ in calls], ["x.parent", "x.child"])
        self.assertEqual(calls[1][1], ((("name", "=", "Child"), ("parent_id", "=", 91)),))
        # The business key still resolves, but the exact original parent binding changed.
        calls.clear()
        lookup.parent_id = 92
        with self.assertRaisesRegex(WorkspaceError, "different record"):
            resolve_identity_crosswalk(
                (child_row,), metadata, by_source, lookup, required_identity_rows=(parent_row,),
            )
        self.assertEqual([model for model, _ in calls], ["x.parent", "x.child"])
