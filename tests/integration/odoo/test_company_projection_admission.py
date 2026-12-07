"""Prove historical group admission against genuine accepted local stores."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.application.data_version.source_packages import SourcePackageState
from impodo.application.workspace.service import MigrationWorkspaceService
from impodo.domain.data_version.models import DataVersionState
from impodo.domain.odoo_database_binding import OdooDatabaseGenerationConflict
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    ActorIdentity,
    AuthorizationError,
    Capability,
    CapabilityAuthorizationPolicy,
)
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import (
    test_company_capture_acceptance as acceptance_fixtures,
)
from tests.support.database_probe import count_duckdb_statements


class CompanyProjectionAdmissionTests(unittest.TestCase):
    def _published(self, *, version="20.0", mode="REMOTE"):
        fixture = acceptance_fixtures.CompanyCaptureAcceptanceTests()
        self.addCleanup(fixture.doCleanups)
        fake, scopes, binding, repository, published, verifier = fixture._published(
            version=version, mode=mode
        )
        data = repository.get_data_version(published.data_version_id)
        arguments = {
            "expected_data_version_revision": data.optimistic_revision,
            "expected_package_revision": published.revision,
            "operation_id": str(uuid4()),
            "actor": LOCAL_ACTOR,
        }
        return fixture, fake, scopes, binding, repository, verifier, arguments

    @staticmethod
    def _service(scopes, repository):
        return CompanyProjectionAdmissionService(
            repository,
            scopes.access,
            scopes.bindings,
            scopes.protected,
            local_operation=run_local_operation_sync,
        )

    def test_accepted_historical_scope_on_both_majors_and_access_modes(self):
        reader = replace(
            LOCAL_ACTOR,
            identity=ActorIdentity("urn:fictional", "reader", "Historical reader"),
            capabilities=frozenset(
                {Capability.PROJECT_VIEW, Capability.PROTECTED_EVIDENCE_READ}
            ),
        )
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture, fake, scopes, binding, repository, verifier, arguments = (
                    self._published(version=version, mode=mode)
                )
                frozen = scopes.accept_capture_set(binding, verifier, **arguments)
                calls = tuple(fake.calls)
                fixture._declare_reset(repository, binding)
                workspace = repository.get_migration_workspace(binding.workspace_id)
                MigrationWorkspaceService(
                    repository, CapabilityAuthorizationPolicy()
                ).close(
                    workspace.workspace_id,
                    actor=LOCAL_ACTOR,
                    expected_revision=workspace.optimistic_revision,
                )
                scopes, repository = fixture._reopen(scopes, repository)
                service = self._service(scopes, repository)
                original = scopes.protected.read

                def read(*args, original=original):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    return original(*args)

                with (
                    patch.object(
                        scopes.protected, "read", side_effect=read
                    ) as protected,
                    patch.object(
                        scopes.bindings.repository,
                        "assert_current",
                        side_effect=AssertionError,
                    ),
                    patch.object(
                        scopes.bindings.repository,
                        "current",
                        side_effect=AssertionError,
                    ),
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as statements,
                ):
                    admission = service.admit(workspace.workspace_id, actor=reader)
                    service.assert_current(admission, actor=reader)
                protected.assert_called_once()
                self.assertEqual(admission.package, frozen)
                self.assertEqual(admission.receipt, frozen.company_acceptance)
                self.assertEqual(admission.odoo_major, int(version.split(".")[0]))
                self.assertEqual(
                    admission.scope.generation_hash, binding.generation_hash
                )
                self.assertEqual(tuple(fake.calls), calls)
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                # Two complete control phases measured 44 statements.
                self.assertLessEqual(len(statements), 44)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertIsNone(getattr(_read_databases, "connections", None))

    def test_pending_store_freeze_and_inconsistent_commit_never_open_protected_scope(
        self,
    ):
        fixture, _, scopes, binding, repository, verifier, arguments = self._published()

        def interrupt_after_store_freeze(stage):
            if stage == "STORE_CREATED":
                raise RuntimeError("Fictional interrupted registry commit")

        with self.assertRaisesRegex(RuntimeError, "Fictional interrupted"):
            scopes.accept_capture_set(
                binding, verifier, fault=interrupt_after_store_freeze, **arguments
            )
        scopes, repository = fixture._reopen(scopes, repository)
        service = self._service(scopes, repository)
        owner = repository.resolve_workspace_access_context(binding.workspace_id)
        self.assertEqual(
            repository.get_data_version(owner.data_version_id).state,
            DataVersionState.DRAFT,
        )
        self.assertEqual(
            repository.get_source_package(owner.data_version_id).state,
            SourcePackageState.FROZEN,
        )
        with patch.object(
            scopes.protected, "read", wraps=scopes.protected.read
        ) as read:
            with self.assertRaises(MigrationConflictError):
                service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
            read.assert_not_called()
        frozen = scopes.accept_capture_set(binding, verifier, **arguments)
        admission = service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
        receipt = admission.receipt
        intent = repository.get_operation_intent(receipt.operation_id)
        # Change genuine stored journal evidence without changing the frozen
        # source-store receipt. Reopening must detect any disagreement.
        with repository.database.connect(repository.registry_path) as connection:
            connection.execute(
                "UPDATE project_operation_intent SET request_hash = ? WHERE operation_id = ?",
                ["sha256:" + "0" * 64, receipt.operation_id],
            )
        with patch.object(
            scopes.protected, "read", wraps=scopes.protected.read
        ) as read:
            with self.assertRaises(MigrationConflictError):
                service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
            with self.assertRaises(MigrationConflictError):
                service.assert_current(admission, actor=LOCAL_ACTOR)
            read.assert_not_called()
        with repository.database.connect(repository.registry_path) as connection:
            connection.execute(
                "UPDATE project_operation_intent SET request_hash = ?, state = 'PENDING' WHERE operation_id = ?",
                [intent.request_hash, receipt.operation_id],
            )
        with patch.object(
            scopes.protected, "read", wraps=scopes.protected.read
        ) as read:
            with self.assertRaises(MigrationConflictError):
                service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
            read.assert_not_called()
        self.assertEqual(repository.get_source_package(owner.data_version_id), frozen)
        with repository.database.connect(repository.registry_path) as connection:
            connection.execute(
                "UPDATE project_operation_intent SET state = 'COMMITTED' WHERE operation_id = ?",
                [receipt.operation_id],
            )
        forged_receipt = replace(receipt, source_binding_hash="sha256:" + "0" * 64)
        path = repository.database.data_version_store_path(
            receipt.project_id, receipt.data_version_id
        )
        with repository.database.connect(path) as connection:
            connection.execute(
                """UPDATE source_package_event SET detail_json = ?
                     WHERE revision = ? AND event_type = 'SOURCE_PACKAGE_FROZEN'""",
                [
                    canonical_json(
                        {
                            "package_hash": forged_receipt.package_hash,
                            "company_acceptance": forged_receipt.to_dict(),
                            "request_hash": forged_receipt.request_hash,
                        }
                    ),
                    frozen.revision,
                ],
            )
        # A locally well-formed receipt still cannot replace the accepted
        # request identity in the registry. Refuse before protected reads.
        self.assertEqual(
            repository.get_source_package(owner.data_version_id).company_acceptance,
            forged_receipt,
        )
        with (
            patch.object(scopes.protected, "read", wraps=scopes.protected.read) as read,
            self.assertRaises(MigrationConflictError),
        ):
            service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
        read.assert_not_called()

    def test_authorization_and_protected_scope_and_binding_fail_closed(self):
        _, _, scopes, binding, repository, verifier, arguments = self._published()
        frozen = scopes.accept_capture_set(binding, verifier, **arguments)
        service = self._service(scopes, repository)
        denied = replace(LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW}))
        with (
            patch.object(
                repository, "get_data_version", wraps=repository.get_data_version
            ) as data,
            patch.object(
                repository, "get_source_package", wraps=repository.get_source_package
            ) as package,
            patch.object(scopes.protected, "read", wraps=scopes.protected.read) as read,
            self.assertRaises(AuthorizationError),
        ):
            service.admit(binding.workspace_id, actor=denied)
        data.assert_not_called()
        package.assert_not_called()
        read.assert_not_called()
        admission = service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
        with self.assertRaises(AuthorizationError):
            service.assert_current(admission, actor=denied)
        # A genuine authenticated scope must still be the exact receipt's
        # scope; an adapter returning a wrong decoded owner must fail closed.
        with (
            patch.object(
                scopes.protected,
                "read",
                return_value=replace(admission.scope, project_id=str(uuid4())),
            ),
            self.assertRaises(MigrationConflictError),
        ):
            service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
        with (
            patch.object(scopes.bindings.repository, "get", return_value=None),
            self.assertRaises(OdooDatabaseGenerationConflict),
        ):
            service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
        # Damage the actual protected artifact and require fresh authentication
        # even when all local control hashes and receipts still agree.
        artifact = next(
            repository.database.root.rglob("odoo-source-company-scopes/*.ipe")
        )
        artifact.write_bytes(b"not the authenticated company scope")
        with self.assertRaisesRegex(MigrationFoundationError, "unavailable or changed"):
            service.admit(binding.workspace_id, actor=LOCAL_ACTOR)
        self.assertEqual(repository.get_source_package(frozen.data_version_id), frozen)


if __name__ == "__main__":
    unittest.main()
