"""Verify one-way, fail-closed upgrades for every current DuckDB store."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

from impodo.adapters.duckdb.constants import (
    SCHEMA_BASELINE_VERSION,
    SCHEMA_GENERATION,
    SCHEMA_VERSION,
)
from impodo.adapters.duckdb.schema.data_version_store import (
    DATA_VERSION_STORE_BASELINE_VERSION,
    DATA_VERSION_STORE_GENERATION,
    DATA_VERSION_STORE_UPGRADES,
    DATA_VERSION_STORE_VERSION,
    ensure_data_version_store,
    initialize_data_version_store,
)
from impodo.adapters.duckdb.schema.forward_upgrades import (
    ForwardSchemaUpgrade,
    create_schema_migration_ledger,
    ensure_current_schema,
)
from impodo.adapters.duckdb.schema.migration_registry import (
    MIGRATION_REGISTRY_BASELINE_VERSION,
    MIGRATION_REGISTRY_GENERATION,
    MIGRATION_REGISTRY_UPGRADES,
    MIGRATION_REGISTRY_VERSION,
    ensure_migration_registry_schema,
)
from impodo.adapters.duckdb.schema.migration_workspace_store import (
    MIGRATION_WORKSPACE_BASELINE_VERSION,
    MIGRATION_WORKSPACE_GENERATION,
    MIGRATION_WORKSPACE_UPGRADES,
    MIGRATION_WORKSPACE_VERSION,
    ensure_migration_workspace_store,
    initialize_migration_workspace_store,
)
from impodo.adapters.duckdb.schema.workspace_engine import (
    WORKSPACE_ENGINE_UPGRADES,
    WorkspaceEngineSchemaMixin,
)
from impodo.domain.data_version.models import DataVersion
from impodo.domain.project.foundation import MigrationStorageCompatibilityError
from impodo.domain.workspace.models import MigrationWorkspace
from impodo.domain.workspace.workbench import WorkspaceStateCompatibilityError

PROJECT_ID = "10000000-0000-4000-8000-000000000001"
DATA_VERSION_ID = "20000000-0000-4000-8000-000000000001"
RUN_ID = "30000000-0000-4000-8000-000000000001"
WORKSPACE_ID = "40000000-0000-4000-8000-000000000001"
CREATED_AT = datetime(2026, 8, 24, 9, 0, tzinfo=UTC)


def _data_version() -> DataVersion:
    return DataVersion(
        data_version_id=DATA_VERSION_ID,
        project_id=PROJECT_ID,
        version_number=1,
        parent_data_version_id=None,
        purpose="AUTHORING",
        state="DRAFT",
        label="Representative export",
        export_as_of="",
        source_package_hash=None,
        optimistic_revision=1,
        created_at=CREATED_AT,
        updated_at=CREATED_AT,
    )


def _workspace() -> MigrationWorkspace:
    return MigrationWorkspace(
        workspace_id=WORKSPACE_ID,
        project_id=PROJECT_ID,
        data_version_id=DATA_VERSION_ID,
        migration_run_id=RUN_ID,
        recipe_application_id=None,
        display_name="Customer authoring",
        state="OPEN",
        optimistic_revision=1,
        created_at=CREATED_AT,
        updated_at=CREATED_AT,
    )


def _schema_fingerprint(connection: duckdb.DuckDBPyConnection) -> str:
    shape = []
    for row in connection.execute("SHOW TABLES").fetchall():
        table = str(row[0])
        columns = tuple(
            str(column[1])
            for column in connection.execute(f"PRAGMA table_info('{table}')").fetchall()
        )
        shape.append((table, columns))
    shape.sort()
    encoded = json.dumps(shape, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


class ForwardUpgradeCompatibilityTests(unittest.TestCase):
    def test_every_current_store_has_a_contiguous_upgrade_path(self) -> None:
        stores = (
            (
                MIGRATION_REGISTRY_BASELINE_VERSION,
                MIGRATION_REGISTRY_VERSION,
                MIGRATION_REGISTRY_UPGRADES,
            ),
            (
                DATA_VERSION_STORE_BASELINE_VERSION,
                DATA_VERSION_STORE_VERSION,
                DATA_VERSION_STORE_UPGRADES,
            ),
            (
                MIGRATION_WORKSPACE_BASELINE_VERSION,
                MIGRATION_WORKSPACE_VERSION,
                MIGRATION_WORKSPACE_UPGRADES,
            ),
            (
                SCHEMA_BASELINE_VERSION,
                SCHEMA_VERSION,
                WORKSPACE_ENGINE_UPGRADES,
            ),
        )
        for baseline, current, upgrades in stores:
            with self.subTest(current=current, upgrades=upgrades):
                self.assertEqual(
                    tuple(sorted(upgrades)),
                    tuple(range(baseline, current)),
                )

    def test_fresh_stores_start_current_with_empty_upgrade_ledgers(self) -> None:
        data_version = _data_version()
        workspace = _workspace()
        schema = WorkspaceEngineSchemaMixin()
        stores = (
            (
                lambda c: ensure_migration_registry_schema(c, Path("registry.duckdb")),
                lambda c: ensure_migration_registry_schema(c, Path("registry.duckdb")),
                MIGRATION_REGISTRY_GENERATION,
                MIGRATION_REGISTRY_VERSION,
                "72febb118e6f3a87eafa3ba690ac02f584bbf80ab4edf71c93805fd0b0c5458c",
            ),
            (
                lambda c: initialize_data_version_store(c, data_version),
                lambda c: ensure_data_version_store(
                    c, Path("data-version.duckdb"), data_version
                ),
                DATA_VERSION_STORE_GENERATION,
                DATA_VERSION_STORE_VERSION,
                "216b1638000078abb7e3522d58bdfbccc97f397e33b0205769d97a64f7f85635",
            ),
            (
                lambda c: initialize_migration_workspace_store(c, workspace),
                lambda c: ensure_migration_workspace_store(
                    c, Path("workspace.duckdb"), workspace
                ),
                MIGRATION_WORKSPACE_GENERATION,
                MIGRATION_WORKSPACE_VERSION,
                "20fcb20795a4a27fe668002bc3b9ad8b8547a0cfd4fc9c680b04ca1df0f092f1",
            ),
            (
                schema._initialize_workspace_database,
                schema._ensure_workspace_database_schema,
                SCHEMA_GENERATION,
                SCHEMA_VERSION,
                # Version 11 binds compact transfer navigation to evidence versions.
                "316a0ef7cca0c735c844e1f373d49ea45015f0724a4447ec6b55cd113b02157e",
            ),
        )
        for initialize, ensure, generation, version, fingerprint in stores:
            with (
                self.subTest(generation=generation),
                duckdb.connect(":memory:") as connection,
            ):
                initialize(connection)
                ensure(connection)
                ensure(connection)
                self.assertEqual(
                    connection.execute(
                        "SELECT generation, version FROM schema_version"
                    ).fetchone(),
                    (generation, version),
                )
                self.assertEqual(_schema_fingerprint(connection), fingerprint)
                self.assertEqual(
                    connection.execute("SELECT * FROM schema_migration").fetchall(), []
                )
                for bad_generation, bad_version in (
                    (generation, 0),
                    (generation, version + 1),
                    ("unsupported-generation", version),
                ):
                    with self.subTest(stored=(bad_generation, bad_version)):
                        connection.execute(
                            "UPDATE schema_version SET generation = ?, version = ?",
                            [bad_generation, bad_version],
                        )
                        with self.assertRaises(
                            (
                                MigrationStorageCompatibilityError,
                                WorkspaceStateCompatibilityError,
                            )
                        ):
                            ensure(connection)
                        self.assertEqual(
                            connection.execute(
                                "SELECT generation, version FROM schema_version"
                            ).fetchone(),
                            (bad_generation, bad_version),
                        )
                        self.assertEqual(_schema_fingerprint(connection), fingerprint)
                        self.assertEqual(
                            connection.execute(
                                "SELECT * FROM schema_migration"
                            ).fetchall(),
                            [],
                        )

    def test_version_eight_preserves_selected_validation_without_binding_old_receipts(self):
        schema = WorkspaceEngineSchemaMixin()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.duckdb"
            with duckdb.connect(path) as connection:
                schema._initialize_workspace_database(connection)
                connection.execute("DROP TABLE transfer_navigation")
                connection.execute("DROP TABLE mapping_validation_current")
                connection.execute("UPDATE schema_version SET version = 8")
                self.assertEqual(
                    _schema_fingerprint(connection),
                    "0a7e0b7a1d98f4de37314b81a8c9269244854c9e9e9699ad4fc3eebbacd2544d",
                )
                connection.execute("""
                    INSERT INTO mapping_validation VALUES
                        ('first', 1, 'v', 'old', '2026-11-01', 'older payload'),
                        ('first', 1, 'v', 'b', '2026-11-02', 'tied later hash'),
                        ('first', 1, 'v', 'a', '2026-11-02', 'selected by older build'),
                        ('first', 2, 'v', 'c', '2026-11-03', 'second revision'),
                        ('second', 1, 'v', 'd', '2026-11-04', 'other mapping')
                """)
                connection.execute("""
                    INSERT INTO mapping_mutation_receipt VALUES (
                        'prior', 'CHECK_MATCHES', 'request', 'COMMITTED', NULL, NULL, 1, 1,
                        'mapping hash', '', '', '2026-11-01', '2026-11-02', 'issuer', 'actor'
                    )
                """)
                history = connection.execute(
                    "SELECT * FROM mapping_validation ORDER BY mapping_id, version, validation_hash"
                ).fetchall()
            for _ in range(2):
                with duckdb.connect(path) as connection:
                    schema._ensure_workspace_database_schema(connection)
                    self.assertEqual(
                        connection.execute(
                            "SELECT * FROM mapping_validation_current ORDER BY mapping_id, version"
                        ).fetchall(),
                        [("first", 1, "a", None, None), ("first", 2, "c", None, None),
                         ("second", 1, "d", None, None)],
                    )
                    self.assertEqual(
                        connection.execute(
                            "SELECT * FROM mapping_validation ORDER BY mapping_id, version, validation_hash"
                        ).fetchall(),
                        history,
                    )
                    self.assertEqual(
                        connection.execute("SELECT state, content_identity FROM mapping_mutation_receipt").fetchall(),
                        [("COMMITTED", "mapping hash")],
                    )
                    self.assertEqual(
                        connection.execute("SELECT * FROM schema_migration").fetchall(),
                        [(8, 9, "current-mapping-validation-v9"), (9, 10, "transfer-navigation-v10"), (10, 11, "transfer-navigation-versions-v11")],
                    )

    def test_failed_upgrade_rolls_back_ddl_version_and_ledger(self) -> None:
        connection = duckdb.connect(":memory:")
        try:
            connection.execute(
                """
                CREATE TABLE schema_version (
                    singleton_id INTEGER PRIMARY KEY,
                    generation VARCHAR NOT NULL,
                    version INTEGER NOT NULL
                );
                INSERT INTO schema_version VALUES (1, 'test-generation', 1);
                CREATE TABLE payload (payload_id INTEGER PRIMARY KEY);
                INSERT INTO payload VALUES (7);
                """
            )

            def add_v2(
                current: duckdb.DuckDBPyConnection,
            ) -> None:
                create_schema_migration_ledger(current)
                current.execute("ALTER TABLE payload ADD COLUMN v2_value VARCHAR")

            def fail_while_adding_v3(
                current: duckdb.DuckDBPyConnection,
            ) -> None:
                current.execute("ALTER TABLE payload ADD COLUMN v3_value VARCHAR")
                raise RuntimeError("simulated interruption")

            with self.assertRaisesRegex(RuntimeError, "incompatible test store"):
                ensure_current_schema(
                    connection,
                    expected_generation="test-generation",
                    baseline_version=1,
                    target_version=3,
                    upgrades={
                        1: ForwardSchemaUpgrade(
                            migration_id="test-v1-to-v2",
                            apply=add_v2,
                        ),
                        2: ForwardSchemaUpgrade(
                            migration_id="test-v2-to-v3",
                            apply=fail_while_adding_v3,
                        ),
                    },
                    validate_current=lambda: None,
                    compatibility_error=lambda: RuntimeError("incompatible test store"),
                )

            self.assertEqual(
                connection.execute("SELECT version FROM schema_version").fetchone(),
                (1,),
            )
            self.assertEqual(
                connection.execute("SHOW TABLES").fetchall(),
                [("payload",), ("schema_version",)],
            )
            self.assertEqual(
                connection.execute("SELECT * FROM payload").fetchall(),
                [(7,)],
            )
        finally:
            connection.close()

    def test_multiple_upgrade_steps_apply_in_order_in_one_open(self) -> None:
        connection = duckdb.connect(":memory:")
        try:
            connection.execute(
                """
                CREATE TABLE schema_version (
                    singleton_id INTEGER PRIMARY KEY,
                    generation VARCHAR NOT NULL,
                    version INTEGER NOT NULL
                );
                INSERT INTO schema_version VALUES (1, 'test-generation', 1);
                """
            )

            ensure_current_schema(
                connection,
                expected_generation="test-generation",
                baseline_version=1,
                target_version=3,
                upgrades={
                    1: ForwardSchemaUpgrade(
                        migration_id="test-v1-to-v2",
                        apply=create_schema_migration_ledger,
                    ),
                    2: ForwardSchemaUpgrade(
                        migration_id="test-v2-to-v3",
                        apply=lambda current: current.execute(
                            "CREATE TABLE current_shape (singleton_id INTEGER)"
                        ),
                    ),
                },
                validate_current=lambda: connection.execute(
                    "SELECT singleton_id FROM current_shape"
                ).fetchall(),
                compatibility_error=lambda: RuntimeError("incompatible test store"),
            )

            self.assertEqual(
                connection.execute("SELECT version FROM schema_version").fetchone(),
                (3,),
            )
            self.assertEqual(
                connection.execute(
                    """
                    SELECT from_version, to_version, migration_id
                      FROM schema_migration
                     ORDER BY to_version
                    """
                ).fetchall(),
                [
                    (1, 2, "test-v1-to-v2"),
                    (2, 3, "test-v2-to-v3"),
                ],
            )
        finally:
            connection.close()

    def test_newer_workspace_version_is_rejected_without_mutation(self) -> None:
        schema = WorkspaceEngineSchemaMixin()
        connection = duckdb.connect(":memory:")
        try:
            schema._initialize_workspace_database(connection)
            connection.execute(
                "UPDATE schema_version SET version = ?",
                [SCHEMA_VERSION + 1],
            )

            with self.assertRaises(WorkspaceStateCompatibilityError):
                schema._ensure_workspace_database_schema(connection)

            self.assertEqual(
                connection.execute("SELECT version FROM schema_version").fetchone(),
                (SCHEMA_VERSION + 1,),
            )
            self.assertEqual(
                connection.execute("SELECT * FROM schema_migration").fetchall(),
                [],
            )
        finally:
            connection.close()

    def test_missing_upgrade_step_is_rejected_before_any_write(self) -> None:
        connection = duckdb.connect(":memory:")
        try:
            connection.execute(
                """
                CREATE TABLE schema_version (
                    singleton_id INTEGER PRIMARY KEY,
                    generation VARCHAR NOT NULL,
                    version INTEGER NOT NULL
                );
                INSERT INTO schema_version VALUES (1, 'test-generation', 1);
                """
            )

            with self.assertRaisesRegex(RuntimeError, "missing upgrade"):
                ensure_current_schema(
                    connection,
                    expected_generation="test-generation",
                    baseline_version=1,
                    target_version=2,
                    upgrades={},
                    validate_current=lambda: None,
                    compatibility_error=lambda: RuntimeError("missing upgrade"),
                )

            self.assertEqual(
                connection.execute("SELECT version FROM schema_version").fetchone(),
                (1,),
            )
            self.assertEqual(
                connection.execute("SHOW TABLES").fetchall(),
                [("schema_version",)],
            )
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
