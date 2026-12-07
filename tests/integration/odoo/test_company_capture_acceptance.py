"""Exercise durable group acceptance with real stores and controlled Odoo reads."""

from __future__ import annotations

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
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.odoo_company_scope import (
    DataVersionOdooCompanyScopeService,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackageService,
    SourcePackageState,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.data_version.models import DataVersionState
from impodo.domain.odoo_database_binding import (
    OdooDatabaseGeneration,
    OdooDatabaseGenerationConflict,
)
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationState,
    utc_now,
)
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    AuthorizationError,
    Capability,
    CapabilityAuthorizationPolicy,
)
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_scoped_capture as capture_fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyCaptureAcceptanceTests(unittest.TestCase):
    def _published(self, *, version="20.0", mode="REMOTE"):
        # Reuse the existing real-store capture fixture without inheriting its
        # test methods or opening the user's actual Odoo/database services.
        fixture = capture_fixtures.CompanyScopedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        fake, scopes, captures, binding, repository, draft = fixture.fixture(
            version=version,
            mode=mode,
        )
        gateway = fake.gateway()
        plan = captures.prepare(
            binding,
            gateway,
            selection=capture_fixtures.ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        publisher = CompanyCapturePublicationService(
            scopes,
            captures,
            fixture.test_artifacts,
            fixture.test_observations,
        )
        published = publisher.publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)
        verifier = CompanyCaptureEvidenceVerifier(
            fixture.test_artifacts, fixture.test_observations
        )
        return fake, scopes, binding, repository, published, verifier

    def _reopen(self, scopes, repository):
        reopened = MigrationFoundationRepository(repository.database)
        authorization = CapabilityAuthorizationPolicy()
        access = WorkspaceAccessService(reopened, authorization)
        return DataVersionOdooCompanyScopeService(
            DataVersionSourcePackageService(reopened, authorization),
            access,
            OdooDatabaseBindingService(
                access,
                authorization,
                DuckDbOdooDatabaseBindingRepository(repository.database),
                review_admission=lambda *_: None,
            ),
            scopes.protected,
            local_operation=run_local_operation_sync,
        ), reopened

    @staticmethod
    def _declare_reset(repository, binding):
        ledger = DuckDbOdooDatabaseBindingRepository(repository.database)
        current = ledger.current(binding.organization_id, binding.scope_hash)
        return ledger.declare(
            OdooDatabaseGeneration(
                binding.organization_id,
                binding.scope_hash,
                current.generation + 1,
                current.generation_hash,
                str(uuid4()),
                LOCAL_ACTOR.identity,
                utc_now(),
                "Fictional database recreated",
            ),
            expected_generation_hash=current.generation_hash,
        )

    def test_accept_and_recover_exact_capture_on_both_majors_and_modes(self):
        cases = (
            ("19.0", "LOCAL", "INTENT_RESERVED"),
            ("19.0", "REMOTE", "STORE_CREATED"),
            ("20.0", "LOCAL", "REGISTRY_COMMITTED"),
            ("20.0", "REMOTE", None),
        )
        for version, mode, interrupted in cases:
            with self.subTest(version=version, mode=mode, interrupted=interrupted):
                fake, scopes, binding, repository, published, verifier = (
                    self._published(version=version, mode=mode)
                )
                source_calls = tuple(fake.calls)
                data = repository.get_data_version(published.data_version_id)
                operation_id = str(uuid4())
                arguments = {
                    "expected_data_version_revision": data.optimistic_revision,
                    "expected_package_revision": published.revision,
                    "operation_id": operation_id,
                    "actor": LOCAL_ACTOR,
                }

                def fault(stage, interrupted=interrupted):
                    if stage == interrupted:
                        raise RuntimeError("Fictional interrupted acceptance")

                if interrupted is not None:
                    with self.assertRaisesRegex(RuntimeError, "Fictional interrupted"):
                        scopes.accept_capture_set(
                            binding, verifier, fault=fault, **arguments
                        )
                    if interrupted == "STORE_CREATED":
                        # Source store already accepted the exact immutable
                        # payload. A later declared reset cannot strand its
                        # historical acceptance during registry recovery.
                        self._declare_reset(repository, binding)
                    scopes, repository = self._reopen(scopes, repository)

                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as statements,
                ):
                    frozen = scopes.accept_capture_set(binding, verifier, **arguments)
                # Both local phases share their registry and Data version
                # owners. The four fixture paths measured 50–76 statements.
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                self.assertLessEqual(len(statements), 80)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertEqual(frozen.state, SourcePackageState.FROZEN)
                self.assertEqual(frozen.revision, published.revision + 1)
                self.assertEqual(frozen.content_hash, published.content_hash)
                self.assertEqual(frozen.datasets, published.datasets)
                self.assertIsNotNone(frozen.company_acceptance)
                self.assertEqual(frozen.company_acceptance.operation_id, operation_id)
                self.assertEqual(
                    frozen.company_acceptance.generation_hash, binding.generation_hash
                )
                self.assertEqual(
                    repository.get_source_package(data.data_version_id), frozen
                )
                accepted = repository.get_data_version(data.data_version_id)
                self.assertEqual(accepted.state, DataVersionState.FROZEN)
                self.assertEqual(
                    accepted.optimistic_revision, data.optimistic_revision + 1
                )
                self.assertEqual(accepted.source_package_hash, published.content_hash)
                self.assertEqual(
                    repository.get_operation_intent(operation_id).state,
                    MigrationOperationState.COMMITTED,
                )
                self.assertEqual(
                    scopes.accept_capture_set(binding, verifier, **arguments), frozen
                )
                with self.assertRaises(MigrationConflictError):
                    scopes.accept_capture_set(
                        binding, verifier, **{**arguments, "operation_id": str(uuid4())}
                    )
                self.assertEqual(tuple(fake.calls), source_calls)

    def test_stale_generation_cannot_accept_pending_draft_and_denied_or_cancelled_never_reserve(
        self,
    ):
        fake, scopes, binding, repository, published, verifier = self._published()
        data = repository.get_data_version(published.data_version_id)
        operation_id = str(uuid4())
        arguments = {
            "expected_data_version_revision": data.optimistic_revision,
            "expected_package_revision": published.revision,
            "operation_id": operation_id,
            "actor": LOCAL_ACTOR,
        }
        source_calls = tuple(fake.calls)
        denied = replace(
            LOCAL_ACTOR,
            capabilities=frozenset(
                {
                    Capability.PROJECT_VIEW,
                    Capability.SOURCE_CAPTURE,
                    Capability.DATA_VERSION_EDIT,
                    Capability.PROTECTED_EVIDENCE_READ,
                }
            ),
        )
        with patch.object(
            scopes.protected, "read", wraps=scopes.protected.read
        ) as protected_read:
            with self.assertRaises(AuthorizationError):
                scopes.accept_capture_set(
                    binding, verifier, **{**arguments, "actor": denied}
                )
            protected_read.assert_not_called()
        with self.assertRaises(OdooSourceCaptureCancelled):
            scopes.accept_capture_set(
                binding, verifier, cancellation=lambda: True, **arguments
            )
        with self.assertRaises(MigrationNotFoundError):
            repository.get_operation_intent(operation_id)

        def fault(stage):
            if stage == "INTENT_RESERVED":
                raise RuntimeError("Fictional interrupted acceptance")

        with self.assertRaisesRegex(RuntimeError, "Fictional interrupted"):
            scopes.accept_capture_set(binding, verifier, fault=fault, **arguments)
        self._declare_reset(repository, binding)
        with self.assertRaises(
            (MigrationConflictError, OdooDatabaseGenerationConflict)
        ):
            scopes.accept_capture_set(binding, verifier, **arguments)
        self.assertEqual(repository.get_source_package(data.data_version_id), published)
        self.assertEqual(
            repository.get_data_version(data.data_version_id).state,
            DataVersionState.DRAFT,
        )
        self.assertEqual(
            repository.get_operation_intent(operation_id).state,
            MigrationOperationState.FAILED,
        )
        with self.assertRaises(
            (MigrationConflictError, OdooDatabaseGenerationConflict)
        ):
            scopes.accept_capture_set(
                binding, verifier, **{**arguments, "operation_id": str(uuid4())}
            )
        self.assertEqual(tuple(fake.calls), source_calls)

    def test_changed_revision_after_authentication_cannot_reserve_acceptance(self):
        fake, scopes, binding, repository, published, verifier = self._published()
        data = repository.get_data_version(published.data_version_id)
        operation_id = str(uuid4())
        arguments = {
            "expected_data_version_revision": data.optimistic_revision,
            "expected_package_revision": published.revision,
            "operation_id": operation_id,
            "actor": LOCAL_ACTOR,
        }
        with self.assertRaises(MigrationConflictError):
            scopes.accept_capture_set(
                binding,
                verifier,
                **{
                    **arguments,
                    "expected_data_version_revision": data.optimistic_revision + 1,
                },
            )
        with self.assertRaises(MigrationNotFoundError):
            repository.get_operation_intent(operation_id)

        original_verify = verifier.verify

        def verify_then_change(*args, **kwargs):
            original_verify(*args, **kwargs)
            scopes.save(
                binding,
                fake.choose((7,)),
                actor=LOCAL_ACTOR,
                expected_package_revision=published.revision,
            )

        with (
            patch.object(verifier, "verify", side_effect=verify_then_change),
            self.assertRaises(MigrationConflictError),
        ):
            scopes.accept_capture_set(binding, verifier, **arguments)
        self.assertEqual(
            repository.get_data_version(data.data_version_id).state,
            DataVersionState.DRAFT,
        )
        current = repository.get_source_package(data.data_version_id)
        self.assertEqual(current.revision, published.revision + 1)
        self.assertEqual(current.datasets, ())
        with self.assertRaises(MigrationNotFoundError):
            repository.get_operation_intent(operation_id)


if __name__ == "__main__":
    unittest.main()
