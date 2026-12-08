"""Round-trip complete group evidence in the shared encrypted archive envelope."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from itertools import product
from pathlib import Path
from unittest.mock import Mock, patch

from impodo.adapters.duckdb.odoo_saved_company_archive import (
    OdooSavedCompanyArchiveBackend,
)
from impodo.adapters.duckdb.odoo_saved_data_archive_payload import decode_payload
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.odoo_saved_data_package import (
    SavedOdooPackageError,
    read_saved_odoo_package,
    write_saved_odoo_package,
)
from impodo.application.odoo_saved_company_archive import OdooSavedCompanyArchiveService
from impodo.domain.odoo_saved_company_data import SavedOdooCompanySetWorkflowError
from impodo.domain.odoo_saved_data_retention import SavedOdooVersionUseKind
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import LOCAL_ACTOR, AuthorizationError, Capability
from impodo.domain.workspace.errors import WorkspaceError
from tests.integration.odoo import test_company_saved_capture_retention as fixtures
from tests.support.database_probe import count_duckdb_statements

PASSWORD = "Fictional test archive password"


class SavedCompanyArchiveTests(unittest.TestCase):
    def _accepted(self, major, mode, *, custom=False):
        fixture = fixtures.SavedCompanyCaptureTests()
        self.addCleanup(fixture.doCleanups)
        fake, binding, foundation, _, service, arguments, artifacts, capture_next = (
            fixture._accepted(major, mode, custom=custom)
        )
        saved = service()
        definition, first = saved.retain(binding.workspace_id, **arguments)
        observations = saved.projection._verifier._observations
        backend = OdooSavedCompanyArchiveBackend(artifacts, observations)
        archive = OdooSavedCompanyArchiveService(saved, backend)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        return fake, foundation, saved, definition, first, archive, root, capture_next

    def test_group_archive_offline_validation_on_both_majors_and_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                custom = (major, mode) == ("20.0", "REMOTE")
                fake, foundation, saved, definition, version, archive, root, _ = (
                    self._accepted(major, mode, custom=custom)
                )
                ids = (definition.project_id, definition.saved_data_id)
                calls = tuple(fake.calls)
                path = root / "version.impodo"
                project_before = foundation.get_project(definition.project_id)
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    self.assertEqual(
                        archive.export_version(
                            *ids,
                            1,
                            destination=path,
                            password=PASSWORD,
                            actor=LOCAL_ACTOR,
                        ),
                        path,
                    )
                self.assertGreater(path.stat().st_size, 0)
                self.assertLessEqual(timings.connection_count, 7)
                self.assertLessEqual(timings.schema_check_count, 7)
                self.assertLessEqual(len(sql), 69)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertEqual(path.read_bytes()[:8], b"IMPSAVE1")
                # Receiving offline verification must not use the original's
                # artifact engine, registry or Project encryption key.
                offline = OdooSavedCompanyArchiveService(
                    saved, OdooSavedCompanyArchiveBackend(Mock(), Mock())
                )
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    receipt = offline.verify_import(
                        definition.project_id,
                        path,
                        password=PASSWORD,
                        actor=LOCAL_ACTOR,
                    )
                self.assertEqual(receipt.source_version_hash, version.content_hash)
                self.assertEqual(receipt.version_number, 1)
                self.assertEqual(receipt.odoo_major, int(major[:2]))
                self.assertEqual(receipt.company_count, 3)
                self.assertEqual(receipt.row_counts, version.row_counts)
                self.assertNotIn("workspace_id", repr(receipt))
                self.assertNotIn("company_id", repr(receipt))
                self.assertEqual(timings.connection_count, 0)
                self.assertEqual(timings.schema_check_count, 0)
                self.assertEqual(len(sql), 0)
                self.assertEqual(tuple(fake.calls), calls)
                self.assertEqual(
                    foundation.get_project(definition.project_id), project_before
                )
                self.assertEqual(
                    saved.repository.get_latest_company_version(*ids),
                    (definition, version),
                )

    def test_archive_claim_authorization_and_tampered_semantics_fail_closed(self):
        fake, foundation, saved, definition, version, archive, root, capture_next = (
            self._accepted("20.0", "LOCAL", custom=True)
        )
        fresh, _, arguments = capture_next()
        updated, second = saved.refresh(
            definition.project_id,
            definition.saved_data_id,
            fresh.workspace_id,
            **fixtures.SavedCompanyCaptureTests._refresh_arguments(
                definition, version, arguments
            ),
        )
        ids = (updated.project_id, updated.saved_data_id)
        calls = tuple(fake.calls)
        path = root / "historical.impodo"

        def active():
            with foundation.database.connect(
                foundation.database.registry_path
            ) as connection:
                return connection.execute(
                    """SELECT version_number FROM saved_odoo_version_use
                    WHERE saved_data_id = ? AND released_at IS NULL ORDER BY version_number""",
                    [updated.saved_data_id],
                ).fetchall()

        original = archive.backend.export

        def observe(*args, **kwargs):
            self.assertEqual(active(), [(1,)])
            return original(*args, **kwargs)

        with patch.object(archive.backend, "export", side_effect=observe):
            archive.export_version(
                *ids, 1, destination=path, password=PASSWORD, actor=LOCAL_ACTOR
            )
        self.assertEqual(active(), [])
        self.assertEqual(
            saved.repository.get_latest_company_version(*ids), (updated, second)
        )
        receipt = archive.verify_import(
            updated.project_id, path, password=PASSWORD, actor=LOCAL_ACTOR
        )
        self.assertEqual(receipt.source_version_hash, version.content_hash)
        with self.assertRaises(
            (MigrationConflictError, SavedOdooCompanySetWorkflowError)
        ):
            saved.repository.acquire_version_uses(
                (version, second),
                kind=SavedOdooVersionUseKind.ARCHIVE,
                actor=LOCAL_ACTOR.identity,
            )
        self.assertEqual(active(), [])
        denied = replace(LOCAL_ACTOR, capabilities=frozenset({Capability.PROJECT_VIEW}))
        with (
            patch.object(archive.backend, "export") as backend,
            self.assertRaises(AuthorizationError),
        ):
            archive.export_version(
                *ids,
                1,
                destination=root / "denied.impodo",
                password=PASSWORD,
                actor=denied,
            )
        backend.assert_not_called()
        with (
            patch.object(archive.backend, "verify") as backend,
            self.assertRaises(AuthorizationError),
        ):
            archive.verify_import(
                updated.project_id, path, password=PASSWORD, actor=denied
            )
        backend.assert_not_called()
        with self.assertRaises(OdooSourceCaptureCancelled):
            archive.export_version(
                *ids,
                1,
                destination=root / "cancelled.impodo",
                password=PASSWORD,
                actor=LOCAL_ACTOR,
                cancellation=lambda: True,
            )
        self.assertEqual(active(), [])
        bounded = root / "too-large.impodo"
        with (
            patch(
                "impodo.adapters.duckdb.odoo_saved_company_archive.SAVED_ODOO_PACKAGE_MAX_TOTAL_BYTES",
                128,
            ),
            self.assertRaises(WorkspaceError),
        ):
            archive.export_version(
                *ids, 1, destination=bounded, password=PASSWORD, actor=LOCAL_ACTOR
            )
        self.assertFalse(bounded.exists())
        self.assertEqual(active(), [])
        with self.assertRaises(SavedOdooPackageError):
            archive.verify_import(
                updated.project_id,
                path,
                password="incorrect password",
                actor=LOCAL_ACTOR,
            )
        damaged = root / "damaged.impodo"
        payload = bytearray(path.read_bytes())
        payload[-30] ^= 1
        damaged.write_bytes(payload)
        with self.assertRaises(SavedOdooPackageError):
            archive.verify_import(
                updated.project_id, damaged, password=PASSWORD, actor=LOCAL_ACTOR
            )
        contents = read_saved_odoo_package(path, root / "decoded", password=PASSWORD)
        members = dict(contents.member_paths)
        raw = members["metadata/source.json"].read_bytes()
        with self.assertRaises(SavedOdooCompanySetWorkflowError):
            decode_payload(raw, members)
        # A fully password-authenticated archive can still be inconsistent:
        # validate the original group scope, model/page hashes and coverage.
        page = next(name for name in members if ".page-" in name)
        schema = next(name for name in members if name.endswith(".schema.json"))
        scope = json.loads(raw)
        scope["scope"]["generation_hash"] = "sha256:" + "0" * 64
        for index, modified in enumerate(
            (
                {**members, page: b"Fictional changed page"},
                {**members, schema: b"Fictional changed schema"},
                {**members, "metadata/source.json": canonical_json(scope).encode()},
                {name: value for name, value in members.items() if name != page},
                {**members, "payload/unreviewed.json": b"{}"},
            )
        ):
            changed = root / f"repacked-{index}.impodo"
            write_saved_odoo_package(changed, modified, password=PASSWORD)
            with self.assertRaises(WorkspaceError):
                archive.verify_import(
                    updated.project_id, changed, password=PASSWORD, actor=LOCAL_ACTOR
                )
        # Non-overwriting export failure also releases the exact claim.
        with self.assertRaises(SavedOdooPackageError):
            archive.export_version(
                *ids, 1, destination=path, password=PASSWORD, actor=LOCAL_ACTOR
            )
        self.assertEqual(active(), [])
        self.assertEqual(tuple(fake.calls), calls)
        self.assertEqual(
            saved.repository.get_latest_company_version(*ids), (updated, second)
        )
