"""Compile one exact durable historical group review after process loss."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import UUID, uuid4, uuid5

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_group_preflight import (
    company_draft_keep_review_available,
    company_draft_preparation_blockers,
    reconstruct_checked_draft,
    reconstruct_checked_keep_review,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewChoice,
    company_group_keep_edit_from_row,
    updated_company_group_keep_choices,
)
from impodo.domain.odoo.company_group_review_decisions import CompanyReviewKeepChoices
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
)
from impodo.domain.run.models import MigrationRunPurpose
from impodo.domain.shared.access import LOCAL_ACTOR
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.integration.odoo.test_company_group_preflight import compiled_group_runtime
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupPrepareCheckedTests(unittest.TestCase):
    def test_blocked_review_keep_exact_reconstruction_both_majors_modes(self):
        """A review choice can resolve blocked shared effects, never grant approval."""
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture = fixtures.company_destination_fixture(
                    self, major, mode, compare_extra=True, compare_membership=True,
                )
                runtime = compiled_group_runtime(fixture)
                checked = runtime.matching.check(
                    actor=LOCAL_ACTOR, inputs=fixture.inputs,
                    mapping=fixture.mapping, choices=fixture.choices,
                )
                group_id = str(uuid4())
                draft = runtime.drafts.save_checked(
                    fixture.inputs, fixture.mapping, checked, actor=LOCAL_ACTOR,
                    group_id=group_id, operation_id=str(uuid4()), expected_revision=None,
                )
                project_id = draft.revision.request.owner.project_id
                self.assertEqual(draft.revision.request.totals.blocked, 1)
                self.assertIn("GROUP_REVIEW_BLOCKED", company_draft_preparation_blockers(draft))
                self.assertTrue(company_draft_keep_review_available(draft))

                def load_rows():
                    return runtime.drafts.load_review_rows(project_id, group_id, actor=LOCAL_ACTOR)

                view, rows = load_rows()
                before = tuple(fixture.transport.calls)
                with self.assertRaises(MigrationConflictError):
                    reconstruct_checked_draft(
                        view, rows, fixture.inputs, fixture.mapping, runtime.matching,
                        actor=LOCAL_ACTOR,
                    )
                self.assertEqual(tuple(fixture.transport.calls), before)
                ((_, (decision,)),) = checked.review.models
                factor = next(effect for effect in decision.effects if effect.comparison.effect.field_name == "factor")
                if (major, mode) == ("19.0", "LOCAL"):
                    target = fixture.transport.rows[4][fixture.source_fake.model][0]
                    previous = target["factor"]
                    target["factor"] = 3.75
                    try:
                        current, rows = load_rows()
                        with self.assertRaises(MigrationConflictError):
                            reconstruct_checked_keep_review(
                                current, rows, fixture.inputs, fixture.mapping, runtime.matching,
                                actor=LOCAL_ACTOR,
                            )
                        self.assertEqual(runtime.drafts.load(project_id, group_id, actor=LOCAL_ACTOR).revision, draft.revision)
                    finally:
                        target["factor"] = previous
                for effect_key in (factor.effect_key, None):
                    current, rows = load_rows()
                    (row,) = tuple(rows)
                    runtime.drafts.require_review_edit_allowed(
                        project_id, group_id, actor=LOCAL_ACTOR,
                        expected_draft_revision=current.revision.revision,
                        expected_draft_hash=current.revision.content_hash,
                    )
                    edit = company_group_keep_edit_from_row(
                        row, comparison_hash=decision.comparison_hash,
                        effect_key=effect_key, keep=True,
                    )
                    with self.assertRaises(MigrationConflictError):
                        company_group_keep_edit_from_row(
                            row, comparison_hash="wrong", effect_key=effect_key, keep=True,
                        )
                    current, rows = load_rows()
                    exact = reconstruct_checked_keep_review(
                        current, rows, fixture.inputs, fixture.mapping, runtime.matching,
                        actor=LOCAL_ACTOR,
                    )
                    choices = updated_company_group_keep_choices(exact.candidate, exact.review, edit)
                    draft = runtime.drafts.save_checked(
                        fixture.inputs, fixture.mapping, exact, actor=LOCAL_ACTOR,
                        group_id=group_id, operation_id=str(uuid4()),
                        expected_revision=current.revision.revision, keep_choices=choices,
                    )
                    with self.assertRaises(MigrationConflictError):
                        runtime.drafts.require_review_edit_allowed(
                            project_id, group_id, actor=LOCAL_ACTOR,
                            expected_draft_revision=current.revision.revision,
                            expected_draft_hash=current.revision.content_hash,
                        )
                self.assertEqual(draft.revision.revision, 3)
                self.assertEqual(draft.revision.request.totals.blocked, 0)
                (row,) = runtime.drafts.read_page(project_id, group_id, 1, actor=LOCAL_ACTOR)
                self.assertEqual(row["decision"]["keep"]["keep_effect_keys"], [factor.effect_key])
                self.assertTrue(row["decision"]["keep"]["keep_membership"])
                self.assertIsNone(runtime.approvals.current_review(
                    project_id, group_id, actor=LOCAL_ACTOR,
                    expected_draft_revision=draft.revision.revision,
                ).approval)

    def _saved(self, major, mode, *, missing=False, keep_setting=False):
        fixture = fixtures.company_destination_fixture(
            self, major, mode, compare_company=True, missing_target=missing
        )
        runtime = compiled_group_runtime(fixture)
        checked = runtime.matching.check(
            actor=LOCAL_ACTOR, inputs=fixture.inputs,
            mapping=fixture.mapping, choices=fixture.choices,
        )
        keeps = ()
        if keep_setting:
            ((dataset_id, (decision,)),) = checked.review.models
            key = next(item.effect_key for item in decision.effects if item.comparison.effect.field_name == "x_setting")
            keeps = (CompanyGroupReviewChoice(dataset_id, 1, CompanyReviewKeepChoices(decision.comparison_hash, (key,))),)
        draft = runtime.drafts.save_checked(
            fixture.inputs, fixture.mapping, checked,
            actor=LOCAL_ACTOR, group_id=str(uuid4()), operation_id=str(uuid4()),
            expected_revision=None, keep_choices=keeps,
        )
        owner = draft.revision.request.owner
        return fixture, draft, {
            "actor": LOCAL_ACTOR,
            "group_id": owner.group_id,
            "expected_draft_revision": draft.revision.revision,
            "operation_id": str(uuid5(UUID(owner.group_id), f"compile:{draft.revision.content_hash}")),
            "purpose": MigrationRunPurpose.TEST,
        }

    @staticmethod
    def _prepare(runtime, fixture, args):
        return runtime.children.prepare_checked_draft(
            runtime.source, fixture.inputs, fixture.mapping, runtime.matching, **args,
        )

    def test_process_restart_exact_review_and_replay_both_majors_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, draft, args = self._saved(major, mode)
                self.assertEqual(company_draft_preparation_blockers(draft), ())
                source_calls = tuple(fixture.source_fake.calls)
                previous_destination = len(fixture.transport.calls)
                runtime = compiled_group_runtime(fixture)
                with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
                    receipt = self._prepare(runtime, fixture, args)
                self.assertEqual(receipt.request.child_receipt.request.draft_hash, draft.revision.content_hash)
                self.assertEqual(sum(child.unresolved_rows for child in receipt.request.children), 0)
                self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
                self.assertGreater(len(fixture.transport.calls), previous_destination)
                print("group preparation", major, mode, timing.connection_count, timing.schema_check_count, len(sql), len(fixture.transport.calls) - previous_destination)
                self.assertLessEqual(timing.connection_count, 36)
                self.assertLessEqual(timing.schema_check_count, 33)
                self.assertLessEqual(len(sql), 430)
                self.assertEqual(timing.lock_retry_count, 0)
                # Full reopen runs with no native calls, even in a new service.
                seen = tuple(fixture.transport.calls)
                replay_runtime = compiled_group_runtime(fixture)
                with collect_duckdb_request_timings() as replay_timing, count_duckdb_statements() as replay_sql:
                    self.assertEqual(self._prepare(replay_runtime, fixture, args), receipt)
                print("group preparation replay", major, mode, replay_timing.connection_count, replay_timing.schema_check_count, len(replay_sql))
                self.assertLessEqual(replay_timing.connection_count, 8)
                self.assertLessEqual(replay_timing.schema_check_count, 8)
                self.assertLessEqual(len(replay_sql), 125)
                self.assertEqual(tuple(fixture.transport.calls), seen)
                self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
                with self.assertRaises(MigrationConflictError):
                    self._prepare(runtime, fixture, {**args, "operation_id": str(uuid4())})

    def test_drift_and_unqualified_create_before_any_child_reservation(self):
        fixture, _, args = self._saved("20.0", "REMOTE")
        runtime = compiled_group_runtime(fixture)
        calls = tuple(fixture.transport.calls)
        with self.assertRaisesRegex(MigrationConflictError, "test runs only"):
            self._prepare(runtime, fixture, {**args, "purpose": MigrationRunPurpose.PRODUCTION})
        with self.assertRaisesRegex(MigrationConflictError, "changed"):
            self._prepare(runtime, fixture, {**args, "expected_draft_revision": 2})
        self.assertEqual(tuple(fixture.transport.calls), calls)
        original = fixture.state_reader.get_company_destination_state

        def changed_authority(*args, **kwargs):
            current = original(*args, **kwargs)
            return replace(current, revision=current.revision + 1)

        # The historical DRAFT authority check must still run before any RPC
        # when reusing the matcher's initial live-admission database scope.
        with (
            patch.object(fixture.state_reader, "get_company_destination_state", side_effect=changed_authority),
            self.assertRaisesRegex(MigrationConflictError, "authority changed"),
        ):
            self._prepare(runtime, fixture, args)
        self.assertEqual(tuple(fixture.transport.calls), calls)
        fixture.transport.rows[4][fixture.source_fake.model][0]["x_setting"] = "Changed after review"
        with self.assertRaisesRegex(MigrationConflictError, "changed"):
            self._prepare(runtime, fixture, args)
        with self.assertRaises(MigrationNotFoundError):
            fixture.foundation.get_operation_intent(args["operation_id"])
        fixture, draft, args = self._saved("20.0", "LOCAL", missing=True)
        self.assertIn("GROUP_LOGICAL_CREATES_UNQUALIFIED", company_draft_preparation_blockers(draft))
        runtime = compiled_group_runtime(fixture)
        calls = tuple(fixture.transport.calls)
        with self.assertRaisesRegex(MigrationConflictError, "unqualified"):
            self._prepare(runtime, fixture, args)
        self.assertEqual(tuple(fixture.transport.calls), calls)
        with self.assertRaises(MigrationNotFoundError):
            fixture.foundation.get_operation_intent(args["operation_id"])

    def test_explicit_keep_is_reconstructed_without_new_review(self):
        fixture, draft, args = self._saved("20.0", "REMOTE", keep_setting=True)
        receipt = self._prepare(compiled_group_runtime(fixture), fixture, args)
        self.assertEqual(receipt.request.review_hash, draft.revision.request.review_hash)
        self.assertEqual(receipt.request.ownership_hash, draft.revision.request.ownership_hash)
        self.assertFalse(any(child.unresolved_rows for child in receipt.request.children))

    def test_retry_after_reserved_child_roots_reconstructs_exact_review(self):
        fixture, _, args = self._saved("20.0", "LOCAL")
        runtime = compiled_group_runtime(fixture)
        with (
            patch("impodo.application.data_version.company_group_child_service.build_company_child_compilation_inputs", side_effect=RuntimeError("interrupted")),
            self.assertRaisesRegex(RuntimeError, "interrupted"),
        ):
            self._prepare(runtime, fixture, args)
        receipt = self._prepare(compiled_group_runtime(fixture), fixture, args)
        self.assertEqual(receipt.request.child_receipt.request.operation_id, args["operation_id"])
