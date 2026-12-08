"""Prove local archive holder recovery through actual ordinary/group consumers."""

from __future__ import annotations

import multiprocessing
import os
import tempfile
from dataclasses import replace
from itertools import product
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.migration_foundation_database import (
    MigrationFoundationDatabase,
)
from impodo.adapters.duckdb.odoo_saved_data_repository import (
    DuckDbSavedOdooDataRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.saved_odoo_archive_locks import LocalSavedOdooReadLocks
from impodo.domain.odoo_saved_data_retention import SavedOdooVersionUseKind
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.shared.access import AuthorizationError, Capability
from tests.integration.odoo.test_company_destination_setup_runtime import (
    accepted_group_source,
)
from tests.integration.web import test_saved_odoo_archive_lifecycle as archive_fixture
from tests.support.browser_scenarios import POST_HEADERS, ProjectSetupBrowserTestCase
from tests.support.database_probe import count_duckdb_statements
from tests.support.identity import resolve_local_actor

_PASSWORD = "Fictional holder archive password"


def _interrupted_worker(root, version, actor, pipe):
    """Stand in for the same actual archive-use registration before abrupt death."""
    repo = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(root))
    authority = LocalSavedOdooReadLocks(Path(root))
    with authority.create() as holder:
        claim, = repo.acquire_version_uses(
            (version,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=actor, read_holder=holder,
        )
        evidence, _, _ = repo.get_read_use(
            version.project_id, version.saved_data_id, version.version_number, claim.use_id,
        )
        pipe.send(evidence)
        pipe.recv()
        # No normal release or context-manager shutdown. The OS must drop the
        # original lock after this genuine process exit.
        os._exit(0)


class SavedOdooReadUseRecoveryTests(ProjectSetupBrowserTestCase):
    _captured_version = archive_fixture.SavedOdooArchiveLifecycleTests._captured_version

    def _version(self, group, major=19, mode="LOCAL"):
        context = self.app.state.context
        actor = resolve_local_actor(context)
        if group:
            context, identity, state, _owner, package, _fake = accepted_group_source(self, f"{major}.0", mode)
            archive = context.saved_odoo_company_archive
            receipt = package.company_acceptance
            assert receipt is not None
            _definition, version = archive.saved_data.retain(
                state.workspace_id, actor=identity.actor, label="Fictional group holder",
                operation_id=str(uuid4()), expected_acceptance_request_hash=receipt.request_hash,
                expected_data_version_revision=receipt.expected_data_version_revision + 1,
            )
            return archive, version, identity.actor
        _definition, version, _publication = self._captured_version(major, connection_mode=mode)
        return context.saved_odoo_archive, version, actor

    def _url(self, version):
        return f"/projects/{version.project_id}/saved-odoo-data/{version.saved_data_id}/versions/{version.version_number}/protected-reads"

    def _post_recovery(self, version, evidence, **overrides):
        return self.client.post(
            f"{self._url(version)}/{evidence.claim.use_id}/recover",
            data={"csrf_token": self.csrf, "evidence_hash": evidence.content_hash, "confirm_recovery": "yes", **overrides},
            headers=POST_HEADERS, follow_redirects=False,
        )

    def test_actual_ordinary_and_group_archive_reader_hold_then_exactly_recover(self):
        scenarios = (*product((False,), (19, 20), ("LOCAL", "REMOTE")), (True, 20, "REMOTE"))
        for group, major, mode in scenarios:
            with self.subTest(group=group, major=major, mode=mode), tempfile.TemporaryDirectory() as directory:
                archive, version, actor = self._version(group, major, mode)
                recovery = self.app.state.context.saved_odoo_read_use_recovery
                repo = archive.saved_data.repository
                ids = (version.project_id, version.saved_data_id, version.version_number)
                method = "export" if group else "export_version"
                original = getattr(archive.backend, method)

                def observe(*args, recovery=recovery, ids=ids, owner_actor=actor, original=original, **kwargs):
                    evidence, = recovery.review(*ids, actor=owner_actor)
                    self.assertIsNotNone(evidence.holder)
                    with self.assertRaises(MigrationConflictError):
                        recovery.recover(*ids, evidence.claim.use_id, expected_evidence_hash=evidence.content_hash, actor=owner_actor)
                    return original(*args, **kwargs)

                normal = Path(directory) / "normal.impodo"
                with patch.object(archive.backend, method, side_effect=observe):
                    archive.export_version(*ids, destination=normal, password=_PASSWORD, actor=actor)
                self.assertTrue(normal.is_file())
                self.assertFalse(recovery.review(*ids, actor=actor))

                # The actual archive reader finishes but terminal registry
                # release fails. A subsequent, explicitly proven recovery may
                # release protection without deleting either retained version.
                abandoned = Path(directory) / "abandoned.impodo"
                with (
                    patch.object(archive.backend, method, side_effect=observe),
                    patch.object(repo, "release_version_uses", side_effect=RuntimeError("Fictional terminal interruption")),
                    self.assertRaisesRegex(RuntimeError, "terminal interruption"),
                ):
                    archive.export_version(*ids, destination=abandoned, password=_PASSWORD, actor=actor)
                self.assertTrue(abandoned.is_file())
                evidence, = recovery.review(*ids, actor=actor)
                with collect_duckdb_request_timings() as timing, count_duckdb_statements() as statements:
                    review = self.client.get(self._url(version))
                self.assertEqual(review.status_code, 200, review.text)
                self.assertIn("Original local holder recorded", review.text)
                self.assertNotIn(evidence.holder.file_hash, review.text)
                self.assertLessEqual(timing.connection_count, 3)
                self.assertLessEqual(timing.schema_check_count, 3)
                self.assertLessEqual(len(statements), 40)
                self.assertEqual(self._post_recovery(version, evidence, csrf_token="forged").status_code, 403)
                self.assertEqual(self._post_recovery(version, evidence, confirm_recovery="").status_code, 422)
                self.assertEqual(self._post_recovery(version, evidence, evidence_hash="sha256:" + "0"*64).status_code, 422)
                denied = replace(actor, capabilities=frozenset({Capability.PROJECT_VIEW}))
                with self.assertRaises(AuthorizationError):
                    recovery.recover(*ids, evidence.claim.use_id, expected_evidence_hash=evidence.content_hash, actor=denied)
                with collect_duckdb_request_timings() as timing, count_duckdb_statements() as statements:
                    recovered = self._post_recovery(version, evidence)
                self.assertEqual(recovered.status_code, 303, recovered.text)
                self.assertLessEqual(timing.connection_count, 4)
                self.assertLessEqual(timing.schema_check_count, 4)
                self.assertLessEqual(len(statements), 60)
                self.assertFalse(recovery.review(*ids, actor=actor))
                restored, released, receipt = repo.get_read_use(*ids, evidence.claim.use_id)
                self.assertEqual(restored, evidence)
                self.assertIsNotNone(released)
                self.assertIsNotNone(receipt)
                self.assertEqual(receipt.evidence_hash, evidence.content_hash)
                self.assertEqual(self._post_recovery(version, evidence).status_code, 303)
                self.assertEqual(repo.get_read_use(*ids, evidence.claim.use_id)[2], receipt)
                self.assertTrue(normal.is_file())
                self.assertTrue(abandoned.is_file())
                if group:
                    self.assertEqual(repo.get_company_version(*ids)[1], version)
                else:
                    self.assertEqual(repo.get_version(*ids), version)
                project = self.app.state.context.migration_projects.get(version.project_id, actor=actor)
                with self.assertRaisesRegex(MigrationConflictError, "saved Odoo data"):
                    self.app.state.context.migration_projects.delete(
                        project.project_id, actor=actor, expected_revision=project.optimistic_revision,
                    )

    def test_process_death_only_proven_claim_recoverable_old_or_replaced_lock_remains_pinned(self):
        archive, version, actor = self._version(False)
        recovery = self.app.state.context.saved_odoo_read_use_recovery
        repo = archive.saved_data.repository
        authority = archive.read_holder_authority
        ids = (version.project_id, version.saved_data_id, version.version_number)
        legacy, = repo.acquire_version_uses((version,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=actor.identity)
        old, = recovery.review(*ids, actor=actor)
        self.assertIsNone(old.holder)
        self.assertEqual(self._post_recovery(version, old).status_code, 422)
        self.assertIn("No original holder proof", self.client.get(self._url(version)).text)
        comparison = repo.acquire_version_uses((version,), kind=SavedOdooVersionUseKind.COMPARISON, actor=actor.identity)
        old_comparison, _, _ = repo.get_read_use(*ids, comparison[0].use_id)
        self.assertIsNone(old_comparison.holder)
        self.assertEqual(set(recovery.review(*ids, actor=actor)), {old, old_comparison})
        self.assertEqual(self._post_recovery(version, old_comparison).status_code, 422)

        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        worker = ctx.Process(target=_interrupted_worker, args=(str(repo.database.root), version, actor.identity, child))
        worker.start()
        child.close()
        try:
            self.assertTrue(parent.poll(30), "Independent local holder did not start")
            evidence = parent.recv()
            self.assertEqual(self._post_recovery(version, evidence).status_code, 422)
            parent.send("abrupt exit")
            worker.join(30)
            self.assertEqual(worker.exitcode, 0)
            self.assertEqual(self._post_recovery(version, evidence).status_code, 303)
        finally:
            parent.close()
            if worker.is_alive():
                worker.terminate()
                worker.join(10)
        # Missing or recreated lock file can never establish exact proof.
        with authority.create() as holder:
            changed, = repo.acquire_version_uses(
                (version,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=actor.identity, read_holder=holder,
            )
        changed_evidence, _, _ = repo.get_read_use(*ids, changed.use_id)
        lock_path = authority.directory / f"{holder.holder_id}.lock"
        original = lock_path.read_bytes()
        lock_path.unlink()
        self.assertEqual(self._post_recovery(version, changed_evidence).status_code, 422)
        lock_path.write_bytes(original + b"changed")
        self.assertEqual(self._post_recovery(version, changed_evidence).status_code, 422)
        self.assertEqual(set(recovery.review(*ids, actor=actor)), {old, old_comparison, changed_evidence})
        repo.release_version_uses((legacy, changed), actor=actor.identity)
        repo.release_version_uses(comparison, actor=actor.identity)

    def test_restore_materialization_holder_remains_until_durable_run_binding(self):
        archive, version, actor = self._version(False, 20, "REMOTE")
        saved = archive.saved_data
        repo = saved.repository
        recovery = self.app.state.context.saved_odoo_read_use_recovery
        ids = (version.project_id, version.saved_data_id, version.version_number)
        operation_id = str(uuid4())
        original = saved.workspaces.prepare_restore

        def observe(*args, **kwargs):
            evidence, = recovery.review(*ids, actor=actor)
            self.assertEqual(evidence.claim.kind, SavedOdooVersionUseKind.RESTORE)
            self.assertIsNotNone(evidence.holder)
            with self.assertRaises(MigrationConflictError):
                recovery.recover(*ids, evidence.claim.use_id, expected_evidence_hash=evidence.content_hash, actor=actor)
            return original(*args, **kwargs)

        with (
            patch.object(saved.workspaces, "prepare_restore", side_effect=observe),
            patch.object(repo, "release_version_uses", side_effect=RuntimeError("Fictional restore terminal interruption")),
            self.assertRaisesRegex(RuntimeError, "terminal interruption"),
        ):
            saved.prepare_restore(*ids, actor=actor, operation_id=operation_id)
        binding = saved.restore_binding_for_operation(*ids, actor=actor, operation_id=operation_id)
        self.assertIsNotNone(binding)
        retained_binding = repo.get_restore_binding(binding.workspace_id)
        self.assertEqual(retained_binding, binding)
        evidence, = recovery.review(*ids, actor=actor)
        self.assertIn("Restore preparation", self.client.get(self._url(version)).text)
        self.assertEqual(self._post_recovery(version, evidence).status_code, 303)
        self.assertFalse(recovery.review(*ids, actor=actor))
        self.assertEqual(repo.get_restore_binding(binding.workspace_id), binding)
        self.assertEqual(repo.get_version(*ids), version)

    def test_v11_singleton_holder_and_recovery_receipt_survive_batch_upgrade(self):
        archive, version, actor = self._version(False)
        repo = archive.saved_data.repository
        authority = archive.read_holder_authority
        recovery = self.app.state.context.saved_odoo_read_use_recovery
        ids = (version.project_id, version.saved_data_id, version.version_number)
        with authority.create() as holder:
            claim, = repo.acquire_version_uses(
                (version,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=actor.identity, read_holder=holder,
            )
        evidence, = recovery.review(*ids, actor=actor)
        receipt = recovery.recover(*ids, claim.use_id, expected_evidence_hash=evidence.content_hash, actor=actor)
        with authority.create() as active_holder:
            active, = repo.acquire_version_uses(
                (version,), kind=SavedOdooVersionUseKind.ARCHIVE, actor=actor.identity, read_holder=active_holder,
            )
        active_before, _, _ = repo.get_read_use(*ids, active.use_id)
        with repo.database.connect(repo.database.registry_path) as connection:
            connection.execute("""CREATE TABLE saved_odoo_archive_holder AS
                SELECT use_id, holder_id, claim_hash, holder_json, holder_hash, recovery_json, recovery_hash
                FROM saved_odoo_read_holder""")
            connection.execute("DROP TABLE saved_odoo_read_holder")
            connection.execute("UPDATE schema_version SET version = 11")
        reopened = DuckDbSavedOdooDataRepository(MigrationFoundationDatabase(repo.database.root))
        self.assertEqual(reopened.get_read_use(*ids, claim.use_id)[0], evidence)
        self.assertEqual(reopened.get_read_use(*ids, claim.use_id)[2], receipt)
        self.assertEqual(reopened.get_read_use(*ids, active.use_id)[0], active_before)
        self.assertEqual(recovery.recover(*ids, claim.use_id, expected_evidence_hash=evidence.content_hash, actor=actor), receipt)
        recovered = recovery.recover(*ids, active.use_id, expected_evidence_hash=active_before.content_hash, actor=actor)
        self.assertEqual(recovered.evidence_hash, active_before.content_hash)
