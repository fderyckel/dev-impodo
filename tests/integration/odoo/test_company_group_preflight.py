"""Recheck durable group-owned scalar DRAFTs via the shared matcher, read-only."""

from __future__ import annotations

import unittest
from itertools import product
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.domain.run.models import MigrationRunPurpose, MigrationRunState
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.web.composition.company_group_matching import (
    build_company_transfer_group_runtime,
)
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.support.database_probe import count_duckdb_statements


def compiled_group_runtime(fixture):
    """Recompose the exact live group runtime over the retained stores."""
    return build_company_transfer_group_runtime(
        access=fixture.access,
        bindings=fixture.bindings,
        destination_workspaces=fixture.state_reader,
        secret_store=fixture.secret_store,
        foundation=fixture.foundation,
        artifacts=fixture.artifacts,
        project_evidence=fixture.project_evidence,
        gateway_factory=lambda state, secret, cancellation: (
            Json2CompanyDestinationMatchingGateway(
                state,
                secret,
                transport=fixture.transport,
                cancellation=cancellation,
            )
        ),
    )


def compiled_group_fixture(test_case, major, mode, *, missing=False):
    """Create one protected and fully compiled DRAFT using the actual shared engine."""
    fixture = fixtures.company_destination_fixture(
        test_case, major, mode, compare_company=True, missing_target=missing
    )
    runtime = compiled_group_runtime(fixture)
    checked = runtime.matching.check(
        actor=LOCAL_ACTOR,
        inputs=fixture.inputs,
        mapping=fixture.mapping,
        choices=fixture.choices,
    )
    draft = runtime.drafts.save_checked(
        fixture.inputs,
        fixture.mapping,
        checked,
        actor=LOCAL_ACTOR,
        group_id=str(uuid4()),
        operation_id=str(uuid4()),
        expected_revision=None,
    )
    owner = draft.revision.request.owner
    args = {
        "actor": LOCAL_ACTOR,
        "group_id": owner.group_id,
        "expected_draft_revision": draft.revision.revision,
        "operation_id": str(uuid4()),
    }
    children = runtime.children.provision_checked(
        fixture.inputs,
        fixture.mapping,
        checked,
        purpose=MigrationRunPurpose.TEST,
        **args,
    )
    compiled = runtime.children.publish_compiled_drafts(
        runtime.source,
        fixture.inputs,
        fixture.mapping,
        checked,
        checked.review,
        checked.ownership,
        **args,
    )
    test_case.assertEqual(compiled.request.child_receipt, children)
    args.pop("operation_id")
    return fixture, runtime, compiled, args

class CompanyGroupPreflightTests(unittest.TestCase):
    def test_current_and_drift_both_majors_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, runtime, compiled, args = compiled_group_fixture(self, major, mode)
                self.assertEqual(
                    sum(child.unresolved_rows for child in compiled.request.children), 0
                )
                previous_source = tuple(fixture.source_fake.calls)
                previous_destination = len(fixture.transport.calls)
                with (
                    collect_duckdb_request_timings() as timing,
                    count_duckdb_statements() as sql,
                ):
                    report = runtime.preflight.check(
                        fixture.inputs, fixture.mapping, **args
                    )
                print(
                    "group preflight",
                    major,
                    mode,
                    timing.connection_count,
                    timing.schema_check_count,
                    len(sql),
                    len(fixture.transport.calls) - previous_destination,
                    report.blockers,
                )
                self.assertTrue(report.no_drift, report.blockers)
                self.assertEqual(report.compilation_hash, compiled.content_hash)
                self.assertEqual(len(report.fresh_context_plan_hashes), 3)
                self.assertIsNotNone(report.fresh_review_hash)
                self.assertIsNotNone(report.fresh_ownership_hash)
                self.assertLessEqual(timing.connection_count, 30)
                self.assertLessEqual(timing.schema_check_count, 30)
                self.assertLessEqual(len(sql), 350)
                self.assertEqual(timing.lock_retry_count, 0)
                self.assertEqual(tuple(fixture.source_fake.calls), previous_source)
                self.assertGreater(len(fixture.transport.calls), previous_destination)
                for child in compiled.request.child_receipt.children:
                    run = fixture.foundation.get_migration_run(child.migration_run_id)
                    self.assertIs(run.state, MigrationRunState.DRAFT)
                    self.assertIsNone(run.target_binding_id)
                if major == "20.0" and mode == "LOCAL":
                    fixture.transport.rows[4][fixture.source_fake.model][0][
                        "x_setting"
                    ] = "Changed after review"
                    drift = runtime.preflight.check(
                        fixture.inputs, fixture.mapping, **args
                    )
                    self.assertFalse(drift.no_drift)
                    self.assertIn("GROUP_LOGICAL_COMPARISON_DRIFT", drift.blockers)
                    fixture.transport.rows[4][fixture.source_fake.model][0][
                        "x_setting"
                    ] = "Other setting"
                    fixture.transport.fields[fixture.source_fake.model]["x_setting"][
                        "string"
                    ] = "Changed metadata label"
                    metadata_drift = runtime.preflight.check(
                        fixture.inputs, fixture.mapping, **args
                    )
                    self.assertFalse(metadata_drift.no_drift)
                    self.assertIn(
                        "GROUP_DESTINATION_SNAPSHOT_DRIFT", metadata_drift.blockers
                    )

    def test_missing_logical_create_blocks_before_any_rpc(self):
        fixture, runtime, compiled, args = compiled_group_fixture(self, "20.0", "REMOTE", missing=True)
        source_calls = tuple(fixture.source_fake.calls)
        destination_calls = tuple(fixture.transport.calls)
        report = runtime.preflight.check(fixture.inputs, fixture.mapping, **args)
        self.assertFalse(report.no_drift)
        self.assertIn("GROUP_COMPILED_ROWS_UNQUALIFIED", report.blockers)
        self.assertFalse(report.fresh_context_plan_hashes)
        self.assertEqual(compiled.content_hash, report.compilation_hash)
        self.assertEqual(source_calls, tuple(fixture.source_fake.calls))
        self.assertEqual(destination_calls, tuple(fixture.transport.calls))
