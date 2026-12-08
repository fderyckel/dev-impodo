"""Bulk proof of archive-owned group children without reopening a live source."""

from __future__ import annotations

import json

import duckdb

from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
)
from impodo.application.data_version.company_group_child_contracts import (
    CompanyGroupChildDraftReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftOwner,
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_mapping_selection_contracts import (
    company_mapping_group_id,
)
from impodo.domain.odoo_database_binding import database_scope_hash
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.run.models import MigrationRun
from impodo.domain.shared.models import target_identity_hash
from impodo.domain.workspace.models import MigrationWorkspace

from .company_group_child_root_proof import (
    child_context_values,
    child_root_models,
    require_child_provision_intent,
    require_child_request_draft,
    require_group_draft_intent,
)
from .foundation_repository_mixin import FoundationRepositoryMixin


def require_archive_child_roots(
    repository: FoundationRepositoryMixin,
    connection: duckdb.DuckDBPyConnection,
    coordinator: CompanyArchiveRestoreCoordinator,
    runs: dict[str, MigrationRun],
    workspaces: dict[str, MigrationWorkspace],
) -> None:
    """Verify all retained revision receipts and the complete local root set.

    A source scan or group CAS reads ownership independent of the provisioning
    actor. Original mutation replays still check that actor. No child root is
    accepted merely because it shares the archive's DataVersion.
    """
    source = coordinator.acceptance
    group_id = company_mapping_group_id(coordinator.workspace_id)
    owner = CompanyGroupDraftOwner(
        group_id, source.project_id, source.data_version_id,
        coordinator.workspace_id, coordinator.workspace_id,
    )
    if not runs and not workspaces and connection.execute(
        """SELECT EXISTS(SELECT 1 FROM company_group_child_provision WHERE group_id = ?)
                   OR EXISTS(SELECT 1 FROM company_group_child_context WHERE group_id = ?)""",
        [group_id, group_id],
    ).fetchone() == (False,):
        return
    provisions = repository._rows(connection, """
        SELECT p.*, d.revision_json AS draft_json, d.content_hash AS draft_hash,
               d.operation_id AS draft_operation_id
          FROM company_group_child_provision p
          LEFT JOIN company_transfer_group_revision d
            ON d.group_id = p.group_id AND d.revision = p.draft_revision
         WHERE p.group_id = ?
    """, [group_id])
    contexts = connection.execute(
        "SELECT * FROM company_group_child_context WHERE group_id = ?",
        [group_id],
    ).fetchall()
    if not provisions:
        if runs or workspaces or contexts:
            raise MigrationConflictError("Archive restore has unjournaled child roots")
        return

    group = connection.execute(
        """SELECT group_id, project_id, data_version_id, source_workspace_id, destination_workspace_id
             FROM company_transfer_group WHERE group_id = ? AND state = 'DRAFT'""",
        [group_id],
    ).fetchone()
    if group != (
        owner.group_id, owner.project_id, owner.data_version_id,
        owner.source_workspace_id, owner.destination_workspace_id,
    ):
        raise MigrationConflictError("Archive restore child group owner changed")

    # Fetch only the exact provision and draft intents used by this group,
    # once. SQL count does not grow with the company list or row count.
    intents = {
        intent.operation_id: intent
        for row in repository._rows(connection, """
            SELECT i.* FROM project_operation_intent i
             WHERE EXISTS (
                SELECT 1 FROM company_group_child_provision p
                 WHERE p.group_id = ? AND p.operation_id = i.operation_id
             ) OR EXISTS (
                SELECT 1 FROM company_group_child_provision p
                  JOIN company_transfer_group_revision d
                    ON d.group_id = p.group_id AND d.revision = p.draft_revision
                 WHERE p.group_id = ? AND d.operation_id = i.operation_id
             )
        """, [group_id, group_id])
        if (intent := repository._intent_from_row(row)) is not None
    }

    setups = {
        str(row["migration_run_id"]): repository._target_setup_from_row(row)
        for row in repository._rows(connection, """
            SELECT t.* FROM migration_run_target_setup t
              JOIN company_group_child_context c ON c.migration_run_id = t.migration_run_id
             WHERE c.group_id = ?
        """, [group_id])
    }
    expected_contexts = []
    expected_runs: dict[str, MigrationRun] = {}
    expected_workspaces: dict[str, MigrationWorkspace] = {}

    for row in provisions:
        try:
            draft = CompanyGroupDraftRevision.from_dict(json.loads(str(row["draft_json"])))
            receipt = CompanyGroupChildDraftReceipt.from_dict(json.loads(str(row["receipt_json"])))
        except (TypeError, ValueError) as error:
            raise MigrationConflictError("Archive restore child receipt changed") from error
        request = receipt.request
        if (
            draft.content_hash != row["draft_hash"]
            or draft.request.operation_id != row["draft_operation_id"]
            or draft.revision != row["draft_revision"]
            or draft.request.owner != owner
            or draft.request.acceptance != source
            or draft.request.source_archive_coordinator != coordinator
            or request.operation_id != row["operation_id"]
            or request.request_hash != row["request_hash"]
            or receipt.content_hash != row["receipt_hash"]
        ):
            raise MigrationConflictError("Archive restore child acceptance or receipt changed")
        require_child_request_draft(draft, request)
        draft_intent = intents.get(draft.request.operation_id)
        if draft_intent is None:
            raise MigrationConflictError("Archive restore child draft journal is missing")
        require_group_draft_intent(draft_intent, draft)
        state = str(row["state"])
        child_intent = require_child_provision_intent(
            receipt, state, intents.get(request.operation_id),
        )
        configured = 0
        authority = draft.request.authority
        for item in receipt.children:
            run, workspace = child_root_models(receipt, item, child_intent)
            if run.migration_run_id in expected_runs or workspace.workspace_id in expected_workspaces:
                raise MigrationConflictError("Archive restore child owner is duplicated")
            expected_runs[run.migration_run_id] = run
            expected_workspaces[workspace.workspace_id] = workspace
            expected_contexts.append(child_context_values(request, item))
            setup = setups.pop(run.migration_run_id, None)
            if setup is not None:
                configured += 1
                if (
                    state != "COMMITTED"
                    or setup.project_id != source.project_id
                    or setup.revision != 1
                    or setup.company_workspace_id != workspace.workspace_id
                    or setup.company_binding_hash is None
                    or database_scope_hash(setup.base_url, setup.database) != authority.destination_scope_hash
                    or target_identity_hash(
                        connection_mode=setup.connection_mode, base_url=setup.base_url, database=setup.database,
                    ) != authority.destination_target_hash
                ):
                    raise MigrationConflictError("Archive restore child target authority changed")
        if configured not in (0, len(receipt.children)):
            raise MigrationConflictError("Archive restore child target setup is incomplete")

    if (
        runs != expected_runs or workspaces != expected_workspaces
        or sorted(contexts) != sorted(expected_contexts) or setups
    ):
        raise MigrationConflictError("Archive restore child root inventory changed")
