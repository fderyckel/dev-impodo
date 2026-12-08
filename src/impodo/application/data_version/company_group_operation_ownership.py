"""Assign one logical owner for prospective multi-company record operations.

This is deliberately earlier than executable row compilation. Ownership
prevents duplicate company-local creates and overlapping updates; the actual
shared row compiler must still resolve relationship intents, order authorized
operations, preflight destination state, and qualify a native writer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_group_dependency_obligations import (
    CompanyOperationBlocker,
    CompanyOperationBlockerIssue,
    CompanyOperationDependencyObligation,
    collect_company_dependency_obligations,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityCandidate,
)
from impodo.application.data_version.company_group_operation_evidence import (
    CompanyOperationGroupEvidence,
    CompanyOperationLogicalRow,
    require_company_operation_evidence,
)
from impodo.application.data_version.company_group_order_review import (
    CompanyGroupOrderCandidate,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewCandidate,
)
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityStatus,
    CompanyLogicalIdentityStatus,
)
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewStatus,
    CompanyReviewEffectAction,
    CompanyReviewEffectDecision,
    CompanyReviewMembershipAction,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_source_projection import CompanyRecordOrigin
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import CanonicalJsonObjectHasher, canonical_json


@dataclass(frozen=True, slots=True, repr=False)
class CompanyLogicalOperationOwner:
    """One original source record owns every prospective effect on one target.

    Source contexts identify checked evidence, not separate write operations.
    Existing-target ownership includes only changed company-scoped scalar
    candidates. Shared creation owns each effect once, even if observed in
    several contexts. No actual child run or target ID for a new record exists.
    """

    owner_key: str
    origin: CompanyRecordOrigin
    status: CompanyLogicalReviewStatus
    destination_record_id: int | None
    source_context_hashes: tuple[str, ...]
    effects: tuple[CompanyReviewEffectDecision, ...]
    create_membership_ids: tuple[int, ...] | None
    decision_hash: str

    def __repr__(self) -> str:
        return "<CompanyLogicalOperationOwner protected>"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupOperationOwnershipCandidate:
    """Protected ownership and link obligations, not an execution schedule."""

    projection_hash: str
    mapping_hash: str
    review_hash: str
    context_plan_hashes: tuple[tuple[str, str], ...]
    order: CompanyGroupOrderCandidate
    models: tuple[tuple[str, tuple[CompanyLogicalOperationOwner, ...]], ...]
    obligations: tuple[CompanyOperationDependencyObligation, ...]
    blockers: tuple[CompanyOperationBlocker, ...]
    content_hash: str = field(repr=False)

    @property
    def owner_count(self) -> int:
        """Count distinct prospective record owners, not writes or RPC calls."""
        return sum(len(rows) for _, rows in self.models)

    def __repr__(self) -> str:
        return "<CompanyGroupOperationOwnershipCandidate protected>"


def build_company_group_operation_ownership(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    *,
    cancellation: CancellationProbe | None = None,
) -> CompanyGroupOperationOwnershipCandidate:
    """Derive exact owners and row-link obligations without authorizing a write."""
    evidence = require_company_operation_evidence(
        inputs,
        mapping,
        identity,
        review,
        matches,
        cancellation=cancellation,
    )
    return _ownership_from_evidence(mapping, identity, review, evidence, cancellation)


def require_checked_company_group_ownership(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    ownership: CompanyGroupOperationOwnershipCandidate,
    *,
    cancellation: CancellationProbe | None = None,
) -> CompanyOperationGroupEvidence:
    """Authenticate exact ownership once and retain the checked context indexes."""
    evidence = require_company_operation_evidence(
        inputs,
        mapping,
        identity,
        review,
        matches,
        cancellation=cancellation,
    )
    if (
        _ownership_from_evidence(mapping, identity, review, evidence, cancellation)
        != ownership
    ):
        raise MigrationFoundationError("Company group operation ownership changed")
    return evidence


def _ownership_from_evidence(
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    evidence: CompanyOperationGroupEvidence,
    cancellation: CancellationProbe | None,
) -> CompanyGroupOperationOwnershipCandidate:
    """Build the candidate only from the operation evidence verified above."""
    models = []
    blockers = []
    existing_targets: set[tuple[str, int]] = set()
    for dataset, rows in evidence.models:
        owners = []
        for row in rows:
            require_not_cancelled(cancellation)
            owner = _logical_owner(row)
            if owner is not None:
                target_id = owner.destination_record_id
                if target_id is not None:
                    # The accepted destination database generation and model
                    # are bound at group admission. Never equate bare IDs across
                    # models; distinct source records cannot own one target.
                    key = (owner.origin.model.manifest.model, target_id)
                    if key in existing_targets:
                        raise MigrationFoundationError(
                            "Company operation target has overlapping owners"
                        )
                    existing_targets.add(key)
                owners.append(owner)
                blockers.append(
                    CompanyOperationBlocker(
                        CompanyOperationBlockerIssue.DEPENDENCY_COMPILATION_REQUIRED,
                        owner.owner_key,
                    )
                )
            elif row.decision.status is CompanyLogicalReviewStatus.BLOCKED:
                blockers.append(
                    CompanyOperationBlocker(
                        CompanyOperationBlockerIssue.LOGICAL_REVIEW_BLOCKED,
                        row.logical_key,
                    )
                )
        models.append((dataset, tuple(owners)))
    obligations, dependency_blockers = collect_company_dependency_obligations(
        evidence,
        odoo_major=mapping.source_scope.choice.selected.odoo_major,
        cancellation=cancellation,
    )
    blockers.extend(dependency_blockers)
    unique_blockers = tuple(
        sorted(
            set(blockers),
            key=lambda item: (
                item.owner_key or "",
                item.source_context_hash or "",
                item.field_name or "",
                item.issue.value,
            ),
        )
    )
    model_tuple = tuple(models)
    require_not_cancelled(cancellation)
    digest = _candidate_hash(
        identity, review, model_tuple, obligations, unique_blockers, cancellation
    )
    require_not_cancelled(cancellation)
    return CompanyGroupOperationOwnershipCandidate(
        identity.projection_hash,
        identity.mapping_hash,
        review.content_hash,
        identity.context_plan_hashes,
        review.order,
        model_tuple,
        obligations,
        unique_blockers,
        digest,
    )


def _logical_owner(
    row: CompanyOperationLogicalRow,
) -> CompanyLogicalOperationOwner | None:
    decision = row.decision
    identity = row.identity
    if decision.status not in (
        CompanyLogicalReviewStatus.CREATE_CANDIDATE,
        CompanyLogicalReviewStatus.UPDATE_CANDIDATE,
    ):
        return None
    creating = decision.status is CompanyLogicalReviewStatus.CREATE_CANDIDATE
    effects = tuple(
        item
        for item in decision.effects
        if item.action
        is (
            CompanyReviewEffectAction.CREATE_CANDIDATE
            if creating
            else CompanyReviewEffectAction.UPDATE_CANDIDATE
        )
    )
    affected = {
        key
        for effect in effects
        for key in effect.comparison.effect.source_context_hashes
    }
    contexts = tuple(
        item.context_hash
        for item in identity.decisions
        if item.context_hash in affected
    )
    target_id = identity.destination_record_id
    membership = decision.membership
    if (
        decision.issues
        or not effects
        or not contexts
        or set(contexts) != affected
        or len({item.effect_key for item in effects}) != len(effects)
    ):
        raise MigrationFoundationError("Company operation effect ownership changed")
    if creating:
        if (
            identity.status is not CompanyLogicalIdentityStatus.MISSING
            or target_id is not None
            or membership.action
            not in (
                CompanyReviewMembershipAction.NOT_DECLARED,
                CompanyReviewMembershipAction.CREATE_CANDIDATE,
            )
            or contexts != tuple(item.context_hash for item in identity.decisions)
            or any(
                item.status is not CompanyContextIdentityStatus.MISSING
                for item in identity.decisions
            )
        ):
            raise MigrationFoundationError(
                "Company creation owner lacks exact missing-target evidence"
            )
    elif (
        identity.status is not CompanyLogicalIdentityStatus.MATCHED
        or target_id is None
        or any(
            effect.comparison.effect.value_scope is not OdooCompanyValueScope.COMPANY
            for effect in effects
        )
        or membership.action
        not in (
            CompanyReviewMembershipAction.NOT_DECLARED,
            CompanyReviewMembershipAction.KEEP_DESTINATION,
            CompanyReviewMembershipAction.PRESERVE_OBSERVED,
        )
        or membership.create_company_ids is not None
        or any(
            item.status is not CompanyContextIdentityStatus.MATCHED
            or item.destination_record_id != target_id
            for item in identity.decisions
        )
    ):
        raise MigrationFoundationError(
            "Company update owner lacks exact existing-target evidence"
        )
    return CompanyLogicalOperationOwner(
        row.logical_key,
        identity.origin,
        decision.status,
        target_id,
        contexts,
        effects,
        membership.create_company_ids,
        decision.decision_hash,
    )


def _candidate_hash(
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    models: tuple[tuple[str, tuple[CompanyLogicalOperationOwner, ...]], ...],
    obligations: tuple[CompanyOperationDependencyObligation, ...],
    blockers: tuple[CompanyOperationBlocker, ...],
    cancellation: CancellationProbe | None,
) -> str:
    """Hash bounded protected evidence one observation at a time."""
    hasher = CanonicalJsonObjectHasher()
    hasher.start_array("blockers")
    for blocker in blockers:
        require_not_cancelled(cancellation)
        hasher.add_encoded_array_item(canonical_json(asdict(blocker)))
    hasher.end_array()
    hasher.add_value("context_plan_hashes", identity.context_plan_hashes)
    hasher.add_value("contract_version", 1)
    hasher.add_value("mapping_hash", identity.mapping_hash)
    hasher.start_array("obligations")
    for obligation in obligations:
        require_not_cancelled(cancellation)
        hasher.add_encoded_array_item(canonical_json(asdict(obligation)))
    hasher.end_array()
    hasher.start_array("owners")
    for dataset, owners in models:
        for owner in owners:
            require_not_cancelled(cancellation)
            hasher.add_encoded_array_item(
                canonical_json(
                    (
                        dataset,
                        owner.origin.row_ordinal,
                        owner.owner_key,
                        owner.status,
                        owner.destination_record_id,
                        owner.source_context_hashes,
                        tuple(item.effect_key for item in owner.effects),
                        owner.create_membership_ids,
                        owner.decision_hash,
                    )
                )
            )
    hasher.end_array()
    hasher.add_value("projection_hash", identity.projection_hash)
    hasher.add_value("review_hash", review.content_hash)
    return hasher.finish()
