"""Keep group-owned DRAFT roots outside ordinary authoring and lifecycle commands."""

from __future__ import annotations

import duckdb

from impodo.domain.project.foundation import MigrationConflictError

_MESSAGE = (
    "This company group child must be managed through its reviewed transfer group"
)


def require_ordinary_group_child_run(
    connection: duckdb.DuckDBPyConnection, migration_run_id: str
) -> None:
    if (
        connection.execute(
            "SELECT 1 FROM company_group_child_context WHERE migration_run_id = ?",
            [migration_run_id],
        ).fetchone()
        is not None
    ):
        raise MigrationConflictError(_MESSAGE)
    if connection.execute(
        """SELECT 1 FROM project_operation_intent WHERE kind = 'COMPANY_ARCHIVE_RESTORE_COORDINATOR'
             AND owner_kind = 'MIGRATION_RUN' AND owner_id = ?""",
        [migration_run_id],
    ).fetchone() is not None:
        raise MigrationConflictError("This archive coordinator requires its multi-company restore workflow")


def require_ordinary_group_child_workspace(
    connection: duckdb.DuckDBPyConnection, workspace_id: str
) -> None:
    if (
        connection.execute(
            "SELECT 1 FROM company_group_child_context WHERE workspace_id = ?",
            [workspace_id],
        ).fetchone()
        is not None
    ):
        raise MigrationConflictError(_MESSAGE)
    if connection.execute(
        """SELECT 1 FROM migration_workspace w JOIN project_operation_intent i
               ON i.owner_id = w.migration_run_id
             WHERE w.workspace_id = ? AND i.kind = 'COMPANY_ARCHIVE_RESTORE_COORDINATOR'
               AND i.owner_kind = 'MIGRATION_RUN'""",
        [workspace_id],
    ).fetchone() is not None:
        raise MigrationConflictError("This archive coordinator requires its multi-company restore workflow")
