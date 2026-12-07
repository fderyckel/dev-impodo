"""Derive partial direct membership claims from an authenticated company capture.

Visibility, ancestry and direct membership are separate facts. This candidate
retains only observed membership and explicit reviewed destination mappings;
it does not establish complete source or destination coverage, plan a removal,
or authorize membership changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from impodo.domain.odoo.company import odoo_company_context_hash
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_scoped_capture import CompanyRelationshipValues
from impodo.domain.odoo.company_source_projection import (
    CompanyLogicalRecord,
    CompanyRecordOrigin,
)
from impodo.domain.odoo.company_transfer import OdooCompanyTransferScopeError
from impodo.domain.odoo_source_capture import OdooCaptureRelationshipColumn
from impodo.domain.project.foundation import MigrationFoundationError


class CompanyMembershipKind(StrEnum):
    """Keep a single-company assignment distinct from a membership list."""

    MANY2ONE = "many2one"
    MANY2MANY = "many2many"


class CompanySourceMembershipIssue(StrEnum):
    """Report observed membership that this migration cannot preserve."""

    OUTSIDE_SELECTED_SOURCE_MEMBERSHIP = "OUTSIDE_SELECTED_SOURCE_MEMBERSHIP"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyMappedMembershipClaim:
    """One observed direct member and its explicitly mapped destination."""

    source_company_id: int
    source_context_hash: str
    destination_company_id: int
    destination_context_hash: str


@dataclass(frozen=True, slots=True, repr=False)
class CompanySourceMembershipReview:
    """Protected partial source evidence for later destination review.

    None means the model declares no direct membership field; an empty tuple
    means a declared field was observed blank. Neither asserts global coverage.
    Mapped claims are not evidence that a destination lacks those memberships.
    """

    origin: CompanyRecordOrigin
    mapping_hash: str
    field_name: str | None
    kind: CompanyMembershipKind | None
    observed_source_company_ids: tuple[int, ...] | None
    mapped_memberships: tuple[CompanyMappedMembershipClaim, ...]
    unmapped_source_company_ids: tuple[int, ...]
    issues: tuple[CompanySourceMembershipIssue, ...]

    @property
    def requested_destination_company_ids(self) -> tuple[int, ...] | None:
        """Return only selected mapped claims, never a removal/clear command."""
        if self.field_name is None:
            return None
        return tuple(item.destination_company_id for item in self.mapped_memberships)

    @property
    def requested_addition_ids(self) -> tuple[int, ...] | None:
        """Return candidate list members to review, not confirmed additions.

        A Many2one assignment is not a list operation. In particular this
        contract cannot replace an existing Many2one destination company.
        """
        if self.kind is not CompanyMembershipKind.MANY2MANY:
            return None
        return self.requested_destination_company_ids

    @property
    def global_source_membership_complete(self) -> bool:
        """A restricted source capture cannot prove global membership."""
        return False

    @property
    def destination_membership_complete(self) -> bool:
        """Source evidence proves no destination membership completeness."""
        return False

    @property
    def destination_root_impact_complete(self) -> bool:
        """Source evidence proves no destination root/branch effect coverage."""
        return False


def _membership_ids(
    relationships: CompanyRelationshipValues,
    field_name: str,
    kind: CompanyMembershipKind,
) -> tuple[int, ...]:
    ids = dict(relationships).get(field_name)
    if ids is None:
        raise MigrationFoundationError("Company membership observation is missing")
    # Use the shared relationship-origin shape, rather than treating Many2many
    # as an ordinary Many2one match scope or coercing a missing field to blank.
    return OdooCaptureRelationshipColumn(
        field_name, kind.value, "res.company", (ids,)
    ).values[0]


def _membership_kind(
    logical: CompanyLogicalRecord, field_name: str
) -> CompanyMembershipKind:
    rules = tuple(
        (kind, relation)
        for name, kind, relation, _ in logical.model.manifest.relationship_rules
        if name == field_name
    )
    if (
        len(rules) != 1
        or rules[0][1] != "res.company"
        or rules[0][0]
        not in (
            CompanyMembershipKind.MANY2ONE,
            CompanyMembershipKind.MANY2MANY,
        )
    ):
        raise MigrationFoundationError(
            "Company membership field has no qualified relationship"
        )
    return CompanyMembershipKind(rules[0][0])


def _member_claims(
    logical: CompanyLogicalRecord,
    mapping: CompanyProjectionMapping,
    field_name: str,
    kind: CompanyMembershipKind,
    broad_ids: tuple[int, ...],
) -> tuple[tuple[CompanyMappedMembershipClaim, ...], tuple[int, ...]]:
    broad_members = frozenset(broad_ids)
    mapped_members: dict[int, CompanyMappedMembershipClaim] = {}
    for record in logical.visible_records():
        context = record.context
        mapped = mapping.context_for(context.context_hash)
        if mapped.source != context:
            raise MigrationFoundationError("Company membership context changed")
        members = frozenset(_membership_ids(record.relationships, field_name, kind))
        self_membership = context.company_id in members
        if not members <= broad_members or self_membership != (
            context.company_id in broad_members
        ):
            raise MigrationFoundationError("Company membership observations disagree")
        # Other members may be filtered out of this singleton read. Visibility
        # alone never implies direct membership (for example, a branch).
        if self_membership:
            mapped_members[context.company_id] = CompanyMappedMembershipClaim(
                context.company_id,
                context.context_hash,
                mapped.destination_company.company_id,
                mapped.destination_context_hash,
            )
    unmapped = []
    for member in broad_ids:
        if member in mapped_members:
            continue
        # The authenticated capture must include each selected direct member's
        # own observation. Only known observed memberships outside the exact
        # selection lack mappings; do not use discovery or root IDs to fill it.
        try:
            mapping.context_for(odoo_company_context_hash(member, (member,)))
        except OdooCompanyTransferScopeError:
            unmapped.append(member)
        else:
            raise MigrationFoundationError(
                "Selected company membership has no observation"
            )
    return tuple(
        mapped_members[member] for member in broad_ids if member in mapped_members
    ), tuple(unmapped)


def review_company_source_membership(
    logical: CompanyLogicalRecord, mapping: CompanyProjectionMapping
) -> CompanySourceMembershipReview:
    """Review exact direct claims without adding another source or target read.

    The surrounding operation must authenticate the source and require the
    mapping's model binding once before scanning its logical records. Repeat
    the constant-sized receipt bindings here instead of traversing every
    selected company for each record.
    """
    model = logical.model
    if (
        model.manifest.scope_hash != mapping.source_scope_hash
        or model.source_package_hash != mapping.source_package_hash
        or model.acceptance_request_hash != mapping.acceptance_request_hash
    ):
        raise MigrationFoundationError(
            "Company membership needs the accepted source and mapping"
        )
    field_name = model.manifest.membership_field
    if field_name is None:
        return CompanySourceMembershipReview(
            logical.origin, mapping.content_hash, None, None, None, (), (), ()
        )
    kind = _membership_kind(logical, field_name)
    broad_ids = _membership_ids(logical.broad_relationships, field_name, kind)
    claims, unmapped = _member_claims(logical, mapping, field_name, kind, broad_ids)
    return CompanySourceMembershipReview(
        logical.origin,
        mapping.content_hash,
        field_name,
        kind,
        broad_ids,
        claims,
        unmapped,
        (CompanySourceMembershipIssue.OUTSIDE_SELECTED_SOURCE_MEMBERSHIP,)
        if unmapped
        else (),
    )
