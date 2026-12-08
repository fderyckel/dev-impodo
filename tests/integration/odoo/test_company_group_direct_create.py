"""Prepare exact direct-owned CREATE rows without granting native authority."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_group_direct_create import (
    prepared_direct_create_count,
)
from impodo.application.data_version.company_group_preflight import (
    company_direct_create_prepared_count,
    company_draft_preparation_blockers,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationNotFoundError,
)
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.shared.models import target_record_binding_hash
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.integration.odoo.test_company_group_preflight import compiled_group_runtime
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupDirectCreateTests(unittest.TestCase):
    def _check(self, major, mode, *, shared=False, constraint=True):
        fixture = fixtures.company_destination_fixture(
            self, major, mode, direct_create=True, direct_create_shared=shared,
        )
        if not constraint:
            fixture.transport.constraint_rows = []
        runtime = compiled_group_runtime(fixture)
        source_calls = tuple(fixture.source_fake.calls)
        remote_before = len(fixture.transport.calls)
        with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
            checked = runtime.matching.check(
                actor=LOCAL_ACTOR, inputs=fixture.inputs, mapping=fixture.mapping, choices=fixture.choices,
            )
        self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
        self.assertEqual(timing.lock_retry_count, 0)
        self.assertLessEqual(timing.connection_count, 12)
        self.assertLessEqual(timing.schema_check_count, 12)
        self.assertLessEqual(len(sql), 118)
        print("direct-create matching", major, mode, timing.connection_count,
              timing.schema_check_count, len(sql), len(fixture.transport.calls) - remote_before)
        return fixture, runtime, checked

    def _save(self, fixture, runtime, checked, *, group_id=None, revision=None):
        source_calls = tuple(fixture.source_fake.calls)
        destination_calls = tuple(fixture.transport.calls)
        with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
            draft = runtime.drafts.save_checked(
                fixture.inputs, fixture.mapping, checked,
                actor=LOCAL_ACTOR, group_id=group_id or str(uuid4()),
                expected_revision=revision, operation_id=str(uuid4()),
            )
        print("direct-create draft", timing.connection_count, timing.schema_check_count, len(sql))
        self.assertEqual(timing.lock_retry_count, 0)
        self.assertLessEqual(timing.connection_count, 8)
        self.assertLessEqual(timing.schema_check_count, 8)
        self.assertLessEqual(len(sql), 130)
        self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
        self.assertEqual(tuple(fixture.transport.calls), destination_calls)
        return draft

    def test_exact_direct_create_preparation_is_not_native_approval(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, runtime, checked = self._check(major, mode)
                self.assertEqual(checked.review.totals.logical_creates, 3)
                self.assertEqual(checked.review.totals.blocked, 0)
                self.assertTrue(all(len(match.direct_create_models) == 1 for match in checked.matches))
                source_calls = tuple(fixture.source_fake.calls)
                destination_calls = tuple(fixture.transport.calls)
                draft = self._save(fixture, runtime, checked)
                self.assertEqual(company_direct_create_prepared_count(draft), 3)
                self.assertIn("GROUP_DIRECT_CREATE_PREPARED_NATIVE_UNQUALIFIED", company_draft_preparation_blockers(draft))
                self.assertNotIn("GROUP_LOGICAL_CREATES_UNQUALIFIED", company_draft_preparation_blockers(draft))
                preparations = draft.manifest.header["direct_create_preparation"]
                self.assertEqual(len(preparations), 3)
                self.assertEqual({item["row_count"] for item in preparations}, {1})
                self.assertEqual(
                    {item["expected_company_binding_hash"] for item in preparations},
                    {target_record_binding_hash("res.company", company) for company in (4, 8, 10)},
                )
                self.assertEqual(len({item["prospective_rows_hash"] for item in preparations}), 3)
                altered = {**draft.manifest.header, "direct_create_preparation": [
                    {**preparations[0], "expected_company_binding_hash": preparations[1]["expected_company_binding_hash"]},
                    *preparations[1:],
                ]}
                with self.assertRaisesRegex(MigrationFoundationError, "coverage changed"):
                    prepared_direct_create_count(altered, logical_creates=3)
                op = str(uuid4())
                owner = draft.revision.request.owner
                with self.assertRaisesRegex(MigrationConflictError, "unqualified"):
                    runtime.children.prepare_checked_draft(
                        runtime.source, fixture.inputs, fixture.mapping, runtime.matching,
                        actor=LOCAL_ACTOR, group_id=owner.group_id,
                        expected_draft_revision=draft.revision.revision, operation_id=op,
                    )
                with self.assertRaises(MigrationNotFoundError):
                    fixture.foundation.get_operation_intent(op)
                # Preparation publishes only authenticated DRAFT evidence,
                # so the group can still change its review rather than strand roots.
                next_draft = self._save(
                    fixture, runtime, checked, group_id=owner.group_id, revision=draft.revision.revision,
                )
                self.assertEqual(next_draft.revision.revision, 2)
                self.assertEqual(company_direct_create_prepared_count(next_draft), 3)
                self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
                self.assertEqual(tuple(fixture.transport.calls), destination_calls)
                self.assertFalse(any(url.endswith(("/create", "/write", "/load", "/unlink")) for url, _, _ in destination_calls))

    def test_shared_visibility_and_missing_native_constraint_do_not_qualify(self):
        for shared, constraint in ((True, True), (False, False)):
            with self.subTest(shared=shared, constraint=constraint):
                fixture, runtime, checked = self._check("20.0", "REMOTE", shared=shared, constraint=constraint)
                draft = self._save(fixture, runtime, checked)
                self.assertGreater(draft.revision.request.totals.logical_creates, 0)
                self.assertEqual(company_direct_create_prepared_count(draft), 0)
                self.assertIn("GROUP_LOGICAL_CREATES_UNQUALIFIED", company_draft_preparation_blockers(draft))

    def test_capability_spoof_cannot_publish_prepared_candidate(self):
        fixture, runtime, checked = self._check("20.0", "LOCAL")
        first = checked.matches[0]
        capability = first.direct_create_models[0]
        bad = replace(capability, destination_unique_constraint_hashes=("sha256:" + "0" * 64,))
        spoofed = replace(checked, matches=(replace(first, direct_create_models=(bad,)), *checked.matches[1:]))
        with self.assertRaisesRegex(MigrationFoundationError, "capability evidence changed"):
            self._save(fixture, runtime, spoofed)

    def test_qualification_adds_no_native_or_local_reads(self):
        fixture, runtime, checked = self._check("20.0", "LOCAL")
        before = len(fixture.transport.calls)
        with patch(
            "impodo.application.data_version.company_group_matching_service.qualify_direct_create_models",
            return_value=(),
        ), collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
            baseline = runtime.matching.check(
                actor=LOCAL_ACTOR, inputs=fixture.inputs, mapping=fixture.mapping, choices=fixture.choices,
            )
        self.assertFalse(any(match.direct_create_models for match in baseline.matches))
        self.assertEqual(checked.review.totals, baseline.review.totals)
        self.assertEqual((timing.connection_count, timing.schema_check_count, len(sql)), (12, 12, 118))
        self.assertEqual(len(fixture.transport.calls) - before, 97)
