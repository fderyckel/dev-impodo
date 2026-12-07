"""Validate and hash protected company review evidence without publishing values."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime

from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationDirectStatus,
    CompanyDestinationEffectImpactStatus,
)
from impodo.domain.odoo.company_group_identity import CompanyLogicalIdentityStatus
from impodo.domain.odoo.company_group_membership_review import (
    CompanyMembershipKind,
    CompanySourceMembershipIssue,
)
from impodo.domain.odoo.company_group_value_review import (
    CompanyLogicalValueReview,
    CompanyScalarComparisonStatus,
    CompanyScalarEffectComparison,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo_source_capture import CaptureScalar
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash


def _require_review_bindings(review: CompanyLogicalValueReview) -> None:
    origin = review.identity.origin
    if (
        review.source.origin != origin
        or review.membership.origin != origin
        or review.impact.origin != origin
        or review.source.mapping_hash != review.membership.mapping_hash
        or review.source.mapping_hash != review.impact.mapping_hash
        or review.identity.destination_record_id != review.impact.destination_record_id
        or review.membership.field_name != review.impact.direct.field_name
        or review.membership.kind != review.impact.direct.kind
        or review.membership.field_name != origin.model.manifest.membership_field
        or tuple(item.effect for item in review.effects) != review.source.effects
        or len(review.effects) != len(review.impact.effects)
    ):
        raise MigrationFoundationError("Company review evidence binding changed")
    _require_membership_coverage(review)
    _require_effect_coverage(review)


def _require_membership_coverage(review: CompanyLogicalValueReview) -> None:
    membership = review.membership
    direct = review.impact.direct
    if membership.field_name is None:
        if (
            membership.kind is not None
            or membership.observed_source_company_ids is not None
            or membership.mapped_memberships
            or membership.unmapped_source_company_ids
            or membership.issues
            or direct.status
            is not CompanyDestinationDirectStatus.NO_DECLARED_MEMBERSHIP
        ):
            raise MigrationFoundationError("Company review membership changed")
        return
    identity = review.identity
    member_contexts = {item.context_hash for item in identity.decisions}
    mapped = membership.mapped_memberships
    claims = tuple(item.source_company_id for item in mapped)
    unmapped = membership.unmapped_source_company_ids
    observed = membership.observed_source_company_ids
    requested = membership.requested_destination_company_ids or ()
    if (
        membership.kind is None
        or (membership.field_name, membership.kind.value, "res.company")
        not in tuple(
            rule[:3] for rule in identity.origin.model.manifest.relationship_rules
        )
        or observed != tuple(sorted({*claims, *unmapped}))
        or len(claims) + len(unmapped) != len({*claims, *unmapped})
        or len(requested) != len(set(requested))
        or len(claims) != len(requested)
        or any(
            item.source_context_hash not in member_contexts
            or identity.origin.model.selected_context(
                item.source_context_hash
            ).company_id
            != item.source_company_id
            or type(item.destination_company_id) is not int
            or item.destination_company_id <= 0
            for item in mapped
        )
        or (
            membership.kind is CompanyMembershipKind.MANY2ONE
            and len(observed or ()) > 1
        )
        or membership.issues
        != (
            (CompanySourceMembershipIssue.OUTSIDE_SELECTED_SOURCE_MEMBERSHIP,)
            if unmapped
            else ()
        )
    ):
        raise MigrationFoundationError("Company review source membership changed")
    expected_status = {
        CompanyLogicalIdentityStatus.BLOCKED: CompanyDestinationDirectStatus.IDENTITY_BLOCKED,
        CompanyLogicalIdentityStatus.MISSING: CompanyDestinationDirectStatus.NO_EXISTING_TARGET,
        CompanyLogicalIdentityStatus.MATCHED: CompanyDestinationDirectStatus.PARTIAL,
    }[identity.status]
    known = direct.requested_observed_company_ids
    unknown = direct.requested_unobserved_company_ids
    if (
        direct.status != expected_status
        or (
            direct.status is CompanyDestinationDirectStatus.IDENTITY_BLOCKED
            and (known is not None or unknown is not None)
        )
        or (
            direct.status is not CompanyDestinationDirectStatus.IDENTITY_BLOCKED
            and (
                known is None
                or unknown is None
                or set(known).intersection(unknown)
                or {*known, *unknown} != set(requested)
                or (
                    direct.status is CompanyDestinationDirectStatus.NO_EXISTING_TARGET
                    and known
                )
            )
        )
    ):
        raise MigrationFoundationError("Company review destination membership changed")


def _require_effect_coverage(review: CompanyLogicalValueReview) -> None:
    identity = review.identity.status
    contexts = {item.context_hash for item in review.identity.decisions}
    rules = {
        name: (kind, scope)
        for name, kind, scope in review.identity.origin.model.manifest.scalar_rules
    }
    coverage: dict[str, set[str]] = {name: set() for name in rules}
    scope_keys = set()
    for comparison, impact in zip(review.effects, review.impact.effects, strict=True):
        effect = comparison.effect
        key = (effect.field_name, effect.value_scope, effect.destination_scope_id)
        impact_key = (
            impact.field_name,
            impact.value_scope,
            impact.destination_scope_id,
        )
        if (
            key != impact_key
            or key in scope_keys
            or rules.get(effect.field_name)
            != (effect.field_type, effect.value_scope.value)
            or impact.status != _expected_impact(identity, effect.value_scope)
            or (effect.destination_scope_id is None)
            != (effect.value_scope is OdooCompanyValueScope.SHARED)
        ):
            raise MigrationFoundationError("Company review field scope changed")
        scope_keys.add(key)
        covered = set(effect.source_context_hashes)
        compared = tuple(
            key for item in comparison.comparisons for key in item.source_context_hashes
        )
        if (
            not covered
            or len(covered) != len(effect.source_context_hashes)
            or coverage[effect.field_name].intersection(covered)
            or set(compared) != covered
            or len(compared) != len(covered)
            or not _comparison_statuses_agree(identity, comparison, covered)
        ):
            raise MigrationFoundationError("Company review observations changed")
        coverage[effect.field_name].update(covered)
    if any(covered != contexts for covered in coverage.values()):
        raise MigrationFoundationError("Company review observations are incomplete")


def _expected_impact(
    identity: CompanyLogicalIdentityStatus,
    scope: OdooCompanyValueScope,
) -> CompanyDestinationEffectImpactStatus:
    if identity is CompanyLogicalIdentityStatus.BLOCKED:
        return CompanyDestinationEffectImpactStatus.IDENTITY_BLOCKED
    if identity is CompanyLogicalIdentityStatus.MISSING:
        return CompanyDestinationEffectImpactStatus.NO_EXISTING_TARGET
    return {
        OdooCompanyValueScope.SHARED: CompanyDestinationEffectImpactStatus.SHARED_SCOPE_UNPROVEN,
        OdooCompanyValueScope.ROOT_COMPANY: CompanyDestinationEffectImpactStatus.ROOT_SCOPE_UNPROVEN,
        OdooCompanyValueScope.COMPANY: CompanyDestinationEffectImpactStatus.COMPANY_CONTEXT_ONLY,
    }[scope]


def _comparison_statuses_agree(
    identity: CompanyLogicalIdentityStatus,
    comparison: CompanyScalarEffectComparison,
    covered: set[str],
) -> bool:
    allowed = (
        {CompanyScalarComparisonStatus.IDENTITY_BLOCKED}
        if identity is CompanyLogicalIdentityStatus.BLOCKED
        else {CompanyScalarComparisonStatus.TARGET_MISSING}
        if identity is CompanyLogicalIdentityStatus.MISSING
        else {
            CompanyScalarComparisonStatus.UNCHANGED,
            CompanyScalarComparisonStatus.DIFFERENT,
            CompanyScalarComparisonStatus.UNAVAILABLE,
        }
    )
    source_values = {
        key: _scalar(item.value)
        for item in comparison.effect.observations
        for key in item.source_context_hashes
    }
    if set(source_values) != covered or sum(
        len(item.source_context_hashes) for item in comparison.effect.observations
    ) != len(covered):
        return False
    observed = set()
    for item in comparison.comparisons:
        if item.status not in allowed or any(
            _scalar(item.source_value) != source_values[key]
            for key in item.source_context_hashes
        ):
            return False
        if item.status in (
            CompanyScalarComparisonStatus.UNCHANGED,
            CompanyScalarComparisonStatus.DIFFERENT,
        ):
            if item.unavailable_reason is not None or (
                (_scalar(item.source_value) == _scalar(item.destination_value))
                != (item.status is CompanyScalarComparisonStatus.UNCHANGED)
            ):
                return False
            observed.add(_scalar(item.destination_value))
        elif item.destination_value is not None:
            return False
    return comparison.inconsistent_destination_value == (len(observed) > 1)


def _scalar(value: CaptureScalar) -> CaptureScalar | tuple[str, str]:
    if isinstance(value, datetime):
        return ("datetime", value.isoformat())
    if isinstance(value, date):
        return ("date", value.isoformat())
    return value


def _effect_payload(comparison: CompanyScalarEffectComparison) -> object:
    """Hash typed values per observed effect without duplicating model manifests."""
    effect = comparison.effect
    return (
        effect.field_name,
        effect.field_type,
        effect.value_scope,
        effect.destination_scope_id,
        effect.source_context_hashes,
        tuple(
            (item.source_context_hashes, _scalar(item.value))
            for item in effect.observations
        ),
        effect.issues,
        tuple(
            (
                item.source_context_hashes,
                item.status,
                _scalar(item.source_value),
                _scalar(item.destination_value),
                item.unavailable_reason,
            )
            for item in comparison.comparisons
        ),
        comparison.inconsistent_destination_value,
    )


def company_review_comparison_hash(
    review: CompanyLogicalValueReview, destination_handling: str
) -> str:
    """Bind choices to the exact protected comparison and destination handling."""
    _require_review_bindings(review)
    origin = review.identity.origin
    model = origin.model
    manifest = model.manifest
    membership = review.membership
    return content_hash(
        {
            "contract": 1,
            "handling": destination_handling,
            "origin": (
                model.source_package_hash,
                model.acceptance_request_hash,
                manifest.scope_hash,
                manifest.plan_hash,
                manifest.snapshot_hash,
                manifest.model,
                manifest.dataset_id,
                manifest.odoo_major,
                origin.row_ordinal,
                origin.record_id,
                origin.write_date,
            ),
            "mapping_hash": review.source.mapping_hash,
            "identity": (
                review.identity.collapsed,
                tuple(asdict(item) for item in review.identity.decisions),
            ),
            "effects": tuple(_effect_payload(item) for item in review.effects),
            "membership": (
                membership.field_name,
                membership.kind,
                membership.observed_source_company_ids,
                tuple(asdict(item) for item in membership.mapped_memberships),
                membership.unmapped_source_company_ids,
                membership.issues,
            ),
            "impact": (
                review.impact.destination_record_id,
                asdict(review.impact.direct),
                tuple(asdict(item) for item in review.impact.effects),
            ),
        }
    )
