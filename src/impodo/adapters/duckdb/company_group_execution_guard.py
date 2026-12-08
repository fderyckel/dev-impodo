"""Keep a dispatched group review immutable while its child journals are owned."""

from impodo.domain.project.foundation import MigrationConflictError


def require_no_group_execution(connection, group_id: str) -> None:
    """No newer review or check can invalidate the original journal authority."""
    if (
        connection.execute(
            """SELECT 1 FROM project_operation_intent
            WHERE owner_kind = 'COMPANY_TRANSFER_GROUP' AND owner_id = ?
              AND kind = 'COMPANY_GROUP_EXECUTION' LIMIT 1""",
            [group_id],
        ).fetchone()
        is not None
    ):
        raise MigrationConflictError(
            "This company group has an execution journal reservation; verify its original outcome"
        )
