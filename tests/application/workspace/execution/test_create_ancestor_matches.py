"""Verify absent incoming hierarchy branches without inventing target IDs."""

from dataclasses import replace
from unittest import TestCase

from impodo.application.workspace.execution.identity_resolution import (
    assert_create_rows_still_absent,
)
from impodo.domain.execution_snapshot import (
    ExecutionDataset,
    ExecutionRow,
    FieldIntent,
    plan_execution_rows,
)
from impodo.domain.shared.models import BusinessReference, LogicalReference
from impodo.domain.workspace.errors import WorkspaceError

MODEL = "x.catalog_section"
KEY_FIELDS = ("x_title", "x_rank")
SCOPE_FIELDS = ("x_ancestor",)
DATASET = ExecutionDataset(
    dataset="Sections",
    sequence=0,
    target_model=MODEL,
    dependencies=("Sections",),
    existing_policy="create",
    identity_fields=KEY_FIELDS,
    scope_fields=SCOPE_FIELDS,
)
METADATA = {DATASET.dataset: DATASET}


def _reference(row):
    return BusinessReference(
        MODEL,
        row.business_identity,
        row.business_scope,
        target_fields=KEY_FIELDS,
        target_scope_fields=SCOPE_FIELDS,
    )


def _row(number, title, rank, parent=None):
    relation = FieldIntent(
        field=SCOPE_FIELDS[0],
        kind="relation",
        relation_operation="replace",
        related_model=MODEL,
        related_identity_fields=KEY_FIELDS,
        related_scope_fields=SCOPE_FIELDS,
        dependency_strength="hard",
        action="SET_NULL" if parent is None else "SET_VALUE",
        value=None
        if parent is None
        else LogicalReference(
            origin="incoming",
            dataset=DATASET.dataset,
            key=parent.source_identity,
        ),
    )
    return ExecutionRow(
        row_id=f"row:{number}",
        dataset=DATASET.dataset,
        source_row=number,
        source_trace_id=f"trace:{number}",
        source_identity=(f"SOURCE:{number}",),
        target_model=MODEL,
        business_identity=(title, rank),
        business_scope=(None if parent is None else _reference(parent),),
        disposition="CREATE",
        target_match_count=0,
        proposed_external_id=f"impodo.section_{number}",
        fields=(
            relation,
            FieldIntent("x_title", "SET_VALUE", title),
            FieldIntent("x_rank", "SET_VALUE", rank),
        ),
    )


class _Writer:
    def __init__(self, existing=None, *, incomplete=False):
        self.existing = existing or {}
        self.incomplete = incomplete
        self.calls = []

    def find_ids_many(self, model, domains):
        self.calls.append((model, domains))
        if self.incomplete:
            return ()
        return tuple(self.existing.get(domain, ()) for domain in domains)


def _root_domain(title, rank):
    return (("x_title", "=", title), ("x_rank", "=", rank), ("x_ancestor", "=", None))


def _child_domain(title, rank, parent_id):
    return (
        ("x_title", "=", title),
        ("x_rank", "=", rank),
        ("x_ancestor", "=", parent_id),
    )


def _planned(*rows):
    planned, plan = plan_execution_rows(rows, (DATASET,))
    assert not plan.blockers
    return planned


class IncomingHierarchyCreateTests(TestCase):
    def test_absent_parent_and_descendants_need_only_one_root_lookup(self):
        root = _row(4, "Root", 1)
        middle = _row(3, "Repeated", 2, root)
        leaf = _row(2, "Repeated", 2, middle)
        writer = _Writer()
        rows = _planned(leaf, middle, root)
        assert_create_rows_still_absent(rows, METADATA, writer)
        self.assertEqual(writer.calls, [(MODEL, (_root_domain("Root", 1),))])

    def test_existing_parent_branch_still_gets_exact_native_child_lookup(self):
        existing_root = replace(_row(1, "Root", 9), disposition="UNCHANGED", fields=())
        new_root = _row(2, "Root", 1)
        branches = (
            _row(3, "Repeated", 2, new_root),
            _row(4, "Repeated", 2, existing_root),
        )
        rows = _planned(existing_root, new_root, *branches)
        writer = _Writer({_root_domain("Root", 9): (901,)})
        assert_create_rows_still_absent(
            tuple(row for row in rows if row.disposition == "CREATE"), METADATA, writer
        )
        requested = [domain for _, domains in writer.calls for domain in domains]
        self.assertCountEqual(
            requested,
            (
                _root_domain("Root", 1),
                _root_domain("Root", 9),
                _child_domain("Repeated", 2, 901),
            ),
        )

    def test_unapproved_missing_or_ambiguous_ancestor_is_not_an_absent_branch(self):
        root = _row(1, "Root", 1)
        child = _row(2, "Child", 2, root)
        rows = _planned(root, child)
        for creates, existing in (
            (rows[1:], {}),
            (rows, {_root_domain("Root", 1): (14, 15)}),
        ):
            with self.subTest(existing=existing):
                writer = _Writer(existing)
                with self.assertRaisesRegex(WorkspaceError, "missing or ambiguous"):
                    assert_create_rows_still_absent(creates, METADATA, writer)
                self.assertEqual(writer.calls, [(MODEL, (_root_domain("Root", 1),))])

    def test_missing_or_deferred_incoming_scope_authority_is_rejected_before_lookup(
        self,
    ):
        root = _row(1, "Root", 1)
        child = _row(2, "Child", 2, root)
        planned = _planned(root, child)
        parent, dependent = planned
        relation = next(
            intent for intent in dependent.fields if intent.kind == "relation"
        )
        for broken in (
            replace(relation, dependency_row_ids=()),
            replace(relation, defer_on_create=True),
            replace(relation, value=replace(relation.value, key=("unreviewed",))),
        ):
            with self.subTest(broken=broken):
                writer = _Writer()
                changed = replace(
                    dependent,
                    fields=tuple(
                        broken if intent == relation else intent
                        for intent in dependent.fields
                    ),
                )
                with self.assertRaisesRegex(
                    WorkspaceError, "incoming relationship is incomplete"
                ):
                    assert_create_rows_still_absent((parent, changed), METADATA, writer)
                self.assertEqual(writer.calls, [])

    def test_new_existing_key_and_incomplete_ancestor_reply_block_writes(self):
        root = _row(1, "Root", 1)
        child = _row(2, "Child", 2, root)
        rows = _planned(root, child)
        with self.assertRaisesRegex(WorkspaceError, "marked for creation now exists"):
            assert_create_rows_still_absent(
                rows, METADATA, _Writer({_root_domain("Root", 1): (10,)})
            )
        with self.assertRaisesRegex(WorkspaceError, "incomplete ancestor identities"):
            assert_create_rows_still_absent(rows, METADATA, _Writer(incomplete=True))

    def test_later_wave_rechecks_native_generated_peer_under_committed_parent(self):
        root = _row(1, "Root", 1)
        child = _row(2, "Child", 2, root)
        rows = _planned(root, child)
        writer = _Writer(
            {_root_domain("Root", 1): (10,), _child_domain("Child", 2, 10): (11,)}
        )
        with self.assertRaisesRegex(WorkspaceError, "marked for creation now exists"):
            assert_create_rows_still_absent(rows[1:], METADATA, writer)
        self.assertEqual(
            writer.calls,
            [
                (MODEL, (_root_domain("Root", 1),)),
                (MODEL, (_child_domain("Child", 2, 10),)),
            ],
        )
