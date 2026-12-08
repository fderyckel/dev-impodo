"""Retain an authenticated group archive under new, independently encrypted ownership."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from pathlib import Path
from unittest.mock import Mock, patch

from impodo.adapters.duckdb.migration_foundation_database import (
    MigrationFoundationDatabase,
)
from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.odoo_saved_company_archive import (
    OdooSavedCompanyArchiveBackend,
)
from impodo.adapters.duckdb.odoo_saved_company_archive_import import (
    OdooSavedCompanyArchiveImporter,
)
from impodo.adapters.duckdb.odoo_saved_data_repository import (
    DuckDbSavedOdooDataRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjection,
)
from impodo.application.odoo_saved_company_archive import OdooSavedCompanyArchiveService
from impodo.application.odoo_saved_company_data_service import (
    OdooSavedCompanyDataService,
)
from impodo.application.project.service import MigrationProjectService
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.cutover.models import MigrationCutoverError
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationState,
)
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    AuthorizationError,
    Capability,
    CapabilityAuthorizationPolicy,
)
from tests.integration.odoo import test_company_saved_capture_archive as fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyArchiveImportTests(unittest.TestCase):
    """Use the same actual archive fixture, never a source transport at import."""

    _accepted = fixtures.SavedCompanyArchiveTests._accepted

    def _receiver(self, root: Path):
        database = MigrationFoundationDatabase(root / "receiver")
        repository = MigrationFoundationRepository(database)
        authorization = CapabilityAuthorizationPolicy()
        projects = MigrationProjectService(repository, authorization)
        project = projects.create(
            actor=LOCAL_ACTOR,
            display_name="Independent receiving Project",
            migration_purpose="Receive fictional saved data",
            source_system_identity="Archive",
        )
        secrets = MemorySecretStore()

        def runtime(repo):
            access = WorkspaceAccessService(repo, authorization)
            saved = OdooSavedCompanyDataService(
                DuckDbSavedOdooDataRepository(repo.database), access, Mock()
            )
            importer = OdooSavedCompanyArchiveImporter(
                repo, ProtectedProjectEvidenceStore(repo.database.root, secrets)
            )
            return OdooSavedCompanyArchiveService(
                saved, OdooSavedCompanyArchiveBackend(Mock(), Mock()), importer=importer
            )

        return database, repository, projects, project, runtime

    def test_retain_and_reopen_in_independent_installation_without_source_or_package(
        self,
    ):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fake, _, _, definition, version, sender, root, _ = self._accepted(
                    major, mode, custom=(mode == "REMOTE")
                )
                path = root / "fictional.impodo"
                sender.export_version(
                    definition.project_id,
                    definition.saved_data_id,
                    1,
                    destination=path,
                    password=fixtures.PASSWORD,
                    actor=LOCAL_ACTOR,
                )
                calls = tuple(fake.calls)
                source_logical = []
                source_context = []
                source = sender.saved_data.projection.scan(
                    version.workspace_id,
                    actor=LOCAL_ACTOR,
                    consume_logical=source_logical.append,
                    consume_context=lambda row, ordinal, result=source_context: (
                        result.append((row, ordinal, row.to_source_row(ordinal)))
                    ),
                )
                database, repository, projects, project, runtime = self._receiver(root)
                receiver = runtime(repository)
                importer = receiver.importer
                assert isinstance(importer, OdooSavedCompanyArchiveImporter)
                original_stage = importer._stage

                def observe(
                    *args,
                    projects=projects,
                    project=project,
                    original_stage=original_stage,
                    **kwargs,
                ):
                    # Pending independent evidence pins the receiving owner
                    # before any protected artifact is written or renamed.
                    with self.assertRaisesRegex(
                        MigrationConflictError, "saved Odoo data"
                    ):
                        projects.delete(
                            project.project_id,
                            actor=LOCAL_ACTOR,
                            expected_revision=project.optimistic_revision,
                        )
                    return original_stage(*args, **kwargs)

                with (
                    patch.object(importer, "_stage", side_effect=observe),
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    retained = receiver.retain_import(
                        project.project_id,
                        path,
                        password=fixtures.PASSWORD,
                        actor=LOCAL_ACTOR,
                    )
                self.assertEqual(
                    retained.verified.source_version_hash, version.content_hash
                )
                self.assertEqual(retained.project_id, project.project_id)
                self.assertNotEqual(retained.project_id, definition.project_id)
                self.assertEqual(retained.verified.row_counts, version.row_counts)
                self.assertLessEqual(timings.connection_count, 3)
                self.assertLessEqual(len(sql), 16)
                self.assertEqual(timings.lock_retry_count, 0)
                intent = repository.get_operation_intent(retained.import_id)
                self.assertEqual(intent.state, MigrationOperationState.COMMITTED)
                self.assertEqual(intent.detail["origin"], "ENCRYPTED_ARCHIVE")
                with database.connect(database.registry_path) as connection:
                    self.assertEqual(
                        connection.execute(
                            "SELECT count(*) FROM data_version"
                        ).fetchone(),
                        (0,),
                    )
                    self.assertEqual(
                        connection.execute(
                            "SELECT count(*) FROM migration_workspace"
                        ).fetchone(),
                        (0,),
                    )
                    self.assertEqual(
                        connection.execute(
                            "SELECT count(*) FROM odoo_workspace_database_binding"
                        ).fetchone(),
                        (0,),
                    )
                files = tuple(
                    (
                        database.root
                        / ".project-evidence-protected"
                        / project.project_id
                    ).rglob("*.ipe")
                )
                self.assertTrue(files)
                self.assertTrue(
                    all(file.read_bytes().startswith(b"IPPRJ001") for file in files)
                )
                self.assertEqual(
                    sum(file.stat().st_size for file in files), retained.encrypted_bytes
                )
                self.assertEqual(
                    receiver.retain_import(
                        project.project_id,
                        path,
                        password=fixtures.PASSWORD,
                        actor=LOCAL_ACTOR,
                    ),
                    retained,
                )
                self.assertEqual(
                    tuple(
                        (
                            database.root
                            / ".project-evidence-protected"
                            / project.project_id
                        ).rglob("*.ipe")
                    ),
                    files,
                )
                path.unlink()
                reopened = runtime(
                    MigrationFoundationRepository(
                        MigrationFoundationDatabase(database.root)
                    )
                )
                with (
                    collect_duckdb_request_timings() as reread,
                    count_duckdb_statements() as reread_sql,
                ):
                    self.assertEqual(
                        reopened.reopen_import(
                            project.project_id, retained.import_id, actor=LOCAL_ACTOR
                        ),
                        retained,
                    )
                self.assertEqual(reread.connection_count, 1)
                self.assertEqual(len(reread_sql), 1)
                logical = []
                contextual = []

                def consume(row, ordinal, result=contextual):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    result.append((row, ordinal, row.to_source_row(ordinal)))

                with (
                    collect_duckdb_request_timings() as scanned,
                    count_duckdb_statements() as scan_sql,
                ):
                    projected = reopened.scan_import(
                        project.project_id,
                        retained.import_id,
                        actor=LOCAL_ACTOR,
                        expected_import_hash=retained.content_hash,
                        consume_logical=logical.append,
                        consume_context=consume,
                    )
                self.assertEqual(logical, source_logical)
                self.assertEqual(contextual, source_context)
                self.assertEqual(projected.receipt.models, source.receipt.models)
                self.assertEqual(
                    projected.receipt.historical_projection_hash,
                    source.receipt.content_hash,
                )
                self.assertEqual(
                    projected.receipt.receiving_project_id, project.project_id
                )
                self.assertEqual(
                    projected.receipt.archive_import_id, retained.import_id
                )
                self.assertEqual(
                    projected.receipt.retained_import_hash, retained.content_hash
                )
                self.assertEqual(
                    projected.receipt.to_dict()["origin"], "ENCRYPTED_ARCHIVE"
                )
                self.assertNotIsInstance(projected, CompanySourceProjection)
                self.assertFalse(hasattr(projected.receipt, "acceptance"))
                self.assertFalse(hasattr(projected, "data_version"))
                self.assertEqual(scanned.connection_count, 2)
                self.assertEqual(len(scan_sql), 2)
                self.assertEqual(scanned.lock_retry_count, 0)
                reopened_importer = reopened.importer
                assert isinstance(reopened_importer, OdooSavedCompanyArchiveImporter)
                denied = replace(
                    LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW})
                )
                with (
                    patch.object(
                        reopened_importer.repository,
                        "get_company_archive_import",
                        side_effect=AssertionError("unauthorized registry read"),
                    ),
                    self.assertRaises(AuthorizationError),
                ):
                    reopened.scan_import(
                        project.project_id,
                        retained.import_id,
                        actor=denied,
                        expected_import_hash=retained.content_hash,
                        consume_logical=Mock(),
                    )
                emit = Mock()
                with self.assertRaisesRegex(MigrationConflictError, "exact retained"):
                    reopened.scan_import(
                        project.project_id,
                        retained.import_id,
                        actor=LOCAL_ACTOR,
                        expected_import_hash="sha256:" + "0" * 64,
                        consume_logical=emit,
                    )
                emit.assert_not_called()
                with self.assertRaises(OdooSourceCaptureCancelled):
                    reopened.scan_import(
                        project.project_id,
                        retained.import_id,
                        actor=LOCAL_ACTOR,
                        expected_import_hash=retained.content_hash,
                        consume_logical=emit,
                        cancellation=lambda: True,
                    )
                emit.assert_not_called()
                if (major, mode) == ("20.0", "REMOTE"):
                    with self.assertRaisesRegex(
                        ValueError, "Fictional consumer abandoned"
                    ):
                        reopened.scan_import(
                            project.project_id,
                            retained.import_id,
                            actor=LOCAL_ACTOR,
                            expected_import_hash=retained.content_hash,
                            consume_logical=Mock(
                                side_effect=ValueError(
                                    "Fictional consumer abandoned candidate"
                                )
                            ),
                        )
                    # Corrupt an isolated fictional receiving ciphertext only;
                    # no provisional record may escape failed authentication.
                    target = files[0]
                    intact = target.read_bytes()
                    try:
                        target.write_bytes(intact[:-1] + bytes([intact[-1] ^ 1]))
                        with self.assertRaises(MigrationCutoverError):
                            reopened.scan_import(
                                project.project_id,
                                retained.import_id,
                                actor=LOCAL_ACTOR,
                                expected_import_hash=retained.content_hash,
                                consume_logical=emit,
                            )
                        emit.assert_not_called()
                    finally:
                        target.write_bytes(intact)
                    with (
                        patch.object(
                            reopened_importer.repository,
                            "get_company_archive_import",
                            side_effect=(
                                retained,
                                replace(
                                    retained,
                                    encrypted_bytes=retained.encrypted_bytes + 1,
                                ),
                            ),
                        ),
                        self.assertRaisesRegex(
                            MigrationConflictError, "changed during projection"
                        ),
                    ):
                        reopened.scan_import(
                            project.project_id,
                            retained.import_id,
                            actor=LOCAL_ACTOR,
                            expected_import_hash=retained.content_hash,
                            consume_logical=Mock(),
                        )
                self.assertEqual(tuple(fake.calls), calls)
                with self.assertRaisesRegex(MigrationConflictError, "saved Odoo data"):
                    projects.delete(
                        project.project_id,
                        actor=LOCAL_ACTOR,
                        expected_revision=project.optimistic_revision,
                    )

    def test_deletion_reservation_fences_import_before_directory_staging(self):
        fake, _, _, definition, _, sender, root, _ = self._accepted("20.0", "LOCAL")
        path = root / "fictional.impodo"
        sender.export_version(
            definition.project_id,
            definition.saved_data_id,
            1,
            destination=path,
            password=fixtures.PASSWORD,
            actor=LOCAL_ACTOR,
        )
        calls = tuple(fake.calls)
        database, repository, projects, project, runtime = self._receiver(root)
        receiver = runtime(repository)

        def during_deletion(*_args, **_kwargs):
            with self.assertRaisesRegex(
                MigrationConflictError, "deletion is in progress"
            ):
                receiver.retain_import(
                    project.project_id,
                    path,
                    password=fixtures.PASSWORD,
                    actor=LOCAL_ACTOR,
                )
            raise RuntimeError("Fictional removal interrupted before staging")

        with (
            patch.object(
                repository, "_stage_project_directories", side_effect=during_deletion
            ),
            self.assertRaisesRegex(RuntimeError, "Fictional removal interrupted"),
        ):
            projects.delete(
                project.project_id,
                actor=LOCAL_ACTOR,
                expected_revision=project.optimistic_revision,
            )
        self.assertEqual(projects.get(project.project_id, actor=LOCAL_ACTOR), project)
        with database.connect(database.registry_path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT count(*) FROM project_operation_intent WHERE kind IN ('PROJECT_DELETE', 'COMPANY_ARCHIVE_IMPORT')"
                ).fetchone(),
                (0,),
            )
        original_commit = repository.commit_company_archive_import

        def lost_reply(*args, **kwargs):
            original_commit(*args, **kwargs)
            raise RuntimeError("Fictional import commit reply lost")

        with (
            patch.object(
                repository, "commit_company_archive_import", side_effect=lost_reply
            ),
            self.assertRaisesRegex(RuntimeError, "commit reply lost"),
        ):
            receiver.retain_import(
                project.project_id, path, password=fixtures.PASSWORD, actor=LOCAL_ACTOR
            )
        retained = receiver.retain_import(
            project.project_id, path, password=fixtures.PASSWORD, actor=LOCAL_ACTOR
        )
        path.unlink()
        self.assertEqual(
            receiver.reopen_import(
                project.project_id, retained.import_id, actor=LOCAL_ACTOR
            ),
            retained,
        )
        self.assertEqual(tuple(fake.calls), calls)
