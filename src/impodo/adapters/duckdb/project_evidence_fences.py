"""Fence independent Project archive materialization against Project removal."""

from impodo.domain.project.foundation import MigrationConflictError


def fence_project_evidence_mutation(connection, project_id: str) -> None:
    """Conflict on the same Project row before either operation reserves itself."""
    row = connection.execute(
        """UPDATE migration_project SET optimistic_revision = optimistic_revision
           WHERE project_id = ? RETURNING project_id""",
        [project_id],
    ).fetchone()
    if row is None:
        raise MigrationConflictError("Project evidence owner changed; reload")


def require_no_pending_project_deletion(connection, project_id: str) -> None:
    """Never begin artifact work while deletion has reserved the Project."""
    if (
        connection.execute(
            """SELECT 1 FROM project_operation_intent WHERE project_id = ?
           AND kind = 'PROJECT_DELETE' AND state = 'PENDING' LIMIT 1""",
            [project_id],
        ).fetchone()
        is not None
    ):
        raise MigrationConflictError(
            "Project deletion is in progress or interrupted; finish its recovery first"
        )
