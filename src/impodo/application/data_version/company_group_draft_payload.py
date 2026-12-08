"""Project checked group evidence into a protected, presentation-only draft.

Keep row evidence explicit: the origin's model contains immutable projection
metadata and large structures that must not be recursively copied per row.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import asdict

from impodo.application.data_version.company_group_draft_contracts import (
    CompanyGroupDraftRequest,
)
from impodo.application.data_version.company_group_matching_service import (
    CompanyGroupMatchingResult,
)
from impodo.application.data_version.company_group_operation_ownership import (
    CompanyGroupOperationOwnershipCandidate,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewCandidate,
    CompanyGroupReviewChoice,
)
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewDecision,
)
from impodo.domain.odoo.company_group_value_review import (
    CompanyLogicalValueReview,
    CompanyScalarEffectComparison,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo_source_capture import CaptureScalar
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.source_snapshot import EncodedSourceCell


def _cell(value: CaptureScalar) -> dict[str, object]:
    encoded = EncodedSourceCell.from_python(value)
    return {"kind": int(encoded.kind), "text": encoded.text}


def _comparison(item: CompanyScalarEffectComparison) -> dict[str, object]:
    effect = item.effect
    return {
        "effect": {
            "field_name": effect.field_name,
            "field_type": effect.field_type,
            "value_scope": effect.value_scope,
            "destination_scope_id": effect.destination_scope_id,
            "source_context_hashes": effect.source_context_hashes,
            "observations": [
                {
                    "source_context_hashes": row.source_context_hashes,
                    "value": _cell(row.value),
                }
                for row in effect.observations
            ],
            "issues": effect.issues,
        },
        "comparisons": [
            {
                "source_context_hashes": row.source_context_hashes,
                "status": row.status,
                "source_value": _cell(row.source_value),
                "destination_value": _cell(row.destination_value),
                "unavailable_reason": row.unavailable_reason,
            }
            for row in item.comparisons
        ],
        "inconsistent_destination_value": item.inconsistent_destination_value,
    }


def _row(
    dataset_id: str,
    review: CompanyLogicalValueReview,
    decision: CompanyLogicalReviewDecision,
) -> dict[str, object]:
    identity = review.identity
    membership = review.membership
    return {
        "dataset_id": dataset_id,
        "row_ordinal": identity.origin.row_ordinal,
        "origin": {
            "record_id": identity.origin.record_id,
            "write_date": identity.origin.write_date,
        },
        "identity": {
            "status": identity.status,
            "destination_record_id": identity.destination_record_id,
            "decisions": [asdict(item) for item in identity.decisions],
            "issues": identity.issues,
            "collapsed": identity.collapsed,
        },
        "source_membership": {
            "field_name": membership.field_name,
            "kind": membership.kind,
            "observed_source_company_ids": membership.observed_source_company_ids,
            "mapped_memberships": [
                asdict(item) for item in membership.mapped_memberships
            ],
            "unmapped_source_company_ids": membership.unmapped_source_company_ids,
            "issues": membership.issues,
        },
        "impact": {
            "destination_record_id": review.impact.destination_record_id,
            "direct": asdict(review.impact.direct),
            "effects": [asdict(item) for item in review.impact.effects],
        },
        "comparisons": [_comparison(item) for item in review.effects],
        "decision": {
            "comparison_hash": decision.comparison_hash,
            "decision_hash": decision.decision_hash,
            "destination_handling": decision.destination_handling,
            "status": decision.status,
            "effects": [
                {
                    "effect_key": item.effect_key,
                    "action": item.action,
                    "issues": item.issues,
                }
                for item in decision.effects
            ],
            "membership": asdict(decision.membership),
            "issues": decision.issues,
            "keep": asdict(decision.keep_choices),
        },
    }


def company_group_draft_rows(
    checked: CompanyGroupMatchingResult,
    review: CompanyGroupReviewCandidate,
    choices: Sequence[CompanyGroupReviewChoice],
) -> Iterator[dict[str, object]]:
    """Yield ordered protected review rows without copying the whole result."""
    selected = {(choice.dataset_id, choice.row_ordinal): choice for choice in choices}
    if len(selected) != len(choices):
        raise MigrationFoundationError("Company group draft choices are duplicated")
    for (dataset_id, values), (decision_dataset, decisions) in zip(
        checked.candidate.review_models, review.models, strict=True
    ):
        if dataset_id != decision_dataset or len(values) != len(decisions):
            raise MigrationFoundationError("Company group draft row coverage changed")
        for value, decision in zip(values, decisions, strict=True):
            if value.identity.origin != decision.origin:
                raise MigrationFoundationError(
                    "Company group draft row identity changed"
                )
            key = (dataset_id, decision.origin.row_ordinal)
            choice = selected.pop(key, None)
            if choice is not None and decision.keep_choices != choice.keep:
                raise MigrationFoundationError(
                    "Company group draft keep choices changed"
                )
            yield _row(dataset_id, value, decision)
    if selected:
        raise MigrationFoundationError("Company group draft choice has no checked row")


def company_group_draft_header(
    request: CompanyGroupDraftRequest,
    mapping: CompanyProjectionMapping,
    checked: CompanyGroupMatchingResult,
    review: CompanyGroupReviewCandidate,
    ownership: CompanyGroupOperationOwnershipCandidate,
) -> dict[str, object]:
    """Bind the exact mapping, plan hashes and dependency projection in protected evidence."""
    if any(match.semantic_snapshot_hashes is None for match in checked.matches):
        raise MigrationFoundationError("Company group matching snapshot evidence is incomplete")
    order = asdict(review.order)
    if (
        content_hash(order) != request.order_hash
        or review.content_hash != request.review_hash
        or mapping.content_hash != request.mapping_hash
        or review.projection_hash != request.projection_hash
        or review.context_plan_hashes != request.context_plan_hashes
        or ownership.content_hash != request.ownership_hash
        or ownership.review_hash != request.review_hash
    ):
        raise MigrationFoundationError("Company group draft planning evidence changed")
    return {
        "source_scope_hash": mapping.source_scope_hash,
        "mapping_hash": mapping.content_hash,
        "review_hash": review.content_hash,
        "projection_hash": review.projection_hash,
        "context_plan_hashes": review.context_plan_hashes,
        "order": order,
        "ownership_hash": ownership.content_hash,
        "prospective_owner_count": ownership.owner_count,
        "dependency_obligation_count": len(ownership.obligations),
        "ownership_blocker_count": len(ownership.blockers),
        "model_row_counts": tuple(
            (dataset_id, len(rows)) for dataset_id, rows in review.models
        ),
        "mapping_pairs": [asdict(item) for item in mapping.reviewed_mapping.pairs],
        "destination_choice": asdict(mapping.destination_choice),
        "contexts": [
            {
                "source_context_hash": match.source_context_hash,
                "plan": match.plan.to_dict(),
                "plan_hash": match.evidence.plan_hash,
                "semantic_snapshot_hashes": match.semantic_snapshot_hashes,
                "source_origins_hash": match.evidence.source_origins_hash,
                "relationship_scope_hash": match.evidence.relationship_scope_hash,
                "read_identity": asdict(match.read_identity),
                "final_read_identity": asdict(match.final_read_identity),
            }
            for match in checked.matches
        ],
    }
