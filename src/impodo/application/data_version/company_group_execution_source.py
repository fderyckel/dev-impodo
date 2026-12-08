"""Expand a checked group source to complete scalar rows for shared compilation.

The existing capture verifier and singleton projection remain the only source
reader. This preparatory contract exposes full source fields and the exact
reviewed protected relationship origins, not an execution snapshot or authority.
"""

from __future__ import annotations

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
    CompanyContextMatchingSourceService,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.access import Actor


def prepare_company_group_execution_source(
    source: CompanyContextMatchingSourceService,
    checked: CompanyContextMatchingInputs,
    *,
    actor: Actor,
    cancellation: CancellationProbe | None = None,
) -> CompanyContextMatchingInputs:
    """Read complete scalar coverage in one authenticated source scan.

    Preserve the exact previously retained relationship fields and reviewed
    scope. A caller must later prove its authorized operation/field mask and
    relationship compilation against these facts. This does not reopen Odoo,
    invent SourceSnapshots or materialize ordinary workspace projections.
    """
    require_not_cancelled(cancellation)
    if not checked.contexts:
        raise MigrationFoundationError(
            "Company execution source context is unavailable"
        )
    first = checked.contexts[0]
    workspace_id = first.source_values.matching_workspace_id
    if any(
        context.source_values.matching_workspace_id != workspace_id
        or context.source_origin_fields != first.source_origin_fields
        or context.relationship_review != first.relationship_review
        for context in checked.contexts
    ):
        raise MigrationFoundationError(
            "Company execution source context binding changed"
        )
    required = {
        model.manifest.dataset_id: tuple(column.stable_key for column in model.columns)
        for model in checked.projection.models
    }
    if checked.archive_coordinator is not None:
        receipt = checked.projection.receipt.acceptance
        expanded = source.prepare_archive(
            receipt.project_id, receipt.data_version_id, actor=actor,
            expected_acceptance_request_hash=receipt.request_hash,
            matching_workspace_id=workspace_id,
            required_columns=required,
            required_relationships=first.source_origin_fields,
            checked_relationship_review=first.relationship_review,
            cancellation=cancellation,
        )
    else:
        expanded = source.prepare(
            checked.source_workspace_id,
            actor=actor,
            matching_workspace_id=workspace_id,
            required_columns=required,
            required_relationships=first.source_origin_fields,
            checked_relationship_review=first.relationship_review,
            cancellation=cancellation,
        )
    require_not_cancelled(cancellation)
    if expanded.projection != checked.projection:
        raise MigrationFoundationError("Accepted company execution source changed")
    for previous, current in zip(checked.contexts, expanded.contexts, strict=True):
        require_not_cancelled(cancellation)
        if (
            previous.context_hash != current.context_hash
            or previous.selection.content_hash != current.selection.content_hash
            or previous.schema.content_hash != current.schema.content_hash
            or previous.source_origin_fields != current.source_origin_fields
            or previous.source_origins != current.source_origins
            or previous.relationship_review != current.relationship_review
        ):
            raise MigrationFoundationError("Company execution source review changed")
        previous.source_values.require_preserved_by(current.source_values)
    return expanded
