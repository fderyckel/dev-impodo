"""Persist MigrationRun roots and target configuration records."""

from __future__ import annotations

import duckdb

from impodo.domain.project.foundation import (
    MigrationConflictError,
    require_revision,
    require_uuid,
)
from impodo.domain.run.setup import MigrationRunTargetSetup
from impodo.domain.shared.access import Actor

from ...domain.run.models import MigrationRun
from ...domain.serialization import canonical_json
from .company_group_child_guard import require_ordinary_group_child_run
from .foundation_repository_mixin import FoundationRepositoryMixin


class FoundationMigrationRunRecords(FoundationRepositoryMixin):
    """Own MigrationRun reads, revisions, and target-setup persistence."""

    def next_run_number(self, project_id: str) -> int:
        return self._next_number(project_id, "migration_run", "run_number")

    def get_migration_run(self, migration_run_id: str) -> MigrationRun:
        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            row = self._exact_row(
                connection,
                table="migration_run",
                id_column="migration_run_id",
                identity=migration_run_id,
                expected_kind="MIGRATION_RUN",
            )
        return self._run_from_row(row)

    def migration_run_project_id(self, migration_run_id: str) -> str:
        return self.get_migration_run(migration_run_id).project_id

    def migration_run_is_mutable(self, migration_run_id: str) -> bool:
        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            row = connection.execute(
                """SELECT state FROM migration_run r WHERE migration_run_id = ?
                    AND NOT EXISTS (SELECT 1 FROM company_group_child_context c
                                      WHERE c.migration_run_id = r.migration_run_id)
                    AND NOT EXISTS (SELECT 1 FROM project_operation_intent i
                                    WHERE i.kind = 'COMPANY_ARCHIVE_RESTORE_COORDINATOR'
                                      AND i.owner_kind = 'MIGRATION_RUN' AND i.owner_id = r.migration_run_id)""",
                [migration_run_id],
            ).fetchone()
            if row is None:
                require_ordinary_group_child_run(connection, migration_run_id)
                self._raise_missing_identity(connection, migration_run_id)
        return row[0] not in {"COMPLETED", "CLOSED"}

    def get_migration_run_target_setup(
        self,
        migration_run_id: str,
    ) -> MigrationRunTargetSetup | None:
        migration_run_id = require_uuid(migration_run_id, "migration_run_id")
        with self.database.connect(self.registry_path) as connection:
            self._exact_row(
                connection,
                table="migration_run",
                id_column="migration_run_id",
                identity=migration_run_id,
                expected_kind="MIGRATION_RUN",
            )
            row = connection.execute(
                "SELECT * FROM migration_run_target_setup "
                "WHERE migration_run_id = ?",
                [migration_run_id],
            ).fetchone()
            columns = (
                [item[0] for item in connection.description]
                if row is not None
                else []
            )
        if row is None:
            return None
        return self._target_setup_from_row(dict(zip(columns, row, strict=True)))

    def replace_migration_run_target_setup(
        self,
        setup: MigrationRunTargetSetup,
        *,
        expected_revision: int | None,
        actor: Actor,
    ) -> MigrationRunTargetSetup:
        with self._registry_transactions.transaction() as connection:
            run = connection.execute(
                """SELECT project_id FROM migration_run r WHERE migration_run_id = ?
                    AND NOT EXISTS (SELECT 1 FROM company_group_child_context c
                                      WHERE c.migration_run_id = r.migration_run_id)
                    AND NOT EXISTS (SELECT 1 FROM project_operation_intent i
                                    WHERE i.kind = 'COMPANY_ARCHIVE_RESTORE_COORDINATOR'
                                      AND i.owner_kind = 'MIGRATION_RUN' AND i.owner_id = r.migration_run_id)""",
                [setup.migration_run_id],
            ).fetchone()
            if run != (setup.project_id,):
                require_ordinary_group_child_run(connection, setup.migration_run_id)
                raise MigrationConflictError(
                    "MigrationRun target setup has inconsistent ownership"
                )
            if setup.company_workspace_id is not None:
                owner = connection.execute(
                    "SELECT migration_run_id, project_id FROM migration_workspace WHERE workspace_id = ?",
                    [setup.company_workspace_id],
                ).fetchone()
                if owner != (setup.migration_run_id, setup.project_id):
                    raise MigrationConflictError("The Odoo company evidence belongs to another run")
            current = connection.execute(
                "SELECT revision FROM migration_run_target_setup "
                "WHERE migration_run_id = ?",
                [setup.migration_run_id],
            ).fetchone()
            if current is None:
                if expected_revision is not None or setup.revision != 1:
                    raise MigrationConflictError(
                        "MigrationRun target setup changed; reload and retry"
                    )
                self._insert_target_setup(connection, setup)
            else:
                if expected_revision is None:
                    raise MigrationConflictError(
                        "MigrationRun target setup revision is required"
                    )
                expected = require_revision(
                    expected_revision,
                    "expected_target_setup_revision",
                )
                if current != (expected,) or setup.revision != expected + 1:
                    raise MigrationConflictError(
                        "MigrationRun target setup changed; reload and retry"
                    )
                updated = connection.execute(
                    """
                    UPDATE migration_run_target_setup
                       SET revision = ?, connection_mode = ?, base_url = ?,
                           database = ?, intended_applications_json = ?,
                           updated_at = ?, company_binding_hash = ?, company_workspace_id = ?
                     WHERE migration_run_id = ? AND revision = ?
                     RETURNING migration_run_id
                    """,
                    [
                        setup.revision,
                        setup.connection_mode.value,
                        setup.base_url,
                        setup.database,
                        canonical_json(list(setup.intended_applications)),
                        setup.updated_at.isoformat(),
                        setup.company_binding_hash,
                        setup.company_workspace_id,
                        setup.migration_run_id,
                        expected,
                    ],
                ).fetchone()
                if updated is None:
                    raise MigrationConflictError(
                        "MigrationRun target setup changed; reload and retry"
                    )
            self._insert_event(
                connection,
                project_id=setup.project_id,
                aggregate_kind="MIGRATION_RUN_TARGET_SETUP",
                aggregate_id=setup.migration_run_id,
                aggregate_revision=setup.revision,
                event_type="MIGRATION_RUN_TARGET_SETUP_REPLACED",
                detail={},
                actor=actor,
                occurred_at=setup.updated_at,
            )
        saved = self.get_migration_run_target_setup(setup.migration_run_id)
        if saved is None:
            raise MigrationConflictError("MigrationRun target setup was not saved")
        return saved

    @staticmethod
    def _insert_target_setup(
        connection: duckdb.DuckDBPyConnection,
        setup: MigrationRunTargetSetup,
    ) -> None:
        """Insert exact setup only after the owning repository's authority fence."""
        connection.execute(
            "INSERT INTO migration_run_target_setup "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                setup.migration_run_id,
                setup.project_id,
                setup.revision,
                setup.connection_mode.value,
                setup.base_url,
                setup.database,
                canonical_json(list(setup.intended_applications)),
                setup.updated_at.isoformat(),
                setup.company_binding_hash,
                setup.company_workspace_id,
            ],
        )

    def list_migration_runs(self, project_id: str) -> tuple[MigrationRun, ...]:
        project_id = require_uuid(project_id, "project_id")
        with self.database.connect(self.registry_path) as connection:
            self._require_project(connection, project_id)
            rows = self._rows(
                connection,
                "SELECT * FROM migration_run WHERE project_id = ? "
                "ORDER BY run_number",
                [project_id],
            )
        return tuple(self._run_from_row(row) for row in rows)

    def save_migration_run(
        self,
        run: MigrationRun,
        *,
        expected_revision: int,
        event_type: str,
        actor: Actor,
    ) -> MigrationRun:
        expected_revision = require_revision(expected_revision)
        if run.optimistic_revision != expected_revision:
            raise MigrationConflictError("MigrationRun revision is stale")
        new_revision = expected_revision + 1
        with self._registry_transactions.transaction() as connection:
            updated = connection.execute(
                """
                UPDATE migration_run
                   SET label = ?, state = ?, target_binding_id = ?,
                       cutover_selection_id = ?, optimistic_revision = ?,
                       updated_at = ?, closed_at = ?
                 WHERE migration_run_id = ? AND optimistic_revision = ?
                   AND NOT EXISTS (SELECT 1 FROM company_group_child_context c
                                      WHERE c.migration_run_id = migration_run.migration_run_id)
                   AND NOT EXISTS (SELECT 1 FROM project_operation_intent i
                                      WHERE i.kind = 'COMPANY_ARCHIVE_RESTORE_COORDINATOR'
                                        AND i.owner_kind = 'MIGRATION_RUN' AND i.owner_id = migration_run.migration_run_id)
                 RETURNING migration_run_id
                """,
                [
                    run.label,
                    run.state.value,
                    run.target_binding_id,
                    run.cutover_selection_id,
                    new_revision,
                    run.updated_at.isoformat(),
                    self._time(run.closed_at),
                    run.migration_run_id,
                    expected_revision,
                ],
            ).fetchone()
            if updated is None:
                require_ordinary_group_child_run(connection, run.migration_run_id)
                raise MigrationConflictError(
                    "MigrationRun changed; reload and retry"
                )
            self._insert_event(
                connection,
                project_id=run.project_id,
                aggregate_kind="MIGRATION_RUN",
                aggregate_id=run.migration_run_id,
                aggregate_revision=new_revision,
                event_type=event_type,
                detail={},
                actor=actor,
                occurred_at=run.updated_at,
            )
        return self.get_migration_run(run.migration_run_id)
