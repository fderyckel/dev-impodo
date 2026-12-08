"""Keep new local Projects usable across application restarts."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import duckdb
from fastapi.testclient import TestClient

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.schema.data_version_store import (
    DATA_VERSION_STORE_GENERATION,
    DATA_VERSION_STORE_VERSION,
)
from impodo.adapters.duckdb.schema.migration_registry import (
    MIGRATION_REGISTRY_GENERATION,
    MIGRATION_REGISTRY_VERSION,
)
from impodo.adapters.duckdb.schema.migration_workspace_store import (
    MIGRATION_WORKSPACE_GENERATION,
    MIGRATION_WORKSPACE_VERSION,
)
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.domain.shared.schema import WORKSPACE_SCHEMA_GENERATION, WORKSPACE_SCHEMA_VERSION
from impodo.web.app import create_local_app
from tests.support.browser_scenarios import POST_HEADERS, _csrf
from tests.support.database_probe import count_duckdb_statements
from tests.support.identity import resolve_local_actor


def _saved_rows(root: Path) -> dict:
    """Retain all existing business rows while ignoring compatibility metadata."""

    rows = {}
    for path in root.rglob("*.duckdb"):
        with duckdb.connect(str(path), read_only=True) as connection:
            for (table,) in connection.execute("SHOW TABLES").fetchall():
                if table in {"schema_version", "schema_migration"}:
                    continue
                quoted = '"' + table.replace('"', '""') + '"'
                rows[(path.relative_to(root), table)] = sorted(
                    connection.execute(f"SELECT * FROM {quoted}").fetchall(),
                    key=repr,
                )
    return rows


class SavedProjectStartupTests(unittest.TestCase):
    def test_default_composition_starts_without_contacting_odoo(self) -> None:
        """Construct every production service before any project is opened."""

        remote = Mock(side_effect=AssertionError("Startup must not contact Odoo"))
        with tempfile.TemporaryDirectory() as temporary:
            app = create_local_app(
                Path(temporary) / "projects",
                secret_store=MemorySecretStore(),
                launch_token="startup-launch",
                connection_tester=remote,
                read_identity_probe=remote,
                write_identity_probe=remote,
                schema_reader=remote,
                schema_read_session_factory=remote,
                model_catalog_reader=remote,
                readiness_reader=remote,
                destination_match_reader=remote,
                source_capture_factory=remote,
                write_executor_factory=remote,
                readback_reader_factory=remote,
            )
            self.assertIsNotNone(app.state.context.odoo_database_bindings)
            with TestClient(app) as client:
                response = client.get("/launch?token=startup-launch")
                self.assertEqual(response.status_code, 200)
            remote.assert_not_called()

    def test_restart_retains_projects_created_from_the_first_project_baseline(
        self,
    ) -> None:
        self._assert_restart_retains_projects()

    def test_restart_upgrades_both_registry_v2_layouts_and_opens_saved_files(
        self,
    ) -> None:
        for missing_profile in (True, False):
            with self.subTest(missing_profile=missing_profile):
                self._assert_restart_retains_projects(
                    historical_registry=True, missing_profile=missing_profile
                )

    def _assert_restart_retains_projects(
        self, *, historical_registry: bool = False, missing_profile: bool = False
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "projects"
            secrets = MemorySecretStore()
            app = create_local_app(
                root, secret_store=secrets, launch_token="saved-project-launch"
            )
            context = app.state.context
            created = context.project_authoring.create(
                actor=resolve_local_actor(context),
                display_name="Saved fictional customer project",
                source_mode="FILE",
                creation_request_id=str(uuid4()),
                source_system_identity="Fictional ERP",
            )
            workspace_id = created.workspace_state.workspace_id
            with TestClient(app) as client:
                page = client.get("/launch?token=saved-project-launch")
                self.assertEqual(page.status_code, 200)
                uploaded = client.post(
                    f"/workspaces/{workspace_id}/files",
                    data={"csrf_token": _csrf(page.text), "revision": "1"},
                    files={
                        "source_file": (
                            "customers.csv",
                            b"code,name\nC001,Fictional customer\n",
                            "text/csv",
                        )
                    },
                    headers=POST_HEADERS,
                    follow_redirects=False,
                )
                self.assertEqual(uploaded.status_code, 303)
            before = _saved_rows(root)
            if historical_registry:
                with duckdb.connect(str(root / "registry.duckdb")) as connection:
                    # Model actual v2: later capture recovery, database
                    # authority, and retirement tables did not exist.
                    for table in (
                        "saved_odoo_read_holder",
                        "saved_odoo_cleanup_plan",
                        "saved_odoo_version_use",
                        "company_group_child_context",
                        "company_group_child_provision",
                        "company_transfer_group_revision",
                        "company_transfer_group",
                        "company_transfer_group_identity",
                        "saved_odoo_version_retirement",
                        "saved_odoo_capture_operation",
                        "saved_odoo_source_binding",
                        "odoo_workspace_database_binding",
                        "odoo_database_generation_current",
                        "odoo_database_generation",
                    ):
                        connection.execute(f'DROP TABLE "{table}"')
                    if missing_profile:
                        connection.execute("DROP TABLE saved_odoo_restore_profile")
                    connection.execute("UPDATE schema_version SET version = 2")
                    connection.execute(
                        "INSERT INTO schema_migration VALUES "
                        "(1, 2, 'saved-odoo-data-and-restore-v2')"
                    )
                # Data versions already saved under registry v2 also predate
                # the nullable protected company-choice reference.
                for path in root.rglob("data-version.duckdb"):
                    with duckdb.connect(str(path)) as connection:
                        connection.execute(
                            "ALTER TABLE source_package_state DROP COLUMN odoo_company_scope_json"
                        )
                        connection.execute("UPDATE schema_version SET version = 1")
            schemas = {
                "registry.duckdb": (MIGRATION_REGISTRY_GENERATION, MIGRATION_REGISTRY_VERSION),
                "data-version.duckdb": (DATA_VERSION_STORE_GENERATION, DATA_VERSION_STORE_VERSION),
                "workspace.duckdb": (MIGRATION_WORKSPACE_GENERATION, MIGRATION_WORKSPACE_VERSION),
                "workspace-engine.duckdb": (WORKSPACE_SCHEMA_GENERATION, WORKSPACE_SCHEMA_VERSION),
            }
            self.assertEqual(
                {path.name for path in root.rglob("*.duckdb")}, set(schemas)
            )
            for restart in range(2):
                with self.subTest(restart=restart):
                    app = create_local_app(
                        root, secret_store=secrets, launch_token="saved-project-launch"
                    )
                    with TestClient(app) as client:
                        projects = client.get("/launch?token=saved-project-launch")
                        self.assertEqual(projects.status_code, 200)
                        self.assertIn("Saved fictional customer project", projects.text)
                        with count_duckdb_statements() as statements, collect_duckdb_request_timings() as timings:
                            files = client.get(f"/workspaces/{workspace_id}/files")
                        self.assertEqual(files.status_code, 200)
                        self.assertIn("customers.csv", files.text)
                        # Admission and rendering share registry, reference,
                        # engine, and Data version owners in one operation.
                        self.assertLessEqual(timings.connection_count, 4)
                        self.assertEqual(timings.schema_check_count, 3)
                        self.assertEqual(
                            sum("duckdb_columns()" in sql for sql in statements),
                            timings.schema_check_count,
                        )
                        self.assertEqual(timings.lock_retry_count, 0)
                    self.assertEqual(_saved_rows(root), before)
                    for path in root.rglob("*.duckdb"):
                        with duckdb.connect(str(path), read_only=True) as connection:
                            self.assertEqual(
                                connection.execute(
                                    "SELECT generation, version FROM schema_version"
                                ).fetchone(),
                                schemas[path.name],
                            )
                            self.assertEqual(
                                connection.execute(
                                    "SELECT * FROM schema_migration ORDER BY to_version"
                                ).fetchall(),
                                [
                                    (1, 2, "saved-odoo-data-and-restore-v2"),
                                    (2, 3, "saved-odoo-restore-profile-v3"),
                                    (3, 4, "saved-odoo-capture-recovery-v4"),
                                    (4, 5, "odoo-database-generation-authority-v5"),
                                    (5, 6, "saved-odoo-version-retirement-v6"),
                                    (6, 7, "company-transfer-group-draft-v7"),
                                    (7, 8, "company-group-child-draft-v8"),
                                    (8, 9, "saved-odoo-version-use-v9"),
                                    (9, 10, "saved-odoo-cleanup-plan-v10"),
                                    (10, 11, "saved-odoo-archive-holder-v11"),
                                    (11, 12, "saved-odoo-read-holder-batch-v12"),
                                ]
                                if historical_registry and path.name == "registry.duckdb"
                                else [(1, 2, "odoo-source-company-scope-v2")]
                                if historical_registry and path.name == "data-version.duckdb"
                                else [],
                            )
