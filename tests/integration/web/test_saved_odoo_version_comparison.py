"""Verify saved-version comparison through real retained artifacts and routes."""

from __future__ import annotations

from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.domain.odoo_saved_data_retention import (
    SavedOdooRetirementBlocker,
    SavedOdooVersionUseKind,
)
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.workspace.workbench import OdooConnectionMode
from tests.integration.web import test_saved_odoo_data_refresh_lifecycle as refresh
from tests.support import browser_scenarios
from tests.support.browser_scenarios import ProjectSetupBrowserTestCase
from tests.support.database_probe import count_duckdb_statements


class _ChangedCaptureSession(browser_scenarios._BrowserOdooCaptureSession):
    def __init__(self, request, now):
        super().__init__(request, now)
        column = replace(self._page.columns[0], values=("Changed contact", "New contact"))
        self._page = replace(self._page, odoo_ids=(12, 13), columns=(column,))
        self._accounting = replace(self._accounting, high_water_id=13)


class SavedOdooVersionComparisonTests(ProjectSetupBrowserTestCase):
    _configured = refresh.SavedOdooDataRefreshLifecycleTests._configured
    mode = OdooConnectionMode.REMOTE

    def _registered_remote_schema_workspace(self, *, odoo_major=19):
        return self._registered_odoo_schema_workspace(odoo_major=odoo_major, connection_mode=self.mode)

    def test_adjacent_versions_compare_offline_in_each_supported_context(self):
        for major, mode in product((19, 20), (OdooConnectionMode.LOCAL, OdooConnectionMode.REMOTE)):
            with self.subTest(major=major, mode=mode):
                self.mode = mode
                service, definition, factory, actor = self._configured(major)
                identity = (definition.project_id, definition.saved_data_id)
                first = service.refresh(*identity, actor=actor, expected_revision=definition.revision,
                    operation_id=str(uuid4()), access_factory=factory)
                current_definition = service.get(*identity, actor=actor)
                with patch.object(browser_scenarios, "_BrowserOdooCaptureSession", _ChangedCaptureSession):
                    second = service.refresh(*identity, actor=actor, expected_revision=current_definition.revision,
                        operation_id=str(uuid4()), access_factory=factory)
                context = self.app.state.context
                compare = context.saved_odoo_version_comparison
                url = f"/projects/{identity[0]}/saved-odoo-data/{identity[1]}/versions/2/compare"
                factory.side_effect = AssertionError("Comparison must not contact source Odoo")
                revision_before = service.get(*identity, actor=actor)
                with (
                    patch.object(context, "source_capture_factory", side_effect=AssertionError("remote source")),
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as statements,
                ):
                    response = self.client.get(url)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn("Changes in saved version 2", response.text)
                self.assertNotIn("Comparison unavailable", response.text)
                self.assertIn('<code>res.partner</code></th><td>1</td><td>1</td><td>1</td><td>0</td>', response.text)
                self.assertNotIn("Changed contact", response.text)
                self.assertNotIn("New contact", response.text)
                # Counting is one set-based Parquet query. Registry and two
                # retained workspace owners are bounded across the whole page.
                self.assertEqual(sum("FROM paired" in query for query in statements), 1)
                print("comparison budget", timings.connection_count, timings.schema_check_count, len(statements))
                self.assertEqual(timings.lock_retry_count, 0)
                original_compare = compare.reader.compare
                def protected_comparison(
                    *args, original_compare=original_compare, first=first, second=second,
                    service=service, recovery=context.saved_odoo_read_use_recovery,
                    owner_actor=actor, identity=identity, **kwargs,
                ):
                    for saved_version in (first, second):
                        self.assertIn(
                            SavedOdooRetirementBlocker.PROTECTED_USE,
                            service.repository.retention_impact_references(saved_version).retirement_blockers,
                        )
                    older, = recovery.review(*identity, 1, actor=owner_actor)
                    newer, = recovery.review(*identity, 2, actor=owner_actor)
                    self.assertEqual(older.claim.kind, SavedOdooVersionUseKind.COMPARISON)
                    self.assertIsNotNone(older.holder)
                    self.assertEqual(older.holder, newer.holder)
                    self.assertEqual(older.claims, newer.claims)
                    with self.assertRaises(MigrationConflictError):
                        recovery.recover(*identity, 1, older.claim.use_id, expected_evidence_hash=older.content_hash, actor=owner_actor)
                    with self.assertRaises(MigrationConflictError):
                        service.repository.release_version_uses((older.claim,), actor=owner_actor.identity)
                    return original_compare(*args, **kwargs)
                with patch.object(compare.reader, "compare", side_effect=protected_comparison):
                    result = service.local_operation(
                        lambda compare=compare, identity=identity, actor=actor: compare.compare_previous(*identity, 2, actor=actor),
                    )
                self.assertIsNone(result.unavailable)
                self.assertEqual([(row.added, row.changed, row.removed, row.unchanged) for row in result.models], [(1, 1, 1, 0)])
                self.assertEqual(service.repository.get_version(*identity, 1), first)
                self.assertEqual(service.repository.get_version(*identity, 2), second)
                self.assertEqual(service.get(*identity, actor=actor), revision_before)
                if major == 20 and mode is OdooConnectionMode.REMOTE:
                    recovery = context.saved_odoo_read_use_recovery
                    with (
                        patch.object(service.repository, "release_version_uses", side_effect=RuntimeError("Fictional comparison interruption")),
                        self.assertRaisesRegex(RuntimeError, "comparison interruption"),
                    ):
                        service.local_operation(lambda compare=compare, identity=identity, actor=actor: compare.compare_previous(*identity, 2, actor=actor))
                    older, = recovery.review(*identity, 1, actor=actor)
                    newer, = recovery.review(*identity, 2, actor=actor)
                    review_url = url.removesuffix("/compare") + "/protected-reads"
                    self.assertIn("Recover both versions", self.client.get(review_url).text)
                    recovery.recover(*identity, 2, newer.claim.use_id, expected_evidence_hash=newer.content_hash, actor=actor)
                    self.assertFalse(recovery.review(*identity, 1, actor=actor))
                    self.assertFalse(recovery.review(*identity, 2, actor=actor))
                    previous_receipt = service.repository.get_read_use(*identity, 1, older.claim.use_id)[2]
                    current_receipt = service.repository.get_read_use(*identity, 2, newer.claim.use_id)[2]
                    self.assertEqual(previous_receipt.recovered_at, current_receipt.recovered_at)
                # A missing origin sidecar must not fabricate zero changes.
                with patch.object(service.provenance, "read_current_origins", return_value=None):
                    unavailable = self.client.get(url)
                self.assertIn("Comparison unavailable", unavailable.text)
                self.assertIn("protected source identities are unavailable", unavailable.text)
                for saved_version in (first, second):
                    self.assertNotIn(
                        SavedOdooRetirementBlocker.PROTECTED_USE,
                        service.repository.retention_impact_references(saved_version).retirement_blockers,
                    )
