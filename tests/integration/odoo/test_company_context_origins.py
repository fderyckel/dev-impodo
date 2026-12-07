"""Verify context-local protected relationship origin pages and input budgets."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_capture import odoo_column_stable_key
from impodo.domain.odoo_provenance import ODOO_ORIGIN_BATCH_MAX_ROWS
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.workspace.errors import WorkspaceError
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_scoped_capture as fixtures
from tests.support.database_probe import count_duckdb_statements


def _relationship_fixture(version, mode, *, paged=False):
    fake = fixtures._global_fixture(version, mode)
    fake.fields["contact_ids"] = fixtures._field(
        "many2many", relation="x_custom.contact"
    )
    fake.fields["other_id"] = fixtures._field("many2one", relation="x_custom.other")
    fake.fields["flag"] = fixtures._field("boolean")

    def row(identifier, members):
        return fixtures._row(
            identifier,
            name=f"Item {identifier}",
            flag=False,
            contact_ids=members,
            other_id=[21, "Other"],
        )

    if paged:
        # One more observed record than the native provenance page size; the
        # other contexts' zero row counts are not fabricated relationship blanks.
        north = [
            row(1001 + index, [9001, 9002])
            for index in range(ODOO_ORIGIN_BATCH_MAX_ROWS + 1)
        ]
        fake.rows = {(3, 7, 9): north, (3,): north, (7,): [], (9,): []}
    else:
        fake.rows = {
            (3, 7, 9): [
                row(101, [9001, 9002, 9003]),
                row(102, [9004]),
                row(103, [9005]),
            ],
            (3,): [row(101, [9001]), row(102, [9004])],
            (7,): [row(101, []), row(103, [9005])],
            (9,): [row(101, [9002])],
        }
    return fake


class CompanyContextOriginsTests(unittest.TestCase):
    def _accepted(self, major, mode, *, paged=False):
        fixture = fixtures.CompanyScopedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        fake, scopes, captures, binding, repository, draft = fixture.fixture(
            version=f"{major}.0",
            mode=mode,
            fake_factory=lambda version, mode: _relationship_fixture(
                version, mode, paged=paged
            ),
        )
        gateway = fake.gateway()
        plan = captures.prepare(
            binding,
            gateway,
            selection=OdooCompanyCaptureSelection(
                fake.model,
                ("name", "flag"),
                ("contact_ids", "other_id"),
            ),
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        published = CompanyCapturePublicationService(
            scopes, captures, fixture.test_artifacts, fixture.test_observations
        ).publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)
        verifier = CompanyCaptureEvidenceVerifier(
            fixture.test_artifacts,
            fixture.test_observations,
        )
        data = repository.get_data_version(published.data_version_id)
        frozen = scopes.accept_capture_set(
            binding,
            verifier,
            actor=LOCAL_ACTOR,
            expected_data_version_revision=data.optimistic_revision,
            expected_package_revision=published.revision,
            operation_id=str(uuid4()),
        )
        projection = CompanySourceProjectionService(
            CompanyProjectionAdmissionService(
                repository,
                scopes.access,
                scopes.bindings,
                scopes.protected,
                local_operation=run_local_operation_sync,
            ),
            verifier,
        )
        return (
            fake,
            binding,
            frozen,
            projection,
            CompanyContextMatchingSourceService(projection),
        )

    def test_exact_observed_origins_on_both_majors_and_connection_modes(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fake, binding, frozen, projection, service = self._accepted(major, mode)
                dataset_id = frozen.datasets[0].dataset_id
                workspace = str(uuid4())
                arguments = {
                    "actor": LOCAL_ACTOR,
                    "matching_workspace_id": workspace,
                    "required_columns": {
                        dataset_id: (
                            odoo_column_stable_key(fake.model, "flag"),
                            odoo_column_stable_key(fake.model, "name"),
                        )
                    },
                    "required_relationships": {dataset_id: ("contact_ids",)},
                }
                calls = tuple(fake.calls)
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    inputs = service.prepare(binding.workspace_id, **arguments)
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                self.assertLessEqual(len(sql), 44)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertEqual(tuple(fake.calls), calls)
                views = {
                    context.company_id: inputs.context_for(context.context_hash)
                    for context in inputs.projection.models[0].contexts
                }
                expected = {
                    3: ((101, 102), ((9001,), (9004,))),
                    7: ((101, 103), ((), (9005,))),
                    9: ((101,), ((9002,),)),
                }
                with (
                    collect_duckdb_request_timings() as read,
                    count_duckdb_statements() as read_sql,
                ):
                    for company, view in views.items():
                        (batch,) = view.source_origins[dataset_id]
                        self.assertEqual(batch.first_row_ordinal, 1)
                        self.assertEqual(batch.odoo_ids, expected[company][0])
                        self.assertEqual(len(batch.write_dates), len(batch.odoo_ids))
                        self.assertTrue(
                            all(
                                value is not None and value.tzinfo == UTC
                                for value in batch.write_dates
                            )
                        )
                        (column,) = batch.relationships
                        self.assertEqual(
                            (column.field_name, column.kind, column.relation_model),
                            ("contact_ids", "many2many", "x_custom.contact"),
                        )
                        self.assertEqual(column.values, expected[company][1])
                        self.assertEqual(
                            view.source_origin_fields[dataset_id], ("contact_ids",)
                        )
                        self.assertFalse(
                            view.relationship_review.allows(fake.model, "contact_ids")
                        )
                        self.assertEqual(
                            repr(view), "<CompanyContextMatchingInput protected>"
                        )
                self.assertEqual(read.connection_count, 0)
                self.assertEqual(read.schema_check_count, 0)
                self.assertEqual(len(read_sql), 0)
                self.assertEqual(tuple(fake.calls), calls)

                # Rejoining original typed cells does not mistake integer zero
                # for captured False or create a new row object in the reader.
                def compare(record, ordinal, *, _inputs=inputs):
                    view = _inputs.context_for(record.context.context_hash)
                    view.source_values.require_observed_row(record, ordinal)
                    altered = replace(
                        record,
                        shared_values=tuple(
                            (name, 0 if name == "flag" else value)
                            for name, value in record.shared_values
                        ),
                    )
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "scalar observation changed"
                    ):
                        view.source_values.require_observed_row(altered, ordinal)

                projection.scan(
                    binding.workspace_id, actor=LOCAL_ACTOR, consume_context=compare
                )
                self.assertEqual(tuple(fake.calls), calls)
                alternate = service.prepare(
                    binding.workspace_id,
                    **{**arguments, "required_relationships": {}},
                )
                for original in inputs.contexts:
                    view = alternate.context_for(original.context_hash)
                    self.assertEqual(view.source_origin_fields[dataset_id], ())
                    self.assertEqual(
                        view.source_origins[dataset_id][0].relationships, ()
                    )
                    self.assertEqual(
                        view.source_origins[dataset_id][0].odoo_ids,
                        original.source_origins[dataset_id][0].odoo_ids,
                    )
                    self.assertNotEqual(
                        view.selection.content_hash, original.selection.content_hash
                    )
                    self.assertNotEqual(
                        view.schema.content_hash, original.schema.content_hash
                    )

    def test_bounded_origin_pages_and_combined_candidate_cap(self):
        fake, binding, frozen, _, service = self._accepted(20, "REMOTE", paged=True)
        dataset_id = frozen.datasets[0].dataset_id
        columns = {dataset_id: (odoo_column_stable_key(fake.model, "name"),)}
        arguments = {
            "actor": LOCAL_ACTOR,
            "matching_workspace_id": str(uuid4()),
            "required_columns": columns,
            "required_relationships": {dataset_id: ("contact_ids",)},
        }
        calls = tuple(fake.calls)
        inputs = service.prepare(binding.workspace_id, **arguments)
        views = {
            context.company_id: inputs.context_for(context.context_hash)
            for context in inputs.projection.models[0].contexts
        }
        pages = views[3].source_origins[dataset_id]
        self.assertEqual(
            tuple(page.first_row_ordinal for page in pages),
            (1, ODOO_ORIGIN_BATCH_MAX_ROWS + 1),
        )
        self.assertEqual(
            tuple(page.row_count for page in pages), (ODOO_ORIGIN_BATCH_MAX_ROWS, 1)
        )
        self.assertEqual(
            tuple(identifier for page in pages for identifier in page.odoo_ids),
            tuple(range(1001, 1002 + ODOO_ORIGIN_BATCH_MAX_ROWS)),
        )
        self.assertEqual(pages[-1].relationships[0].values, ((9001, 9002),))
        for company in (7, 9):
            self.assertEqual(
                views[company].source_origin_fields[dataset_id], ("contact_ids",)
            )
            self.assertEqual(views[company].source_origins[dataset_id], ())
        # Explicitly unknown or uncaptured relationship names cannot become
        # origin columns, including for contexts whose observed row count is 0.
        for relationships in (
            {dataset_id: ("unknown",)},
            {"unknown-dataset": ("contact_ids",)},
        ):
            with self.assertRaisesRegex(WorkspaceError, "accepted company capture"):
                service.prepare(
                    binding.workspace_id,
                    **{**arguments, "required_relationships": relationships},
                )

        # Exercise the operation-local combined byte cap, not the unrelated
        # source artifact admission cap. An individually modest origin row plus
        # scalars must exceed the reduced candidate limit safely.
        policy = odoo_source_policy(20)
        self.assertIsNotNone(policy)
        with (
            patch(
                "impodo.application.data_version.company_context_matching_source.odoo_source_policy",
                return_value=replace(policy, max_snapshot_bytes=250),
            ),
            self.assertRaisesRegex(WorkspaceError, "protected candidate size limit"),
        ):
            service.prepare(binding.workspace_id, **arguments)
        self.assertEqual(tuple(fake.calls), calls)
