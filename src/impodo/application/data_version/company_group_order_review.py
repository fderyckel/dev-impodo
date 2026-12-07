"""Read-only dependency projections for an authenticated company group.

The existing transfer order scheduler owns per-context ordering. The group
candidate is not a persisted workspace plan, child run or execution authority.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityCandidate,
)
from impodo.application.transfer_order_service import (
    TransferOrderCandidate,
    plan_order_candidate,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.workspace.errors import WorkspaceError


class CompanyContextOrderIssue(StrEnum):
    """Explain why a company context has no ready dependency order."""

    MATCH_NOT_READY = "MATCH_NOT_READY"
    ORDER_BLOCKED = "ORDER_BLOCKED"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyContextOrderCandidate:
    """One protected shared-scheduler projection bound to exact matched context."""

    source_context_hash: str
    destination_match_plan_hash: str
    order: TransferOrderCandidate | None
    issue: CompanyContextOrderIssue | None

    @property
    def ready(self) -> bool:
        """Ordering readiness is distinct from company review or write authority."""
        return self.order is not None and self.order.ready and self.issue is None


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupOrderCandidate:
    """Per-context ordering only, not a shared-record execution schedule."""

    projection_hash: str
    mapping_hash: str
    contexts: tuple[CompanyContextOrderCandidate, ...]

    @property
    def ready(self) -> bool:
        """Every context has a complete dataset dependency order."""
        return bool(self.contexts) and all(item.ready for item in self.contexts)


def build_company_group_order_candidate(
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    identity: CompanyGroupIdentityCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    *,
    cancellation: CancellationProbe | None = None,
) -> CompanyGroupOrderCandidate:
    """Reuse ordinary dependency semantics without fabricating workspace state.

    Identity reconciliation has already checked source origins, the exact
    destination and all matcher outputs. This projection checks their bindings
    again, and retains incomplete contexts as blockers for later review.
    """
    expected = tuple(context.source.context_hash for context in mapping.contexts)
    plan_hashes = tuple(
        (match.source_context_hash, match.plan.content_hash) for match in matches
    )
    if (
        identity.mapping_hash != mapping.content_hash
        or identity.projection_hash != inputs.projection.receipt.content_hash
        or tuple(context for context, _ in plan_hashes) != expected
        or plan_hashes != identity.context_plan_hashes
    ):
        raise MigrationFoundationError("Company dependency evidence changed")
    results = []
    for match, (_, plan_hash) in zip(matches, plan_hashes, strict=True):
        require_not_cancelled(cancellation)
        source = inputs.context_for(match.source_context_hash)
        if (
            match.plan.source_selection_hash != source.selection.content_hash
            or match.plan.source_schema_hash != source.schema.content_hash
            or match.evidence.relationship_scope_hash
            != source.relationship_scope.content_hash
        ):
            raise MigrationFoundationError("Company dependency source scope changed")
        result = None
        if (
            not match.plan.ready
            or not match.plan.create_field_defaults_complete
            or any(
                item.destination_create_key_count and item.write_blocking_reasons
                for item in match.plan.model_matches
            )
        ):
            issue = CompanyContextOrderIssue.MATCH_NOT_READY
        else:
            try:
                result = plan_order_candidate(
                    match.plan, relationship_scope=source.relationship_scope
                )
            except WorkspaceError as error:
                # A mismatch after ready admission is not evidence of a valid
                # order. Do not silently consume it as an ordinary row blocker.
                raise MigrationFoundationError(
                    "Company dependency ordering evidence is unavailable"
                ) from error
            if result.destination_match_plan_hash != plan_hash:
                raise MigrationFoundationError("Company dependency order changed")
            issue = None if result.ready else CompanyContextOrderIssue.ORDER_BLOCKED
        results.append(
            CompanyContextOrderCandidate(
                match.source_context_hash, plan_hash, result, issue
            )
        )
    require_not_cancelled(cancellation)
    return CompanyGroupOrderCandidate(
        identity.projection_hash, identity.mapping_hash, tuple(results)
    )
