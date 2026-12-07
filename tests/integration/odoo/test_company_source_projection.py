"""Verify the complete accepted group projection without an Odoo connection."""

from __future__ import annotations

import json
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
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_capture_acceptance as fixtures
from tests.integration.odoo import test_company_scoped_capture as capture_fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanySourceProjectionTests(unittest.TestCase):
    def _accepted(self, *, version="20.0", mode="REMOTE"):
        fixture = fixtures.CompanyCaptureAcceptanceTests()
        self.addCleanup(fixture.doCleanups)
        fake, scopes, binding, repository, published, verifier = fixture._published(
            version=version, mode=mode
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
        admission = CompanyProjectionAdmissionService(
            repository,
            scopes.access,
            scopes.bindings,
            scopes.protected,
            local_operation=run_local_operation_sync,
        )
        return (
            fake,
            binding,
            repository,
            frozen,
            CompanySourceProjectionService(admission, verifier),
        )

    def test_complete_model_set_includes_empty_models_and_rejects_late_corruption(self):
        for version in ("19.0", "20.0"):
            with self.subTest(version=version):
                fixture = capture_fixtures.CompanyScopedCaptureTests()
                self.addCleanup(fixture.doCleanups)
                fake, scopes, captures, binding, repository, draft = fixture.fixture(
                    version=version
                )
                custom = capture_fixtures._global_fixture(version, "REMOTE")
                if version == "20.0":
                    custom.rows = {context: [] for context in custom.rows}
                gateways = {fake.model: fake.gateway(), custom.model: custom.gateway()}

                class GatewaySet:
                    def __init__(self, model_gateways):
                        self.gateways = model_gateways

                    def recheck_scope(self, *args, **kwargs):
                        for gateway in self.gateways.values():
                            gateway.recheck_scope(*args, **kwargs)

                    def probe_context(self, scope, selection, context, **kwargs):
                        return self.gateways[selection.model].probe_context(
                            scope, selection, context, **kwargs
                        )

                    def count_matching(self, request, *args, **kwargs):
                        return self.gateways[request.model].count_matching(
                            request, *args, **kwargs
                        )

                    def open_capture(self, request, *args, **kwargs):
                        return self.gateways[request.model].open_capture(
                            request, *args, **kwargs
                        )

                gateway = GatewaySet(gateways)
                plans = tuple(
                    captures.prepare(
                        binding,
                        gateway,
                        selection=selection,
                        actor=LOCAL_ACTOR,
                        expected_package_revision=draft.revision,
                    )
                    for selection in (
                        capture_fixtures.ACCOUNT_SELECTION,
                        OdooCompanyCaptureSelection(
                            custom.model, ("contextual_value",)
                        ),
                    )
                )
                publisher = CompanyCapturePublicationService(
                    scopes, captures, fixture.test_artifacts, fixture.test_observations
                )
                published = publisher.publish(
                    binding, gateway, plans, actor=LOCAL_ACTOR
                )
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
                admission = CompanyProjectionAdmissionService(
                    repository,
                    scopes.access,
                    scopes.bindings,
                    scopes.protected,
                    local_operation=run_local_operation_sync,
                )
                service = CompanySourceProjectionService(admission, verifier)
                observed = []
                result = service.scan(
                    binding.workspace_id,
                    actor=LOCAL_ACTOR,
                    consume_logical=observed.append,
                )
                self.assertEqual(len(result.models), 2)
                self.assertEqual(
                    {
                        model.manifest.model: model.manifest.row_count
                        for model in result.models
                    },
                    {fake.model: 4, custom.model: 1 if version == "19.0" else 0},
                )
                self.assertEqual(
                    sum(summary.logical_row_count for summary in result.receipt.models),
                    len(observed),
                )
                if version == "19.0":
                    last = frozen.datasets[-1]
                    manifest = OdooCompanyCaptureManifest.from_dict(
                        last.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
                    )
                    with fixture.test_artifacts.materialize_source_snapshot(
                        frozen.data_version_id,
                        last.snapshot_storage_key,
                        expected_sha256=manifest.snapshot_artifact_hash,
                    ) as path:
                        original_path = path
                    original_path.write_bytes(b"Fictional damaged final model snapshot")
                    observed.clear()
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "unavailable or changed"
                    ):
                        service.scan(
                            binding.workspace_id,
                            actor=LOCAL_ACTOR,
                            consume_logical=observed.append,
                        )
                    self.assertEqual(len(observed), frozen.datasets[0].row_count)

    def test_context_views_preserve_one_origin_and_explicit_availability(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fake, binding, repository, frozen, service = self._accepted(
                    version=version, mode=mode
                )
                calls = tuple(fake.calls)
                logical = []
                views = {3: [], 7: [], 9: []}

                def consume(context, ordinal, views=views):
                    views[context.context.company_id].append(
                        (context, context.to_source_row(ordinal))
                    )

                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    result = service.scan(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        consume_logical=logical.append,
                        consume_context=consume,
                    )
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                self.assertLessEqual(len(sql), 44)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertEqual(len(result.models), 1)
                (verified_model,) = result.verified_models
                self.assertEqual(verified_model.manifest, result.models[0].manifest)
                self.assertEqual(
                    verified_model.schema.odoo_major, int(version.split(".")[0])
                )
                self.assertEqual(
                    verified_model.schema.model, result.models[0].manifest.model
                )
                self.assertEqual(
                    verified_model.source_binding, frozen.datasets[0].source
                )
                self.assertEqual(
                    [row.origin.record_id for row in logical], [101, 102, 103, 104]
                )
                self.assertEqual(
                    [row.origin.row_ordinal for row in logical], [1, 2, 3, 4]
                )
                model = result.models[0]
                contexts = {context.company_id: context for context in model.contexts}
                self.assertEqual(contexts[9].root_company_id, 3)
                self.assertEqual(logical[0].direct_membership, (3, 7))
                self.assertEqual(logical[1].direct_membership, (3, 99))
                self.assertIsNone(logical[3].context_record(contexts[3].context_hash))
                self.assertEqual(
                    {
                        company: [
                            (context.origin.record_id, row.number, row.values["code"])
                            for context, row in rows
                        ]
                        for company, rows in views.items()
                    },
                    {
                        3: [(101, 1, "400000"), (102, 2, "600100")],
                        7: [(101, 1, "411000"), (103, 2, "600100"), (104, 3, None)],
                        9: [(101, 1, "400000"), (102, 2, "600100")],
                    },
                )
                self.assertFalse(views[7][1][1].values["active"])
                for rows in views.values():
                    for context, row in rows:
                        self.assertIs(
                            context.origin,
                            logical[context.origin.row_ordinal - 1].origin,
                        )
                        self.assertEqual(
                            set(row.values), {"account_type", "active", "name", "code"}
                        )
                receipt = result.receipt
                self.assertEqual(receipt.acceptance, frozen.company_acceptance)
                self.assertEqual(receipt.models[0].logical_row_count, 4)
                self.assertEqual(
                    dict(receipt.models[0].context_row_counts),
                    {
                        contexts[key].context_hash: len(rows)
                        for key, rows in views.items()
                    },
                )
                serialized = json.dumps(receipt.to_dict())
                for protected in (
                    '"record_id"',
                    '"company_id"',
                    '"values"',
                    '"relationships"',
                    "Trade receivables",
                ):
                    self.assertNotIn(protected, serialized)
                repeated = service.scan(
                    binding.workspace_id,
                    actor=LOCAL_ACTOR,
                    consume_logical=lambda _: None,
                )
                self.assertEqual(repeated.receipt.content_hash, receipt.content_hash)
                self.assertEqual(tuple(fake.calls), calls)
                self.assertEqual(
                    repository.get_source_package(frozen.data_version_id), frozen
                )

    def test_consumer_failure_and_changed_control_evidence_cannot_return_receipt(self):
        _, binding, repository, frozen, service = self._accepted()

        def fail(_):
            raise ValueError("Fictional consumer abandoned candidate")

        with self.assertRaisesRegex(ValueError, "abandoned candidate"):
            service.scan(binding.workspace_id, actor=LOCAL_ACTOR, consume_logical=fail)
        observed = []
        receipt = frozen.company_acceptance
        self.assertIsNotNone(receipt)

        def change_control(row):
            observed.append(row.origin.record_id)
            if len(observed) == 4:
                with repository.database.connect(
                    repository.registry_path
                ) as connection:
                    connection.execute(
                        "UPDATE project_operation_intent SET state = 'PENDING' WHERE operation_id = ?",
                        [receipt.operation_id],
                    )

        with self.assertRaises(MigrationConflictError):
            service.scan(
                binding.workspace_id, actor=LOCAL_ACTOR, consume_logical=change_control
            )
        self.assertEqual(observed, [101, 102, 103, 104])
