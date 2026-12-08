"""Verify additive DRAFT-only registry upgrades and exact rollback."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import duckdb

from impodo.adapters.duckdb.migration_foundation_database import (
    MigrationFoundationDatabase,
)
from impodo.adapters.duckdb.schema.migration_registry import (
    MIGRATION_REGISTRY_VERSION,
    ensure_migration_registry_schema,
)
from impodo.domain.project.foundation import MigrationStorageCompatibilityError


class CompanyGroupDraftUpgradeTests(unittest.TestCase):
    def test_v6_registry_preserves_prior_identity_on_full_startup_and_adds_draft_owner(
        self,
    ):
        with TemporaryDirectory() as folder:
            database = MigrationFoundationDatabase(folder)
            identity = str(uuid4())
            with database.connect(database.registry_path) as conn:
                conn.execute(
                    "INSERT INTO migration_project_identity VALUES (?)", [identity]
                )
                for table in (
                    "saved_odoo_read_holder",
                    "saved_odoo_cleanup_plan",
                    "saved_odoo_version_use",
                    "company_group_child_context",
                    "company_group_child_provision",
                    "company_transfer_group_revision",
                    "company_transfer_group",
                    "company_transfer_group_identity",
                ):
                    conn.execute(f"DROP TABLE {table}")
                conn.execute("UPDATE schema_version SET version = 6")
            reopened = MigrationFoundationDatabase(folder)
            with reopened.connect(reopened.registry_path) as conn:
                self.assertEqual(
                    conn.execute("SELECT version FROM schema_version").fetchone(),
                    (MIGRATION_REGISTRY_VERSION,),
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT project_id FROM migration_project_identity"
                    ).fetchone(),
                    (identity,),
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*) FROM company_transfer_group"
                    ).fetchone(),
                    (0,),
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT * FROM schema_migration ORDER BY to_version"
                    ).fetchall(),
                    [
                        (6, 7, "company-transfer-group-draft-v7"),
                        (7, 8, "company-group-child-draft-v8"),
                        (8, 9, "saved-odoo-version-use-v9"),
                        (9, 10, "saved-odoo-cleanup-plan-v10"),
                        (10, 11, "saved-odoo-archive-holder-v11"),
                        (11, 12, "saved-odoo-read-holder-batch-v12"),
                    ],
                )

    @staticmethod
    def _v7_with_group(connection: duckdb.DuckDBPyConnection) -> dict[str, list[tuple]]:
        """Model an existing v7 group without assuming future child ownership."""
        ensure_migration_registry_schema(connection, Path("registry.duckdb"))
        connection.execute("DROP TABLE saved_odoo_read_holder")
        connection.execute("DROP TABLE saved_odoo_cleanup_plan")
        connection.execute("DROP TABLE saved_odoo_version_use")
        connection.execute("DROP TABLE company_group_child_context")
        connection.execute("DROP TABLE company_group_child_provision")
        connection.execute("UPDATE schema_version SET version = 7")
        connection.execute("""
            INSERT INTO migration_project_identity VALUES ('project');
            INSERT INTO data_version_identity VALUES ('version');
            INSERT INTO migration_workspace_identity VALUES ('source'), ('destination');
            INSERT INTO company_transfer_group_identity VALUES ('group', 'project');
            INSERT INTO company_transfer_group VALUES (
                'group', 'project', 'version', 'source', 'destination', 'DRAFT', 2,
                'second-hash', 'created', 'updated'
            );
            INSERT INTO company_transfer_group_revision VALUES
                ('group', 1, 'project', 'version', 'first-intent', '{"first":1}', 'first-hash'),
                ('group', 2, 'project', 'version', 'second-intent', '{"second":2}', 'second-hash');
            INSERT INTO schema_migration VALUES (6, 7, 'company-transfer-group-draft-v7');
        """)
        tables = (
            "company_transfer_group_identity",
            "company_transfer_group",
            "company_transfer_group_revision",
        )
        return {
            table: sorted(connection.execute(f"SELECT * FROM {table}").fetchall())
            for table in tables
        }

    def test_v7_group_history_survives_v8_upgrade_and_repeated_open(self):
        with duckdb.connect(":memory:") as connection:
            before = self._v7_with_group(connection)
            for _ in range(2):
                ensure_migration_registry_schema(connection, Path("registry.duckdb"))
                for table, rows in before.items():
                    self.assertEqual(
                        sorted(connection.execute(f"SELECT * FROM {table}").fetchall()),
                        rows,
                    )
                for table in (
                    "company_group_child_context",
                    "company_group_child_provision",
                ):
                    self.assertEqual(
                        connection.execute(f"SELECT * FROM {table}").fetchall(), []
                    )
                self.assertEqual(
                    connection.execute("SELECT version FROM schema_version").fetchone(),
                    (MIGRATION_REGISTRY_VERSION,),
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT * FROM schema_migration ORDER BY to_version"
                    ).fetchall(),
                    [
                        (6, 7, "company-transfer-group-draft-v7"),
                        (7, 8, "company-group-child-draft-v8"),
                        (8, 9, "saved-odoo-version-use-v9"),
                        (9, 10, "saved-odoo-cleanup-plan-v10"),
                        (10, 11, "saved-odoo-archive-holder-v11"),
                        (11, 12, "saved-odoo-read-holder-batch-v12"),
                    ],
                )

    def test_v7_child_upgrade_rejects_other_shape_drift_atomically(self):
        with duckdb.connect(":memory:") as connection:
            before = self._v7_with_group(connection)
            connection.execute("CREATE TABLE unknown_registry_table (value INTEGER)")
            tables = connection.execute("SHOW TABLES").fetchall()
            with self.assertRaises(MigrationStorageCompatibilityError):
                ensure_migration_registry_schema(connection, Path("registry.duckdb"))
            self.assertEqual(connection.execute("SHOW TABLES").fetchall(), tables)
            self.assertEqual(
                connection.execute("SELECT version FROM schema_version").fetchone(),
                (7,),
            )
            self.assertEqual(
                connection.execute("SELECT * FROM schema_migration").fetchall(),
                [(6, 7, "company-transfer-group-draft-v7")],
            )
            for table, rows in before.items():
                self.assertEqual(
                    sorted(connection.execute(f"SELECT * FROM {table}").fetchall()),
                    rows,
                )

    def test_current_fresh_and_reopened_shape_is_exact(self):
        with duckdb.connect(":memory:") as conn:
            ensure_migration_registry_schema(conn, Path("registry.duckdb"))
            ensure_migration_registry_schema(conn, Path("registry.duckdb"))
            self.assertEqual(
                conn.execute("SELECT count(*) FROM schema_migration").fetchone(), (0,)
            )


if __name__ == "__main__":
    unittest.main()
