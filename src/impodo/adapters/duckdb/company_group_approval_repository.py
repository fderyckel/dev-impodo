"""Publish immutable group-only preflight/consent receipts in the shared ledger."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import duckdb

from impodo.application.data_version.company_group_approval_contracts import (
    CompanyGroupApprovalReceipt,
    CompanyGroupPreflightReceipt,
    CompanyGroupPreflightRequest,
)
from impodo.application.data_version.company_group_approval_service import (
    CompanyGroupReviewStatus,
)
from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_group_preflight import (
    CompanyGroupDraftPreflight,
)
from impodo.domain.cutover.approvals import ApprovalEvidence
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
    require_hash,
    require_uuid,
    utc_now,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import Actor, Capability

from .company_group_compiled_repository import DuckDbCompanyGroupCompiledRepository
from .company_group_execution_guard import require_no_group_execution
from .project_evidence_fences import require_no_pending_project_deletion

_OWNER = "COMPANY_TRANSFER_GROUP"
_PREFLIGHT = MigrationOperationKind.COMPANY_GROUP_PREFLIGHT
_APPROVE = MigrationOperationKind.COMPANY_GROUP_APPROVE
_PREFLIGHT_COMMITTED = "GROUP_PREFLIGHT_COMMITTED"
_APPROVAL_COMMITTED = "GROUP_APPROVAL_COMMITTED"


class DuckDbCompanyGroupApprovalRepository:
    """A newer or interrupted preflight fences all prior consolidated consent."""

    def __init__(
        self,
        compiled: DuckDbCompanyGroupCompiledRepository,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.compiled = compiled
        self.groups = compiled.groups
        self.foundation = compiled.foundation
        self._clock = clock

    def current_review(
        self,
        draft: CompanyGroupDraftRevision,
        *,
        actor: Actor,
        include_approval: bool,
    ) -> CompanyGroupReviewStatus:
        """Read one current status, including a newer failed or pending check."""
        owner = draft.request.owner
        with self.groups._transaction() as connection:
            require_no_pending_project_deletion(connection, owner.project_id)
            self.groups._require_current_mapping_selection(connection, draft.request)
            compilation = self.compiled.current_in_transaction(
                connection, draft, actor=actor
            )
            if compilation is None:
                # The compiled receipt path already fenced the exact group
                # revision; only the missing-receipt case needs this query.
                self.require_current_draft_root(connection, draft)
                return CompanyGroupReviewStatus()
            latest = self._latest(connection, draft, compilation)
            if latest is None:
                return CompanyGroupReviewStatus(compilation=compilation)
            intent, request = latest
            if _request(intent, actor=actor) != request:
                raise MigrationConflictError("Company preflight request changed")
            if intent.state is not MigrationOperationState.COMMITTED:
                return CompanyGroupReviewStatus(
                    compilation=compilation, preflight_status=intent.state
                )
            return self._review_receipt(
                connection, draft, compilation, _receipt(intent, request),
                actor=actor, include_approval=include_approval,
            )

    def require_current_draft_root(
        self, connection: duckdb.DuckDBPyConnection, draft: CompanyGroupDraftRevision,
    ) -> None:
        """Fence an absent child-compile or execution receipt against the exact draft root."""
        owner = draft.request.owner
        root = self.groups._root(connection, owner.group_id)
        if root is None or tuple(root[:7]) != (
            owner.group_id,
            owner.project_id,
            owner.data_version_id,
            owner.source_workspace_id,
            owner.destination_workspace_id,
            draft.revision,
            draft.content_hash,
        ):
            raise MigrationConflictError("Company group review changed; reload")

    def _review_receipt(
        self,
        connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        preflight: CompanyGroupPreflightReceipt,
        *,
        actor: Actor,
        include_approval: bool,
    ) -> CompanyGroupReviewStatus:
        try:
            preflight.require_fresh(at=self._clock())
        except MigrationConflictError:
            fresh = False
        else:
            fresh = True
        can_approve = include_approval and _compilation_qualified(draft, compilation) and fresh
        approval = None
        if can_approve:
            intent = self.groups._intent(connection, preflight.approval_operation_id)
            if intent is not None:
                approval = _approval(intent, preflight, actor)
        return CompanyGroupReviewStatus(
            compilation=compilation,
            preflight=preflight,
            preflight_status=MigrationOperationState.COMMITTED,
            approval=approval,
            can_approve=can_approve,
        )

    def _current(
        self,
        connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision,
        actor: Actor,
    ) -> CompanyCompiledDraftReceipt:
        require_no_pending_project_deletion(connection, draft.request.owner.project_id)
        receipt = self.compiled.current_in_transaction(connection, draft, actor=actor)
        if receipt is None:
            raise MigrationNotFoundError("Company compiled DRAFT is unavailable")
        return receipt

    def _latest(
        self,
        connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
    ) -> tuple[MigrationOperationIntent, CompanyGroupPreflightRequest] | None:
        owner = draft.request.owner
        rows = self.foundation._rows(
            connection,
            """SELECT * FROM project_operation_intent WHERE owner_kind = ?
                 AND owner_id = ? AND project_id = ? AND kind = ? AND expected_revision = ?
                 ORDER BY CAST(json_extract(detail_json, '$.preflight_request.sequence') AS BIGINT)
                   DESC NULLS FIRST LIMIT 2""",
            [
                _OWNER,
                owner.group_id,
                owner.project_id,
                _PREFLIGHT.value,
                draft.revision,
            ],
        )
        if not rows:
            return None
        intent = self.foundation._intent_from_row(rows[0])
        request = _request(intent)
        request.require_draft(draft, compilation)
        if len(rows) == 2:
            previous = _request(self.foundation._intent_from_row(rows[1]))
            previous.require_draft(draft, compilation)
            if previous.sequence + 1 != request.sequence:
                raise MigrationConflictError("Company preflight sequence changed")
        elif request.sequence != 1:
            raise MigrationConflictError("Company preflight sequence changed")
        return intent, request

    def reserve(
        self,
        draft: CompanyGroupDraftRevision,
        *,
        operation_id: str,
        actor: Actor,
    ) -> tuple[CompanyGroupPreflightRequest, CompanyGroupPreflightReceipt | None]:
        """Allocate before Odoo I/O; interrupted attempts need a new explicit check."""
        require_uuid(operation_id, "preflight_operation_id")
        with self.groups._transaction() as connection:
            compilation = self._current(connection, draft, actor)
            latest = self._latest(connection, draft, compilation)
            existing = self.groups._intent(connection, operation_id)
            if existing is not None:
                request = _request(existing, actor=actor)
                request.require_draft(draft, compilation)
                if latest is None or latest[0].operation_id != operation_id:
                    raise MigrationOperationReplayError(
                        "A newer company preflight superseded this check"
                    )
                if existing.state is not MigrationOperationState.COMMITTED:
                    raise MigrationOperationReplayError(
                        "Company preflight was interrupted or is active; start a new check"
                    )
                return request, _receipt(existing, request)
            require_no_group_execution(connection, draft.request.owner.group_id)
            request = CompanyGroupPreflightRequest.from_draft(
                draft,
                compilation,
                operation_id=operation_id,
                sequence=1 if latest is None else latest[1].sequence + 1,
            )
            intent = self.foundation._reserve_intent(
                operation_id=operation_id,
                project_id=request.owner.project_id,
                owner_kind=_OWNER,
                owner_id=request.owner.group_id,
                kind=_PREFLIGHT,
                request_hash=request.content_hash,
                expected_revision=request.draft_revision,
                detail={"preflight_request": request.to_dict()},
                actor=actor,
                connection=connection,
            )
            if (
                _request(intent, actor=actor) != request
                or intent.state is not MigrationOperationState.PENDING
            ):
                raise MigrationOperationReplayError(
                    "Company preflight reservation changed"
                )
            # No native writes exist for these attempts. Explicitly supersede
            # older pending checks instead of releasing unrelated worker claims.
            connection.execute(
                """UPDATE project_operation_intent SET state = 'FAILED',
                     stage = 'GROUP_PREFLIGHT_SUPERSEDED', last_error = 'A newer company preflight was reserved',
                     updated_at = ? WHERE owner_kind = ? AND owner_id = ? AND project_id = ?
                     AND kind = ? AND state = 'PENDING' AND operation_id <> ?""",
                [
                    utc_now().isoformat(),
                    _OWNER,
                    request.owner.group_id,
                    request.owner.project_id,
                    _PREFLIGHT.value,
                    operation_id,
                ],
            )
            return request, None

    def commit(
        self,
        draft: CompanyGroupDraftRevision,
        request: CompanyGroupPreflightRequest,
        report: CompanyGroupDraftPreflight,
        *,
        actor: Actor,
    ) -> CompanyGroupPreflightReceipt:
        with self.groups._transaction() as connection:
            compilation = self._current(connection, draft, actor)
            request.require_draft(draft, compilation)
            latest = self._latest(connection, draft, compilation)
            if (
                latest is None
                or latest[1] != request
                or latest[0].state is not MigrationOperationState.PENDING
            ):
                raise MigrationConflictError(
                    "Company preflight was superseded; check again"
                )
            intent = latest[0]
            if (
                _request(intent, actor=actor) != request
                or report.checked_by != intent.actor
            ):
                raise MigrationConflictError("Company preflight actor changed")
            receipt = CompanyGroupPreflightReceipt(request, report, intent.created_at)
            if report.checked_at > self._clock():
                raise MigrationConflictError(
                    "Company preflight time changed; check again"
                )
            self.foundation._commit_intent(
                connection,
                request.operation_id,
                stage=_PREFLIGHT_COMMITTED,
                result={
                    "preflight_receipt": receipt.to_dict(),
                    "receipt_hash": receipt.content_hash,
                },
            )
            return receipt

    def fail(self, request: CompanyGroupPreflightRequest, *, actor: Actor) -> None:
        """Record an interrupted attempt without reviving a prior receipt."""
        with self.groups._transaction() as connection:
            intent = self.groups._intent(connection, request.operation_id)
            if intent is None:
                return
            if _request(intent, actor=actor) != request:
                raise MigrationOperationReplayError(
                    "Company preflight failure scope changed"
                )
            if intent.state is MigrationOperationState.PENDING:
                connection.execute(
                    """UPDATE project_operation_intent SET state = 'FAILED',
                         stage = 'GROUP_PREFLIGHT_FAILED', last_error = 'Company preflight did not complete',
                         updated_at = ? WHERE operation_id = ? AND state = 'PENDING'""",
                    [utc_now().isoformat(), request.operation_id],
                )

    def _current_preflight(
        self,
        connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt | None,
        *,
        preflight_operation_id: str,
        expected_preflight_hash: str,
        actor: Actor,
    ) -> tuple[CompanyGroupPreflightReceipt, CompanyCompiledDraftReceipt]:
        require_uuid(preflight_operation_id, "preflight_operation_id")
        require_hash(expected_preflight_hash, "expected_preflight_hash")
        current_compilation = self._current(connection, draft, actor)
        if compilation is not None and current_compilation != compilation:
            raise MigrationConflictError("Company compiled DRAFT changed; check again")
        latest = self._latest(connection, draft, current_compilation)
        if latest is None or latest[0].operation_id != preflight_operation_id:
            raise MigrationConflictError(
                "Company preflight is not current; check again"
            )
        intent, request = latest
        if _request(intent, actor=actor) != request:
            raise MigrationConflictError("Company preflight request changed")
        receipt = _receipt(intent, request)
        if receipt.content_hash != expected_preflight_hash:
            raise MigrationOperationReplayError(
                "Company preflight confirmation does not match"
            )
        return receipt, current_compilation

    def reopen_preflight(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        *,
        preflight_operation_id: str,
        expected_preflight_hash: str,
        actor: Actor,
    ) -> CompanyGroupPreflightReceipt:
        """Reopen a current exact check for display, even if blocked or expired."""
        with self.groups._transaction() as connection:
            receipt, _ = self._current_preflight(
                connection,
                draft,
                compilation,
                preflight_operation_id=preflight_operation_id,
                expected_preflight_hash=expected_preflight_hash,
                actor=actor,
            )
            return receipt

    def require_approval_in_transaction(
        self, connection: duckdb.DuckDBPyConnection,
        draft: CompanyGroupDraftRevision, compilation: CompanyCompiledDraftReceipt | None,
        expected: CompanyGroupApprovalReceipt, *, actor: Actor, fresh: bool = True,
    ) -> CompanyCompiledDraftReceipt:
        """Reauthenticate existing exact consent in the group execution CAS."""
        preflight, current_compilation = self._current_preflight(
            connection, draft, compilation,
            preflight_operation_id=expected.preflight.request.operation_id,
            expected_preflight_hash=expected.preflight.content_hash,
            actor=actor,
        )
        intent = self.groups._intent(connection, expected.operation_id)
        if intent is None or _approval(intent, preflight, actor) != expected:
            raise MigrationConflictError("Company group approval changed")
        if fresh:
            preflight.require_fresh(at=self._clock())
        return current_compilation

    def approval(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt | None,
        *,
        preflight_operation_id: str,
        expected_preflight_hash: str,
        actor: Actor,
        allow_create: bool,
    ) -> CompanyGroupApprovalReceipt:
        """Record explicit consent, or reopen it; ordinary execution stays unavailable."""
        if allow_create and compilation is None:
            raise MigrationConflictError("Protected company compilation is required for consent")
        with self.groups._transaction() as connection:
            preflight, current_compilation = self._current_preflight(
                connection,
                draft,
                compilation,
                preflight_operation_id=preflight_operation_id,
                expected_preflight_hash=expected_preflight_hash,
                actor=actor,
            )
            now = self._clock()
            preflight.require_fresh(at=now)
            if not _compilation_qualified(draft, current_compilation):
                raise MigrationConflictError(
                    "Company group contains unresolved or unqualified operations"
                )
            operation_id = preflight.approval_operation_id
            intent = self.groups._intent(connection, operation_id)
            if intent is not None:
                return _approval(intent, preflight, actor)
            if not allow_create:
                raise MigrationNotFoundError("Company group approval is unavailable")
            approval = CompanyGroupApprovalReceipt(
                operation_id,
                preflight,
                ApprovalEvidence.from_actor(
                    actor,
                    capability=Capability.EXPORT_PLAN_APPROVE,
                    approved_at=now,
                ),
            )
            request_detail = _approval_detail(preflight)
            intent = self.foundation._reserve_intent(
                operation_id=operation_id,
                project_id=preflight.request.owner.project_id,
                owner_kind=_OWNER,
                owner_id=preflight.request.owner.group_id,
                kind=_APPROVE,
                request_hash=content_hash(request_detail),
                expected_revision=draft.revision,
                detail=request_detail,
                actor=actor,
                connection=connection,
            )
            if (
                intent.state is not MigrationOperationState.PENDING
                or intent.stage != "INTENT_RESERVED"
            ):
                raise MigrationOperationReplayError(
                    "Company approval reservation changed"
                )
            self.foundation._commit_intent(
                connection,
                operation_id,
                stage=_APPROVAL_COMMITTED,
                result={
                    "approval_receipt": approval.to_dict(),
                    "receipt_hash": approval.content_hash,
                },
            )
            return approval


def _compilation_qualified(
    draft: CompanyGroupDraftRevision, compilation: CompanyCompiledDraftReceipt
) -> bool:
    return (
        not any(child.unresolved_rows for child in compilation.request.children)
        and not draft.request.totals.logical_creates
        and not draft.request.totals.blocked
    )


def _actor_key(actor: Actor) -> tuple[str, str]:
    return actor.identity.issuer, actor.identity.subject_id


def _valid_preflight_state(intent: MigrationOperationIntent) -> bool:
    if intent.state is MigrationOperationState.PENDING:
        return (
            intent.stage == "INTENT_RESERVED"
            and not intent.result
            and not intent.last_error
        )
    if intent.state is MigrationOperationState.COMMITTED:
        return (
            intent.stage == _PREFLIGHT_COMMITTED
            and set(intent.result) == {"preflight_receipt", "receipt_hash"}
            and not intent.last_error
        )
    return not intent.result and (intent.stage, intent.last_error) in {
        ("GROUP_PREFLIGHT_FAILED", "Company preflight did not complete"),
        ("GROUP_PREFLIGHT_SUPERSEDED", "A newer company preflight was reserved"),
    }


def _request(
    intent: MigrationOperationIntent, *, actor: Actor | None = None
) -> CompanyGroupPreflightRequest:
    try:
        request = CompanyGroupPreflightRequest.from_dict(
            intent.detail["preflight_request"]
        )
        if (
            intent.operation_id != request.operation_id
            or intent.owner_kind != _OWNER
            or intent.owner_id != request.owner.group_id
            or intent.project_id != request.owner.project_id
            or intent.kind is not _PREFLIGHT
            or intent.request_hash != request.content_hash
            or intent.expected_revision != request.draft_revision
            or canonical_json(intent.detail)
            != canonical_json({"preflight_request": request.to_dict()})
            or (
                actor is not None
                and (intent.actor.issuer, intent.actor.subject_id) != _actor_key(actor)
            )
            or not _valid_preflight_state(intent)
        ):
            raise ValueError("scope")
        return request
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationOperationReplayError(
            "Stored company preflight request changed"
        ) from error


def _receipt(
    intent: MigrationOperationIntent, request: CompanyGroupPreflightRequest
) -> CompanyGroupPreflightReceipt:
    try:
        if (
            intent.state is not MigrationOperationState.COMMITTED
            or intent.stage != _PREFLIGHT_COMMITTED
        ):
            raise MigrationConflictError(
                "Company preflight did not finish; check again"
            )
        receipt = CompanyGroupPreflightReceipt.from_dict(
            intent.result["preflight_receipt"]
        )
        if (
            receipt.request != request
            or receipt.started_at != intent.created_at
            or receipt.report.checked_by != intent.actor
            or intent.last_error
            or set(intent.result) != {"preflight_receipt", "receipt_hash"}
            or intent.result["receipt_hash"] != receipt.content_hash
        ):
            raise ValueError("ownership")
        return receipt
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationOperationReplayError(
            "Stored company preflight receipt changed"
        ) from error


def _approval_detail(preflight: CompanyGroupPreflightReceipt) -> dict[str, object]:
    return {
        "preflight_operation_id": preflight.request.operation_id,
        "preflight_hash": preflight.content_hash,
    }


def _approval(
    intent: MigrationOperationIntent,
    preflight: CompanyGroupPreflightReceipt,
    actor: Actor,
) -> CompanyGroupApprovalReceipt:
    try:
        receipt = CompanyGroupApprovalReceipt.from_dict(
            intent.result["approval_receipt"]
        )
        request = preflight.request
        if (
            receipt.preflight != preflight
            or receipt.operation_id != intent.operation_id
            or intent.owner_kind != _OWNER
            or intent.owner_id != request.owner.group_id
            or intent.project_id != request.owner.project_id
            or intent.kind is not _APPROVE
            or intent.expected_revision != request.draft_revision
            or intent.request_hash != content_hash(_approval_detail(preflight))
            or canonical_json(intent.detail)
            != canonical_json(_approval_detail(preflight))
            or intent.actor != receipt.evidence.approved_by
            or (intent.actor.issuer, intent.actor.subject_id) != _actor_key(actor)
            or intent.state is not MigrationOperationState.COMMITTED
            or intent.stage != _APPROVAL_COMMITTED
            or intent.last_error
            or set(intent.result) != {"approval_receipt", "receipt_hash"}
            or intent.result["receipt_hash"] != receipt.content_hash
        ):
            raise ValueError("ownership")
        return receipt
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationOperationReplayError(
            "Stored company approval receipt changed"
        ) from error
