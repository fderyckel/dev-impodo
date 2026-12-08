"""Protected logical review intentions over verified company comparisons.

These decisions describe what could be reviewed for a future transfer. They
neither authorize a write nor turn an incomplete destination observation into
an assignment, mutation, or equality claim.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum

from impodo.domain.odoo.company_destination_impact_review import (
    CompanyDestinationDirectIssue,
    CompanyDestinationDirectStatus,
    CompanyDestinationEffectImpact,
    CompanyDestinationEffectImpactStatus,
)
from impodo.domain.odoo.company_group_identity import CompanyLogicalIdentityStatus
from impodo.domain.odoo.company_group_membership_review import CompanyMembershipKind
from impodo.domain.odoo.company_group_review_evidence import (
    company_review_comparison_hash,
)
from impodo.domain.odoo.company_group_value_review import (
    CompanyLogicalValueReview,
    CompanyScalarComparisonStatus,
    CompanyScalarEffectComparison,
)
from impodo.domain.odoo.company_source_projection import CompanyRecordOrigin
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.project.foundation import MigrationFoundationError, require_hash
from impodo.domain.serialization import content_hash
from impodo.domain.workspace.destination_matching import (
    DESTINATION_CREATE_ONLY_HANDLINGS,
    DESTINATION_HANDLINGS,
    DESTINATION_HIERARCHY_UPDATE_HANDLINGS,
    DESTINATION_NO_WRITE_HANDLINGS,
)


class CompanyLogicalReviewStatus(StrEnum):
    """One logical-record intention, not a write or approval classification."""

    BLOCKED = "BLOCKED"
    REUSE = "REUSE"
    UNCHANGED = "UNCHANGED"
    UPDATE_CANDIDATE = "UPDATE_CANDIDATE"
    CREATE_CANDIDATE = "CREATE_CANDIDATE"


class CompanyReviewEffectAction(StrEnum):
    """Disposition of one scalar effect in the reviewed group."""

    BLOCKED = "BLOCKED"
    KEEP_DESTINATION = "KEEP_DESTINATION"
    UNCHANGED = "UNCHANGED"
    UPDATE_CANDIDATE = "UPDATE_CANDIDATE"
    CREATE_CANDIDATE = "CREATE_CANDIDATE"


class CompanyReviewMembershipAction(StrEnum):
    """Membership review never replaces or removes an existing assignment."""

    NOT_DECLARED = "NOT_DECLARED"
    BLOCKED = "BLOCKED"
    KEEP_DESTINATION = "KEEP_DESTINATION"
    PRESERVE_OBSERVED = "PRESERVE_OBSERVED"
    CREATE_CANDIDATE = "CREATE_CANDIDATE"


class CompanyReviewIssue(StrEnum):
    """Why an intended effect cannot enter the next review phase."""

    IDENTITY_BLOCKED = "IDENTITY_BLOCKED"
    DESTINATION_REQUIRED_EXISTING = "DESTINATION_REQUIRED_EXISTING"
    SOURCE_EFFECT_UNRESOLVED = "SOURCE_EFFECT_UNRESOLVED"
    DESTINATION_SCALAR_UNAVAILABLE = "DESTINATION_SCALAR_UNAVAILABLE"
    DESTINATION_SCALAR_INCONSISTENT = "DESTINATION_SCALAR_INCONSISTENT"
    SHARED_IMPACT_UNPROVEN = "SHARED_IMPACT_UNPROVEN"
    ROOT_IMPACT_UNPROVEN = "ROOT_IMPACT_UNPROVEN"
    SOURCE_MEMBERSHIP_UNMAPPED = "SOURCE_MEMBERSHIP_UNMAPPED"
    DESTINATION_MEMBERSHIP_UNAVAILABLE = "DESTINATION_MEMBERSHIP_UNAVAILABLE"
    DESTINATION_MEMBERSHIP_INCONSISTENT = "DESTINATION_MEMBERSHIP_INCONSISTENT"
    MEMBERSHIP_ADDITION_UNQUALIFIED = "MEMBERSHIP_ADDITION_UNQUALIFIED"
    MEMBERSHIP_REASSIGNMENT_UNQUALIFIED = "MEMBERSHIP_REASSIGNMENT_UNQUALIFIED"
    MEMBERSHIP_DIFFERENCE_REQUIRES_KEEP = "MEMBERSHIP_DIFFERENCE_REQUIRES_KEEP"
    CREATE_MEMBERSHIP_NOT_EXPLICIT = "CREATE_MEMBERSHIP_NOT_EXPLICIT"
    CREATE_ROOT_MEMBERSHIP_UNPROVEN = "CREATE_ROOT_MEMBERSHIP_UNPROVEN"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyReviewKeepChoices:
    """Explicit no-mutation choices bound to one exact comparison and handling."""

    comparison_hash: str
    keep_effect_keys: tuple[str, ...] = ()
    keep_membership: bool = False

    def __post_init__(self) -> None:
        if (
            not isinstance(self.comparison_hash, str)
            or not isinstance(self.keep_effect_keys, tuple)
            or any(not isinstance(key, str) for key in self.keep_effect_keys)
            or len(set(self.keep_effect_keys)) != len(self.keep_effect_keys)
            or type(self.keep_membership) is not bool
        ):
            raise MigrationFoundationError("Company keep choices are invalid")
        require_hash(self.comparison_hash, "company_comparison_hash")
        for key in self.keep_effect_keys:
            require_hash(key, "company_effect_key")
        object.__setattr__(
            self, "keep_effect_keys", tuple(sorted(self.keep_effect_keys))
        )

    def __repr__(self) -> str:
        return "<CompanyReviewKeepChoices protected>"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyReviewEffectDecision:
    """One opaque selection key and its protected comparison disposition."""

    effect_key: str
    comparison: CompanyScalarEffectComparison
    action: CompanyReviewEffectAction
    issues: tuple[CompanyReviewIssue, ...] = ()

    def __repr__(self) -> str:
        return "<CompanyReviewEffectDecision protected>"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyReviewMembershipDecision:
    """Preservation intention or selected direct members of a new target only."""

    action: CompanyReviewMembershipAction
    issues: tuple[CompanyReviewIssue, ...] = ()
    create_company_ids: tuple[int, ...] | None = None

    def __repr__(self) -> str:
        return "<CompanyReviewMembershipDecision protected>"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyLogicalReviewDecision:
    """A protected, repeatably derived candidate; never a row write plan."""

    origin: CompanyRecordOrigin
    comparison_hash: str
    decision_hash: str
    destination_handling: str
    status: CompanyLogicalReviewStatus
    effects: tuple[CompanyReviewEffectDecision, ...]
    membership: CompanyReviewMembershipDecision
    issues: tuple[CompanyReviewIssue, ...]
    keep_choices: CompanyReviewKeepChoices

    def __repr__(self) -> str:
        return "<CompanyLogicalReviewDecision protected>"

    @property
    def has_blocking_issues(self) -> bool:
        """A non-blocked candidate still needs group review and write assurance."""
        return self.status is CompanyLogicalReviewStatus.BLOCKED


def review_company_logical_decision(
    review: CompanyLogicalValueReview,
    destination_handling: str,
    *,
    choices: CompanyReviewKeepChoices | None = None,
) -> CompanyLogicalReviewDecision:
    """Review effects without discarding unobserved membership or global risks."""
    if (
        destination_handling not in DESTINATION_HANDLINGS
        or destination_handling in DESTINATION_HIERARCHY_UPDATE_HANDLINGS
    ):
        raise MigrationFoundationError("Company review destination handling is invalid")
    comparison_hash = company_review_comparison_hash(review, destination_handling)
    keys = tuple(
        content_hash((comparison_hash, ordinal))
        for ordinal in range(len(review.effects))
    )
    checked = (
        choices if choices is not None else CompanyReviewKeepChoices(comparison_hash)
    )
    if checked.comparison_hash != comparison_hash or not set(
        checked.keep_effect_keys
    ) <= set(keys):
        raise MigrationFoundationError("Company keep choices are stale or unknown")
    if checked.keep_membership and review.membership.field_name is None:
        raise MigrationFoundationError("Company membership is not declared")
    identity_status = review.identity.status
    if identity_status is CompanyLogicalIdentityStatus.MISSING and (
        checked.keep_effect_keys or checked.keep_membership
    ):
        raise MigrationFoundationError(
            "A missing destination record has no values to keep"
        )

    keeps = frozenset(checked.keep_effect_keys)
    reuse = destination_handling in (
        DESTINATION_NO_WRITE_HANDLINGS | DESTINATION_CREATE_ONLY_HANDLINGS
    )
    requires_existing = destination_handling in DESTINATION_NO_WRITE_HANDLINGS
    effects = tuple(
        _review_effect(
            key,
            effect,
            impact,
            identity_status,
            key in keeps or reuse,
            requires_existing,
        )
        for key, effect, impact in zip(
            keys, review.effects, review.impact.effects, strict=True
        )
    )
    membership = _review_membership(
        review, checked.keep_membership or reuse, requires_existing
    )
    issues = {issue for effect in effects for issue in effect.issues}
    issues.update(membership.issues)
    if identity_status is CompanyLogicalIdentityStatus.BLOCKED:
        issues.add(CompanyReviewIssue.IDENTITY_BLOCKED)
    if identity_status is CompanyLogicalIdentityStatus.MISSING and requires_existing:
        issues.add(CompanyReviewIssue.DESTINATION_REQUIRED_EXISTING)
    issue_tuple = tuple(sorted(issues))
    status = _logical_status(identity_status, reuse, effects, membership, issue_tuple)
    decision_hash = content_hash(
        {
            "comparison_hash": comparison_hash,
            "keep_effect_keys": checked.keep_effect_keys,
            "keep_membership": checked.keep_membership,
            "status": status,
            "effects": tuple(
                (effect.effect_key, effect.action, effect.issues) for effect in effects
            ),
            "membership": asdict(membership),
            "issues": issue_tuple,
        }
    )
    return CompanyLogicalReviewDecision(
        review.identity.origin,
        comparison_hash,
        decision_hash,
        destination_handling,
        status,
        effects,
        membership,
        issue_tuple,
        checked,
    )


def _logical_status(
    identity: CompanyLogicalIdentityStatus,
    reuse: bool,
    effects: tuple[CompanyReviewEffectDecision, ...],
    membership: CompanyReviewMembershipDecision,
    issues: tuple[CompanyReviewIssue, ...],
) -> CompanyLogicalReviewStatus:
    if issues:
        return CompanyLogicalReviewStatus.BLOCKED
    if identity is CompanyLogicalIdentityStatus.MISSING:
        return CompanyLogicalReviewStatus.CREATE_CANDIDATE
    if any(
        effect.action is CompanyReviewEffectAction.UPDATE_CANDIDATE
        for effect in effects
    ):
        return CompanyLogicalReviewStatus.UPDATE_CANDIDATE
    if (
        reuse
        or membership.action is CompanyReviewMembershipAction.KEEP_DESTINATION
        or any(
            effect.action is CompanyReviewEffectAction.KEEP_DESTINATION
            for effect in effects
        )
    ):
        return CompanyLogicalReviewStatus.REUSE
    return CompanyLogicalReviewStatus.UNCHANGED


def _review_effect(
    key: str,
    comparison: CompanyScalarEffectComparison,
    impact: CompanyDestinationEffectImpact,
    identity_status: CompanyLogicalIdentityStatus,
    keep: bool,
    requires_existing: bool,
) -> CompanyReviewEffectDecision:
    issues = []
    if identity_status is CompanyLogicalIdentityStatus.BLOCKED:
        issues.append(CompanyReviewIssue.IDENTITY_BLOCKED)
    elif identity_status is CompanyLogicalIdentityStatus.MISSING and requires_existing:
        issues.append(CompanyReviewIssue.DESTINATION_REQUIRED_EXISTING)
    elif identity_status is CompanyLogicalIdentityStatus.MATCHED and keep:
        return CompanyReviewEffectDecision(
            key, comparison, CompanyReviewEffectAction.KEEP_DESTINATION
        )
    elif comparison.effect.issues or len(comparison.effect.observations) != 1:
        issues.append(CompanyReviewIssue.SOURCE_EFFECT_UNRESOLVED)
    if issues:
        return CompanyReviewEffectDecision(
            key, comparison, CompanyReviewEffectAction.BLOCKED, tuple(issues)
        )
    if identity_status is CompanyLogicalIdentityStatus.MISSING:
        return CompanyReviewEffectDecision(
            key, comparison, CompanyReviewEffectAction.CREATE_CANDIDATE
        )

    statuses = {item.status for item in comparison.comparisons}
    if CompanyScalarComparisonStatus.UNAVAILABLE in statuses:
        issues.append(CompanyReviewIssue.DESTINATION_SCALAR_UNAVAILABLE)
    if comparison.inconsistent_destination_value:
        issues.append(CompanyReviewIssue.DESTINATION_SCALAR_INCONSISTENT)
    if CompanyScalarComparisonStatus.DIFFERENT in statuses:
        if impact.status is CompanyDestinationEffectImpactStatus.SHARED_SCOPE_UNPROVEN:
            issues.append(CompanyReviewIssue.SHARED_IMPACT_UNPROVEN)
        elif impact.status is CompanyDestinationEffectImpactStatus.ROOT_SCOPE_UNPROVEN:
            issues.append(CompanyReviewIssue.ROOT_IMPACT_UNPROVEN)
    action = (
        CompanyReviewEffectAction.BLOCKED
        if issues
        else CompanyReviewEffectAction.UPDATE_CANDIDATE
        if CompanyScalarComparisonStatus.DIFFERENT in statuses
        else CompanyReviewEffectAction.UNCHANGED
    )
    return CompanyReviewEffectDecision(key, comparison, action, tuple(issues))


def _review_membership(
    review: CompanyLogicalValueReview,
    keep: bool,
    requires_existing: bool,
) -> CompanyReviewMembershipDecision:
    membership = review.membership
    identity = review.identity.status
    if membership.field_name is None:
        if identity is CompanyLogicalIdentityStatus.MISSING and any(
            item.effect.value_scope is OdooCompanyValueScope.ROOT_COMPANY
            for item in review.effects
        ):
            return CompanyReviewMembershipDecision(
                CompanyReviewMembershipAction.BLOCKED,
                (CompanyReviewIssue.CREATE_ROOT_MEMBERSHIP_UNPROVEN,),
            )
        return CompanyReviewMembershipDecision(
            CompanyReviewMembershipAction.NOT_DECLARED
        )
    if identity is CompanyLogicalIdentityStatus.BLOCKED:
        return CompanyReviewMembershipDecision(
            CompanyReviewMembershipAction.BLOCKED,
            (CompanyReviewIssue.IDENTITY_BLOCKED,),
        )
    if identity is CompanyLogicalIdentityStatus.MISSING:
        return _review_create_membership(review, requires_existing)
    if keep:
        return CompanyReviewMembershipDecision(
            CompanyReviewMembershipAction.KEEP_DESTINATION
        )

    direct = review.impact.direct
    requested = frozenset(membership.requested_destination_company_ids or ())
    issues = []
    if membership.issues or membership.unmapped_source_company_ids:
        issues.append(CompanyReviewIssue.SOURCE_MEMBERSHIP_UNMAPPED)
    if (
        direct.status is not CompanyDestinationDirectStatus.PARTIAL
        or CompanyDestinationDirectIssue.DIRECT_OBSERVATION_UNAVAILABLE in direct.issues
    ):
        issues.append(CompanyReviewIssue.DESTINATION_MEMBERSHIP_UNAVAILABLE)
    if CompanyDestinationDirectIssue.INCONSISTENT_DIRECT_EVIDENCE in direct.issues:
        issues.append(CompanyReviewIssue.DESTINATION_MEMBERSHIP_INCONSISTENT)
    if direct.requested_unobserved_company_ids:
        issues.append(
            CompanyReviewIssue.MEMBERSHIP_ADDITION_UNQUALIFIED
            if membership.kind is CompanyMembershipKind.MANY2MANY
            else CompanyReviewIssue.MEMBERSHIP_REASSIGNMENT_UNQUALIFIED
        )
    extra = set(direct.observed_selected_company_ids) - requested
    if membership.kind is CompanyMembershipKind.MANY2ONE:
        extra.update(set(direct.observed_outside_company_ids) - requested)
    if extra:
        issues.append(CompanyReviewIssue.MEMBERSHIP_DIFFERENCE_REQUIRES_KEEP)
    return CompanyReviewMembershipDecision(
        CompanyReviewMembershipAction.BLOCKED
        if issues
        else CompanyReviewMembershipAction.PRESERVE_OBSERVED,
        tuple(issues),
    )


def _review_create_membership(
    review: CompanyLogicalValueReview,
    requires_existing: bool,
) -> CompanyReviewMembershipDecision:
    membership = review.membership
    requested = membership.requested_destination_company_ids or ()
    issues = []
    if requires_existing:
        issues.append(CompanyReviewIssue.DESTINATION_REQUIRED_EXISTING)
    if membership.issues or membership.unmapped_source_company_ids:
        issues.append(CompanyReviewIssue.SOURCE_MEMBERSHIP_UNMAPPED)
    if not requested or (
        membership.kind is CompanyMembershipKind.MANY2ONE and len(requested) != 1
    ):
        issues.append(CompanyReviewIssue.CREATE_MEMBERSHIP_NOT_EXPLICIT)
    claimed_contexts = {
        claim.source_context_hash for claim in membership.mapped_memberships
    }
    if any(
        item.effect.value_scope is OdooCompanyValueScope.ROOT_COMPANY
        and not claimed_contexts.intersection(item.effect.source_context_hashes)
        for item in review.effects
    ):
        issues.append(CompanyReviewIssue.CREATE_ROOT_MEMBERSHIP_UNPROVEN)
    return CompanyReviewMembershipDecision(
        CompanyReviewMembershipAction.BLOCKED
        if issues
        else CompanyReviewMembershipAction.CREATE_CANDIDATE,
        tuple(issues),
        None if issues else tuple(sorted(requested)),
    )
