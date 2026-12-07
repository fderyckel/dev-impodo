"""Protected scalar comparison evidence from one reviewed destination singleton.

Only the captured fields with a corresponding readable, qualified live shape
enter a comparison. Missing field evidence is distinct from an observed blank.
This is not an approval or evidence of complete global record membership.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum

from impodo.domain.odoo.company_capture_rules import select_company_value_scope
from impodo.domain.odoo.company_group_membership_review import CompanyMembershipKind
from impodo.domain.odoo.company_scoped_capture import (
    CompanyScalarValues,
    is_company_membership_field,
)
from impodo.domain.odoo.company_source_projection import CompanyProjectionModel
from impodo.domain.odoo.company_transfer import (
    OdooCompanyTransferScopeError,
    OdooCompanyValueScope,
)
from impodo.domain.odoo_source_capture import (
    OdooCaptureRelationshipColumn,
    is_odoo_capture_value_field,
)
from impodo.domain.project.foundation import require_hash
from impodo.domain.shared.models import FieldMetadata
from impodo.domain.workspace.contracts import SchemaField


class CompanyDestinationScalarIssue(StrEnum):
    """Explain why a captured scalar cannot be compared in this destination."""

    MISSING_FIELD = "MISSING_FIELD"
    INCOMPATIBLE_FIELD = "INCOMPATIBLE_FIELD"
    DIFFERENT_VALUE_SCOPE = "DIFFERENT_VALUE_SCOPE"
    UNQUALIFIED_VALUE_SCOPE = "UNQUALIFIED_VALUE_SCOPE"


class CompanyDestinationMembershipIssue(StrEnum):
    """Explain why the declared destination membership cannot be observed."""

    MISSING_FIELD = "MISSING_FIELD"
    INCOMPATIBLE_FIELD = "INCOMPATIBLE_FIELD"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationMembershipObservation:
    """One partial direct-membership observation, never global coverage.

    An empty tuple is an observed blank assignment/list. None is unavailable
    and carries an explicit reason. The enclosing scalar record binds the
    observed record and singleton.
    """

    field_name: str
    kind: CompanyMembershipKind
    company_ids: tuple[int, ...] | None
    unavailable_reason: CompanyDestinationMembershipIssue | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.kind, CompanyMembershipKind)
            or (
                self.company_ids is None
                and not isinstance(
                    self.unavailable_reason, CompanyDestinationMembershipIssue
                )
            )
            or (
                self.company_ids is not None
                and (
                    self.unavailable_reason is not None
                    or type(self.company_ids) is not tuple
                    or any(type(item) is not int for item in self.company_ids)
                )
            )
        ):
            raise ValueError("Destination company membership evidence is invalid.")
        # Validate the shape and canonical member ordering as in protected
        # source capture. Do not normalize malformed already-decoded IDs.
        OdooCaptureRelationshipColumn(
            self.field_name, self.kind.value, "res.company", (self.company_ids or (),)
        )

    def __repr__(self) -> str:
        return "<CompanyDestinationMembershipObservation protected>"

    @property
    def global_membership_complete(self) -> bool:
        """A singleton read cannot establish complete destination membership."""
        return False


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationScalarRecord:
    """Exact protected scalar evidence for an already matched destination ID."""

    model: str
    dataset_id: str
    target_id: int
    source_context_hash: str
    destination_context_hash: str
    mapping_hash: str
    values: CompanyScalarValues
    unavailable_reasons: tuple[tuple[str, CompanyDestinationScalarIssue], ...]
    membership: CompanyDestinationMembershipObservation | None = None

    def __post_init__(self) -> None:
        for value in (
            self.source_context_hash,
            self.destination_context_hash,
            self.mapping_hash,
        ):
            require_hash(value, "destination_scalar_context_hash")
        names = tuple(name for name, _ in self.values)
        unavailable = self.unavailable_fields
        if (
            not self.model
            or not self.dataset_id
            or type(self.target_id) is not int
            or self.target_id < 1
            or names != tuple(sorted(set(names)))
            or unavailable != tuple(sorted(set(unavailable)))
            or set(names).intersection(unavailable)
            or not (names or unavailable)
            or self.membership is not None
            and (
                not isinstance(self.membership, CompanyDestinationMembershipObservation)
                or self.membership.field_name in names + unavailable
            )
            or any(
                not isinstance(issue, CompanyDestinationScalarIssue)
                for _, issue in self.unavailable_reasons
            )
        ):
            raise ValueError("Destination scalar comparison evidence is invalid.")

    def __repr__(self) -> str:
        return "<CompanyDestinationScalarRecord protected>"

    @property
    def unavailable_fields(self) -> tuple[str, ...]:
        """Captured fields lacking qualified destination comparison evidence."""
        return tuple(name for name, _ in self.unavailable_reasons)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationScalarProjection:
    """One model's readable scalar rules and the excluded qualified fields."""

    fields: tuple[tuple[str, str], ...]
    unavailable_reasons: tuple[tuple[str, CompanyDestinationScalarIssue], ...]
    membership: CompanyDestinationMembershipProjection | None = None

    @property
    def request_fields(self) -> tuple[str, ...]:
        """Read scalar and qualified membership fields in a single ID batch."""
        names = tuple(name for name, _ in self.fields)
        if self.membership is not None and self.membership.unavailable_reason is None:
            names = (*names, self.membership.field_name)
        return tuple(sorted(names))


@dataclass(frozen=True, slots=True, repr=False)
class CompanyDestinationMembershipProjection:
    """The reviewed relation shape and any live metadata coverage limitation."""

    field_name: str
    kind: CompanyMembershipKind
    unavailable_reason: CompanyDestinationMembershipIssue | None


def _destination_membership_projection(
    model: CompanyProjectionModel, fields: Mapping[str, FieldMetadata]
) -> CompanyDestinationMembershipProjection | None:
    manifest = model.manifest
    name = manifest.membership_field
    if name is None:
        return None
    rules = tuple(
        (kind, relation)
        for field_name, kind, relation, _ in manifest.relationship_rules
        if field_name == name
    )
    if (
        len(rules) != 1
        or rules[0][1] != "res.company"
        or rules[0][0] not in ("many2one", "many2many")
    ):
        raise ValueError("The company membership field has no qualified relationship.")
    kind = CompanyMembershipKind(rules[0][0])
    field = fields.get(name)
    issue = None
    if field is None:
        issue = CompanyDestinationMembershipIssue.MISSING_FIELD
    elif field.type != kind.value or not is_company_membership_field(field):
        issue = CompanyDestinationMembershipIssue.INCOMPATIBLE_FIELD
    return CompanyDestinationMembershipProjection(name, kind, issue)


def destination_scalar_projection(
    model: CompanyProjectionModel, fields: Mapping[str, FieldMetadata]
) -> CompanyDestinationScalarProjection:
    """Reapply the shared native scope and capture policy to live descriptors."""
    manifest = model.manifest
    readable = []
    unavailable = []
    for name, field_type, expected_scope in manifest.scalar_rules:
        field = fields.get(name)
        if field is None:
            issue = CompanyDestinationScalarIssue.MISSING_FIELD
        elif field.type != field_type or not is_odoo_capture_value_field(
            SchemaField(**asdict(field))
        ):
            issue = CompanyDestinationScalarIssue.INCOMPATIBLE_FIELD
        else:
            try:
                scope = select_company_value_scope(
                    manifest.odoo_major,
                    manifest.model,
                    field,
                    fields,
                    manifest.membership_field,
                )
            except OdooCompanyTransferScopeError:
                issue = CompanyDestinationScalarIssue.UNQUALIFIED_VALUE_SCOPE
            else:
                if (
                    scope is OdooCompanyValueScope.SHARED
                    and name in manifest.reviewed_selection.company_scoped_fields
                ):
                    scope = OdooCompanyValueScope.COMPANY
                if scope.value == expected_scope:
                    readable.append((name, field_type))
                    continue
                issue = CompanyDestinationScalarIssue.DIFFERENT_VALUE_SCOPE
        unavailable.append((name, issue))
    return CompanyDestinationScalarProjection(
        tuple(readable),
        tuple(unavailable),
        _destination_membership_projection(model, fields),
    )
