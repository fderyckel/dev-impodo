"""Accept retained group archives into a receiver-owned, offline DataVersion."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import UUID, uuid4, uuid5

from impodo.adapters.artifacts.local_store import LocalArtifactStore
from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.odoo_saved_company_archive_import import (
    OdooSavedCompanyArchiveImporter,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.adapters.protected_odoo_company_capture import (
    ProtectedOdooCompanyCaptureStore,
)
from impodo.adapters.protected_odoo_source_company_scope import (
    ProtectedOdooSourceCompanyScopeStore,
)
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
)
from impodo.application.data_version.company_archive_source import (
    CompanyArchiveSourceAcceptanceService,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCaptureArtifactPublisher,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjection,
)
from impodo.application.data_version.source_packages import SourcePackageState
from impodo.domain.cutover.models import MigrationCutoverError
from impodo.domain.data_version.models import DataVersionState
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationState,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR, AuthorizationError, Capability
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_saved_archive_import as imports
from tests.integration.odoo.test_company_saved_capture_archive import PASSWORD
from tests.support.database_probe import count_duckdb_statements


class CompanyArchiveSourceTests(unittest.TestCase):
    _accepted = imports.CompanyArchiveImportTests._accepted
    _receiver = imports.CompanyArchiveImportTests._receiver

    def _retained(self, major, mode):
        fake, _, _, definition, version, sender, root, _ = self._accepted(
            major, mode, custom=mode == "REMOTE"
        )
        path = root / "fictional.impodo"
        sender.export_version(
            definition.project_id,
            definition.saved_data_id,
            1,
            destination=path,
            password=PASSWORD,
            actor=LOCAL_ACTOR,
        )
        source_logical = []
        source_context = []
        source = sender.saved_data.projection.scan(
            version.workspace_id,
            actor=LOCAL_ACTOR,
            consume_logical=lambda row: source_logical.append(
                (row.model.manifest.model, row.row_ordinal, row.captured)
            ),
            consume_context=lambda row, ordinal: source_context.append(
                (
                    row.model.manifest.model,
                    row.origin.record_id,
                    (
                        row.context.context_hash,
                        row.context.company_id,
                        row.context.root_company_id,
                        row.context.ordinal,
                    ),
                    row.observation,
                    row.to_source_row(ordinal),
                )
            ),
        )
        database, repository, _, project, runtime = self._receiver(root)

        def reopen(repo):
            receiver = runtime(repo)
            importer = receiver.importer
            assert isinstance(importer, OdooSavedCompanyArchiveImporter)
            evidence = importer.evidence
            artifacts = LocalArtifactStore(repo.database.root / "artifacts")
            observations = ProtectedOdooCompanyCaptureStore(evidence)
            scope = ProtectedOdooSourceCompanyScopeStore(evidence)
            receiver.source_acceptor = CompanyArchiveSourceAcceptanceService(
                repo,
                receiver.saved_data.access.authorization,
                importer,
                scope,
                artifacts,
                CompanyCaptureArtifactPublisher(artifacts, observations),
                CompanyCaptureEvidenceVerifier(artifacts, observations),
                local_operation=run_local_operation_sync,
            )
            return receiver

        receiver = reopen(repository)
        retained = receiver.retain_import(
            project.project_id, path, password=PASSWORD, actor=LOCAL_ACTOR
        )
        path.unlink()
        arguments = {
            "actor": LOCAL_ACTOR,
            "expected_import_hash": retained.content_hash,
            "expected_project_revision": project.optimistic_revision,
        }
        root_id = str(uuid5(UUID(retained.import_id), "archive-data-version"))
        return (
            fake,
            source,
            source_logical,
            source_context,
            database,
            repository,
            project,
            reopen,
            receiver,
            retained,
            arguments,
            root_id,
        )

    def test_accept_exact_reowned_rows_on_both_majors_and_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                (
                    fake,
                    source,
                    logical,
                    contextual,
                    database,
                    repo,
                    project,
                    reopen,
                    receiver,
                    retained,
                    arguments,
                    root_id,
                ) = self._retained(major, mode)
                calls = tuple(fake.calls)
                with (
                    collect_duckdb_request_timings() as timing,
                    count_duckdb_statements() as statements,
                ):
                    package = receiver.accept_source_import(
                        project.project_id, retained.import_id, **arguments
                    )
                self.assertLessEqual(timing.connection_count, 10)
                self.assertLessEqual(len(statements), 148)
                self.assertEqual(timing.lock_retry_count, 0)
                self.assertEqual(package.data_version_id, root_id)
                self.assertEqual(package.project_id, project.project_id)
                self.assertEqual(package.revision, 3)
                self.assertIs(package.state, SourcePackageState.FROZEN)
                self.assertIsNone(package.company_acceptance)
                receipt = package.company_archive_acceptance
                self.assertIsNotNone(receipt)
                self.assertEqual(receipt.archive_origin.import_id, retained.import_id)
                self.assertEqual(
                    receipt.archive_origin.historical_projection_hash,
                    source.receipt.content_hash,
                )
                self.assertEqual(
                    receipt.archive_origin.import_hash, retained.content_hash
                )
                self.assertEqual(
                    receipt.archive_origin.historical_package_hash,
                    source.package.content_hash,
                )
                self.assertEqual(
                    package.odoo_company_scope.archive_origin, receipt.archive_origin
                )
                self.assertNotEqual(package.content_hash, source.package.content_hash)
                self.assertNotEqual(
                    package.odoo_company_scope.logical_hash,
                    source.package.odoo_company_scope.logical_hash,
                )
                self.assertEqual(
                    repo.get_data_version(root_id).state, DataVersionState.FROZEN
                )
                self.assertEqual(repo.get_data_version(root_id).optimistic_revision, 2)
                self.assertEqual(
                    repo.get_operation_intent(receipt.operation_id).state,
                    MigrationOperationState.COMMITTED,
                )
                for receiving, historical in zip(
                    package.datasets, source.package.datasets, strict=True
                ):
                    new = OdooCompanyCaptureManifest.from_dict(
                        receiving.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
                    )
                    old = OdooCompanyCaptureManifest.from_dict(
                        historical.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
                    )
                    self.assertNotEqual(receiving.dataset_id, historical.dataset_id)
                    self.assertNotEqual(new.plan_hash, old.plan_hash)
                    self.assertEqual(new.context_digests, old.context_digests)
                    self.assertEqual(new.context_row_counts, old.context_row_counts)
                with database.connect(database.registry_path) as connection:
                    for table in (
                        "migration_run",
                        "migration_workspace",
                        "odoo_workspace_database_binding",
                    ):
                        self.assertEqual(
                            connection.execute(
                                f"SELECT count(*) FROM {table}"
                            ).fetchone(),
                            (0,),
                        )
                    self.assertEqual(
                        connection.execute(
                            "SELECT count(*) FROM data_version"
                        ).fetchone(),
                        (1,),
                    )
                with self.assertRaises(MigrationConflictError):
                    repo.require_ordinary_data_version(root_id, project.project_id)
                files = self._files(database.root)
                receiver = reopen(MigrationFoundationRepository(database))
                with (
                    collect_duckdb_request_timings() as replay_timing,
                    count_duckdb_statements() as replay_sql,
                ):
                    replayed = receiver.accept_source_import(
                        project.project_id, retained.import_id, **arguments
                    )
                self.assertLessEqual(replay_timing.connection_count, 6)
                self.assertLessEqual(len(replay_sql), 45)
                self.assertEqual(replay_timing.lock_retry_count, 0)
                self.assertEqual(package, replayed)
                self.assertEqual(self._files(database.root), files)
                actual_logical = []
                actual_context = []

                def consume_logical(row, actual_logical=actual_logical):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    actual_logical.append(
                        (row.model.manifest.model, row.row_ordinal, row.captured)
                    )

                def consume_context(row, ordinal, actual_context=actual_context):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    actual_context.append(
                        (
                            row.model.manifest.model,
                            row.origin.record_id,
                            (
                                row.context.context_hash,
                                row.context.company_id,
                                row.context.root_company_id,
                                row.context.ordinal,
                            ),
                            row.observation,
                            row.to_source_row(ordinal),
                        )
                    )

                with (
                    collect_duckdb_request_timings() as scanned,
                    count_duckdb_statements() as scan_sql,
                ):
                    projected = receiver.scan_accepted_source(
                        project.project_id,
                        root_id,
                        actor=LOCAL_ACTOR,
                        expected_acceptance_request_hash=receipt.request_hash,
                        consume_logical=consume_logical,
                        consume_context=consume_context,
                    )
                self.assertEqual(scanned.connection_count, 4)
                self.assertLessEqual(len(scan_sql), 38)
                self.assertEqual(actual_logical, logical)
                self.assertEqual(actual_context, contextual)
                self.assertNotIsInstance(projected, CompanySourceProjection)
                self.assertEqual(projected.receipt.acceptance, receipt)
                self.assertEqual(
                    projected.receipt.to_dict()["origin"], "ENCRYPTED_ARCHIVE"
                )
                acceptor = receiver.source_acceptor
                assert isinstance(acceptor, CompanyArchiveSourceAcceptanceService)
                scope = acceptor.protected.read(project.project_id, root_id, package.odoo_company_scope)
                with patch.object(acceptor.verifier, "_scan", side_effect=AssertionError("metadata must not scan rows")):
                    self.assertEqual(
                        acceptor.verifier.read_reviewed_schemas(package, scope), projected.verified_models,
                    )
                self.assertEqual(tuple(fake.calls), calls)
                self.assertEqual(scanned.lock_retry_count, 0)

    def test_archive_restore_coordinator_replays_exact_offline_roots(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                self._assert_archive_coordinator_replay(major, mode)

    def _assert_archive_coordinator_replay(self, major, mode):
        (
            fake, _, logical, _, database, repo, project, reopen, receiver,
            retained, arguments, root_id,
        ) = self._retained(major, mode)
        package = receiver.accept_source_import(project.project_id, retained.import_id, **arguments)
        receipt = package.company_archive_acceptance
        assert receipt is not None
        with collect_duckdb_request_timings() as navigation_timing, count_duckdb_statements() as navigation_sql:
            navigation = receiver.project_restore_sources(project.project_id, actor=LOCAL_ACTOR)
        self.assertEqual(tuple(navigation), (root_id,))
        self.assertEqual(navigation[root_id].acceptance_request_hash, receipt.request_hash)
        self.assertIsNone(navigation[root_id].coordinator_state)
        self.assertLessEqual(navigation_timing.connection_count, 1)
        self.assertLessEqual(len(navigation_sql), 10)
        calls = tuple(fake.calls)
        revision = repo.get_project(project.project_id).optimistic_revision
        kwargs = {
            "actor": LOCAL_ACTOR,
            "expected_acceptance_request_hash": receipt.request_hash,
            "expected_project_revision": revision,
        }
        prepare = lambda **extra: receiver.prepare_restore_coordinator(
            project.project_id, root_id, **{**kwargs, **extra},
        )
        with self.assertRaises(AuthorizationError):
            prepare(actor=replace(LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW})))
        with self.assertRaises(MigrationConflictError):
            prepare(expected_acceptance_request_hash="sha256:" + "0" * 64)
        with self.assertRaises(MigrationConflictError):
            prepare(expected_project_revision=revision - 1)
        self.assertFalse(repo.list_migration_runs(project.project_id))

        def interrupt(stage):
            if stage == "REGISTRY_COMMITTED":
                raise RuntimeError("Fictional interruption before coordinator store")

        with self.assertRaisesRegex(RuntimeError, "before coordinator store"):
            prepare(fault=interrupt)
        operation_id = CompanyArchiveRestoreCoordinator.identity(root_id, "operation")
        intent = repo.get_operation_intent(operation_id)
        self.assertIs(intent.state, MigrationOperationState.PENDING)
        self.assertEqual(receiver.project_restore_sources(project.project_id, actor=LOCAL_ACTOR)[root_id].coordinator_state, "PENDING")
        self.assertEqual(repo.get_project(project.project_id).optimistic_revision, revision + 1)
        coordinator = CompanyArchiveRestoreCoordinator.from_dict(intent.detail["coordinator"])
        with self.assertRaises(MigrationConflictError):
            receiver.reopen_restore_coordinator(
                project.project_id, root_id, actor=LOCAL_ACTOR,
                expected_acceptance_request_hash=receipt.request_hash,
            )
        self.assertFalse(database.workspace_store_path(project.project_id, coordinator.workspace_id).exists())
        self.assertEqual(len(repo.list_migration_runs(project.project_id)), 1)
        self.assertEqual(len(repo.list_project_migration_workspaces(project.project_id)), 1)
        rows = []
        receiver.scan_accepted_source(
            project.project_id, root_id, actor=LOCAL_ACTOR,
            expected_acceptance_request_hash=receipt.request_hash,
            consume_logical=lambda row: rows.append((row.model.manifest.model, row.row_ordinal, row.captured)),
        )
        self.assertEqual(rows, logical)

        # An unrelated authorized project revision after reservation
        # cannot strand or duplicate the coordinator on restart.
        data = repo.get_data_version(root_id)
        other = replace(
            data, data_version_id=str(uuid4()), version_number=data.version_number + 1,
            state=DataVersionState.DRAFT, optimistic_revision=1, frozen_at=None, source_package_hash=None,
            label="Concurrent ordinary draft",
        )
        repo.create_data_version(
            other, expected_workspace_revision=revision + 1,
            operation_id=str(uuid4()), request_hash=content_hash({"fixture": other.data_version_id}),
            actor=LOCAL_ACTOR,
        )
        repo = MigrationFoundationRepository(database)
        receiver = reopen(repo)
        with self.assertRaises(MigrationConflictError):
            prepare(expected_project_revision=revision + 2)
        with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
            prepared = receiver.prepare_restore_coordinator_current_or_resume(
                project.project_id, root_id, **{**kwargs, "expected_project_revision": revision + 2},
            )
        self.assertEqual(prepared, coordinator)
        self.assertEqual(prepare(), coordinator)
        self.assertIs(repo.get_operation_intent(operation_id).state, MigrationOperationState.COMMITTED)
        self.assertEqual(receiver.project_restore_sources(project.project_id, actor=LOCAL_ACTOR)[root_id].coordinator_state, "COMMITTED")
        self.assertEqual(
            receiver.reopen_restore_coordinator(
                project.project_id, root_id, actor=replace(
                    LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW, Capability.PROTECTED_EVIDENCE_READ}),
                ),
                expected_acceptance_request_hash=receipt.request_hash,
            ),
            coordinator,
        )
        self.assertLessEqual(timing.connection_count, 8)
        self.assertLessEqual(len(sql), 100)
        self.assertEqual(timing.lock_retry_count, 0)
        self.assertEqual(repo.get_project(project.project_id).optimistic_revision, revision + 2)
        workspace = repo.get_migration_workspace(coordinator.workspace_id)
        run = repo.get_migration_run(coordinator.migration_run_id)
        self.assertEqual(workspace.data_version_id, root_id)
        self.assertEqual(workspace.migration_run_id, run.migration_run_id)
        self.assertIsNone(run.target_binding_id)
        self.assertIsNone(repo.get_migration_run_target_setup(run.migration_run_id))
        self.assertEqual(len(repo.list_migration_runs(project.project_id)), 1)
        self.assertEqual(len(repo.list_project_migration_workspaces(project.project_id)), 1)
        with database.connect(database.registry_path) as connection:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM odoo_workspace_database_binding WHERE workspace_id = ?",
                [coordinator.workspace_id],
            ).fetchone(), (0,))
        with self.assertRaises(MigrationConflictError):
            repo.require_ordinary_data_version(root_id, project.project_id)
        with self.assertRaisesRegex(MigrationConflictError, "archive coordinator"):
            repo.save_migration_run(run, expected_revision=1, event_type="ORDINARY_CHANGE", actor=LOCAL_ACTOR)
        with self.assertRaisesRegex(MigrationConflictError, "archive coordinator"):
            repo.save_migration_workspace(workspace, expected_revision=1, event_type="ORDINARY_CHANGE", actor=LOCAL_ACTOR)
        with self.assertRaises(MigrationConflictError):
            prepare(expected_project_revision=revision + 2)
        # Reopening the exact archive still works without any live
        # source/destination credentials or ordinary engine state.
        self.assertEqual(
            receiver.accept_source_import(project.project_id, retained.import_id, **arguments),
            package,
        )
        self.assertEqual(tuple(fake.calls), calls)

    def test_project_revision_can_advance_after_atomic_archive_root_reservation(self):
        (
            _, _, _, _, _, repo, project, _, receiver, retained, arguments, root_id,
        ) = self._retained("20.0", "LOCAL")
        other_id = str(uuid4())
        original_complete = repo._complete_data_version_store

        def interrupt_after_registry(stored, intent, *, fault=None):
            if stored.data_version_id != root_id:
                return original_complete(stored, intent, fault=fault)
            # Another ordinary DataVersion is legitimately admitted after the
            # registry phase, before the archive's filesystem store is linked.
            other = replace(
                stored, data_version_id=other_id, version_number=stored.version_number + 1,
                label="Concurrent fictional source version",
            )
            repo.create_data_version(
                other, expected_workspace_revision=repo.get_project(project.project_id).optimistic_revision,
                operation_id=str(uuid4()), request_hash=content_hash({"fixture": other_id}),
                actor=LOCAL_ACTOR,
            )
            raise RuntimeError("Fictional interruption before archive store link")

        with (
            patch.object(repo, "_complete_data_version_store", side_effect=interrupt_after_registry),
            self.assertRaisesRegex(RuntimeError, "before archive store link"),
        ):
            repo.provision_company_archive_source(
                retained, expected_project_revision=arguments["expected_project_revision"],
                actor=LOCAL_ACTOR,
            )
        self.assertEqual({item.data_version_id for item in repo.list_data_versions(project.project_id)}, {root_id, other_id})
        self.assertGreater(repo.get_project(project.project_id).optimistic_revision, arguments["expected_project_revision"])
        current_revision = repo.get_project(project.project_id).optimistic_revision
        current_arguments = {**arguments, "expected_project_revision": current_revision}
        with self.assertRaises(MigrationConflictError):
            receiver.accept_source_import(project.project_id, retained.import_id, **current_arguments)
        package = receiver.accept_source_import_current_or_resume(
            project.project_id, retained.import_id, **current_arguments,
        )
        self.assertEqual(package.data_version_id, root_id)
        self.assertIs(package.state, SourcePackageState.FROZEN)
        self.assertIs(repo.get_data_version(other_id).state, DataVersionState.DRAFT)
        self.assertEqual(
            receiver.accept_source_import_current_or_resume(
                project.project_id, retained.import_id, **current_arguments,
            ),
            package,
        )
        with self.assertRaises(MigrationConflictError):
            receiver.accept_source_import_current_or_resume(
                project.project_id, retained.import_id,
                **{**current_arguments, "actor": replace(LOCAL_ACTOR, identity=replace(LOCAL_ACTOR.identity, subject_id="different-actor"))},
            )
        self.assertEqual({item.data_version_id for item in repo.list_data_versions(project.project_id)}, {root_id, other_id})

    def test_interrupted_publication_and_freeze_replays_exact_bytes(self):
        (
            _,
            _,
            _,
            _,
            database,
            repo,
            project,
            reopen,
            receiver,
            retained,
            arguments,
            root_id,
        ) = self._retained("20.0", "REMOTE")
        accept = lambda **extra: receiver.accept_source_import(
            project.project_id, retained.import_id, **arguments, **extra
        )

        def fault(stage):
            def fail_at(actual):
                if stage == actual:
                    raise RuntimeError(stage)

            return fail_at

        with self.assertRaises(MigrationConflictError):
            receiver.accept_source_import(
                project.project_id,
                retained.import_id,
                **{
                    **arguments,
                    "expected_import_hash": "sha256:" + "0" * 64,
                },
            )
        self.assertFalse(repo.list_data_versions(project.project_id))
        self.assertIsNone(getattr(_read_databases, "connections", None))
        denied = replace(LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW}))
        with (
            patch.object(
                receiver.importer,
                "open_source",
                side_effect=AssertionError("unauthorized read"),
            ),
            self.assertRaises(AuthorizationError),
        ):
            receiver.accept_source_import(
                project.project_id, retained.import_id, **{**arguments, "actor": denied}
            )
        retained_files = self._files(database.root)
        with self.assertRaisesRegex(RuntimeError, "ARCHIVE_MODEL_SET_STAGED"):
            accept(fault=fault("ARCHIVE_MODEL_SET_STAGED"))
        draft = repo.get_source_package(root_id)
        self.assertEqual(draft.revision, 1)
        self.assertFalse(draft.datasets)
        remaining_files = self._files(database.root)
        # The deterministic scope can persist for retry; no unpublished
        # observations/schema pages or shared snapshot may survive.
        self.assertEqual(
            {
                name: raw
                for name, raw in remaining_files.items()
                if "odoo-company-archive-imports" in name
            },
            retained_files,
        )
        self.assertTrue(
            all(
                "odoo-company-archive-imports" in name
                or "odoo-source-company-scopes" in name
                for name in remaining_files
            )
        )
        with self.assertRaises(MigrationConflictError):
            repo.require_ordinary_data_version(root_id, project.project_id)
        original_replace = repo.replace_draft_source_package

        def lost_reply(*args, **kwargs):
            original_replace(*args, **kwargs)
            raise RuntimeError("Fictional lost package publication reply")

        with (
            patch.object(repo, "replace_draft_source_package", side_effect=lost_reply),
            self.assertRaisesRegex(
                RuntimeError, "Fictional lost package publication reply"
            ),
        ):
            accept()
        published = repo.get_source_package(root_id)
        self.assertEqual(published.revision, 2)
        self.assertTrue(published.datasets)
        files = self._files(database.root)
        with self.assertRaisesRegex(RuntimeError, "STORE_CREATED"):
            accept(fault=fault("STORE_CREATED"))
        interrupted = repo.get_source_package(root_id)
        receipt = interrupted.company_archive_acceptance
        self.assertIs(interrupted.state, SourcePackageState.FROZEN)
        self.assertIs(repo.get_data_version(root_id).state, DataVersionState.DRAFT)
        self.assertIs(
            repo.get_operation_intent(receipt.operation_id).state,
            MigrationOperationState.PENDING,
        )
        with self.assertRaises(MigrationConflictError):
            receiver.scan_accepted_source(
                project.project_id,
                root_id,
                actor=LOCAL_ACTOR,
                expected_acceptance_request_hash=receipt.request_hash,
                consume_logical=Mock(),
            )
        receiver = reopen(MigrationFoundationRepository(database))
        self.assertEqual(accept(), interrupted)
        self.assertEqual(accept(), interrupted)
        self.assertEqual(self._files(database.root), files)
        self.assertIs(
            repo.get_operation_intent(receipt.operation_id).state,
            MigrationOperationState.COMMITTED,
        )
        self.assertIs(repo.get_data_version(root_id).state, DataVersionState.FROZEN)
        emit = Mock()
        with self.assertRaises(MigrationConflictError):
            receiver.scan_accepted_source(
                project.project_id,
                root_id,
                actor=LOCAL_ACTOR,
                expected_acceptance_request_hash="sha256:" + "0" * 64,
                consume_logical=emit,
            )
        emit.assert_not_called()
        # Existing archive intent may not be replayed for a different revision.
        with self.assertRaises(MigrationConflictError):
            receiver.accept_source_import(
                project.project_id,
                retained.import_id,
                **{
                    **arguments,
                    "expected_project_revision": project.optimistic_revision + 1,
                },
            )
        self.assertEqual(self._files(database.root), files)

    @staticmethod
    def _files(root):
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file() and path.suffix in (".ipe", ".parquet")
        }

    def test_archive_scope_no_overwrite_on_concurrent_first_publication(self):
        with TemporaryDirectory() as root:
            store = ProtectedProjectEvidenceStore(root, MemorySecretStore())
            owner = str(uuid4())
            args = {
                "artifact_kind": "odoo-source-company-scopes",
                "artifact_id": str(uuid4()),
                "logical_hash": content_hash({"fictional": True}),
                "payload": b"fictional scope",
            }
            winner = []

            def competing_publication(*_):
                stored = store.put_artifact(owner, **args)
                winner.append(stored)
                raise FileExistsError

            with patch(
                "impodo.adapters.protected_project_evidence_store.os.link",
                side_effect=competing_publication,
            ):
                saved = store.put_artifact(owner, **args, publish_once=True)
            self.assertEqual(saved, winner[0])
            self.assertEqual(
                store.put_artifact(owner, **args, publish_once=True), saved
            )
            with self.assertRaises(MigrationCutoverError):
                store.put_artifact(
                    owner,
                    **{**args, "payload": b"changed fictional scope"},
                    publish_once=True,
                )
