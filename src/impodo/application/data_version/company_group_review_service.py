"""Consolidate protected logical review decisions without approving any write.

This candidate retains the shared per-context dependency projections and the
exact source/destination comparison meaning. A later persisted group and child
review lifecycle must independently re-admit authority, order and preflight.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field

from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityCandidate,
)
from impodo.application.data_version.company_group_order_review import (
    CompanyGroupOrderCandidate,
)
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewDecision,
    CompanyLogicalReviewStatus,
    CompanyReviewKeepChoices,
    review_company_logical_decision,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import CanonicalJsonObjectHasher, canonical_json


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupReviewChoice:
    """Explicit keep decisions for one exact protected logical candidate row."""

    dataset_id: str
    row_ordinal: int
    keep: CompanyReviewKeepChoices


@dataclass(frozen=True, slots=True)
class CompanyGroupReviewTotals:
    """Logical record dispositions, not native writes or RPC call counts."""

    logical_creates: int
    logical_updates: int
    unchanged: int
    reuse_only: int
    blocked: int


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupReviewCandidate:
    """A protected draft of the group review, distinct from child approvals."""

    projection_hash: str
    mapping_hash: str
    context_plan_hashes: tuple[tuple[str, str], ...]
    order: CompanyGroupOrderCandidate
    models: tuple[tuple[str, tuple[CompanyLogicalReviewDecision, ...]], ...]
    totals: CompanyGroupReviewTotals
    content_hash: str = field(repr=False)

    @property
    def decisions_complete(self) -> bool:
        """Review intent is unblocked, but not ready for execution or approval."""
        return self.totals.blocked == 0 and self.order.ready


def _group_model_handlings(
    identity: CompanyGroupIdentityCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    order: CompanyGroupOrderCandidate,
) -> dict[str, str]:
    """Preserve one exact model policy and dependency order in every context."""
    plan_hashes = tuple(
        (match.source_context_hash, match.plan.content_hash) for match in matches
    )
    if (
        identity.projection_hash != order.projection_hash
        or identity.mapping_hash != order.mapping_hash
        or identity.context_plan_hashes != plan_hashes
        or plan_hashes
        != tuple(
            (item.source_context_hash, item.destination_match_plan_hash)
            for item in order.contexts
        )
    ):
        raise MigrationFoundationError("Company group review evidence changed")
    if not matches:
        raise MigrationFoundationError("Company group review requires checked contexts")
    expected = tuple(dataset_id for dataset_id, _ in identity.models)
    if tuple(dataset_id for dataset_id, _ in identity.review_models) != expected or len(
        set(expected)
    ) != len(expected):
        raise MigrationFoundationError("Company logical review models changed")
    policies: dict[str, str] | None = None
    for context in matches:
        current = {
            model.dataset_id: model.destination_handling
            for model in context.plan.model_matches
        }
        if set(current) != set(expected) or (
            policies is not None and current != policies
        ):
            raise MigrationFoundationError("Company model review policies changed")
        policies = current
    if policies is None:
        raise MigrationFoundationError("Company model review policies are unavailable")
    return policies


def _choices_by_row(
    choices: Sequence[CompanyGroupReviewChoice],
) -> dict[tuple[str, int], CompanyReviewKeepChoices]:
    selected = {}
    for choice in choices:
        key = (choice.dataset_id, choice.row_ordinal)
        if (
            type(choice.row_ordinal) is not int
            or choice.row_ordinal < 1
            or key in selected
        ):
            raise MigrationFoundationError(
                "Company group review choices are duplicated or invalid"
            )
        selected[key] = choice.keep
    return selected


def build_company_group_review_candidate(
    identity: CompanyGroupIdentityCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    order: CompanyGroupOrderCandidate,
    *,
    choices: Sequence[CompanyGroupReviewChoice] = (),
    cancellation: CancellationProbe | None = None,
) -> CompanyGroupReviewCandidate:
    """Fold approved-to-review keep choices into the immutable comparison candidate.

    Choices can only omit proposed effects; unverifiable writes remain blocked.
    The row comparison hash rejects stale choices. This function does not store
    choices, generate child runs, or admit a native write.
    """
    require_not_cancelled(cancellation)
    policies = _group_model_handlings(identity, matches, order)
    pending = _choices_by_row(choices)
    counts: Counter[CompanyLogicalReviewStatus] = Counter()
    model_results = []
    hasher = CanonicalJsonObjectHasher()
    hasher.add_value("context_plan_hashes", identity.context_plan_hashes)
    hasher.add_value("contract_version", 1)
    hasher.add_value("mapping_hash", identity.mapping_hash)
    hasher.add_value("order", asdict(order))
    hasher.add_value("projection_hash", identity.projection_hash)
    hasher.start_array("rows")
    for (dataset_id, rows), (_, reviews) in zip(
        identity.models, identity.review_models, strict=True
    ):
        require_not_cancelled(cancellation)
        if len(rows) != len(reviews):
            raise MigrationFoundationError(
                "Company logical review row coverage changed"
            )
        decisions = []
        for ordinal, (row, review) in enumerate(zip(rows, reviews, strict=True), 1):
            require_not_cancelled(cancellation)
            if (
                row != review.identity
                or row.origin.row_ordinal != ordinal
                or row.origin.model.manifest.dataset_id != dataset_id
            ):
                raise MigrationFoundationError(
                    "Company logical review row identity changed"
                )
            decision = review_company_logical_decision(
                review,
                policies[dataset_id],
                choices=pending.pop((dataset_id, ordinal), None),
            )
            counts[decision.status] += 1
            hasher.add_encoded_array_item(
                canonical_json((dataset_id, ordinal, decision.decision_hash))
            )
            decisions.append(decision)
        model_results.append((dataset_id, tuple(decisions)))
    if pending:
        raise MigrationFoundationError(
            "Company group review choice refers to an unavailable row"
        )
    hasher.end_array()
    require_not_cancelled(cancellation)
    return CompanyGroupReviewCandidate(
        identity.projection_hash,
        identity.mapping_hash,
        identity.context_plan_hashes,
        order,
        tuple(model_results),
        CompanyGroupReviewTotals(
            counts[CompanyLogicalReviewStatus.CREATE_CANDIDATE],
            counts[CompanyLogicalReviewStatus.UPDATE_CANDIDATE],
            counts[CompanyLogicalReviewStatus.UNCHANGED],
            counts[CompanyLogicalReviewStatus.REUSE],
            counts[CompanyLogicalReviewStatus.BLOCKED],
        ),
        hasher.finish(),
    )
