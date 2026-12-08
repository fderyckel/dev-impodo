"""Publish bounded child DRAFT artifacts using the existing operation ledger."""

from __future__ import annotations

from dataclasses import asdict
from uuid import UUID, uuid5

import duckdb

from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
    CompanyCompiledDraftRequest,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import Actor

from .company_group_child_repository import DuckDbCompanyGroupChildRepository

_KIND = "COMPANY_TRANSFER_GROUP"
_STAGE = "GROUP_CHILD_DRAFT_PLANS_COMMITTED"


class DuckDbCompanyGroupCompiledRepository:
    """Only one durable compilation for the current group revision; no approval."""

    def __init__(self, children: DuckDbCompanyGroupChildRepository) -> None:
        self.children = children
        self.groups = children.groups
        self.foundation = children.foundation

    def get(
        self,
        draft: CompanyGroupDraftRevision,
        *,
        actor: Actor,
    ) -> CompanyCompiledDraftReceipt | None:
        with self.groups._transaction() as connection:
            return self.current_in_transaction(connection, draft, actor=actor)

    def current_in_transaction(
        self,
        connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision,
        *,
        actor: Actor,
    ) -> CompanyCompiledDraftReceipt | None:
        """Reuse the exact DRAFT, child and target fence inside a group CAS."""
        operation_id = str(
            uuid5(
                UUID(draft.request.owner.group_id), f"compiled-draft:{draft.revision}"
            )
        )
        intent = self.groups._intent(connection, operation_id)
        if intent is None:
            return None
        receipt = self._decode(intent, actor)
        self._fence(connection, draft, receipt.request, actor)
        return receipt

    def commit(
        self,
        draft: CompanyGroupDraftRevision,
        receipt: CompanyCompiledDraftReceipt,
        *,
        actor: Actor,
    ) -> CompanyCompiledDraftReceipt:
        request = receipt.request
        child = request.child_receipt.request
        with self.groups._transaction() as connection:
            self._fence(connection, draft, request, actor)
            checked = self.groups._intent(connection, request.operation_id)
            if checked is not None:
                existing = self._decode(checked, actor)
                if existing.request != request:
                    raise MigrationOperationReplayError(
                        "Company compiled DRAFT meaning changed; review a new revision"
                    )
                return existing
            intent = self.foundation._reserve_intent(
                operation_id=request.operation_id,
                project_id=child.project_id,
                owner_kind=_KIND,
                owner_id=child.group_id,
                kind=MigrationOperationKind.COMPANY_GROUP_CHILD_COMPILE,
                request_hash=request.content_hash,
                expected_revision=child.draft_revision,
                detail={"compiled_request": request.to_dict()},
                actor=actor,
                connection=connection,
            )
            if (
                intent.state is not MigrationOperationState.PENDING
                or intent.stage != "INTENT_RESERVED"
            ):
                raise MigrationOperationReplayError(
                    "Company compiled DRAFT operation changed"
                )
            self.foundation._commit_intent(
                connection,
                request.operation_id,
                stage=_STAGE,
                result={
                    "compiled_receipt": receipt.to_dict(),
                    "receipt_hash": receipt.content_hash,
                },
            )
            return receipt

    def _fence(
        self,
        connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision,
        request: CompanyCompiledDraftRequest,
        actor: Actor,
    ) -> None:
        request.require_draft(draft)
        child = request.child_receipt.request
        self.children._fence(connection, draft, child)
        existing = self.children._existing(connection, child)
        if existing is None:
            raise MigrationNotFoundError("Company child DRAFT receipt is unavailable")
        reservation = self.children._reservation(
            connection,
            existing,
            self.groups._intent(connection, child.operation_id),
            actor,
        )
        if not reservation.committed or reservation.receipt != request.child_receipt:
            raise MigrationConflictError("Company child DRAFT ownership changed")
        setups = {
            row["migration_run_id"]: self.foundation._target_setup_from_row(row)
            for row in self.foundation._rows(
                connection,
                """SELECT t.* FROM migration_run_target_setup t
                     JOIN company_group_child_context c ON c.migration_run_id = t.migration_run_id
                    WHERE c.group_id = ? AND c.draft_revision = ?""",
                [child.group_id, child.draft_revision],
            )
        }
        if len(setups) != len(request.children) or any(
            root.migration_run_id not in setups
            or content_hash(asdict(setups[root.migration_run_id]))
            != plan.target_setup_hash
            for root, plan in zip(
                request.child_receipt.children, request.children, strict=True
            )
        ):
            raise MigrationConflictError("Company child target setup changed")

    @staticmethod
    def _decode(
        intent: MigrationOperationIntent, actor: Actor
    ) -> CompanyCompiledDraftReceipt:
        try:
            receipt = CompanyCompiledDraftReceipt.from_dict(
                intent.result["compiled_receipt"]
            )
            request = receipt.request
            child = request.child_receipt.request
            if (
                intent.operation_id != request.operation_id
                or intent.project_id != child.project_id
                or intent.owner_id != child.group_id
                or intent.owner_kind != _KIND
                or intent.kind is not MigrationOperationKind.COMPANY_GROUP_CHILD_COMPILE
                or intent.expected_revision != child.draft_revision
                or intent.request_hash != request.content_hash
                or intent.state is not MigrationOperationState.COMMITTED
                or intent.stage != _STAGE
                or intent.last_error
                or (intent.actor.issuer, intent.actor.subject_id)
                != (actor.identity.issuer, actor.identity.subject_id)
                or canonical_json(intent.detail)
                != canonical_json({"compiled_request": request.to_dict()})
                or set(intent.result) != {"compiled_receipt", "receipt_hash"}
                or intent.result["receipt_hash"] != receipt.content_hash
            ):
                raise ValueError("ownership")
            return receipt
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationOperationReplayError(
                "Stored company compiled DRAFT receipt changed"
            ) from error

    def staging_is_referenced(
        self, staged: CompanyCompiledDraftReceipt, *, actor: Actor
    ) -> bool:
        """Resolve uncertain commits before deleting uniquely caller-owned staging."""
        with self.groups._transaction() as connection:
            intent = self.groups._intent(connection, staged.request.operation_id)
            if intent is None:
                return False
            existing = self._decode(intent, actor)
            # Never delete any byte named by an authenticated durable receipt.
            return bool(
                {item.artifact_id for item in staged.artifacts}
                & {item.artifact_id for item in existing.artifacts}
            )
