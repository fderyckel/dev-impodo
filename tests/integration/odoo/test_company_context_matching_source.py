"""Protect exact company matching operands and one-scan database budgets."""

from __future__ import annotations

import unittest
from itertools import product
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
from impodo.application.destination_matching_service import DestinationMatchKeyChoice
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_capture import odoo_column_stable_key
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.workspace.errors import WorkspaceError
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_scoped_capture as fixtures
from tests.support.database_probe import count_duckdb_statements


def _custom(version, mode, *, empty=False):
    fake = fixtures._global_fixture(version, mode)
    fake.fields["flag"] = fixtures._field("boolean")

    def row(identifier, key, flag):
        return fixtures._row(
            identifier,
            contextual_value=key,
            name=f"Unretained name {identifier}",
            factor=1.25,
            flag=flag,
        )

    fake.rows = {
        (3, 7, 9): [
            row(101, " North ", False),
            row(102, "North", True),
            row(103, "South", True),
        ],
        (3,): [row(101, " North ", False), row(102, "North", True)],
        (7,): [row(101, False, False), row(103, "South", True)],
        (9,): [row(101, "Branch", False)],
    }
    if empty:
        fake.rows = {context: [] for context in fake.rows}
    return fake


class CompanyContextMatchingSourceTests(unittest.TestCase):
    def _accepted(self, major, mode, *, empty=False):
        fixture = fixtures.CompanyScopedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        fake, scopes, captures, binding, repository, draft = fixture.fixture(
            version=f"{major}.0",
            mode=mode,
            fake_factory=lambda version, mode: _custom(version, mode, empty=empty),
        )
        gateway = fake.gateway()
        plan = captures.prepare(
            binding,
            gateway,
            selection=OdooCompanyCaptureSelection(
                fake.model, ("contextual_value", "flag", "name")
            ),
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        published = CompanyCapturePublicationService(
            scopes, captures, fixture.test_artifacts, fixture.test_observations
        ).publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)
        verifier = CompanyCaptureEvidenceVerifier(
            fixture.test_artifacts, fixture.test_observations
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
        return fake, binding, frozen, CompanyContextMatchingSourceService(projection)

    def test_one_protected_context_input_scan_and_no_reader_database_calls(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fake, binding, frozen, service = self._accepted(major, mode)
                dataset_id = frozen.datasets[0].dataset_id
                key = odoo_column_stable_key(fake.model, "contextual_value")
                flag = odoo_column_stable_key(fake.model, "flag")
                omitted = odoo_column_stable_key(fake.model, "name")
                workspace = str(uuid4())
                arguments = {
                    "actor": LOCAL_ACTOR,
                    "matching_workspace_id": workspace,
                    "required_columns": {dataset_id: (key, flag)},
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
                projection_model = inputs.projection.models[0]
                views = {
                    context.company_id: inputs.context_for(context.context_hash)
                    for context in projection_model.contexts
                }
                self.assertEqual(set(views), {3, 7, 9})
                expected = {3: ("North", "North"), 7: (None, "South"), 9: ("Branch",)}
                counts = {3: (("North", 2),), 7: (("South", 1),), 9: (("Branch", 1),)}
                raw = {
                    3: ((False, " North "), (True, "North")),
                    7: ((False, None), (True, "South")),
                    9: ((False, "Branch"),),
                }
                with (
                    collect_duckdb_request_timings() as reader_timings,
                    count_duckdb_statements() as reader_sql,
                ):
                    for company, view in views.items():
                        dataset = view.selection.datasets[0]
                        self.assertEqual(dataset.dataset_id, dataset_id)
                        self.assertEqual(dataset.source.context_hash, view.context_hash)
                        self.assertEqual(dataset.row_count, len(expected[company]))
                        self.assertEqual(
                            {column.stable_key for column in dataset.columns},
                            {key, flag, omitted},
                        )
                        self.assertEqual(view.schema.odoo_version, f"{major}.0")
                        self.assertEqual(
                            view.schema.models[0],
                            inputs.projection.verified_models[
                                0
                            ].schema.to_schema_model(),
                        )
                        self.assertEqual(
                            view.source_values.source_key_rows(
                                workspace, dataset_id, key
                            ),
                            expected[company],
                        )
                        self.assertEqual(
                            view.source_values.source_key_tuples(
                                workspace, dataset_id, (key,)
                            ),
                            tuple((value,) for value in expected[company]),
                        )
                        self.assertEqual(
                            view.source_values.source_identity_counts(
                                workspace, dataset_id, key, maximum_distinct_values=10
                            ),
                            counts[company],
                        )
                        self.assertEqual(
                            view.source_values.source_condition_rows(
                                workspace, dataset_id, (flag, key)
                            ),
                            raw[company],
                        )
                        view.require_matching_choices(
                            (DestinationMatchKeyChoice(dataset_id, key),)
                        )
                        with self.assertRaisesRegex(WorkspaceError, "retained"):
                            view.source_values.source_key_rows(
                                workspace, dataset_id, omitted
                            )
                        with self.assertRaisesRegex(
                            WorkspaceError, "another workspace"
                        ):
                            view.source_values.source_key_rows(
                                str(uuid4()), dataset_id, key
                            )
                        for choice in (
                            DestinationMatchKeyChoice(
                                dataset_id, key, scope_fields=("company_id",)
                            ),
                            DestinationMatchKeyChoice(
                                dataset_id, key, destination_handling="reference_only"
                            ),
                        ):
                            with self.assertRaisesRegex(
                                WorkspaceError, "reviewed relationship scope"
                            ):
                                view.require_matching_choices((choice,))
                self.assertEqual(reader_timings.connection_count, 0)
                self.assertEqual(reader_timings.schema_check_count, 0)
                self.assertEqual(len(reader_sql), 0)
                self.assertEqual(tuple(fake.calls), calls)
                self.assertEqual(
                    len({view.selection.content_hash for view in views.values()}), 3
                )
                self.assertEqual(
                    len({view.schema.content_hash for view in views.values()}), 3
                )
                self.assertNotIn(" North ", repr(inputs))
                with self.assertRaisesRegex(WorkspaceError, "selected company"):
                    inputs.context_for(projection_model.manifest.context_hashes[0])
                # Same accepted evidence with different requested column order has
                # unchanged source/schema identity. Values remain operation-local.
                repeated = service.prepare(
                    binding.workspace_id,
                    actor=LOCAL_ACTOR,
                    matching_workspace_id=workspace,
                    required_columns={dataset_id: (flag, key)},
                )
                self.assertEqual(
                    repeated.projection.receipt.content_hash,
                    inputs.projection.receipt.content_hash,
                )
                for original in inputs.contexts:
                    again = repeated.context_for(original.context_hash)
                    self.assertEqual(
                        again.selection.selection_id, original.selection.selection_id
                    )
                    self.assertEqual(
                        again.selection.content_hash, original.selection.content_hash
                    )
                    self.assertEqual(
                        again.schema.content_hash, original.schema.content_hash
                    )
                self.assertEqual(tuple(fake.calls), calls)

    def test_empty_models_keep_verified_columns_and_contexts(self):
        fake, binding, frozen, service = self._accepted(20, "REMOTE", empty=True)
        dataset_id = frozen.datasets[0].dataset_id
        key = odoo_column_stable_key(fake.model, "contextual_value")
        workspace = str(uuid4())
        inputs = service.prepare(
            binding.workspace_id,
            actor=LOCAL_ACTOR,
            matching_workspace_id=workspace,
            required_columns={dataset_id: (key,)},
        )
        self.assertEqual(len(inputs.contexts), 3)
        for view in inputs.contexts:
            self.assertEqual(view.selection.datasets[0].row_count, 0)
            self.assertEqual(
                view.source_values.source_key_rows(workspace, dataset_id, key), ()
            )
            self.assertEqual(view.source_origins[dataset_id], ())
            self.assertEqual(view.source_origin_fields[dataset_id], ())
            view.require_matching_choices((DestinationMatchKeyChoice(dataset_id, key),))
        with self.assertRaisesRegex(WorkspaceError, "accepted company capture"):
            service.prepare(
                binding.workspace_id,
                actor=LOCAL_ACTOR,
                matching_workspace_id=workspace,
                required_columns={dataset_id: ("unknown-column",)},
            )
