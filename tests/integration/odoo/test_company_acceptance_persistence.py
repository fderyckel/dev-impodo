"""Verify durable group acceptance, exact replay and stale local CAS boundaries."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.odoo_database_binding_repository import (
    DuckDbOdooDatabaseBindingRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.service import DataVersionService
from impodo.application.data_version.source_packages import SourcePackageState
from impodo.domain.data_version.models import DataVersionState
from impodo.domain.odoo_database_binding import (
    OdooDatabaseGeneration,
    OdooDatabaseGenerationConflict,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationNotFoundError,
    MigrationOperationReplayError,
    MigrationOperationState,
    utc_now,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_scoped_capture as capture_fixture
from tests.support.database_probe import count_duckdb_statements


class SimulatedAcceptanceInterruption(RuntimeError):
    pass


def interrupt_at(expected_stage: str):
    def interrupt(stage: str) -> None:
        if stage == expected_stage:
            raise SimulatedAcceptanceInterruption(stage)

    return interrupt


class CompanyAcceptancePersistenceTests(unittest.TestCase):
    def _published(self, version, mode):
        fake, scopes, captures, binding, repository, draft = (
            capture_fixture.CompanyScopedCaptureTests.fixture(
                self, version=version, mode=mode
            )
        )
        gateway = fake.gateway()
        publisher = CompanyCapturePublicationService(
            scopes, captures, self.test_artifacts, self.test_observations
        )

        def publish(revision):
            plan = captures.prepare(
                binding,
                gateway,
                selection=capture_fixture.ACCOUNT_SELECTION,
                actor=LOCAL_ACTOR,
                expected_package_revision=revision,
            )
            return publisher.publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)

        return repository, binding, publish(draft.revision), publish

    @staticmethod
    def _receipt(repository, binding, package):
        version = repository.get_data_version(package.data_version_id)
        return CompanySourceAcceptanceReceipt(
            project_id=package.project_id,
            data_version_id=package.data_version_id,
            package_revision=package.revision,
            package_hash=package.content_hash,
            scope_hash=package.odoo_company_scope.logical_hash,
            generation_hash=binding.generation_hash,
            database_scope_hash=binding.scope_hash,
            source_binding_hash=binding.content_hash,
            source_workspace_id=binding.workspace_id,
            organization_id=binding.organization_id,
            expected_data_version_revision=version.optimistic_revision,
            operation_id=str(uuid4()),
        )

    @staticmethod
    def _freeze(repository, receipt, *, fault=None, actor=LOCAL_ACTOR):
        return run_local_operation_sync(
            lambda: repository.freeze_company_source_package(
                receipt.data_version_id,
                receipt=receipt,
                expected_data_version_revision=receipt.expected_data_version_revision,
                expected_package_revision=receipt.package_revision,
                operation_id=receipt.operation_id,
                request_hash=receipt.request_hash,
                actor=actor,
                fault=fault,
            )
        )

    @staticmethod
    def _reset(repository, binding):
        ledger = DuckDbOdooDatabaseBindingRepository(repository.database)
        ledger.declare(
            OdooDatabaseGeneration(
                binding.organization_id,
                binding.scope_hash,
                1,
                binding.generation_hash,
                str(uuid4()),
                LOCAL_ACTOR.identity,
                utc_now(),
                "Fictional reset",
            ),
            expected_generation_hash=binding.generation_hash,
        )

    def test_freeze_resumes_after_each_cross_store_interruption(self):
        for version, mode, stage in (
            ("19.0", "LOCAL", "INTENT_RESERVED"),
            ("19.0", "REMOTE", "STORE_CREATED"),
            ("20.0", "LOCAL", "STORE_CREATED"),
            ("20.0", "REMOTE", "REGISTRY_COMMITTED"),
        ):
            with self.subTest(version=version, mode=mode, stage=stage):
                repository, binding, package, _ = self._published(version, mode)
                receipt = self._receipt(repository, binding, package)
                with self.assertRaises(SimulatedAcceptanceInterruption):
                    self._freeze(repository, receipt, fault=interrupt_at(stage))
                reopened = MigrationFoundationRepository(repository.database)
                stored = reopened.get_source_package(receipt.data_version_id)
                intent = reopened.get_operation_intent(receipt.operation_id)
                self.assertEqual(intent.detail["company_acceptance"], receipt.to_dict())
                self.assertEqual(intent.request_hash, receipt.request_hash)
                self.assertEqual(stored.content_hash, package.content_hash)
                if stage == "INTENT_RESERVED":
                    self.assertEqual(stored.state, SourcePackageState.DRAFT)
                    self.assertEqual(intent.state, MigrationOperationState.PENDING)
                    with self.assertRaisesRegex(
                        MigrationConflictError, "Resume the pending"
                    ):
                        self._freeze(
                            reopened, replace(receipt, operation_id=str(uuid4()))
                        )
                    different_actor = replace(
                        LOCAL_ACTOR,
                        identity=replace(
                            LOCAL_ACTOR.identity, subject_id="other-actor"
                        ),
                    )
                    with self.assertRaises(MigrationOperationReplayError):
                        self._freeze(reopened, receipt, actor=different_actor)
                else:
                    self.assertEqual(stored.state, SourcePackageState.FROZEN)
                    self.assertEqual(stored.company_acceptance, receipt)
                    # The original generation remains the historical meaning;
                    # a reset after the store freeze cannot strand that receipt.
                    self._reset(reopened, binding)
                with (
                    count_duckdb_statements() as sql,
                    collect_duckdb_request_timings() as timings,
                ):
                    frozen = self._freeze(reopened, receipt)
                self.assertLessEqual(timings.connection_count, 2)
                self.assertLessEqual(timings.schema_check_count, 2)
                self.assertLessEqual(len(sql), 95)
                self.assertEqual(frozen.state, SourcePackageState.FROZEN)
                self.assertEqual(frozen.content_hash, package.content_hash)
                self.assertEqual(frozen.company_acceptance, receipt)
                self.assertEqual(frozen.revision, package.revision + 1)
                self.assertEqual(
                    reopened.get_source_package(receipt.data_version_id), frozen
                )
                registry = reopened.get_data_version(receipt.data_version_id)
                self.assertEqual(registry.state, DataVersionState.FROZEN)
                self.assertEqual(registry.source_package_hash, package.content_hash)
                self.assertEqual(
                    registry.optimistic_revision,
                    receipt.expected_data_version_revision + 1,
                )
                self.assertEqual(self._freeze(reopened, receipt), frozen)
                self.assertEqual(
                    reopened.get_operation_intent(receipt.operation_id).state,
                    MigrationOperationState.COMMITTED,
                )
                with self.assertRaises(MigrationFoundationError):
                    self._freeze(reopened, replace(receipt, operation_id=str(uuid4())))
                with self.assertRaisesRegex(
                    MigrationFoundationError, "multi-company transfer"
                ):
                    frozen.require_acceptance_ready()
                path = reopened.database.data_version_store_path(
                    frozen.project_id, frozen.data_version_id
                )
                with reopened.database.connect(path) as connection:
                    (event,) = connection.execute(
                        "SELECT detail_json FROM source_package_event WHERE event_type = 'SOURCE_PACKAGE_FROZEN'"
                    ).fetchall()
                    self.assertEqual(
                        json.loads(event[0])["company_acceptance"], receipt.to_dict()
                    )
                    self.assertNotIn("allowed_company_ids", event[0])
                    self.assertNotIn("Trade receivables", event[0])
                    connection.execute(
                        "UPDATE source_package_event SET detail_json = '{}' WHERE event_type = 'SOURCE_PACKAGE_FROZEN'"
                    )
                with self.assertRaisesRegex(MigrationConflictError, "receipt"):
                    reopened.get_source_package(receipt.data_version_id)

    def test_stale_commands_reserve_nothing_and_recapture_retires_pending_intent(self):
        repository, binding, package, publish = self._published("20.0", "REMOTE")
        receipt = self._receipt(repository, binding, package)
        for wrong in (
            replace(
                receipt,
                package_revision=receipt.package_revision + 1,
                operation_id=str(uuid4()),
            ),
            replace(
                receipt,
                package_hash=content_hash("different package"),
                operation_id=str(uuid4()),
            ),
            replace(
                receipt,
                expected_data_version_revision=receipt.expected_data_version_revision
                + 1,
                operation_id=str(uuid4()),
            ),
        ):
            with self.assertRaises(MigrationFoundationError):
                self._freeze(repository, wrong)
            with self.assertRaises(MigrationNotFoundError):
                repository.get_operation_intent(wrong.operation_id)
        with self.assertRaises(SimulatedAcceptanceInterruption):
            self._freeze(repository, receipt, fault=interrupt_at("INTENT_RESERVED"))
        versions = DataVersionService(repository, CapabilityAuthorizationPolicy())
        with self.assertRaises(MigrationConflictError):
            versions.rename(
                receipt.data_version_id,
                actor=LOCAL_ACTOR,
                expected_revision=receipt.expected_data_version_revision,
                label="Pending",
            )
        newer = publish(package.revision)
        self.assertEqual(
            repository.get_operation_intent(receipt.operation_id).state,
            MigrationOperationState.FAILED,
        )
        # Simulate losing the retirement response after the next source CAS.
        # The exact newer draft still disproves that older pending receipt,
        # so an ordinary metadata edit can recover without a new capture.
        interrupted = self._receipt(repository, binding, newer)
        with self.assertRaises(SimulatedAcceptanceInterruption):
            self._freeze(repository, interrupted, fault=interrupt_at("INTENT_RESERVED"))
        with patch(
            "impodo.adapters.duckdb.foundation_data_version_commands.retire_replaced_company_acceptances",
            return_value=False,
        ):
            newer = publish(newer.revision)
        self.assertEqual(
            repository.get_operation_intent(interrupted.operation_id).state,
            MigrationOperationState.PENDING,
        )
        renamed = versions.rename(
            receipt.data_version_id,
            actor=LOCAL_ACTOR,
            expected_revision=receipt.expected_data_version_revision,
            label="New source",
        )
        self.assertEqual(renamed.label, "New source")
        self.assertEqual(
            repository.get_operation_intent(interrupted.operation_id).state,
            MigrationOperationState.FAILED,
        )
        next_receipt = self._receipt(repository, binding, newer)
        self.assertEqual(
            self._freeze(repository, next_receipt).company_acceptance, next_receipt
        )

    def test_reset_before_store_freeze_retires_exact_pending_intent(self):
        repository, binding, package, _ = self._published("19.0", "LOCAL")
        receipt = self._receipt(repository, binding, package)
        with self.assertRaises(SimulatedAcceptanceInterruption):
            self._freeze(repository, receipt, fault=interrupt_at("INTENT_RESERVED"))
        self._reset(repository, binding)
        with self.assertRaises(OdooDatabaseGenerationConflict):
            self._freeze(repository, receipt)
        self.assertEqual(
            repository.get_operation_intent(receipt.operation_id).state,
            MigrationOperationState.FAILED,
        )
        self.assertEqual(
            repository.get_source_package(receipt.data_version_id), package
        )
        fresh_operation = replace(receipt, operation_id=str(uuid4()))
        with self.assertRaises(OdooDatabaseGenerationConflict):
            self._freeze(repository, fresh_operation)
        with self.assertRaises(MigrationNotFoundError):
            repository.get_operation_intent(fresh_operation.operation_id)
        versions = DataVersionService(repository, CapabilityAuthorizationPolicy())
        versions.rename(
            receipt.data_version_id,
            actor=LOCAL_ACTOR,
            expected_revision=receipt.expected_data_version_revision,
            label="Review new source",
        )
