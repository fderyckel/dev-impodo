"""Persist fixed-size, display-only transfer progress in the engine transaction."""

from __future__ import annotations

import json
from dataclasses import astuple, fields, replace

import duckdb

from impodo.application.workspace.navigation import TransferNavigationProgress
from impodo.domain.workspace.workbench import (
    SourceMode,
    WorkspaceState,
    WorkspaceStateCompatibilityError,
)

from .serialization import (
    decode_workspace_state,
    transfer_evidence_recovery_step,
    transfer_evidence_versions,
)

PROGRESS_COLUMNS = tuple(field.name for field in fields(TransferNavigationProgress))
_CONTRACT_COLUMNS = ("match_contract_version", "review_contract_version")
_V10_PROGRESS_COLUMNS = tuple(name for name in PROGRESS_COLUMNS if name not in _CONTRACT_COLUMNS)


def create_transfer_navigation(
    connection: duckdb.DuckDBPyConnection, *, contract_versions: bool = True,
) -> None:
    """Create one display row independently of the size of the matching evidence."""

    versions = ", match_contract_version INTEGER, review_contract_version INTEGER" if contract_versions else ""
    connection.execute(f"""
        CREATE TABLE transfer_navigation (
            singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
            workspace_id VARCHAR NOT NULL, selection_hash VARCHAR NOT NULL, schema_hash VARCHAR NOT NULL,
            match_present BOOLEAN NOT NULL, order_present BOOLEAN NOT NULL, review_present BOOLEAN NOT NULL,
            match_ready BOOLEAN NOT NULL, order_ready BOOLEAN NOT NULL, review_current BOOLEAN NOT NULL,
            review_approved BOOLEAN NOT NULL, preflight_current BOOLEAN NOT NULL, preflight_ready BOOLEAN NOT NULL,
            expires_at TIMESTAMPTZ{versions}
        )
    """)


def save_transfer_navigation(connection: duckdb.DuckDBPyConnection, workspace: WorkspaceState) -> None:
    """Replace the summary together with its authoritative transfer state."""

    if workspace.source_mode is not SourceMode.ODOO:
        return
    progress = TransferNavigationProgress.from_workspace(workspace)
    connection.execute(
        f"INSERT OR REPLACE INTO transfer_navigation VALUES (1, {', '.join('?' for _ in PROGRESS_COLUMNS)})",
        astuple(progress),
    )


def upgrade_transfer_navigation(connection: duckdb.DuckDBPyConnection) -> None:
    """Backfill existing Odoo workspaces once while upgrading their engine."""

    create_transfer_navigation(connection, contract_versions=False)
    row = connection.execute(
        "SELECT * FROM workspace_projection_cache WHERE source_mode = 'ODOO'"
    ).fetchone()
    if row is None:
        return
    data = dict(zip((item[0] for item in connection.description), row, strict=True))
    match = data.get("destination_match_plan_json")
    # No match can advance a later stage. Retain presence of any stale later evidence.
    workspace_id = str(json.loads(match).get("workspace_id", "")) if match else ""
    workspace = decode_workspace_state(data, [], workspace_id=workspace_id)
    progress = TransferNavigationProgress.from_workspace(workspace)
    connection.execute(
        f"INSERT INTO transfer_navigation VALUES (1, {', '.join('?' for _ in _V10_PROGRESS_COLUMNS)})",
        tuple(getattr(progress, name) for name in _V10_PROGRESS_COLUMNS),
    )


def upgrade_transfer_navigation_versions(connection: duckdb.DuckDBPyConnection) -> None:
    """Bind existing compact progress to the saved evidence version envelopes once."""

    connection.execute("ALTER TABLE transfer_navigation ADD COLUMN match_contract_version INTEGER")
    connection.execute("ALTER TABLE transfer_navigation ADD COLUMN review_contract_version INTEGER")
    row = connection.execute("""
        SELECT cache.destination_match_plan_json, cache.transfer_review_package_json
          FROM workspace_projection_cache AS cache
          JOIN transfer_navigation AS progress ON progress.singleton_id = cache.singleton_id
         WHERE cache.source_mode = 'ODOO'
    """).fetchone()
    if row is not None:
        connection.execute(
            "UPDATE transfer_navigation SET match_contract_version = ?, review_contract_version = ?",
            transfer_evidence_versions(*row),
        )


def recover_transfer_navigation(
    workspace: WorkspaceState, progress: TransferNavigationProgress,
) -> tuple[WorkspaceState, TransferNavigationProgress]:
    """Project retired evidence away using only the compact version bindings."""

    if (
        (progress.match_present and progress.match_contract_version is None)
        or (progress.review_present and progress.review_contract_version is None)
    ):
        raise WorkspaceStateCompatibilityError("Saved transfer navigation is missing its evidence version")
    step = transfer_evidence_recovery_step(
        progress.match_contract_version, progress.review_contract_version,
    )
    if step is None:
        return workspace, progress
    if step == "destination-matching":
        progress = replace(
            progress, selection_hash="", schema_hash="", match_present=False,
            order_present=False, match_ready=False, order_ready=False,
        )
    return replace(workspace, transfer_evidence_recovery_step=step), replace(
        progress, review_present=False, review_current=False, review_approved=False,
        preflight_current=False, preflight_ready=False, expires_at=None,
    )
