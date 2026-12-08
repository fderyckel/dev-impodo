"""Derive a candidate company model set from ordinary reviewed source choices.

The ordinary source service remains the authority for schema, selection,
relationship review and allowed capture fields. Company qualification can add
protected membership observations, never broaden a chosen record population.
The result is a transient preparation candidate, not capture publication or
transfer authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from impodo.application.odoo_source_capture_service import PreparedOdooCaptureAssessment
from impodo.domain.odoo.company_scoped_capture import (
    OdooCompanyCaptureSelection,
)
from impodo.domain.odoo.company_source_authoring import (
    CompanySourceAuthoringModel,
    CompanySourceAuthoringReview,
    company_reviewed_model_structure_hash,
    company_source_credential_authority_hash,
)
from impodo.domain.odoo.company_transfer import qualified_company_transfer_major
from impodo.domain.odoo_capture import (
    OdooCaptureFilterPolicy,
    OdooCaptureRole,
    odoo_capture_selection_set_hash,
)
from impodo.domain.odoo_database_binding import OdooDatabaseBinding
from impodo.domain.odoo_relationship_scope import OdooRelationshipScope
from impodo.domain.odoo_source_capture import OdooSourceCaptureRequest
from impodo.domain.odoo_source_policy import odoo_source_policy, odoo_source_policy_hash
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaOrigin,
)


@dataclass(frozen=True, slots=True, repr=False)
class ReviewedCompanyCaptureSelectionSet:
    """Exact checked ordinary plan inputs for context-specific qualification."""

    schema: OdooSchemaCatalog = field(repr=False)
    selection_set_hash: str
    requests: tuple[OdooSourceCaptureRequest, ...] = field(repr=False)
    selections: tuple[OdooCompanyCaptureSelection, ...]
    relationship_scope: OdooRelationshipScope | None = field(repr=False)

    def snapshot(
        self, binding: OdooDatabaseBinding, *, credential_binding_hash: str,
    ) -> CompanySourceAuthoringReview:
        """Bind the exact ordinary projection into the company scope's protected CAS."""
        if (
            self.schema.workspace_id != binding.workspace_id
            or self.schema.read_credential_binding_hash != credential_binding_hash
        ):
            raise MigrationConflictError("The reviewed Odoo source authority changed.")
        models = {item.name: item for item in self.schema.models}
        return CompanySourceAuthoringReview(
            source_workspace_id=binding.workspace_id,
            source_binding_hash=binding.content_hash,
            authority_hash=company_source_credential_authority_hash(binding.content_hash, credential_binding_hash),
            selection_set_hash=self.selection_set_hash,
            schema_capture_hash=self.schema.content_hash,
            odoo_major=qualified_company_transfer_major(self.schema.odoo_version),
            policy_hash=self.schema.policy_hash,
            connection_target_hash=self.schema.connection_target_hash,
            read_principal_hash=self.schema.read_principal_hash,
            relationship_scope_json=(self.relationship_scope.to_json() if self.relationship_scope is not None else None),
            models=tuple(CompanySourceAuthoringModel(
                request.model, company_reviewed_model_structure_hash(models[request.model]),
                request.projection, request.relationship_projection,
            ) for request in self.requests),
        )


def derive_reviewed_company_selection_set(
    prepared: PreparedOdooCaptureAssessment,
    *,
    expected_selection_set_hash: str,
    expected_data_version_id: str,
    expected_credential_binding_hash: str,
) -> ReviewedCompanyCaptureSelectionSet:
    """Translate only fully reviewed, unfiltered complete model populations."""
    if not prepared.contexts:
        raise MigrationFoundationError("Save a complete reviewed Odoo source plan first.")
    schema = prepared.schema
    selection_hash = odoo_capture_selection_set_hash(prepared.selections)
    if (
        prepared.workspace_id != schema.workspace_id
        or schema.pending_refresh is not None
        or schema.origin is not SchemaOrigin.LIVE_API
        or selection_hash != expected_selection_set_hash
        or schema.read_credential_binding_hash != expected_credential_binding_hash
        or {item.model for item in prepared.selections} != {item.name for item in schema.models}
    ):
        raise MigrationConflictError("The reviewed Odoo source plan changed. Reload its fields and choices.")
    major = qualified_company_transfer_major(schema.odoo_version)
    policy = odoo_source_policy(major)
    if policy is None or schema.policy_hash != odoo_source_policy_hash(major):
        raise MigrationFoundationError("Review and save the current Odoo source policy first.")
    requests = []
    selections = []
    for request, reviewed_schema, selection in sorted(prepared.contexts, key=lambda item: item[0].model):
        if (
            reviewed_schema != schema
            or selection.data_version_id != expected_data_version_id
            or request.data_version_id != expected_data_version_id
            or request.selection_hash != selection.content_hash
            or request.model != selection.model
            or request.policy_hash != schema.policy_hash
        ):
            raise MigrationConflictError("The reviewed Odoo source models do not belong to this source.")
        # The group reader admits active_test=False for ALL_MATCHING_RECORDS.
        # ACTIVE_AND_ARCHIVED_RECORDS is the same full population, while even
        # a single direct/protected filter or dependency-only capture cannot
        # yet be represented by the company reader. Refuse rather than widen.
        if (
            selection.capture_role is not OdooCaptureRole.ROOT
            or request.capture_role is not OdooCaptureRole.ROOT
            or selection.filter_policy not in {
                OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
                OdooCaptureFilterPolicy.ACTIVE_AND_ARCHIVED_RECORDS,
            }
            or request.filter_policy != selection.filter_policy
            or selection.filter_clauses
            or selection.protected_filter_artifact_hash is not None
            or selection.protected_discovery_omission_hash is not None
            or selection.discovery_omission_count
            or request.filter_clauses
            or request.approved_discovery_omissions
            or request.member_ids
            or request.discovery_relationship_projection
            or request.maximum_rows != policy.max_rows
            or request.page_size != policy.page_size
        ):
            raise MigrationFoundationError(
                "Company capture currently requires complete unfiltered model populations, "
                "including archived records when applicable, with standard page limits. "
                "Review the source choices; linked-only and omitted-record plans are unsupported."
            )
        requests.append(request)
        selections.append(OdooCompanyCaptureSelection(
            model=request.model,
            field_names=tuple(item.name for item in request.projection),
            relationship_names=tuple(item.name for item in request.relationship_projection),
            # Classify company/root context fields and direct membership only
            # through the same qualified metadata rules as capture itself.
        ))
    return ReviewedCompanyCaptureSelectionSet(schema, selection_hash, tuple(requests), tuple(selections), prepared.relationship_scope)
