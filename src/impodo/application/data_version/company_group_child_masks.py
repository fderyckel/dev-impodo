"""Project group review intent into exact child row ownership masks.

These are protected compilation candidates over admitted child DRAFTs, not
ordinary review packages or approved execution snapshots. A group create is
never transformed into a create on each child; it remains a logical dependency.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_group_child_contracts import (
    CompanyGroupChildDraft,
    CompanyGroupChildDraftReceipt,
)
from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRevision,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityCandidate,
)
from impodo.application.data_version.company_group_operation_evidence import (
    CompanyOperationContextEvidence,
    CompanyOperationContextRow,
)
from impodo.application.data_version.company_group_operation_ownership import (
    CompanyGroupOperationOwnershipCandidate,
    CompanyLogicalOperationOwner,
    require_checked_company_group_ownership,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewCandidate,
)
from impodo.domain.odoo.company_group_identity import CompanyContextIdentityStatus
from impodo.domain.odoo.company_group_review_decisions import CompanyLogicalReviewStatus
from impodo.domain.odoo.company_projection_mapping import (
    CompanyMappedProjectionContext,
    CompanyProjectionMapping,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError, require_hash
from impodo.domain.serialization import (
    CanonicalJsonObjectHasher,
    canonical_json,
    content_hash,
)
from impodo.domain.workspace.destination_matching import DestinationModelMatch
from impodo.domain.workspace.transfer_review_fields import (
    TransferReviewFieldScope,
    transfer_review_field_scope,
)


class CompanyChildRowAction(StrEnum):
    """Candidate meaning of one context-local row, not a native disposition."""

    REUSE_EXISTING = "REUSE_EXISTING"
    UPDATE_EXISTING = "UPDATE_EXISTING"
    GROUP_CREATE_DEPENDENT = "GROUP_CREATE_DEPENDENT"
    BLOCKED = "BLOCKED"


class CompanyChildRowIssue(StrEnum):
    """Why a child row cannot enter ordinary compilation."""

    LOGICAL_REVIEW_BLOCKED = "LOGICAL_REVIEW_BLOCKED"
    FIELD_NOT_QUALIFIED = "FIELD_NOT_QUALIFIED"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildRowMask:
    """Exact context row and allowed scalar candidates, never approved fields."""

    source_row: int
    logical_key: str
    action: CompanyChildRowAction
    destination_record_id: int | None
    scalar_fields: tuple[str, ...] = ()
    issue: CompanyChildRowIssue | None = None

    def __post_init__(self) -> None:
        require_hash(self.logical_key, "company_child_logical_key")
        target_id = self.destination_record_id
        if (
            type(self.source_row) is not int
            or self.source_row < 1
            or not isinstance(self.action, CompanyChildRowAction)
            or (
                target_id is not None and (type(target_id) is not int or target_id <= 0)
            )
            or any(not name for name in self.scalar_fields)
            or self.scalar_fields != tuple(sorted(set(self.scalar_fields)))
        ):
            raise MigrationFoundationError("Company child row mask is inconsistent")
        if (
            (self.action is CompanyChildRowAction.UPDATE_EXISTING)
            != bool(self.scalar_fields)
            or (
                self.action
                in (
                    CompanyChildRowAction.UPDATE_EXISTING,
                    CompanyChildRowAction.REUSE_EXISTING,
                )
                and target_id is None
            )
            or (
                self.action is CompanyChildRowAction.GROUP_CREATE_DEPENDENT
                and target_id is not None
            )
            or (
                self.action is CompanyChildRowAction.BLOCKED
                and not isinstance(self.issue, CompanyChildRowIssue)
            )
            or (
                self.action is not CompanyChildRowAction.BLOCKED
                and self.issue is not None
            )
        ):
            raise MigrationFoundationError("Company child row action is inconsistent")


@dataclass(frozen=True, slots=True, repr=False)
class CompanyChildContextMask:
    """One real child DRAFT with per-dataset ordered row masks."""

    child: CompanyGroupChildDraft
    datasets: tuple[tuple[str, tuple[CompanyChildRowMask, ...]], ...]


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupChildMaskCandidate:
    """Exact compiled-to-review input shape, not an operation approval."""

    child_receipt_hash: str
    group_review_hash: str
    operation_ownership_hash: str
    contexts: tuple[CompanyChildContextMask, ...]
    content_hash: str


def _require_draft_bindings(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    draft: CompanyGroupDraftRevision,
    children: CompanyGroupChildDraftReceipt,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    ownership: CompanyGroupOperationOwnershipCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
) -> None:
    request = draft.request
    owner = request.owner
    child_request = children.request
    acceptance = inputs.projection.receipt.acceptance
    if (
        request.source_archive_coordinator != inputs.archive_coordinator
        or request.acceptance != acceptance
        or owner.project_id != acceptance.project_id
        or owner.data_version_id != acceptance.data_version_id
        or owner.source_workspace_id != inputs.source_workspace_id
        or owner.destination_workspace_id != mapping.destination_binding.workspace_id
        or child_request.group_id != owner.group_id
        or child_request.project_id != owner.project_id
        or child_request.data_version_id != owner.data_version_id
        or child_request.draft_revision != draft.revision
        or child_request.draft_hash != draft.content_hash
        or request.projection_hash != identity.projection_hash
        or request.mapping_hash != identity.mapping_hash
        or request.context_plan_hashes != identity.context_plan_hashes
        or request.review_hash != review.content_hash
        or request.order_hash != content_hash(asdict(review.order))
        or request.ownership_hash != ownership.content_hash
        or request.totals != review.totals
        or ownership.review_hash != review.content_hash
    ):
        raise MigrationFoundationError("Company child mask draft binding changed")
    authority = request.authority
    binding = mapping.destination_binding
    choice = mapping.destination_choice.selected
    if (
        authority.destination_binding_hash != binding.content_hash
        or authority.destination_scope_hash != binding.scope_hash
        or authority.destination_generation_hash != binding.generation_hash
        or authority.destination_target_hash != choice.identity.target_hash
        or authority.destination_read_principal_hash != choice.identity.principal_hash
        or authority.odoo_major != choice.odoo_major
        or any(
            match.plan.workspace_id != owner.destination_workspace_id
            or match.plan.destination_credential_binding_hash
            != authority.destination_credential_binding_hash
            for match in matches
        )
    ):
        raise MigrationFoundationError(
            "Company child mask destination authority changed"
        )


def _require_context(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    child: CompanyGroupChildDraft,
    context: CompanyOperationContextEvidence,
) -> CompanyMappedProjectionContext:
    source = context.source
    projection = child.projection
    mapped = mapping.context_for(source.context_hash)
    inventory = tuple(
        (
            model.dataset_id,
            model.plan_hash,
            model.snapshot_hash,
            dict(model.context_row_counts)[source.context_hash],
        )
        for model in inputs.projection.receipt.models
    )
    if (
        projection.source_context_hash != source.context_hash
        or projection.destination_context_hash != mapped.destination_context_hash
        or projection.source_selection_hash != source.selection.content_hash
        or projection.source_schema_hash != source.schema.content_hash
        or projection.source_origins_hash != context.match.evidence.source_origins_hash
        or projection.relationship_scope_hash != source.relationship_scope.content_hash
        or projection.match_plan_hash != context.match.plan.content_hash
        or projection.datasets != inventory
    ):
        raise MigrationFoundationError("Company child mask source context changed")
    return mapped


def _row_mask(
    row: CompanyOperationContextRow,
    owner: CompanyLogicalOperationOwner | None,
    match: DestinationModelMatch,
    review_scope: TransferReviewFieldScope,
    source_context_hash: str,
    destination_company_id: int,
) -> CompanyChildRowMask:
    number = row.batch.first_row_ordinal + row.offset
    key = row.logical.logical_key
    status = row.logical.decision.status
    if status is CompanyLogicalReviewStatus.BLOCKED:
        return CompanyChildRowMask(
            number,
            key,
            CompanyChildRowAction.BLOCKED,
            None,
            issue=CompanyChildRowIssue.LOGICAL_REVIEW_BLOCKED,
        )
    if status is CompanyLogicalReviewStatus.CREATE_CANDIDATE:
        if (
            owner is None
            or source_context_hash not in owner.source_context_hashes
            or row.decision.status is not CompanyContextIdentityStatus.MISSING
        ):
            raise MigrationFoundationError("Group creation has no exact logical owner")
        return CompanyChildRowMask(
            number, key, CompanyChildRowAction.GROUP_CREATE_DEPENDENT, None
        )
    target_id = row.decision.destination_record_id
    if (
        row.decision.status is not CompanyContextIdentityStatus.MATCHED
        or target_id is None
    ):
        raise MigrationFoundationError("Company child existing identity is unavailable")
    if owner is None:
        return CompanyChildRowMask(
            number, key, CompanyChildRowAction.REUSE_EXISTING, target_id
        )
    if (
        owner.destination_record_id != target_id
        or owner.status is not CompanyLogicalReviewStatus.UPDATE_CANDIDATE
    ):
        raise MigrationFoundationError("Company child existing owner changed")
    effects = tuple(
        effect.comparison.effect
        for effect in owner.effects
        if source_context_hash in effect.comparison.effect.source_context_hashes
    )
    if not effects:
        return CompanyChildRowMask(
            number, key, CompanyChildRowAction.REUSE_EXISTING, target_id
        )
    allowed = (
        set(review_scope.scalar_write_fields)
        - set(match.key_fields)
        - set(match.scope_fields)
        - set(match.destination_managed_fields)
        - set(match.excluded_fields)
    )
    fields = tuple(sorted(effect.field_name for effect in effects))
    if (
        not set(fields) <= allowed
        or len(fields) != len(set(fields))
        or match.destination_handling != "transfer"
        or match.requires_workflow_handler
        or any(
            effect.value_scope is not OdooCompanyValueScope.COMPANY
            or effect.destination_scope_id != destination_company_id
            or effect.source_context_hashes != (source_context_hash,)
            for effect in effects
        )
    ):
        return CompanyChildRowMask(
            number,
            key,
            CompanyChildRowAction.BLOCKED,
            target_id,
            issue=CompanyChildRowIssue.FIELD_NOT_QUALIFIED,
        )
    return CompanyChildRowMask(
        number, key, CompanyChildRowAction.UPDATE_EXISTING, target_id, fields
    )


def build_company_child_masks(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    ownership: CompanyGroupOperationOwnershipCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    draft: CompanyGroupDraftRevision,
    children: CompanyGroupChildDraftReceipt,
    *,
    cancellation: CancellationProbe | None = None,
) -> CompanyGroupChildMaskCandidate:
    """Prepare exact per-context scalar intent and logical create dependencies.

    This pure projection does not admit execution. A caller still needs the
    actual current committed child receipt, authenticated source, shared row
    compiler, preflight approval and a native create receipt for dependencies.
    """
    require_not_cancelled(cancellation)
    _require_draft_bindings(
        inputs, mapping, draft, children, identity, review, ownership, matches
    )
    evidence = require_checked_company_group_ownership(
        inputs,
        mapping,
        identity,
        review,
        matches,
        ownership,
        cancellation=cancellation,
    )
    owners = {owner.owner_key: owner for _, rows in ownership.models for owner in rows}
    results = []
    hasher = CanonicalJsonObjectHasher()
    hasher.add_value("child_receipt_hash", children.content_hash)
    hasher.add_value("contract_version", 1)
    hasher.add_value("group_review_hash", review.content_hash)
    hasher.add_value("operation_ownership_hash", ownership.content_hash)
    hasher.start_array("rows")
    for child, context in zip(children.children, evidence.contexts, strict=True):
        require_not_cancelled(cancellation)
        mapped = _require_context(inputs, mapping, child, context)
        plans = {match.dataset_id: match for match in context.match.plan.model_matches}
        relationships: dict[str, list[str]] = {name: [] for name in plans}
        for link in context.match.plan.relationship_matches:
            relationships[link.dataset_id].append(link.field_name)
        review_scopes = {
            name: transfer_review_field_scope(match, relationships[name])
            for name, match in plans.items()
        }
        datasets = []
        for dataset_id, rows_by_origin in context.rows.items():
            masks = []
            for row in rows_by_origin.values():
                require_not_cancelled(cancellation)
                mask = _row_mask(
                    row,
                    owners.get(row.logical.logical_key),
                    plans[dataset_id],
                    review_scopes[dataset_id],
                    context.source.context_hash,
                    mapped.destination_company.company_id,
                )
                if mask.source_row != len(masks) + 1:
                    raise MigrationFoundationError(
                        "Company child mask row order changed"
                    )
                masks.append(mask)
                hasher.add_encoded_array_item(
                    canonical_json(
                        (child.projection.source_context_hash, dataset_id, asdict(mask))
                    )
                )
            datasets.append((dataset_id, tuple(masks)))
        results.append(CompanyChildContextMask(child, tuple(datasets)))
    hasher.end_array()
    require_not_cancelled(cancellation)
    return CompanyGroupChildMaskCandidate(
        children.content_hash,
        review.content_hash,
        ownership.content_hash,
        tuple(results),
        hasher.finish(),
    )
