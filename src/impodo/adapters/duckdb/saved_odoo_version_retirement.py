"""Persist retirement receipts and fence all new uses of the retained payload."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime

import duckdb

from impodo.domain.odoo_saved_data import SavedOdooDataVersion
from impodo.domain.odoo_saved_data_retention import (
    SavedOdooRetirementBlocker,
    SavedOdooVersionRetiredError,
    SavedOdooVersionRetirement,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import ActorIdentity


def lock_saved_data_version_admission(
    connection: duckdb.DuckDBPyConnection, data_version_id: str
) -> None:
    """Serialize saved references with retirement of the same DataVersion.

    The no-op update deliberately participates in DuckDB's write/write
    conflict detection without changing the DataVersion's immutable evidence
    or optimistic revision. The registry transaction owns the lock.
    """
    row = connection.execute(
        """UPDATE data_version SET optimistic_revision = optimistic_revision
           WHERE data_version_id = ?
             AND NOT EXISTS (
                 SELECT 1 FROM saved_odoo_version_retirement
                 WHERE data_version_id = data_version.data_version_id
             )
           RETURNING data_version_id""",
        [data_version_id],
    ).fetchone()
    if row is None:
        raise SavedOdooVersionRetiredError()


def read_retirement_references(
    connection: duckdb.DuckDBPyConnection, version: SavedOdooDataVersion
) -> tuple[tuple[int, ...], tuple[SavedOdooRetirementBlocker, ...]]:
    """Return counts and exact blockers together in the registry transaction."""
    row = connection.execute(
        """WITH scope(project_id, saved_data_id, data_version_id, workspace_id, operation_id) AS
               (VALUES (?, ?, ?, ?, ?))
           SELECT
               (SELECT COUNT(*) FROM saved_odoo_data_version v
                WHERE v.project_id = s.project_id AND v.saved_data_id = s.saved_data_id
                   AND NOT EXISTS(SELECT 1 FROM saved_odoo_version_retirement t
                                  WHERE t.saved_data_id = v.saved_data_id AND t.version_number = v.version_number)),
               (SELECT COUNT(*) FROM saved_odoo_data_version v
                WHERE v.project_id = s.project_id AND v.data_version_id = s.data_version_id),
               (SELECT COUNT(*) FROM saved_odoo_capture_operation o
                WHERE o.project_id = s.project_id AND o.data_version_id = s.data_version_id),
               (SELECT COUNT(*) FROM saved_odoo_restore_binding b
                WHERE b.project_id = s.project_id AND b.data_version_id = s.data_version_id),
               (SELECT COUNT(*) FROM data_version d WHERE d.project_id = s.project_id AND d.parent_data_version_id = s.data_version_id),
               (SELECT COUNT(*) FROM saved_odoo_restore_profile p
                JOIN migration_workspace w ON w.workspace_id = p.credential_workspace_id
                WHERE p.project_id = s.project_id AND w.project_id = s.project_id AND w.data_version_id = s.data_version_id),
               (SELECT COUNT(*) FROM migration_run r WHERE r.project_id = s.project_id AND r.data_version_id = s.data_version_id),
               (SELECT COUNT(*) FROM migration_workspace w WHERE w.project_id = s.project_id AND w.data_version_id = s.data_version_id),
               EXISTS(SELECT 1 FROM migration_workspace w
                      JOIN saved_odoo_data_definition d
                            ON json_extract_string(d.definition_json, '$.source_workspace_id') = w.workspace_id
                            AND d.project_id = w.project_id
                      WHERE w.project_id = s.project_id AND w.data_version_id = s.data_version_id),
               EXISTS(SELECT 1 FROM saved_odoo_capture_operation o
                      WHERE o.data_version_id = s.data_version_id AND o.operation_id <> s.operation_id),
               EXISTS(SELECT 1 FROM migration_run r
                      WHERE r.data_version_id = s.data_version_id
                      AND (r.state IN ('RUNNING', 'INCOMPLETE') OR NOT EXISTS
                          (SELECT 1 FROM migration_workspace w WHERE w.workspace_id = s.workspace_id
                           AND w.migration_run_id = r.migration_run_id))),
               EXISTS(SELECT 1 FROM migration_workspace w
                      WHERE w.data_version_id = s.data_version_id AND w.workspace_id <> s.workspace_id),
               EXISTS(SELECT 1 FROM migration_workspace w
                      WHERE w.data_version_id = s.data_version_id AND w.workspace_id = s.workspace_id
                        AND w.state <> 'CLOSED'),
               (SELECT COUNT(*) FROM saved_odoo_data_version v WHERE v.data_version_id = s.data_version_id) <> 1,
               EXISTS(SELECT 1 FROM saved_odoo_restore_binding b WHERE b.data_version_id = s.data_version_id),
               EXISTS(SELECT 1 FROM data_version d WHERE d.parent_data_version_id = s.data_version_id),
               EXISTS(SELECT 1 FROM saved_odoo_restore_profile p
                      JOIN migration_workspace w ON w.workspace_id = p.credential_workspace_id
                      WHERE w.data_version_id = s.data_version_id),
               EXISTS(SELECT 1 FROM project_operation_intent i
                      WHERE i.project_id = s.project_id AND i.state = 'PENDING'
                        AND (i.owner_id IN (s.workspace_id, s.data_version_id)
                             OR EXISTS(SELECT 1 FROM migration_run r
                                       WHERE r.migration_run_id = i.owner_id
                                         AND r.data_version_id = s.data_version_id))),
               (SELECT COUNT(*) FROM saved_odoo_version_use u
                      WHERE u.released_at IS NULL AND
                        (u.data_version_id = s.data_version_id OR
                         (u.saved_data_id = s.saved_data_id AND u.version_number = ?)))
           FROM scope s""",
        [
            version.project_id,
            version.saved_data_id,
            version.data_version_id,
            version.workspace_id,
            version.operation_id,
            version.version_number,
        ],
    ).fetchone()
    if row is None:
        raise MigrationConflictError("Saved version references could not be verified")
    counts = (*tuple(int(value) for value in row[:8]), int(row[18]))
    B = SavedOdooRetirementBlocker
    blockers = tuple(
        reason
        for blocked, reason in (
            (row[13], B.MULTIPLE_SAVED_REFERENCES),
            (row[8], B.CURRENT_SOURCE),
            (row[9], B.OTHER_CAPTURE),
            (row[14], B.RESTORE_REFERENCE),
            (row[15], B.CHILD_DATA_VERSION),
            (row[16], B.DESTINATION_PROFILE),
            (row[10], B.RUN_REFERENCE),
            (row[11], B.OTHER_WORKSPACE),
            (row[12], B.OPEN_CAPTURE),
            (row[17], B.PENDING_WORK),
            (row[18], B.PROTECTED_USE),
        )
        if blocked
    )
    return counts, blockers


def require_retirement_references_clear(
    connection: duckdb.DuckDBPyConnection, version: SavedOdooDataVersion
) -> None:
    """Reject any use that is not the isolated, closed capture lineage."""
    _, blockers = read_retirement_references(connection, version)
    if blockers:
        raise MigrationConflictError(
            "This saved version still has references that prevent retirement. "
            + " ".join(reason.explanation for reason in blockers)
        )


def insert_saved_version_retirement(
    connection: duckdb.DuckDBPyConnection, receipt: SavedOdooVersionRetirement
) -> None:
    """Insert exact durable evidence after all retirement checks have passed."""
    connection.execute(
        "INSERT INTO saved_odoo_version_retirement VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            receipt.project_id,
            receipt.saved_data_id,
            receipt.version_number,
            receipt.data_version_id,
            receipt.operation_id,
            canonical_json(asdict(receipt)),
            receipt.content_hash,
        ],
    )


def retirement_for_operation(
    connection: duckdb.DuckDBPyConnection, operation_id: str, *,
    expected_workspace_id: str | None = None,
) -> SavedOdooVersionRetirement | None:
    """Read and verify the immutable result of a retirement operation."""
    row = connection.execute(
        """SELECT t.project_id, t.saved_data_id, t.version_number, t.data_version_id,
                  t.operation_id, t.retirement_json, t.content_hash, v.content_hash, v.workspace_id
           FROM saved_odoo_version_retirement t
           JOIN saved_odoo_data_version v
             ON v.saved_data_id = t.saved_data_id AND v.version_number = t.version_number
             AND v.project_id = t.project_id AND v.data_version_id = t.data_version_id
           WHERE t.operation_id = ?""",
        [operation_id],
    ).fetchone()
    if row is None:
        return None
    if expected_workspace_id is not None and str(row[8]) != expected_workspace_id:
        raise MigrationConflictError("Retirement operation belongs to another capture workspace")
    try:
        payload = json.loads(str(row[5]))
        if not isinstance(payload, dict):
            raise TypeError("Retirement evidence is not an object")
        identity = ActorIdentity(**payload.pop("actor"))
        retired_at = datetime.fromisoformat(payload.pop("retired_at"))
        receipt = SavedOdooVersionRetirement(
            actor=identity, retired_at=retired_at, **payload
        )
        if (
            (
                receipt.project_id,
                receipt.saved_data_id,
                receipt.version_number,
                receipt.data_version_id,
                receipt.operation_id,
            )
            != tuple(row[:5])
            or receipt.content_hash != row[6]
            or receipt.version_hash != row[7]
        ):
            raise ValueError("Retirement identity or evidence changed")
        return receipt
    except (TypeError, ValueError, KeyError) as error:
        raise MigrationFoundationError(
            "Saved version retirement evidence is invalid"
        ) from error
