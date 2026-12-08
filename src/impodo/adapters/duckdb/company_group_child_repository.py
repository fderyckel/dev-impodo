"""Provision real group-owned child DRAFT roots without ordinary setup authority."""

from __future__ import annotations

import json
from dataclasses import replace

import duckdb

from impodo.application.data_version.company_group_child_contracts import (
    CompanyGroupChildDraft,
    CompanyGroupChildDraftReceipt,
    CompanyGroupChildDraftRequest,
    CompanyGroupChildReservation,
    CompanyGroupChildTargetContext,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.domain.odoo_database_binding import database_scope_hash
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.models import MigrationWorkspace

from .company_group_child_root_proof import (
    CHILD_COMMITTED_STAGE,
    CHILD_PENDING_STAGE,
    GROUP_OWNER_KIND,
    child_context_values,
    child_root_models,
    require_child_provision_intent,
    require_child_request_draft,
)
from .company_transfer_group_repository import DuckDbCompanyTransferGroupRepository
from .migration_foundation_repository import MigrationFoundationRepository

_KIND = GROUP_OWNER_KIND
_PENDING = CHILD_PENDING_STAGE
_COMMITTED = CHILD_COMMITTED_STAGE


class DuckDbCompanyGroupChildRepository:
    """Reserve roots atomically; link owner stores outside registry transactions."""

    def __init__(self, foundation: MigrationFoundationRepository) -> None:
        self.foundation = foundation
        self.groups = DuckDbCompanyTransferGroupRepository(foundation)
        self.database = foundation.database

    def reserve(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
        *,
        actor: Actor,
    ) -> CompanyGroupChildReservation:
        with self.groups._transaction() as connection:
            project_revision = self._fence(connection, draft, request)
            existing = self._existing(connection, request)
            if existing is not None:
                intent = self.groups._intent(connection, request.operation_id)
                return self._reservation(connection, existing, intent, actor)
            intent = self.foundation._reserve_intent(
                operation_id=request.operation_id,
                project_id=request.project_id,
                owner_kind=_KIND,
                owner_id=request.group_id,
                kind=MigrationOperationKind.COMPANY_GROUP_CHILD_PROVISION,
                request_hash=request.request_hash,
                expected_revision=request.draft_revision,
                detail={"child_request": request.to_dict()},
                actor=actor,
                connection=connection,
            )
            if (
                intent.state is not MigrationOperationState.PENDING
                or intent.stage != "INTENT_RESERVED"
            ):
                raise MigrationOperationReplayError(
                    "Company child draft operation is inconsistent"
                )
            receipt = self._insert_roots(connection, request, intent, actor)
            self.foundation._set_pending_stage(
                connection, intent.operation_id, _PENDING
            )
            self.foundation._advance_project(
                connection, request.project_id, project_revision, intent.created_at
            )
            return CompanyGroupChildReservation(
                receipt,
                tuple(
                    child_root_models(receipt, item, intent)[1] for item in receipt.children
                ),
                False,
            )

    def existing_request(
        self, draft: CompanyGroupDraftRevision, operation_id: str, *, actor: Actor
    ) -> CompanyGroupChildDraftRequest:
        """Recover exactly the originally reserved request, without creating roots."""
        owner = draft.request.owner
        with self.groups._transaction() as connection:
            row = connection.execute(
                """SELECT operation_id, receipt_json FROM company_group_child_provision
                    WHERE group_id = ? AND draft_revision = ?""",
                [owner.group_id, draft.revision],
            ).fetchone()
            if row is None or row[0] != operation_id:
                raise MigrationOperationReplayError(
                    "Company child provisioning operation not found"
                )
            request = CompanyGroupChildDraftReceipt.from_dict(
                json.loads(row[1])
            ).request
            if request.operation_id != operation_id:
                raise MigrationOperationReplayError(
                    "Company child provisioning operation changed"
                )
            existing = self._existing(connection, request)
            if existing is None:
                raise MigrationOperationReplayError(
                    "Company child provisioning receipt not found"
                )
            self._fence(connection, draft, request)
            self._reservation(
                connection,
                existing,
                self.groups._intent(connection, operation_id),
                actor,
            )
            return request

    def _fence(
        self,
        connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
    ) -> int:
        require_child_request_draft(draft, request)
        owner = draft.request.owner
        root = self.groups._root(connection, owner.group_id)
        if (
            root is None
            or tuple(root[:5])
            != (
                owner.group_id,
                owner.project_id,
                owner.data_version_id,
                owner.source_workspace_id,
                owner.destination_workspace_id,
            )
            or (root[5], root[6]) != (draft.revision, draft.content_hash)
            or self.groups._revision(connection, owner, draft.revision) != draft
        ):
            raise MigrationConflictError(
                "Company group changed; provision its current reviewed DRAFT"
            )
        intent = self.groups._intent(connection, draft.request.operation_id)
        if intent is None:
            raise MigrationConflictError("Company group draft receipt is unavailable")
        self.groups._require_committed_receipt(intent, draft)
        return self.groups._fence_owners(connection, draft.request)

    @staticmethod
    def _existing(
        connection: duckdb.DuckDBPyConnection,
        request: CompanyGroupChildDraftRequest,
    ) -> tuple[CompanyGroupChildDraftReceipt, str] | None:
        row = connection.execute(
            """SELECT operation_id, request_hash, receipt_json, receipt_hash, state
                 FROM company_group_child_provision
                WHERE group_id = ? AND draft_revision = ?""",
            [request.group_id, request.draft_revision],
        ).fetchone()
        if row is None:
            return None
        if (row[0], row[1]) != (request.operation_id, request.request_hash):
            raise MigrationOperationReplayError(
                "Resume the existing company child provisioning operation"
            )
        receipt = CompanyGroupChildDraftReceipt.from_dict(json.loads(row[2]))
        if receipt.request != request or receipt.content_hash != row[3]:
            raise MigrationConflictError("Stored company child draft receipt changed")
        return receipt, str(row[4])

    def _reservation(
        self,
        connection: duckdb.DuckDBPyConnection,
        existing: tuple[CompanyGroupChildDraftReceipt, str],
        intent: MigrationOperationIntent | None,
        actor: Actor,
    ) -> CompanyGroupChildReservation:
        receipt, state = existing
        committed = state == "COMMITTED"
        intent = require_child_provision_intent(receipt, state, intent, actor=actor)
        workspaces = self._verify_roots(connection, receipt, intent)
        return CompanyGroupChildReservation(receipt, workspaces, committed)

    def _insert_roots(
        self,
        connection: duckdb.DuckDBPyConnection,
        request: CompanyGroupChildDraftRequest,
        intent: MigrationOperationIntent,
        actor: Actor,
    ) -> CompanyGroupChildDraftReceipt:
        row = connection.execute(
            "SELECT coalesce(max(run_number), 0) FROM migration_run WHERE project_id = ?",
            [request.project_id],
        ).fetchone()
        if row is None:
            raise MigrationConflictError("Company child run numbering is unavailable")
        receipt = CompanyGroupChildDraftReceipt(
            request,
            tuple(
                CompanyGroupChildDraft(
                    context,
                    request.owner_id(context, workspace=False),
                    request.owner_id(context, workspace=True),
                    int(row[0]) + index,
                )
                for index, context in enumerate(request.contexts, 1)
            ),
        )
        connection.execute(
            "INSERT INTO company_group_child_provision VALUES (?, ?, ?, ?, ?, ?, 'PENDING')",
            [
                request.group_id,
                request.draft_revision,
                request.operation_id,
                request.request_hash,
                canonical_json(receipt.to_dict()),
                receipt.content_hash,
            ],
        )
        for item in receipt.children:
            run, workspace = child_root_models(receipt, item, intent)
            for identity in (item.migration_run_id, item.workspace_id):
                self.foundation._assert_identity_available(connection, identity)
            connection.execute(
                "INSERT INTO migration_run_identity VALUES (?)", [run.migration_run_id]
            )
            connection.execute(
                "INSERT INTO migration_run VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                self.foundation._run_values(run),
            )
            connection.execute(
                "INSERT INTO migration_workspace_identity VALUES (?)",
                [workspace.workspace_id],
            )
            connection.execute(
                "INSERT INTO migration_workspace VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                self.foundation._workspace_values(workspace),
            )
            connection.execute(
                "INSERT INTO company_group_child_context VALUES (?, ?, ?, ?, ?, ?, ?)",
                child_context_values(request, item),
            )
            for kind, identity in (
                ("MIGRATION_RUN", run.migration_run_id),
                ("MIGRATION_WORKSPACE", workspace.workspace_id),
            ):
                self.foundation._insert_event(
                    connection,
                    project_id=request.project_id,
                    aggregate_kind=kind,
                    aggregate_id=identity,
                    aggregate_revision=1,
                    event_type="COMPANY_GROUP_CHILD_RESERVED",
                    detail={
                        "group_id": request.group_id,
                        "draft_revision": request.draft_revision,
                        "operation_id": request.operation_id,
                    },
                    actor=actor,
                    occurred_at=intent.created_at,
                )
        return receipt

    def _verify_roots(
        self,
        connection: duckdb.DuckDBPyConnection,
        receipt: CompanyGroupChildDraftReceipt,
        intent: MigrationOperationIntent,
    ) -> tuple[MigrationWorkspace, ...]:
        request = receipt.request
        contexts = connection.execute(
            "SELECT * FROM company_group_child_context WHERE group_id = ? AND draft_revision = ? ORDER BY source_context_hash",
            [request.group_id, request.draft_revision],
        ).fetchall()
        expected = sorted(
            tuple(child_context_values(request, item)) for item in receipt.children
        )
        if sorted(contexts) != expected:
            raise MigrationConflictError("Company child context ownership changed")
        # Read both owner sets in bulk. Per-model/source row counts must not
        # enlarge registry SQL work, and a large company list needs only two
        # owner reads at each reservation/finalization fence.
        parameters = [request.group_id, request.draft_revision]
        runs = {
            row["migration_run_id"]: self.foundation._run_from_row(row)
            for row in self.foundation._rows(
                connection,
                """SELECT r.* FROM migration_run r JOIN company_group_child_context c
                     ON c.migration_run_id = r.migration_run_id
                    WHERE c.group_id = ? AND c.draft_revision = ?""",
                parameters,
            )
        }
        stored_workspaces = {
            row["workspace_id"]: self.foundation._workspace_from_row(row)
            for row in self.foundation._rows(
                connection,
                """SELECT w.* FROM migration_workspace w JOIN company_group_child_context c
                     ON c.workspace_id = w.workspace_id
                    WHERE c.group_id = ? AND c.draft_revision = ?""",
                parameters,
            )
        }
        workspaces = []
        for item in receipt.children:
            run, workspace = child_root_models(receipt, item, intent)
            if (
                runs.get(run.migration_run_id) != run
                or stored_workspaces.get(workspace.workspace_id) != workspace
            ):
                raise MigrationConflictError("Company child DRAFT roots changed")
            workspaces.append(workspace)
        return tuple(workspaces)

    def link_store(self, workspace: MigrationWorkspace, *, committed: bool) -> None:
        """Verify or initialize an exact foundation store; no retained registry owner."""
        if committed:
            self.database.ensure_workspace_store(workspace)
        else:
            self.database.create_workspace_store(workspace)

    def commit(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
        *,
        actor: Actor,
    ) -> CompanyGroupChildDraftReceipt:
        with self.groups._transaction() as connection:
            return self._commit(connection, draft, request, actor)

    def _commit(
        self,
        connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupChildDraftRequest,
        actor: Actor,
    ) -> CompanyGroupChildDraftReceipt:
        self._fence(connection, draft, request)
        existing = self._existing(connection, request)
        if existing is None:
            raise MigrationConflictError("Reserve company child roots first")
        admission = self._reservation(
            connection,
            existing,
            self.groups._intent(connection, request.operation_id),
            actor,
        )
        receipt = admission.receipt
        if any(
            not self.database.workspace_store_path(
                workspace.project_id, workspace.workspace_id
            ).is_file()
            for workspace in admission.workspaces
        ):
            raise MigrationConflictError(
                "Link every company child foundation store before committing"
            )
        if not admission.committed:
            connection.execute(
                "UPDATE company_group_child_provision SET state = 'COMMITTED' WHERE group_id = ? AND draft_revision = ? AND state = 'PENDING'",
                [request.group_id, request.draft_revision],
            )
            self.foundation._commit_intent(
                connection,
                request.operation_id,
                stage=_COMMITTED,
                result={"receipt_hash": receipt.content_hash},
            )
        return receipt

    def bind_target_setups(
        self,
        draft: CompanyGroupDraftRevision,
        receipt: CompanyGroupChildDraftReceipt,
        targets: tuple[CompanyGroupChildTargetContext, ...],
        *,
        actor: Actor,
    ) -> tuple[CompanyGroupChildTargetContext, ...]:
        """Persist revision-one group target choices atomically; never an approval."""
        request = receipt.request
        authority = draft.request.authority
        if tuple(target.child for target in targets) != receipt.children or any(
            target.setup.project_id != request.project_id
            or target.company.target_hash != authority.destination_target_hash
            or database_scope_hash(target.setup.base_url, target.setup.database)
            != authority.destination_scope_hash
            for target in targets
        ):
            raise MigrationConflictError("Company child target setup authority changed")
        with self.groups._transaction() as connection:
            # Keep the actual receipt finalization and target setup writes in
            # one transaction; no duplicated authority reads or partial setup.
            if self._commit(connection, draft, request, actor) != receipt:
                raise MigrationConflictError(
                    "Company child provisioning receipt changed"
                )
            stored = {
                row["migration_run_id"]: self.foundation._target_setup_from_row(row)
                for row in self.foundation._rows(
                    connection,
                    """SELECT t.* FROM migration_run_target_setup t
                         JOIN company_group_child_context c ON c.migration_run_id = t.migration_run_id
                        WHERE c.group_id = ? AND c.draft_revision = ?""",
                    [request.group_id, request.draft_revision],
                )
            }
            if stored:
                if len(stored) != len(targets):
                    raise MigrationConflictError(
                        "Company child target setup is incomplete"
                    )
                result = []
                for target in targets:
                    setup = stored.get(target.child.migration_run_id)
                    if (
                        setup is None
                        or replace(target.setup, updated_at=setup.updated_at) != setup
                    ):
                        raise MigrationConflictError(
                            "Company child target setup changed"
                        )
                    result.append(replace(target, setup=setup))
                return tuple(result)
            for target in targets:
                setup = target.setup
                self.foundation._insert_target_setup(connection, setup)
                self.foundation._insert_event(
                    connection,
                    project_id=setup.project_id,
                    aggregate_kind="MIGRATION_RUN_TARGET_SETUP",
                    aggregate_id=setup.migration_run_id,
                    aggregate_revision=setup.revision,
                    event_type="COMPANY_GROUP_CHILD_TARGET_SETUP_BOUND",
                    detail={
                        "group_id": request.group_id,
                        "draft_revision": request.draft_revision,
                        "draft_hash": request.draft_hash,
                    },
                    actor=actor,
                    occurred_at=setup.updated_at,
                )
            return targets
