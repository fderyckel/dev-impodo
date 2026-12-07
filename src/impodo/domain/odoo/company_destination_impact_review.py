"""Review observed destination membership without claiming global impact coverage.

A singleton's direct company membership may be filtered by Odoo. Even a
verified discovery of every accessible active company proves neither full
record membership nor the full company hierarchy. This protected candidate
explains the evidence present, the effects that still need complete proof,
and the safe alternative of keeping a destination value. It authorizes no
mutation.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from impodo.domain.odoo.company_destination_values import (
    CompanyDestinationMembershipIssue,
    CompanyDestinationScalarRecord,
)
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityStatus,
    CompanyLogicalIdentityDecision,
    CompanyLogicalIdentityStatus,
)
from impodo.domain.odoo.company_group_membership_review import (
    CompanyMembershipKind,
    CompanySourceMembershipReview,
)
from impodo.domain.odoo.company_group_source_review import (
    CompanySourceValueEffect,
    CompanySourceValueReview,
)
from impodo.domain.odoo.company_projection_mapping import (
    CompanyMappedProjectionContext,
    CompanyProjectionMapping,
)
from impodo.domain.odoo.company_source_projection import CompanyRecordOrigin
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.project.foundation import MigrationFoundationError


class CompanyDestinationDirectStatus(StrEnum):
    """Describe the kind of membership evidence, not permission to change it."""

    NO_DECLARED_MEMBERSHIP = "NO_DECLARED_MEMBERSHIP"
    NO_EXISTING_TARGET = "NO_EXISTING_TARGET"
    IDENTITY_BLOCKED = "IDENTITY_BLOCKED"
    PARTIAL = "PARTIAL"


class CompanyDestinationMembershipContextStatus(StrEnum):
    """An omitted direct member is not proof that the record lacks membership."""

    MEMBER_OBSERVED = "MEMBER_OBSERVED"
    MEMBER_NOT_OBSERVED = "MEMBER_NOT_OBSERVED"
    UNAVAILABLE = "UNAVAILABLE"


class CompanyDestinationDirectIssue(StrEnum):
    """Actionable limitations or inconsistencies in restricted membership reads."""

    GLOBAL_MEMBERSHIP_INCOMPLETE = "GLOBAL_MEMBERSHIP_INCOMPLETE"
    DIRECT_OBSERVATION_UNAVAILABLE = "DIRECT_OBSERVATION_UNAVAILABLE"
    OUTSIDE_SELECTED_MEMBERSHIP_OBSERVED = "OUTSIDE_SELECTED_MEMBERSHIP_OBSERVED"
    INCONSISTENT_DIRECT_EVIDENCE = "INCONSISTENT_DIRECT_EVIDENCE"
    REQUESTED_MEMBERSHIP_NOT_OBSERVED = "REQUESTED_MEMBERSHIP_NOT_OBSERVED"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationMembershipContext:
    """One exact matched singleton's own member status and returned direct IDs."""

    source_context_hash: str
    destination_context_hash: str
    destination_company_id: int
    target_id: int
    status: CompanyDestinationMembershipContextStatus
    company_ids: tuple[int, ...] | None
    unavailable_reason: CompanyDestinationMembershipIssue | None


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationDirectMembershipReview:
    """Partial direct membership of the checked target, not record visibility."""

    field_name: str | None
    kind: CompanyMembershipKind | None
    status: CompanyDestinationDirectStatus
    contexts: tuple[CompanyDestinationMembershipContext, ...]
    observed_selected_company_ids: tuple[int, ...]
    observed_outside_company_ids: tuple[int, ...]
    requested_observed_company_ids: tuple[int, ...] | None
    requested_unobserved_company_ids: tuple[int, ...] | None
    issues: tuple[CompanyDestinationDirectIssue, ...]

    @property
    def global_membership_complete(self) -> bool:
        """Selected or all visible singleton reads cannot prove global coverage."""
        return False

    @property
    def requested_addition_candidate_ids(self) -> tuple[int, ...] | None:
        """Identify unobserved requested list members, never confirmed absences.

        A Many2one assignment is not a list addition. Missing or blocked
        identities have no checked existing target for an addition.
        """
        if (
            self.kind is not CompanyMembershipKind.MANY2MANY
            or self.status is not CompanyDestinationDirectStatus.PARTIAL
        ):
            return None
        return self.requested_unobserved_company_ids

    def __repr__(self) -> str:
        return "<CompanyDestinationDirectMembershipReview protected>"


class CompanyDestinationEffectImpactStatus(StrEnum):
    """Describe how much of a proposed field's target effect is bounded."""

    IDENTITY_BLOCKED = "IDENTITY_BLOCKED"
    NO_EXISTING_TARGET = "NO_EXISTING_TARGET"
    COMPANY_CONTEXT_ONLY = "COMPANY_CONTEXT_ONLY"
    SHARED_SCOPE_UNPROVEN = "SHARED_SCOPE_UNPROVEN"
    ROOT_SCOPE_UNPROVEN = "ROOT_SCOPE_UNPROVEN"


class CompanyDestinationEffectImpactIssue(StrEnum):
    """Explain why keeping a destination value or complete proof is required."""

    GLOBAL_EFFECT_COVERAGE_INCOMPLETE = "GLOBAL_EFFECT_COVERAGE_INCOMPLETE"
    OUTSIDE_DIRECT_MEMBERSHIP_OBSERVED = "OUTSIDE_DIRECT_MEMBERSHIP_OBSERVED"
    OUTSIDE_SHARED_IMPACT_POSSIBLE = "OUTSIDE_SHARED_IMPACT_POSSIBLE"
    OUTSIDE_ROOT_IMPACT_POSSIBLE = "OUTSIDE_ROOT_IMPACT_POSSIBLE"
    OUTSIDE_MEMBER_ROOT_UNKNOWN = "OUTSIDE_MEMBER_ROOT_UNKNOWN"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationEffectImpact:
    """Potential impact of the source effect's exact field and mapped scope.

    The outside hierarchy IDs are possible visibility effects only, never
    asserted direct members or complete affected companies. The caller uses
    comparable current values to determine whether a change is proposed.
    """

    field_name: str
    value_scope: OdooCompanyValueScope
    destination_scope_id: int | None
    status: CompanyDestinationEffectImpactStatus
    observed_outside_direct_company_ids: tuple[int, ...]
    potential_outside_hierarchy_company_ids: tuple[int, ...]
    outside_direct_unknown_root_company_ids: tuple[int, ...]
    issues: tuple[CompanyDestinationEffectImpactIssue, ...]

    @property
    def requires_external_scope_evidence(self) -> bool:
        """A changed shared/root value remains blocked without complete proof."""
        return self.status in (
            CompanyDestinationEffectImpactStatus.SHARED_SCOPE_UNPROVEN,
            CompanyDestinationEffectImpactStatus.ROOT_SCOPE_UNPROVEN,
        )

    def __repr__(self) -> str:
        return "<CompanyDestinationEffectImpact protected>"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationImpactReview:
    """Exact logical origin with direct membership and effect-aligned limitations."""

    origin: CompanyRecordOrigin
    mapping_hash: str
    destination_record_id: int | None
    direct: CompanyDestinationDirectMembershipReview
    effects: tuple[CompanyDestinationEffectImpact, ...]

    @property
    def existing_target(self) -> bool:
        """Only an unblocked logical match proposes an existing target."""
        return self.destination_record_id is not None

    def __repr__(self) -> str:
        return "<CompanyDestinationImpactReview protected>"


def _membership_context(
    context: CompanyMappedProjectionContext,
    target_id: int,
    record: CompanyDestinationScalarRecord | None,
    membership: CompanySourceMembershipReview,
) -> CompanyDestinationMembershipContext:
    """Estimate no absence when a snapshot omits, filters, or cannot read a field."""
    observation = record.membership if record is not None else None
    if observation is not None and (
        observation.field_name != membership.field_name
        or observation.kind != membership.kind
    ):
        raise MigrationFoundationError("Destination membership field evidence changed")
    members = observation.company_ids if observation is not None else None
    company_id = context.destination_company.company_id
    status = (
        CompanyDestinationMembershipContextStatus.UNAVAILABLE
        if members is None
        else CompanyDestinationMembershipContextStatus.MEMBER_OBSERVED
        if company_id in members
        else CompanyDestinationMembershipContextStatus.MEMBER_NOT_OBSERVED
    )
    return CompanyDestinationMembershipContext(
        context.source.context_hash,
        context.destination_context_hash,
        company_id,
        target_id,
        status,
        members,
        observation.unavailable_reason if observation is not None else None,
    )


def _review_direct(
    identity: CompanyLogicalIdentityDecision,
    membership: CompanySourceMembershipReview,
    contexts: tuple[CompanyDestinationMembershipContext, ...],
    selected_ids: frozenset[int],
) -> CompanyDestinationDirectMembershipReview:
    """Retain positive observations; never turn an omitted member into a deletion."""
    status = (
        CompanyDestinationDirectStatus.NO_DECLARED_MEMBERSHIP
        if membership.field_name is None
        else CompanyDestinationDirectStatus.IDENTITY_BLOCKED
        if identity.status is CompanyLogicalIdentityStatus.BLOCKED
        else CompanyDestinationDirectStatus.NO_EXISTING_TARGET
        if identity.status is CompanyLogicalIdentityStatus.MISSING
        else CompanyDestinationDirectStatus.PARTIAL
    )
    # Do not aggregate memberships of different targets into a blocked identity.
    observed = (
        {member for item in contexts for member in (item.company_ids or ())}
        if status is CompanyDestinationDirectStatus.PARTIAL
        else set()
    )
    requested = membership.requested_destination_company_ids
    comparable = (
        requested is not None
        and status is not CompanyDestinationDirectStatus.IDENTITY_BLOCKED
    )
    observed_requested = (
        tuple(sorted(set(requested or ()) & observed)) if comparable else None
    )
    unobserved_requested = (
        tuple(sorted(set(requested or ()) - observed)) if comparable else None
    )
    outside = tuple(sorted(observed - selected_ids))
    issues = []
    if status is CompanyDestinationDirectStatus.PARTIAL:
        issues.append(CompanyDestinationDirectIssue.GLOBAL_MEMBERSHIP_INCOMPLETE)
        if any(item.company_ids is None for item in contexts):
            issues.append(CompanyDestinationDirectIssue.DIRECT_OBSERVATION_UNAVAILABLE)
        if outside:
            issues.append(
                CompanyDestinationDirectIssue.OUTSIDE_SELECTED_MEMBERSHIP_OBSERVED
            )
        if _inconsistent_direct_evidence(membership.kind, observed, contexts):
            issues.append(CompanyDestinationDirectIssue.INCONSISTENT_DIRECT_EVIDENCE)
        if unobserved_requested:
            issues.append(
                CompanyDestinationDirectIssue.REQUESTED_MEMBERSHIP_NOT_OBSERVED
            )
    return CompanyDestinationDirectMembershipReview(
        membership.field_name,
        membership.kind,
        status,
        contexts,
        tuple(sorted(observed & selected_ids)),
        outside,
        observed_requested,
        unobserved_requested,
        tuple(issues),
    )


def _inconsistent_direct_evidence(
    kind: CompanyMembershipKind | None,
    observed: set[int],
    contexts: tuple[CompanyDestinationMembershipContext, ...],
) -> bool:
    # Two different positive Many2one IDs cannot describe one stable assignment.
    # Membership returned elsewhere but omitted by its own singleton is also
    # suspect. It may be filtering rather than a changed record, so do not
    # interpret this mismatch as an authoritative negative finding.
    return (kind is CompanyMembershipKind.MANY2ONE and len(observed) > 1) or any(
        item.destination_company_id in observed
        and item.status is CompanyDestinationMembershipContextStatus.MEMBER_NOT_OBSERVED
        for item in contexts
    )


class CompanyDestinationImpactReviewer:
    """Bind a group once; examine only each record's observed contexts and effects."""

    def __init__(self, mapping: CompanyProjectionMapping) -> None:
        self._mapping = mapping
        self._selected_ids = frozenset(
            item.destination_company.company_id for item in mapping.contexts
        )
        self._roots = {
            entry.company.company_id: entry.root_company_id
            for entry in mapping.destination_choice.discovery.companies
        }
        self._outside_hierarchy = tuple(sorted(set(self._roots) - self._selected_ids))
        by_root: dict[int, list[int]] = defaultdict(list)
        for company_id in self._outside_hierarchy:
            by_root[self._roots[company_id]].append(company_id)
        self._outside_by_root = {key: tuple(ids) for key, ids in by_root.items()}

    def review(
        self,
        identity: CompanyLogicalIdentityDecision,
        source: CompanySourceValueReview,
        membership: CompanySourceMembershipReview,
        records: Mapping[str, CompanyDestinationScalarRecord],
    ) -> CompanyDestinationImpactReview:
        """Review current membership and shared/root risk for a protected record."""
        self._require_binding(identity, source, membership)
        contexts = self._membership_contexts(identity, membership, records)
        direct = _review_direct(identity, membership, contexts, self._selected_ids)
        known_by_root: dict[int, list[int]] = defaultdict(list)
        unknown = []
        for member in direct.observed_outside_company_ids:
            root = self._roots.get(member)
            if root is None:
                unknown.append(member)
            else:
                known_by_root[root].append(member)
        observed_by_root = {key: tuple(ids) for key, ids in known_by_root.items()}
        unknown_roots = tuple(unknown)
        effects = tuple(
            self._effect_impact(
                identity.status, effect, direct, observed_by_root, unknown_roots
            )
            for effect in source.effects
        )
        return CompanyDestinationImpactReview(
            identity.origin,
            self._mapping.content_hash,
            identity.destination_record_id,
            direct,
            effects,
        )

    def _require_binding(
        self,
        identity: CompanyLogicalIdentityDecision,
        source: CompanySourceValueReview,
        membership: CompanySourceMembershipReview,
    ) -> None:
        mapping = self._mapping
        model = identity.origin.model
        if (
            source.origin != identity.origin
            or membership.origin != identity.origin
            or source.mapping_hash != mapping.content_hash
            or membership.mapping_hash != mapping.content_hash
            or model.manifest.scope_hash != mapping.source_scope_hash
            or model.source_package_hash != mapping.source_package_hash
            or model.acceptance_request_hash != mapping.acceptance_request_hash
            or membership.field_name != model.manifest.membership_field
            or (membership.field_name is None) != (membership.kind is None)
            or (
                membership.kind is not None
                and (membership.field_name, membership.kind.value, "res.company")
                not in tuple(rule[:3] for rule in model.manifest.relationship_rules)
            )
        ):
            raise MigrationFoundationError("Company destination impact binding changed")
        visible = {item.context_hash for item in identity.decisions}
        for claim in membership.mapped_memberships:
            context = mapping.context_for(claim.source_context_hash)
            if (
                claim.source_context_hash not in visible
                or claim.source_company_id != context.source.company_id
                or claim.destination_company_id
                != context.destination_company.company_id
                or claim.destination_context_hash != context.destination_context_hash
            ):
                raise MigrationFoundationError(
                    "Company destination membership mapping changed"
                )
        rules = {
            name: (kind, scope) for name, kind, scope in model.manifest.scalar_rules
        }
        for effect in source.effects:
            if (
                rules.get(effect.field_name)
                != (effect.field_type, effect.value_scope.value)
                or not effect.source_context_hashes
                or not set(effect.source_context_hashes) <= visible
                or any(
                    self._scope_id(effect, context) != effect.destination_scope_id
                    for context in effect.source_context_hashes
                )
            ):
                raise MigrationFoundationError(
                    "Company destination effect scope changed"
                )

    def _scope_id(
        self, effect: CompanySourceValueEffect, context_hash: str
    ) -> int | None:
        context = self._mapping.context_for(context_hash)
        if effect.value_scope is OdooCompanyValueScope.ROOT_COMPANY:
            return context.destination_root_company_id
        if effect.value_scope is OdooCompanyValueScope.COMPANY:
            return context.destination_company.company_id
        return None

    def _membership_contexts(
        self,
        identity: CompanyLogicalIdentityDecision,
        membership: CompanySourceMembershipReview,
        records: Mapping[str, CompanyDestinationScalarRecord],
    ) -> tuple[CompanyDestinationMembershipContext, ...]:
        matched = {
            decision.context_hash: decision.destination_record_id
            for decision in identity.decisions
            if decision.status is CompanyContextIdentityStatus.MATCHED
        }
        model = identity.origin.model.manifest
        for context_hash, record in records.items():
            if (
                record.target_id != matched.get(context_hash)
                or record.model != model.model
                or record.dataset_id != model.dataset_id
                or record.source_context_hash != context_hash
                or record.mapping_hash != self._mapping.content_hash
                or record.destination_context_hash
                != self._mapping.context_for(context_hash).destination_context_hash
                or (membership.field_name is None and record.membership is not None)
            ):
                raise MigrationFoundationError(
                    "Company destination impact target changed"
                )
        if membership.field_name is None:
            return ()
        return tuple(
            _membership_context(
                self._mapping.context_for(key), target, records.get(key), membership
            )
            for key, target in matched.items()
            if target is not None
        )

    def _effect_impact(
        self,
        identity_status: CompanyLogicalIdentityStatus,
        effect: CompanySourceValueEffect,
        direct: CompanyDestinationDirectMembershipReview,
        known_by_root: Mapping[int, tuple[int, ...]],
        unknown_root: tuple[int, ...],
    ) -> CompanyDestinationEffectImpact:
        status = (
            CompanyDestinationEffectImpactStatus.IDENTITY_BLOCKED
            if identity_status is CompanyLogicalIdentityStatus.BLOCKED
            else CompanyDestinationEffectImpactStatus.NO_EXISTING_TARGET
            if identity_status is CompanyLogicalIdentityStatus.MISSING
            else CompanyDestinationEffectImpactStatus.SHARED_SCOPE_UNPROVEN
            if effect.value_scope is OdooCompanyValueScope.SHARED
            else CompanyDestinationEffectImpactStatus.ROOT_SCOPE_UNPROVEN
            if effect.value_scope is OdooCompanyValueScope.ROOT_COMPANY
            else CompanyDestinationEffectImpactStatus.COMPANY_CONTEXT_ONLY
        )
        known = potential = unknown = ()
        issues = []
        if status in (
            CompanyDestinationEffectImpactStatus.SHARED_SCOPE_UNPROVEN,
            CompanyDestinationEffectImpactStatus.ROOT_SCOPE_UNPROVEN,
        ):
            issues.append(
                CompanyDestinationEffectImpactIssue.GLOBAL_EFFECT_COVERAGE_INCOMPLETE
            )
        if status is CompanyDestinationEffectImpactStatus.SHARED_SCOPE_UNPROVEN:
            known = direct.observed_outside_company_ids
            potential = self._outside_hierarchy
            if potential:
                issues.append(
                    CompanyDestinationEffectImpactIssue.OUTSIDE_SHARED_IMPACT_POSSIBLE
                )
        elif status is CompanyDestinationEffectImpactStatus.ROOT_SCOPE_UNPROVEN:
            root = effect.destination_scope_id
            if root is None:
                raise MigrationFoundationError(
                    "Company destination root effect changed"
                )
            known = known_by_root.get(root, ())
            potential = self._outside_by_root.get(root, ())
            unknown = unknown_root
            if potential:
                issues.append(
                    CompanyDestinationEffectImpactIssue.OUTSIDE_ROOT_IMPACT_POSSIBLE
                )
            if unknown:
                issues.append(
                    CompanyDestinationEffectImpactIssue.OUTSIDE_MEMBER_ROOT_UNKNOWN
                )
        if known:
            issues.append(
                CompanyDestinationEffectImpactIssue.OUTSIDE_DIRECT_MEMBERSHIP_OBSERVED
            )
        return CompanyDestinationEffectImpact(
            effect.field_name,
            effect.value_scope,
            effect.destination_scope_id,
            status,
            known,
            potential,
            unknown,
            tuple(issues),
        )
