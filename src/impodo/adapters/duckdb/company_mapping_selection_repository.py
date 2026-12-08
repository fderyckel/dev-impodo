"""Commit exact group company selections in the existing operation ledger."""

from __future__ import annotations

import duckdb

from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftOwner,
)
from impodo.application.data_version.company_mapping_selection_contracts import (
    CompanyMappingSelectionReceipt,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
)
from impodo.domain.shared.access import Actor

from .company_transfer_group_repository import DuckDbCompanyTransferGroupRepository
from .schema.migration_registry import ensure_migration_registry_schema

_KIND = "COMPANY_TRANSFER_GROUP"
_STAGE = "GROUP_MAPPING_SELECTED"


class DuckDbCompanyMappingSelectionRepository:
    """Monotonic selection CAS, preserving all immutable committed receipts."""

    def __init__(self, groups: DuckDbCompanyTransferGroupRepository) -> None:
        self.groups = groups
        self.foundation = groups.foundation
        self.database = groups.database

    def current(self, owner: CompanyGroupDraftOwner) -> CompanyMappingSelectionReceipt | None:
        with self.database.connect(self.database.registry_path) as connection:
            ensure_migration_registry_schema(connection, self.database.registry_path)
            return self.groups.current_mapping_selection(connection, owner)

    def precheck(self, owner: CompanyGroupDraftOwner, *, expected_revision: int | None, operation_id: str, actor: Actor) -> CompanyMappingSelectionReceipt | None:
        with self.database.connect(self.database.registry_path) as connection:
            ensure_migration_registry_schema(connection, self.database.registry_path)
            return self._precheck(connection, owner, expected_revision, operation_id, actor)

    def _precheck(
        self, connection: duckdb.DuckDBPyConnection, owner: CompanyGroupDraftOwner,
        expected_revision: int | None, operation_id: str, actor: Actor,
    ) -> CompanyMappingSelectionReceipt | None:
        current = self.groups.current_mapping_selection(connection, owner)
        existing = self.groups._intent(connection, operation_id)
        if existing is not None:
            receipt = self.groups.decode_mapping_selection(existing)
            if (
                receipt.request.owner != owner or receipt.request.expected_revision != expected_revision
                or receipt.actor != actor.identity or receipt != current
            ):
                raise MigrationOperationReplayError("Company mapping selection operation changed or was replaced")
            return receipt
        if (current.revision if current else None) != expected_revision:
            raise MigrationConflictError("The company mapping selection changed; reload before reviewing again")
        if connection.execute("""
            SELECT group_id FROM company_transfer_group
             WHERE project_id = ? AND data_version_id = ? AND source_workspace_id = ?
             LIMIT 1
        """, [owner.project_id, owner.data_version_id, owner.source_workspace_id]).fetchone() is not None:
            raise MigrationConflictError("A reviewed group draft already uses these company matches; its mapping cannot be replaced here")
        return None

    def commit(self, receipt: CompanyMappingSelectionReceipt, *, actor: Actor) -> CompanyMappingSelectionReceipt:
        request = receipt.request
        owner = request.owner
        if receipt.actor != actor.identity:
            raise MigrationOperationReplayError("Company mapping selection actor changed")
        with self.groups._transaction() as connection:
            project_revision = self.groups._fence_owners(connection, request)
            existing = self._precheck(connection, owner, request.expected_revision, request.operation_id, actor)
            if existing is not None:
                if existing.request != request:
                    raise MigrationOperationReplayError("Company mapping selection meaning changed")
                return existing
            intent = self.foundation._reserve_intent(
                operation_id=request.operation_id, project_id=owner.project_id,
                owner_kind=_KIND, owner_id=owner.group_id,
                kind=MigrationOperationKind.COMPANY_GROUP_MAPPING_SAVE,
                request_hash=request.request_hash, expected_revision=request.expected_revision,
                detail={"mapping_request": request.to_dict()}, actor=actor, connection=connection,
            )
            if intent.state is not MigrationOperationState.PENDING or intent.stage != "INTENT_RESERVED":
                raise MigrationOperationReplayError("Company mapping selection operation changed")
            self.foundation._advance_project(connection, owner.project_id, project_revision, receipt.created_at)
            self.foundation._insert_event(
                connection, project_id=owner.project_id,
                aggregate_kind=_KIND, aggregate_id=owner.group_id,
                aggregate_revision=receipt.revision,
                event_type="COMPANY_GROUP_MAPPING_SELECTED",
                detail={"operation_id": request.operation_id, "selection_hash": receipt.content_hash},
                actor=actor, occurred_at=receipt.created_at,
            )
            self.foundation._commit_intent(
                connection, request.operation_id, stage=_STAGE,
                result={"mapping_selection": receipt.to_dict(), "receipt_hash": receipt.content_hash},
            )
        return receipt

    def artifact_is_referenced(self, receipt: CompanyMappingSelectionReceipt) -> bool:
        """Resolve a lost commit reply before deleting only unpublished staging."""
        with self.database.connect(self.database.registry_path) as connection:
            ensure_migration_registry_schema(connection, self.database.registry_path)
            intent = self.groups._intent(connection, receipt.request.operation_id)
            if intent is None:
                return False
            existing = self.groups.decode_mapping_selection(intent)
            if existing.request != receipt.request:
                raise MigrationOperationReplayError("Company mapping selection operation changed")
            return existing.artifact == receipt.artifact
