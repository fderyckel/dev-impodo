"""Qualify an existing one-level parent identity in the shared company transfer."""

from __future__ import annotations

import unittest
from copy import deepcopy
from itertools import product
from uuid import UUID, uuid4, uuid5

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_group_child_plan import (
    restore_company_compiled_schedule,
    restore_company_scoped_memberships,
)
from impodo.application.data_version.company_group_preflight import (
    company_draft_preparation_blockers,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewChoice,
)
from impodo.domain.odoo.company_group_review_decisions import CompanyReviewKeepChoices
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    MigrationNotFoundError,
)
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.shared.models import target_record_binding_hash
from impodo.domain.workspace.errors import WorkspaceError
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.integration.odoo.test_company_context_relationship_matching import (
    CHILD,
    PARENT,
)
from tests.integration.odoo.test_company_group_preflight import compiled_group_runtime
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupScopedExistingTests(unittest.TestCase):
    def _prepared(self, major, mode):
        fixture = fixtures.company_destination_fixture(self, major, mode, scoped_parent=True)
        runtime = compiled_group_runtime(fixture)
        checked = runtime.matching.check(
            actor=LOCAL_ACTOR, inputs=fixture.inputs, mapping=fixture.mapping, choices=fixture.choices,
        )
        self.assertEqual(checked.review.totals.logical_updates, 4)
        self.assertEqual(checked.review.totals.logical_creates, 0)
        self.assertEqual(checked.review.totals.blocked, 0)
        draft = runtime.drafts.save_checked(
            fixture.inputs, fixture.mapping, checked, actor=LOCAL_ACTOR,
            group_id=str(uuid4()), operation_id=str(uuid4()), expected_revision=None,
        )
        self.assertEqual(company_draft_preparation_blockers(draft), ())
        owner = draft.revision.request.owner
        args = {
            "actor": LOCAL_ACTOR, "group_id": owner.group_id,
            "expected_draft_revision": draft.revision.revision,
        }
        operation_id = str(uuid5(UUID(owner.group_id), f"compile:{draft.revision.content_hash}"))
        source_calls = tuple(tuple(fake.calls) for fake in fixture.source_fakes)
        with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
            compiled = runtime.children.prepare_checked_draft(
                runtime.source, fixture.inputs, fixture.mapping, runtime.matching,
                **args, operation_id=operation_id,
            )
        self.assertFalse(any(child.unresolved_rows for child in compiled.request.children))
        self.assertEqual(tuple(tuple(fake.calls) for fake in fixture.source_fakes), source_calls)
        self.assertEqual(timing.lock_retry_count, 0)
        print("scoped preparation", major, mode, timing.connection_count, timing.schema_check_count, len(sql))
        return fixture, runtime, compiled, args, source_calls

    def test_scoped_existing_compile_and_preflight(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, runtime, compiled, args, source_calls = self._prepared(major, mode)
                check = runtime.approvals.check_and_record(
                    fixture.inputs, fixture.mapping, **args, operation_id=str(uuid4())
                )
                self.assertTrue(check.report.no_drift, check.report.blockers)
                self.assertEqual(check.request.compilation_hash, compiled.content_hash)
                self.assertEqual(tuple(tuple(fake.calls) for fake in fixture.source_fakes), source_calls)
                if (major, mode) == ("20.0", "LOCAL"):
                    draft = runtime.drafts.load(
                        check.request.owner.project_id, args["group_id"],
                        actor=LOCAL_ACTOR, revision=args["expected_draft_revision"],
                    )
                    plans = []
                    runtime.approvals._compiled.reopen(draft.revision, actor=LOCAL_ACTOR, consume_plan=plans.append)
                    for raw, mapped in zip(plans, fixture.mapping.contexts, strict=True):
                        self.assertEqual(raw["contract_version"], 2)
                        schedule = restore_company_compiled_schedule(raw)
                        (expectation,) = restore_company_scoped_memberships(raw, schedule)
                        self.assertEqual(expectation.field_name, "company_id")
                        self.assertEqual(expectation.kind.value, "many2one")
                        updates = tuple(row for row in schedule.rows if row.disposition == "UPDATE")
                        self.assertEqual({row_id for row_id, _ in expectation.row_bindings}, {row.row_id for row in updates})
                        self.assertTrue(all(binding == target_record_binding_hash("res.company", mapped.destination_company.company_id)
                            for _, binding in expectation.row_bindings))
                        self.assertTrue(all(field.field == "x_setting" for row in updates for field in row.fields))
                        # v1 scoped rows and missing v2 read evidence never enter approval.
                        previous = deepcopy(raw)
                        previous.pop("scoped_memberships")
                        previous["contract_version"] = 1
                        with self.assertRaises(MigrationFoundationError):
                            restore_company_scoped_memberships(previous, schedule)
                        missing = deepcopy(raw)
                        missing["scoped_memberships"][0]["row_bindings"] = []
                        with self.assertRaises(MigrationFoundationError):
                            restore_company_scoped_memberships(missing, schedule)
                    # Missing parent blocks through the shared matcher itself.
                    parent = fixture.transport.rows[4][PARENT][0]
                    parent["name"] = "Changed parent"
                    with self.assertRaisesRegex(WorkspaceError, "matching-scope parent must"):
                        runtime.preflight.check(fixture.inputs, fixture.mapping, **args)
                    parent["name"] = "Parent A"
                    # Same business label but different native parent is drift;
                    # even the same child ID cannot silently change its binding.
                    parent["id"] = 991
                    for row in fixture.transport.rows[4][CHILD]:
                        if row["parent_id"][0] == 901:
                            row["parent_id"][0] = 991
                    report = runtime.preflight.check(fixture.inputs, fixture.mapping, **args)
                    self.assertFalse(report.no_drift)
                    self.assertIn("GROUP_DESTINATION_SNAPSHOT_DRIFT", report.blockers)


    def test_changed_direct_owner_cannot_be_waived_by_keep_membership(self):
        fixture = fixtures.company_destination_fixture(self, "20.0", "REMOTE", scoped_parent=True)
        fixture.transport.rows[4][CHILD][0]["company_id"] = False
        runtime = compiled_group_runtime(fixture)
        checked = runtime.matching.check(
            actor=LOCAL_ACTOR, inputs=fixture.inputs, mapping=fixture.mapping, choices=fixture.choices,
        )
        self.assertGreater(checked.review.totals.blocked, 0)
        choices = tuple(
            CompanyGroupReviewChoice(
                dataset_id, row.origin.row_ordinal,
                CompanyReviewKeepChoices(row.comparison_hash, (), True),
            )
            for dataset_id, rows in checked.review.models for row in rows
            if row.membership.issues
        )
        self.assertTrue(choices)
        draft = runtime.drafts.save_checked(
            fixture.inputs, fixture.mapping, checked, actor=LOCAL_ACTOR,
            group_id=str(uuid4()), operation_id=str(uuid4()), expected_revision=None,
            keep_choices=choices,
        )
        self.assertEqual(draft.revision.request.totals.blocked, 0)
        operation_id = str(uuid4())
        with self.assertRaisesRegex(MigrationFoundationError, "exact observed direct company assignment"):
            runtime.children.prepare_checked_draft(
                runtime.source, fixture.inputs, fixture.mapping, runtime.matching,
                actor=LOCAL_ACTOR, group_id=draft.revision.request.owner.group_id,
                expected_draft_revision=draft.revision.revision, operation_id=operation_id,
            )
        with self.assertRaises(MigrationNotFoundError):
            fixture.foundation.get_operation_intent(operation_id)
