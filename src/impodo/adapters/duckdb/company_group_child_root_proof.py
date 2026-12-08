"""Shared immutable child root and journal facts for live and archive groups."""

from __future__ import annotations

from impodo.application.data_version.company_group_child_contracts import (
    CompanyGroupChildDraft,
    CompanyGroupChildDraftReceipt,
    CompanyGroupChildDraftRequest,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationIntent,
    MigrationOperationKind,
    MigrationOperationReplayError,
    MigrationOperationState,
)
from impodo.domain.run.models import MigrationRun, MigrationRunState
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.models import MigrationWorkspace, MigrationWorkspaceState

GROUP_OWNER_KIND = "COMPANY_TRANSFER_GROUP"
CHILD_PENDING_STAGE = "GROUP_CHILD_ROOTS_RESERVED"
CHILD_COMMITTED_STAGE = "GROUP_CHILD_STORES_LINKED"


def require_child_request_draft(
    draft: CompanyGroupDraftRevision, request: CompanyGroupChildDraftRequest,
) -> None:
    owner = draft.request.owner
    if (
        (request.group_id, request.project_id, request.data_version_id)
        != (owner.group_id, owner.project_id, owner.data_version_id)
        or request.draft_revision != draft.revision
        or request.draft_hash != draft.content_hash
        or tuple((c.source_context_hash, c.match_plan_hash) for c in request.contexts)
        != draft.request.context_plan_hashes
    ):
        raise MigrationConflictError("Company group changed; provision its exact reviewed DRAFT")


def require_group_draft_intent(intent: MigrationOperationIntent, revision: CompanyGroupDraftRevision) -> None:
    """Authenticate the immutable group revision's original journal."""
    request = revision.request
    if (
        intent.operation_id != request.operation_id
        or intent.state is not MigrationOperationState.COMMITTED
        or intent.stage != "GROUP_DRAFT_COMMITTED"
        or intent.last_error
        or intent.kind is not MigrationOperationKind.COMPANY_GROUP_DRAFT_SAVE
        or intent.owner_kind != GROUP_OWNER_KIND
        or intent.owner_id != request.owner.group_id
        or intent.project_id != request.owner.project_id
        or intent.request_hash != request.request_hash
        or intent.expected_revision != request.expected_revision
        or intent.actor != revision.actor
        or canonical_json(intent.detail) != canonical_json({"draft_request": request.to_dict()})
        or intent.result != {
            "group_id": request.owner.group_id,
            "revision": revision.revision,
            "revision_hash": revision.content_hash,
        }
    ):
        raise MigrationConflictError("Company group draft receipt is incomplete or changed")


def require_child_provision_intent(
    receipt: CompanyGroupChildDraftReceipt, state: str, intent: MigrationOperationIntent | None,
    *, actor: Actor | None = None,
) -> MigrationOperationIntent:
    """Verify a historical child root journal; check its original actor on mutation replay."""
    request = receipt.request
    committed = state == "COMMITTED"
    if (
        state not in {"PENDING", "COMMITTED"}
        or intent is None
        or intent.operation_id != request.operation_id
        or intent.owner_kind != GROUP_OWNER_KIND
        or intent.owner_id != request.group_id
        or intent.project_id != request.project_id
        or intent.kind is not MigrationOperationKind.COMPANY_GROUP_CHILD_PROVISION
        or intent.expected_revision != request.draft_revision
        or intent.request_hash != request.request_hash
        or intent.last_error
        or (
            actor is not None
            and (intent.actor.issuer, intent.actor.subject_id)
                != (actor.identity.issuer, actor.identity.subject_id)
        )
        or intent.state is not (
            MigrationOperationState.COMMITTED if committed else MigrationOperationState.PENDING
        )
        or intent.stage != (CHILD_COMMITTED_STAGE if committed else CHILD_PENDING_STAGE)
        or canonical_json(intent.detail) != canonical_json({"child_request": request.to_dict()})
        or intent.result != ({"receipt_hash": receipt.content_hash} if committed else {})
    ):
        raise MigrationOperationReplayError("Company child provisioning receipt changed")
    return intent


def child_context_values(
    request: CompanyGroupChildDraftRequest, item: CompanyGroupChildDraft,
) -> tuple[str | int, ...]:
    return (
        request.group_id, request.draft_revision,
        item.projection.source_context_hash, item.projection.destination_context_hash,
        item.migration_run_id, item.workspace_id, item.projection.content_hash,
    )


def child_root_models(
    receipt: CompanyGroupChildDraftReceipt, child: CompanyGroupChildDraft,
    intent: MigrationOperationIntent,
) -> tuple[MigrationRun, MigrationWorkspace]:
    """Reconstruct the actual immutable foundation roots, without creating them."""
    request = receipt.request
    label = f"Company group child {child.run_number}"
    return (
        MigrationRun(
            child.migration_run_id, request.project_id, request.data_version_id,
            child.run_number, request.purpose, label, MigrationRunState.DRAFT,
            None, None, 1, intent.created_at, intent.created_at,
        ),
        MigrationWorkspace(
            child.workspace_id, request.project_id, request.data_version_id,
            child.migration_run_id, None, label, MigrationWorkspaceState.OPEN,
            1, intent.created_at, intent.created_at,
        ),
    )
