"""Exercise read-only retention reference disclosure on retained Odoo captures."""

from __future__ import annotations

from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.odoo_saved_data_retention import saved_version_retention_impact
from impodo.domain.shared.access import AuthorizationError, Capability
from impodo.domain.workspace.workbench import OdooConnectionMode
from tests.integration.web import test_saved_odoo_data_refresh_lifecycle as refresh
from tests.support.browser_scenarios import ProjectSetupBrowserTestCase
from tests.support.database_probe import count_duckdb_statements


class SavedOdooVersionRetentionTests(ProjectSetupBrowserTestCase):
    _configured = refresh.SavedOdooDataRefreshLifecycleTests._configured
    mode = OdooConnectionMode.REMOTE

    def _registered_remote_schema_workspace(self, *, odoo_major=19):
        return self._registered_odoo_schema_workspace(
            odoo_major=odoo_major, connection_mode=self.mode
        )

    def test_retention_discloses_bound_and_unbound_runs_without_mutation(self):
        for major, mode in product(
            (19, 20), (OdooConnectionMode.LOCAL, OdooConnectionMode.REMOTE)
        ):
            with self.subTest(major=major, mode=mode):
                self.mode = mode
                service, definition, factory, actor = self._configured(major)
                identity = (definition.project_id, definition.saved_data_id)
                version = service.refresh(
                    *identity,
                    actor=actor,
                    expected_revision=definition.revision,
                    operation_id=str(uuid4()),
                    access_factory=factory,
                )
                before = service.get(*identity, actor=actor)
                context = self.app.state.context
                restore = service.prepare_restore(
                    *identity, 1, actor=actor, operation_id=str(uuid4())
                )
                project = context.migration_projects.get(identity[0], actor=actor)
                unbound = context.migration_runs.create(
                    identity[0],
                    actor=actor,
                    expected_workspace_revision=project.optimistic_revision,
                    data_version_id=version.data_version_id,
                    purpose="AUTHORING",
                    label="Fictional unbound restore",
                )
                factory.side_effect = AssertionError(
                    "Retention details must not contact Odoo"
                )
                url = f"/projects/{identity[0]}/saved-odoo-data/{identity[1]}/versions/1/retention"
                with (
                    patch.object(
                        context,
                        "source_capture_factory",
                        side_effect=AssertionError("remote capture"),
                    ),
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as statements,
                ):
                    response = self.client.get(url)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn("Retention details for version 1", response.text)
                self.assertIn("Latest version", response.text)
                self.assertIn("Only saved version", response.text)
                self.assertIn("3 runs · 2 workspaces", response.text)
                self.assertIn(f"Run {unbound.run_number}", response.text)
                self.assertNotIn(unbound.migration_run_id, response.text)
                self.assertNotIn(restore.workspace_id, response.text)
                self.assertIn(
                    "not the disk space that could be recovered", response.text
                )
                self.assertNotIn("Capture size unavailable", response.text)
                self.assertEqual(
                    sum(
                        "WITH scope(project_id, saved_data_id, data_version_id)"
                        in query
                        for query in statements
                    ),
                    1,
                )
                self.assertEqual(
                    sum(
                        "SELECT r.run_number, r.state" in query for query in statements
                    ),
                    1,
                )
                # Registry, source-owner and source-engine stores are the only
                # physical owners; count and bounded details share a snapshot.
                self.assertLessEqual(timings.connection_count, 3)
                self.assertLessEqual(timings.schema_check_count, 3)
                self.assertLessEqual(len(statements), 27)
                self.assertEqual(timings.lock_retry_count, 0)
                impact = service.local_operation(
                    lambda: saved_version_retention_impact(
                        service, *identity, 1, actor=actor
                    )
                )
                references = impact.references
                self.assertEqual(references.restore_binding_count, 1)
                self.assertEqual(references.capture_operation_count, 1)
                self.assertEqual(references.data_version_saved_references, 1)
                self.assertEqual(sum(run.capture_run for run in references.runs), 1)
                self.assertGreater(impact.captured_payload_bytes, 0)
                self.assertEqual(service.get(*identity, actor=actor), before)
                self.assertEqual(service.repository.get_version(*identity, 1), version)
                self.assertTrue(
                    service.repository.retained_data_version(version.data_version_id)
                )
                denied = replace(
                    actor, capabilities=frozenset({Capability.PROJECT_VIEW})
                )
                with (
                    patch.object(
                        service.repository,
                        "retention_impact_references",
                        side_effect=AssertionError("denied reference read"),
                    ),
                    patch.object(
                        service.provenance,
                        "current_manifests",
                        side_effect=AssertionError("denied manifest read"),
                    ),
                    self.assertRaises(AuthorizationError),
                ):
                    saved_version_retention_impact(service, *identity, 1, actor=denied)
                with patch.object(
                    service.provenance, "current_manifests", return_value=()
                ):
                    response = self.client.get(url)
                self.assertIn("Capture size unavailable", response.text)
                self.assertIn("3 runs · 2 workspaces", response.text)
                self.assertEqual(
                    self.client.get(
                        url.replace("versions/1/", "versions/999/")
                    ).status_code,
                    404,
                )

                if major == 20 and mode is OdooConnectionMode.LOCAL:
                    # Provision extra fictional registry-only direct references
                    # without materializing dozens of unused workspace stores.
                    database = service.repository.database
                    ids = [str(uuid4()) for _ in range(52)]
                    with database.connect(database.registry_path) as connection:
                        connection.executemany(
                            "INSERT INTO migration_run_identity VALUES (?)",
                            [(value,) for value in ids],
                        )
                        connection.executemany(
                            """INSERT INTO migration_run
                               SELECT ?, project_id, data_version_id, ?, purpose,
                                      label, state, target_binding_id, cutover_selection_id,
                                      optimistic_revision, created_at, updated_at, closed_at
                               FROM migration_run WHERE migration_run_id = ?""",
                            [
                                (
                                    value,
                                    unbound.run_number + offset,
                                    unbound.migration_run_id,
                                )
                                for offset, value in enumerate(ids, 1)
                            ],
                        )
                    with (
                        collect_duckdb_request_timings() as expanded_timings,
                        count_duckdb_statements() as expanded_statements,
                    ):
                        expanded = self.client.get(url)
                    self.assertIn("55 runs · 2 workspaces", expanded.text)
                    self.assertIn("Showing the first 50 of 55 runs.", expanded.text)
                    self.assertNotIn(f">Run {unbound.run_number + 52}<", expanded.text)
                    self.assertLessEqual(expanded_timings.connection_count, 3)
                    self.assertLessEqual(len(expanded_statements), 27)
