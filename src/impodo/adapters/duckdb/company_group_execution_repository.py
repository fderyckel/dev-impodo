"""Reserve one original group execution and its exact child journal identities."""

from __future__ import annotations

import json
from dataclasses import asdict
from uuid import UUID, uuid5

from impodo.application.data_version.company_group_compiled_contracts import (
    CompanyCompiledDraftReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_group_execution_contracts import (
    CompanyChildExecutionClaim,
    CompanyGroupExecutionRequest,
)
from impodo.application.data_version.company_group_execution_service import (
    CompanyGroupExecutionStatus,
)
from impodo.domain.execution.models import ExecutionRun, ExecutionRunStatus
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
    require_hash,
)
from impodo.domain.reconciliation import ReconciliationRun, ReconciliationRunStatus
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import Actor

from .company_group_approval_repository import DuckDbCompanyGroupApprovalRepository
from .project_evidence_fences import (
    fence_project_evidence_mutation,
    require_no_pending_project_deletion,
)


class DuckDbCompanyGroupExecutionRepository:
    """The existing registry ledger owns dispatch, not an ordinary approval or writer."""

    def __init__(self, approvals: DuckDbCompanyGroupApprovalRepository) -> None:
        self.approvals = approvals
        self.groups = approvals.groups
        self.foundation = approvals.foundation

    def current_status(
        self, draft: CompanyGroupDraftRevision, *, actor: Actor,
    ) -> CompanyGroupExecutionStatus:
        """Read exact journal coverage and original consent, not a fresh write grant."""
        owner = draft.request.owner
        operation_id = self._operation_id(draft)
        with self.groups._transaction() as connection:
            require_no_pending_project_deletion(connection, owner.project_id)
            self.groups._require_current_mapping_selection(connection, draft.request)
            intent = self.groups._intent(connection, operation_id)
            if intent is None:
                self.approvals.require_current_draft_root(connection, draft)
                return CompanyGroupExecutionStatus()
            request = CompanyGroupExecutionRequest.from_dict(
                intent.detail.get("execution_request")
            )
            self._validate_intent(intent, request, actor, stage=intent.stage)
            # Resolve and fence the current compilation alongside its original
            # approval in one transaction; do not repeat the child-root reads.
            compilation = self.approvals.require_approval_in_transaction(
                connection, draft, None, request.approval,
                actor=actor, fresh=False,
            )
            request.require_compilation(draft, compilation)
            # Only independently verified ledger receipts count. An uncertain
            # journal start or recovery has no authority to replay writes.
            children = intent.result.get("children", [])
            if not isinstance(children, list):
                raise MigrationOperationReplayError("Company execution result changed")
            return CompanyGroupExecutionStatus(
                stage=intent.stage,
                approval_hash=request.approval.content_hash,
                total_children=sum(bool(item.update_count) for item in request.children),
                verified_children=sum(self._child_verified(item) for item in children),
            )

    @staticmethod
    def _operation_id(draft: CompanyGroupDraftRevision) -> str:
        return str(uuid5(
            UUID(draft.request.owner.group_id), f"native-execution:{draft.revision}"
        ))

    def reserve(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        request: CompanyGroupExecutionRequest,
        *,
        actor: Actor,
    ) -> CompanyGroupExecutionRequest:
        """Allocate the same child journal IDs across lost local reservation replies."""
        request.require_compilation(draft, compilation)
        owner = draft.request.owner
        with self.groups._transaction() as connection:
            fence_project_evidence_mutation(connection, owner.project_id)
            self.approvals.require_approval_in_transaction(
                connection, draft, compilation, request.approval, actor=actor
            )
            intent = self.groups._intent(connection, request.operation_id)
            if intent is None:
                competing = connection.execute(
                    """SELECT 1 FROM project_operation_intent WHERE owner_kind = 'COMPANY_TRANSFER_GROUP'
                       AND owner_id = ? AND kind = 'COMPANY_GROUP_EXECUTION' LIMIT 1""",
                    [owner.group_id],
                ).fetchone()
                if competing is not None:
                    raise MigrationConflictError(
                        "Another company group execution already owns its journals"
                    )
                intent = self.foundation._reserve_intent(
                    operation_id=request.operation_id,
                    project_id=owner.project_id,
                    owner_kind="COMPANY_TRANSFER_GROUP",
                    owner_id=owner.group_id,
                    kind=MigrationOperationKind.COMPANY_GROUP_EXECUTION,
                    request_hash=request.content_hash,
                    expected_revision=draft.revision,
                    detail={"execution_request": request.to_dict()},
                    actor=actor,
                    connection=connection,
                )
            if (
                intent.operation_id != request.operation_id
                or intent.project_id != owner.project_id
                or intent.owner_kind != "COMPANY_TRANSFER_GROUP"
                or intent.owner_id != owner.group_id
                or intent.kind is not MigrationOperationKind.COMPANY_GROUP_EXECUTION
                or intent.expected_revision != draft.revision
                or intent.request_hash != request.content_hash
                or intent.state is not MigrationOperationState.PENDING
                or intent.stage != "INTENT_RESERVED"
                or intent.result
                or intent.last_error
                or (intent.actor.issuer, intent.actor.subject_id)
                != (actor.identity.issuer, actor.identity.subject_id)
                or canonical_json(intent.detail)
                != canonical_json({"execution_request": request.to_dict()})
            ):
                raise MigrationOperationReplayError(
                    "Company execution journal reservation changed; recover the original outcome"
                )
            return request

    def begin(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        request: CompanyGroupExecutionRequest,
        *,
        actor: Actor,
    ) -> None:
        """Consume the group start exactly once; lost replies never authorize redispatch."""
        with self.groups._transaction() as connection:
            self.approvals.require_approval_in_transaction(
                connection, draft, compilation, request.approval, actor=actor
            )
            self._require_intent(connection, request, actor, stage="INTENT_RESERVED")
            if (
                connection.execute(
                    """UPDATE project_operation_intent SET stage = 'GROUP_NATIVE_DISPATCH_STARTED'
                   WHERE operation_id = ? AND state = 'PENDING' AND stage = 'INTENT_RESERVED'
                   RETURNING operation_id""",
                    [request.operation_id],
                ).fetchone()
                is None
            ):
                raise MigrationOperationReplayError(
                    "Group execution already started; verify the original journals"
                )

    def require_child(
        self,
        request: CompanyGroupExecutionRequest,
        claim: CompanyChildExecutionClaim,
        *,
        actor: Actor,
    ) -> None:
        """Reopen the same durable dispatch claim before any child journal or transport."""
        with self.groups._transaction() as connection:
            self._require_intent(
                connection, request, actor, stage="GROUP_NATIVE_DISPATCH_STARTED"
            )
            if claim not in request.children or not claim.update_count:
                raise MigrationConflictError("Company child journal claim changed")
            owner = request.approval.preflight.request.owner
            row = connection.execute(
                """SELECT 1 FROM company_group_child_context c
                      JOIN migration_workspace w ON w.workspace_id = c.workspace_id
                     WHERE c.group_id = ? AND c.draft_revision = ? AND c.workspace_id = ?
                       AND c.migration_run_id = ? AND w.state = 'OPEN'""",
                [
                    owner.group_id,
                    request.approval.preflight.request.draft_revision,
                    claim.workspace_id,
                    claim.migration_run_id,
                ],
            ).fetchone()
            if row is None:
                raise MigrationConflictError(
                    "Company execution child ownership changed"
                )

    def _require_intent(
        self,
        connection,
        request: CompanyGroupExecutionRequest,
        actor: Actor,
        *,
        stage: str,
    ) -> None:
        intent = self.groups._intent(connection, request.operation_id)
        self._validate_intent(intent, request, actor, stage=stage)

    def _validate_intent(
        self,
        intent: MigrationOperationIntent | None,
        request: CompanyGroupExecutionRequest,
        actor: Actor,
        *,
        stage: str,
    ) -> None:
        """Authenticate the exact receipt read on this same local transaction."""
        if stage not in {
            "INTENT_RESERVED",
            "GROUP_NATIVE_DISPATCH_STARTED",
            "GROUP_NATIVE_DISPATCH_VERIFIED",
        }:
            raise MigrationOperationReplayError("Unknown company execution stage")
        owner = request.approval.preflight.request.owner
        if (
            intent is None
            or intent.operation_id != request.operation_id
            or intent.owner_kind != "COMPANY_TRANSFER_GROUP"
            or intent.owner_id != owner.group_id
            or intent.project_id != owner.project_id
            or intent.kind is not MigrationOperationKind.COMPANY_GROUP_EXECUTION
            or intent.state
            is not (
                MigrationOperationState.COMMITTED
                if stage == "GROUP_NATIVE_DISPATCH_VERIFIED"
                else MigrationOperationState.PENDING
            )
            or intent.stage != stage
            or intent.request_hash != request.content_hash
            or intent.expected_revision
            != request.approval.preflight.request.draft_revision
            or canonical_json(intent.detail)
            != canonical_json({"execution_request": request.to_dict()})
            or (stage == "INTENT_RESERVED" and intent.result)
            or intent.last_error
            or (intent.actor.issuer, intent.actor.subject_id)
            != (actor.identity.issuer, actor.identity.subject_id)
        ):
            raise MigrationOperationReplayError(
                "Company execution changed or already started; verify its original journals"
            )
        if intent.result:
            children = intent.result.get("children")
            if (
                not isinstance(children, list)
                or set(intent.result) != {"children", "children_hash"}
                or intent.result["children_hash"] != content_hash(children)
            ):
                raise MigrationOperationReplayError(
                    "Stored company execution receipts changed"
                )
            expected = tuple(
                item.execution_run_id for item in request.children if item.update_count
            )
            if (
                len(children) > len(expected)
                or any(
                    not isinstance(item, dict)
                    or set(item)
                    not in (
                        {
                            "execution_run_id",
                            "journal_hash",
                            "verification_hash",
                            "verification_status",
                            "run_status",
                        },
                        {
                            "execution_run_id",
                            "journal_hash",
                            "verification_hash",
                            "verification_status",
                            "run_status",
                            "verified_recovery_hash",
                        },
                    )
                    for item in children
                )
                or tuple(item["execution_run_id"] for item in children)
                != expected[: len(children)]
            ):
                raise MigrationOperationReplayError(
                    "Stored company child receipt coverage changed"
                )
            for item in children:
                require_hash(item["journal_hash"], "company_child_journal_hash")
                require_hash(
                    item["verification_hash"], "company_child_verification_hash"
                )
                if "verified_recovery_hash" in item:
                    require_hash(
                        item["verified_recovery_hash"],
                        "company_child_verified_recovery_hash",
                    )
                    if (
                        item["verification_status"]
                        == ReconciliationRunStatus.VERIFIED.value
                    ):
                        raise MigrationOperationReplayError(
                            "Unexpected recovery receipt for originally verified child"
                        )
                if item["verification_status"] not in {
                    value.value for value in ReconciliationRunStatus
                } or item["run_status"] not in {
                    value.value for value in ExecutionRunStatus
                }:
                    raise MigrationOperationReplayError(
                        "Stored company child receipt status changed"
                    )
            if stage == "GROUP_NATIVE_DISPATCH_VERIFIED" and (
                len(children) != len(expected)
                or any(not self._child_verified(item) for item in children)
            ):
                raise MigrationOperationReplayError(
                    "Committed company verification coverage changed"
                )
        elif stage == "GROUP_NATIVE_DISPATCH_VERIFIED":
            raise MigrationOperationReplayError(
                "Committed company verification receipt is missing"
            )

    def reopen(
        self,
        draft: CompanyGroupDraftRevision,
        compilation: CompanyCompiledDraftReceipt,
        *,
        expected_approval_hash: str,
        actor: Actor,
    ) -> CompanyGroupExecutionRequest:
        """Recover only the original durable dispatch, even after consent expiry; no write grant."""
        operation_id = self._operation_id(draft)
        with self.groups._transaction() as connection:
            intent = self.groups._intent(connection, operation_id)
            if intent is None or intent.stage not in {
                "GROUP_NATIVE_DISPATCH_STARTED",
                "GROUP_NATIVE_DISPATCH_VERIFIED",
            }:
                raise MigrationNotFoundError("Company execution has not started")
            request = CompanyGroupExecutionRequest.from_dict(
                intent.detail.get("execution_request")
            )
            self._validate_intent(intent, request, actor, stage=intent.stage)
            request.require_compilation(draft, compilation)
            if request.approval.content_hash != expected_approval_hash:
                raise MigrationConflictError(
                    "Company execution recovery approval changed"
                )
            self.approvals.require_approval_in_transaction(
                connection,
                draft,
                compilation,
                request.approval,
                actor=actor,
                fresh=False,
            )
            return request

    def record_child_result(
        self,
        request: CompanyGroupExecutionRequest,
        claim: CompanyChildExecutionClaim,
        run: ExecutionRun,
        verification: ReconciliationRun,
        *,
        actor: Actor,
        recovery: bool = False,
    ) -> None:
        """Record compact, value-free journal and independent read-back evidence exactly once."""
        if (
            claim not in request.children
            or not claim.update_count
            or run.run_id != claim.execution_run_id
            or run.workspace_id != claim.workspace_id
            or run.snapshot_hash != claim.plan_hash
            or run.snapshot_root_hash != claim.root_hash
            or verification.execution_run_id != run.run_id
            or verification.workspace_id != run.workspace_id
            or verification.snapshot_hash != run.snapshot_hash
            or verification.target_hash != run.target_hash
            or len(verification.rows) != claim.update_count
        ):
            raise MigrationConflictError(
                "Company child verification is not bound to the original journal"
            )
        receipt = {
            "execution_run_id": run.run_id,
            "journal_hash": content_hash(asdict(run)),
            "verification_hash": content_hash(json.loads(verification.to_json())),
            "verification_status": verification.status.value,
            "run_status": run.status.value,
        }
        with self.groups._transaction() as connection:
            intent = self.groups._intent(connection, request.operation_id)
            if intent is None:
                raise MigrationNotFoundError("Company execution disappeared")
            self._validate_intent(intent, request, actor, stage=intent.stage)
            if intent.stage not in {
                "GROUP_NATIVE_DISPATCH_STARTED",
                "GROUP_NATIVE_DISPATCH_VERIFIED",
            }:
                raise MigrationConflictError("Company execution has not dispatched")
            children = intent.result.get("children", [])
            if not isinstance(children, list):
                raise MigrationOperationReplayError("Company execution result changed")
            existing = next(
                (item for item in children if item["execution_run_id"] == run.run_id),
                None,
            )
            expected = tuple(
                item.execution_run_id for item in request.children if item.update_count
            )
            if existing is not None:
                if existing == receipt:
                    return
                if not recovery or existing["journal_hash"] != receipt["journal_hash"]:
                    raise MigrationOperationReplayError(
                        "Original company verification evidence is immutable"
                    )
                if (
                    self._child_verified(existing)
                    or verification.status is not ReconciliationRunStatus.VERIFIED
                ):
                    # Do not overwrite the first verified evidence or historical
                    # failure. The caller still receives the live read-back.
                    return
                if intent.state is not MigrationOperationState.PENDING:
                    raise MigrationOperationReplayError(
                        "Company execution is already settled"
                    )
                updated = [
                    {**item, "verified_recovery_hash": receipt["verification_hash"]}
                    if item is existing
                    else item
                    for item in children
                ]
            else:
                if intent.state is not MigrationOperationState.PENDING:
                    raise MigrationOperationReplayError(
                        "Company execution is already settled"
                    )
                if (
                    len(children) >= len(expected)
                    or tuple(item["execution_run_id"] for item in children)
                    != expected[: len(children)]
                    or run.run_id != expected[len(children)]
                ):
                    raise MigrationConflictError(
                        "Company group child verification order changed"
                    )
                updated = [*children, receipt]
            if len(updated) == len(expected) and all(
                self._child_verified(item) for item in updated
            ):
                self.foundation._commit_intent(
                    connection,
                    request.operation_id,
                    stage="GROUP_NATIVE_DISPATCH_VERIFIED",
                    result={
                        "children": updated,
                        "children_hash": content_hash(updated),
                    },
                )
            else:
                connection.execute(
                    "UPDATE project_operation_intent SET result_json = ? WHERE operation_id = ? AND state = 'PENDING'",
                    [
                        canonical_json(
                            {
                                "children": updated,
                                "children_hash": content_hash(updated),
                            }
                        ),
                        request.operation_id,
                    ],
                )

    @staticmethod
    def _child_verified(receipt: dict[str, str]) -> bool:
        return (
            receipt["verification_status"] == ReconciliationRunStatus.VERIFIED.value
            or "verified_recovery_hash" in receipt
        )
