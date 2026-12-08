"""Expand checked context values through the same authenticated source reader."""

from __future__ import annotations

import unittest
from dataclasses import replace
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_group_execution_source import (
    prepare_company_group_execution_source,
)
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.workspace.errors import WorkspaceError
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupExecutionSourceTests(unittest.TestCase):
    def test_complete_rows_and_exact_existing_scope_in_one_authenticated_scan(self):
        for version, mode in (("19.0", "LOCAL"), ("20.0", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture = fixtures.company_destination_fixture(
                    self,
                    version,
                    mode,
                    compare_extra=True,
                    compare_membership=True,
                )
                initial = fixture.inputs
                first = initial.contexts[0]
                with self.assertRaises(WorkspaceError):
                    list(
                        first.iter_full_rows(first.selection.datasets[0].dataset_id)
                    )
                source_calls = tuple(fixture.source_fake.calls)
                destination_calls = tuple(fixture.transport.calls)
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    full = prepare_company_group_execution_source(
                        CompanyContextMatchingSourceService(fixture.projection),
                        initial,
                        actor=LOCAL_ACTOR,
                    )
                self.assertEqual(full.projection, initial.projection)
                self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
                self.assertEqual(tuple(fixture.transport.calls), destination_calls)
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                self.assertLessEqual(len(sql), 44)
                for before, after in zip(initial.contexts, full.contexts, strict=True):
                    self.assertEqual(
                        before.relationship_review, after.relationship_review
                    )
                    self.assertEqual(
                        before.selection.content_hash, after.selection.content_hash
                    )
                    self.assertEqual(
                        before.schema.content_hash, after.schema.content_hash
                    )
                    self.assertEqual(before.source_origins, after.source_origins)
                    dataset = after.selection.datasets[0]
                    (row,) = tuple(after.iter_full_rows(dataset.dataset_id))
                    self.assertEqual(row.number, 1)
                    self.assertEqual(row.values["factor"], 1.25)
                    self.assertIn(
                        row.values["contextual_value"], ("North", "Central", "Branch")
                    )
                    row.values["factor"] = 999.0
                    self.assertEqual(
                        next(after.iter_full_rows(dataset.dataset_id)).values[
                            "factor"
                        ],
                        1.25,
                    )
                changed = replace(
                    first,
                    source_values=replace(
                        first.source_values, matching_workspace_id=str(uuid4())
                    ),
                )
                with self.assertRaises(MigrationFoundationError):
                    prepare_company_group_execution_source(
                        CompanyContextMatchingSourceService(fixture.projection),
                        replace(initial, contexts=(changed, *initial.contexts[1:])),
                        actor=LOCAL_ACTOR,
                    )


if __name__ == "__main__":
    unittest.main()
