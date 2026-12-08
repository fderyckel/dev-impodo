"""Compact, protected ordinary-review commitments for an authored company source.

The scope's package CAS pins the exact reviewed model set before the ordinary
editor closes. Only typed read projections and authority/content digests are
retained; no source values or credentials are serialized. Historical archive
verification can authenticate these commitments but cannot use them as live
source authority.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any

from impodo.domain.odoo_capture import MAX_ODOO_CAPTURE_ROOT_DATASETS
from impodo.domain.odoo_relationship_scope import (
    ODOO_RELATIONSHIP_SCOPE_CONTRACT_VERSION,
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
)
from impodo.domain.odoo_source_capture import (
    OdooCaptureFieldProjection,
    OdooCaptureRelationshipProjection,
)
from impodo.domain.odoo_source_policy import odoo_source_policy, odoo_source_policy_hash
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    require_hash,
    require_uuid,
)
from impodo.domain.serialization import content_hash
from impodo.domain.workspace.contracts import SchemaField, SchemaModel

if TYPE_CHECKING:
    from impodo.domain.odoo.company_scoped_capture import (
        OdooCompanyCaptureSelection,
        OdooCompanyModelSpec,
    )

_MODEL = re.compile(r"[a-z_][a-z0-9_.]{0,127}")
_ADMITTED_ACTIONS = frozenset({
    OdooRelationshipCaptureAction.CAPTURE_LINKED,
    OdooRelationshipCaptureAction.PRESERVE_LINKED,
    OdooRelationshipCaptureAction.MATCH_EXISTING,
})


def _capture_field_structure(value: SchemaField) -> SchemaField:
    """Ignore only supplemental create defaults and presentation labels."""
    return replace(
        value, label="", selection=tuple((code, "") for code, _ in value.selection),
        create_default_present=False, create_default_value=None,
    )


def company_reviewed_model_structure_hash(model: SchemaModel) -> str:
    """Bind the full qualified read structure before and after company selection."""
    fields = tuple(sorted(model.fields, key=lambda item: item.name))
    if not fields or len({item.name for item in fields}) != len(fields):
        raise MigrationFoundationError("Company reviewed model fields are invalid.")
    return content_hash({
        "model": model.name,
        "fields": [asdict(_capture_field_structure(item)) for item in fields],
        "unique_constraints": [asdict(item) for item in sorted(
            set(model.unique_constraints), key=lambda item: (item.name, item.definition),
        )],
    })


def company_source_credential_authority_hash(binding_hash: str, credential_binding_hash: str) -> str:
    """Commit a checked credential generation to its exact database review.

    This is an opaque historical commitment, not a credential, key ID, or
    independently replayable authority in an imported archive.
    """
    require_hash(binding_hash, "source_binding_hash")
    require_hash(credential_binding_hash, "credential_binding_hash")
    return content_hash({
        "kind": "COMPANY_SOURCE_CREDENTIAL_AUTHORITY",
        "binding_hash": binding_hash,
        "credential_binding_hash": credential_binding_hash,
    })


@dataclass(frozen=True, slots=True, repr=False)
class CompanySourceAuthoringModel:
    """The exact ordinary capture projection and full read structure commitment."""

    model: str
    structure_hash: str
    projection: tuple[OdooCaptureFieldProjection, ...] = field(repr=False)
    relationship_projection: tuple[OdooCaptureRelationshipProjection, ...] = field(repr=False)

    def __post_init__(self) -> None:
        require_hash(self.structure_hash, "company_reviewed_model_structure_hash")
        scalar_names = tuple(item.name for item in self.projection)
        relation_names = tuple(item.name for item in self.relationship_projection)
        if (
            _MODEL.fullmatch(self.model) is None
            or not scalar_names
            or scalar_names != tuple(sorted(set(scalar_names)))
            or relation_names != tuple(sorted(set(relation_names)))
            or set(scalar_names).intersection(relation_names)
        ):
            raise MigrationFoundationError("Company reviewed model projection is invalid.")

    def require_selection(self, selection: OdooCompanyCaptureSelection) -> None:
        """No authored scope can be narrowed, extended, or manually reclassified."""
        if (
            selection.model != self.model
            or selection.field_names != tuple(item.name for item in self.projection)
            or selection.relationship_names != tuple(item.name for item in self.relationship_projection)
            or selection.membership_field is not None
            or selection.no_direct_membership
            or selection.company_scoped_fields
        ):
            raise MigrationConflictError("The authored company model choices changed. Review the source again.")

    def require_structure(self, model: SchemaModel) -> None:
        """Authenticate already-probed live or retained metadata, without another RPC."""
        if company_reviewed_model_structure_hash(model) != self.structure_hash:
            raise MigrationConflictError(
                "Company metadata or source read authority no longer matches the reviewed fields. "
                "Check the source fields again."
            )

    def require_spec(self, spec: OdooCompanyModelSpec) -> None:
        """Membership is protected context evidence; all business links stay exact."""
        if (
            spec.model != self.model
            or tuple(item.projection for item in spec.scalars) != self.projection
            or tuple(item for item in spec.relationships if item.name != spec.membership_field)
            != tuple(item for item in self.relationship_projection if item.name != spec.membership_field)
        ):
            raise MigrationConflictError("Company qualification changed the reviewed capture projection.")

    @classmethod
    def from_payload(cls, payload: Any) -> CompanySourceAuthoringModel:
        """Reconstruct typed projections; the enclosing canonical scope check is exact."""
        return cls(
            model=payload["model"], structure_hash=payload["structure_hash"],
            projection=tuple(OdooCaptureFieldProjection(**item) for item in payload["projection"]),
            relationship_projection=tuple(OdooCaptureRelationshipProjection(**item) for item in payload["relationship_projection"]),
        )


@dataclass(frozen=True, slots=True, repr=False)
class CompanySourceAuthoringReview:
    """Immutable authoring commitment bound to one exact live source review."""

    source_workspace_id: str
    source_binding_hash: str
    authority_hash: str
    selection_set_hash: str
    schema_capture_hash: str
    odoo_major: int
    policy_hash: str
    connection_target_hash: str
    read_principal_hash: str
    models: tuple[CompanySourceAuthoringModel, ...] = field(repr=False)
    relationship_scope_json: str | None = field(repr=False)

    def __post_init__(self) -> None:
        require_uuid(self.source_workspace_id, "source_workspace_id")
        for name in (
            "source_binding_hash", "authority_hash", "selection_set_hash", "schema_capture_hash",
            "policy_hash", "connection_target_hash", "read_principal_hash",
        ):
            require_hash(getattr(self, name), name)
        names = tuple(item.model for item in self.models)
        policy = odoo_source_policy(self.odoo_major)
        if (
            policy is None
            or self.policy_hash != odoo_source_policy_hash(self.odoo_major)
            or not 1 <= len(names) <= MAX_ODOO_CAPTURE_ROOT_DATASETS
            or names != tuple(sorted(set(names)))
            or any(link.relation_model not in names for model in self.models for link in model.relationship_projection)
        ):
            raise MigrationFoundationError("Company authored model set is invalid.")
        reviewed = self.relationship_scope
        if reviewed is not None:
            if (
                reviewed.contract_version != ODOO_RELATIONSHIP_SCOPE_CONTRACT_VERSION
                or reviewed.to_json() != self.relationship_scope_json
                or reviewed.root_models != names
                or reviewed.required_capture_models != frozenset(names)
                or any(item.source_model not in names for item in reviewed.decisions)
            ):
                raise MigrationFoundationError("Review the current exact company source relationship choices.")
            links = {
                (model.model, link.name): link
                for model in self.models for link in model.relationship_projection
            }
            for decision in reviewed.decisions:
                if decision.action not in _ADMITTED_ACTIONS:
                    continue
                link = links.get(decision.identity)
                if (
                    link is None or link.kind != decision.relationship_type
                    or link.relation_model != decision.relation_model
                    or link.kind not in {"many2one", "many2many"}
                    or decision.source_model == "res.company"
                    or decision.relation_model == "res.company"
                ):
                    # Current authored group capture supports complete root
                    # populations and retained direct business links. It
                    # cannot turn inverse discovery or company mapping into
                    # ordinary relationship write/reference authority.
                    raise MigrationFoundationError(
                        "The reviewed relationship action is not supported for this company capture. "
                        "Review its direct retained relationship or choose a fresh source scope."
                    )

    @property
    def relationship_scope(self) -> OdooRelationshipScope | None:
        """Return the original exact reviewed actions, never a reinterpreted allowlist."""
        return (OdooRelationshipScope.from_json(self.relationship_scope_json)
                if self.relationship_scope_json is not None else None)

    def admitted_relationship_fields(self, model: str) -> tuple[str, ...]:
        """Project only authored ordinary actions into bounded matching origin reads."""
        self.model(model)
        reviewed = self.relationship_scope
        return (() if reviewed is None else tuple(
            decision.field_name for decision in reviewed.decisions
            if decision.source_model == model and decision.action in _ADMITTED_ACTIONS
        ))

    def model(self, model: str) -> CompanySourceAuthoringModel:
        """Resolve exactly one admitted model from the bounded review."""
        found = next((item for item in self.models if item.model == model), None)
        if found is None:
            raise MigrationConflictError("The authored company model set changed. Review the source again.")
        return found

    def require_model_set(self, names: Sequence[str]) -> None:
        """Reject any incomplete, duplicate, or additional model publication."""
        if tuple(sorted(names)) != tuple(item.model for item in self.models):
            raise MigrationConflictError("The authored company model set changed. Review the source again.")

    def require_binding(self, workspace_id: str, binding_hash: str) -> None:
        """Keep the review tied to its originally reviewed workspace and source binding."""
        if (workspace_id, binding_hash) != (self.source_workspace_id, self.source_binding_hash):
            raise MigrationConflictError("The reviewed company source binding changed. Review the source again.")

    def require_authority(self, authority_hash: str | None) -> None:
        """A missing or replaced key commitment cannot start a new source read."""
        if authority_hash != self.authority_hash:
            raise MigrationConflictError(
                "The reviewed source checking key changed. Review the source company choice again."
            )

    @classmethod
    def from_payload(cls, payload: Any) -> CompanySourceAuthoringReview:
        """Reconstruct only the typed authored scope extension."""
        return cls(**{
            **payload,
            "models": tuple(CompanySourceAuthoringModel.from_payload(item) for item in payload["models"]),
        })
