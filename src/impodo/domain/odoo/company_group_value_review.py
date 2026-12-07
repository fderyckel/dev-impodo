"""Fold exact singleton comparisons into one protected logical record review.

The source effects and destination scalars have already been authenticated by
separate boundaries. This is a comparison candidate, never a write decision.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationImpactReview,
    CompanyDestinationImpactReviewer,
)
from impodo.domain.odoo.company_destination_values import (
    CompanyDestinationScalarIssue,
    CompanyDestinationScalarRecord,
)
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityStatus,
    CompanyLogicalIdentityDecision,
    CompanyLogicalIdentityStatus,
)
from impodo.domain.odoo.company_group_membership_review import (
    CompanySourceMembershipReview,
)
from impodo.domain.odoo.company_group_source_review import (
    CompanySourceValueEffect,
    CompanySourceValueReview,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo_source_capture import CaptureScalar
from impodo.domain.project.foundation import MigrationFoundationError


class CompanyScalarComparisonStatus(StrEnum):
    """Describe observed scalar equality without turning it into a write."""

    UNCHANGED = "UNCHANGED"
    DIFFERENT = "DIFFERENT"
    TARGET_MISSING = "TARGET_MISSING"
    UNAVAILABLE = "UNAVAILABLE"
    IDENTITY_BLOCKED = "IDENTITY_BLOCKED"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyScalarComparison:
    """Contexts with the same source/destination observation and disposition."""

    source_context_hashes: tuple[str, ...]
    status: CompanyScalarComparisonStatus
    source_value: CaptureScalar
    destination_value: CaptureScalar
    unavailable_reason: CompanyDestinationScalarIssue | None = None


@dataclass(frozen=True, slots=True, repr=False)
class CompanyScalarEffectComparison:
    """One effect and its checked comparisons, not a proposed mutation."""

    effect: CompanySourceValueEffect
    comparisons: tuple[CompanyScalarComparison, ...]
    inconsistent_destination_value: bool

    @property
    def requires_destination_impact_check(self) -> bool:
        """A changed shared/root value needs externally proven affected scope."""
        return self.effect.value_scope is not OdooCompanyValueScope.COMPANY and any(
            item.status is CompanyScalarComparisonStatus.DIFFERENT
            for item in self.comparisons
        )


@dataclass(frozen=True, slots=True, repr=False)
class CompanyLogicalValueReview:
    """Source effects, partial membership claims and actual destination comparisons."""

    identity: CompanyLogicalIdentityDecision
    source: CompanySourceValueReview
    membership: CompanySourceMembershipReview
    effects: tuple[CompanyScalarEffectComparison, ...]
    impact: CompanyDestinationImpactReview

    @property
    def requires_destination_impact_check(self) -> bool:
        """Shared/root field changes are not safe on restricted observations alone."""
        return any(effect.requires_destination_impact_check for effect in self.effects)

    @property
    def requires_destination_membership_check(self) -> bool:
        """Any declared direct membership needs its own later destination review."""
        return self.membership.field_name is not None

    @property
    def has_blocking_issues(self) -> bool:
        """Identify evidence and scope barriers; absence is not write approval."""
        return (
            self.identity.status is CompanyLogicalIdentityStatus.BLOCKED
            or self.source.has_blocking_issues
            or self.requires_destination_impact_check
            or self.requires_destination_membership_check
            or any(
                effect.inconsistent_destination_value
                or any(
                    item.status is CompanyScalarComparisonStatus.UNAVAILABLE
                    for item in effect.comparisons
                )
                for effect in self.effects
            )
        )


def compare_company_logical_values(
    identity: CompanyLogicalIdentityDecision,
    source: CompanySourceValueReview,
    membership: CompanySourceMembershipReview,
    records: Mapping[str, CompanyDestinationScalarRecord],
    impact_reviewer: CompanyDestinationImpactReviewer,
) -> CompanyLogicalValueReview:
    """Compare observations on the matched logical record, not its numeric source ID.

    The caller checks the exact model, context, mapping and target coverage of
    the destination records once. No context without an observation is expanded.
    Missing values and missing identity evidence remain distinct from observed
    blank values. Results aggregate equal comparisons by their observed scope.
    """
    if (
        source.origin != identity.origin
        or membership.origin != identity.origin
        or source.mapping_hash != membership.mapping_hash
    ):
        raise MigrationFoundationError("Company value review origin changed")
    matched = {
        decision.context_hash: decision.destination_record_id
        for decision in identity.decisions
        if decision.status is CompanyContextIdentityStatus.MATCHED
    }
    for context_hash, record in records.items():
        if (
            record.source_context_hash != context_hash
            or record.mapping_hash != source.mapping_hash
            or record.dataset_id != identity.origin.model.manifest.dataset_id
            or record.model != identity.origin.model.manifest.model
            or record.target_id != matched.get(context_hash)
        ):
            raise MigrationFoundationError("Company value review target changed")
    destination_values = {
        context_hash: dict(record.values) for context_hash, record in records.items()
    }
    unavailable = {
        key: dict(record.unavailable_reasons) for key, record in records.items()
    }
    comparisons = tuple(
        _compare_effect(identity.status, effect, destination_values, unavailable)
        for effect in source.effects
    )
    impact = impact_reviewer.review(identity, source, membership, records)
    return CompanyLogicalValueReview(identity, source, membership, comparisons, impact)


def _compare_effect(
    identity_status: CompanyLogicalIdentityStatus,
    effect: CompanySourceValueEffect,
    destination_values: Mapping[str, Mapping[str, CaptureScalar]],
    unavailable: Mapping[str, Mapping[str, CompanyDestinationScalarIssue]],
) -> CompanyScalarEffectComparison:
    grouped: dict[
        tuple[
            CompanyScalarComparisonStatus,
            CaptureScalar,
            CaptureScalar,
            CompanyDestinationScalarIssue | None,
        ],
        list[str],
    ] = {}
    observed: set[CaptureScalar] = set()
    for observation in effect.observations:
        for context_hash in observation.source_context_hashes:
            values = destination_values.get(context_hash, {})
            actual = values.get(effect.field_name)
            reason = None
            if identity_status is CompanyLogicalIdentityStatus.BLOCKED:
                status = CompanyScalarComparisonStatus.IDENTITY_BLOCKED
                actual = None
            elif identity_status is CompanyLogicalIdentityStatus.MISSING:
                status = CompanyScalarComparisonStatus.TARGET_MISSING
                actual = None
            elif effect.field_name not in values:
                status = CompanyScalarComparisonStatus.UNAVAILABLE
                reason = unavailable.get(context_hash, {}).get(effect.field_name)
            else:
                observed.add(actual)
                status = (
                    CompanyScalarComparisonStatus.UNCHANGED
                    if actual == observation.value
                    else CompanyScalarComparisonStatus.DIFFERENT
                )
            grouped.setdefault((status, observation.value, actual, reason), []).append(
                context_hash
            )
    return CompanyScalarEffectComparison(
        effect,
        tuple(
            CompanyScalarComparison(tuple(contexts), status, proposed, actual, reason)
            for (status, proposed, actual, reason), contexts in grouped.items()
        ),
        len(observed) > 1,
    )
