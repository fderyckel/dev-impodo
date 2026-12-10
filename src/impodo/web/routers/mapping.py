"""Expose the Match data editor and its evidence transitions.

Layer: web route. The save action parses the browser form into complete
dataset-centric contracts, first preserves a recoverable working draft, then
optionally asks ``MappingWorkspaceService`` to validate an immutable revision
or submit it. Preview and transformation-impact routes are projections and do
not authorize preparation, review, or loading.

See ``docs/architecture/python-code-map.md`` and
``tests/integration/web/test_mapping_workflow.py``.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, replace
from io import StringIO
from time import perf_counter
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.concurrency import run_in_threadpool

from impodo.adapters.artifacts.mapping_review import (
    MappingReviewGenerationError,
    build_mapping_review_row_projection,
    mapping_review_workbook_name,
    write_mapping_review_workbook,
)
from impodo.application.shared.artifacts import ArtifactStoreError
from impodo.application.shared.secrets import SecretStoreError
from impodo.application.workspace.access import bind_workspace_access_context
from impodo.application.workspace.mapping.incoming_dependencies import (
    repair_unambiguous_incoming_dependencies,
)
from impodo.application.workspace.mapping.service import MappingCheckInputs
from impodo.application.workspace.mapping.value_match_choices import (
    combined_value_choices,
    incoming_value_choices,
)
from impodo.domain.mapping.contracts import ReferenceKeyMapping, ResolverOrigin
from impodo.domain.matching_order import (
    MatchingIdentityChoiceCause,
    MatchingIdentityChoiceFilter,
    MatchingIdentityChoicePage,
    MatchingOrderCheckStatus,
    MatchingOrderVersionConflict,
)
from impodo.domain.odoo.compatibility import (
    OdooOperation,
    assess_odoo_operation,
    recognize_odoo_version,
)
from impodo.domain.odoo.contracts import ConnectorError
from impodo.domain.preparation.source import SourceLoadError
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.run.contracts import (
    MigrationRunPlanningError,
    RecipeApplicationStatus,
)
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.contracts import (
    MappingWorkingDraft,
    OdooSchemaCatalog,
    SchemaOrigin,
    SourceSelection,
)
from impodo.domain.workspace.derived_entities import (
    derived_consumer_links,
    related_dataset_links,
)
from impodo.domain.workspace.errors import SourcePreparationReadError, WorkspaceError
from impodo.domain.workspace.reference_keys import reference_policy_hash
from impodo.domain.workspace.supporting_errors import SupportingPlanIncompleteError
from impodo.domain.workspace.supporting_review import SupportingReviewRequiredError
from impodo.domain.workspace.workbench import SourceMode, WorkspaceStateError
from impodo.web.composition.target_readers import (
    _capture_mapping_supporting_values,
    _read_readiness_snapshots,
    _refresh_mapping_odoo_defaults,
    _relationship_value_choices,
    _source_value_choices,
    _supporting_matching_fields,
)
from impodo.web.selection_choices import (
    load_selection_refresh,
    refresh_selection_choices,
)

from ...application.odoo_read_failures import classify_odoo_read_failure
from ...domain.errors import ReadinessError
from ...domain.mapping.contracts import (
    MAPPING_CONTRACT_VERSION,
    SUPPORTED_MAPPING_CONTRACT_VERSIONS,
    RelationshipValueSource,
    RowInclusionMode,
    TargetFieldHandling,
    UnsupportedMappingContractError,
)
from ...domain.mapping.mutations import (
    MappingMutationAction,
    MappingMutationReceipt,
    MappingMutationState,
    MappingVersionConflict,
)
from ...domain.mapping.row_inclusion_review import (
    RowInclusionReviewFilter,
    RowInclusionReviewOutcome,
    RowInclusionReviewSnapshot,
)
from ...domain.mapping.validation.evidence import (
    MappingValidationResult,
    MappingValidationStatus,
)
from ...domain.staging.scale import (
    BOUNDED_DIRECT_BROWSER_EVALUATION_ROW_LIMIT,
    MATERIALIZED_BROWSER_EVALUATION_ROW_LIMIT,
)
from ...domain.staging.transformation_impact import TransformationImpactFilter
from ...domain.workspace.supporting_lookups import portable_supporting_value
from ..composition.page_reads import (
    run_local_operation,
    run_local_operation_sync,
    run_page_read,
)
from ..constants import (
    TRANSFORMATION_IMPACT_OUTCOMES,
    TRANSFORMATION_IMPACT_PAGE_SIZE,
)
from ..context import WebContext
from ..diagnostics import (
    set_diagnostic_mapping_operation_id,
    set_diagnostic_working_draft_version,
)
from ..forms import (
    _is_json_request,
    _mapping_request_form,
    _optional_int,
    _optional_nonnegative_query_int,
    _secure_form,
    _text,
    _texts,
    decode_mapping_form,
    read_mapping_body,
)
from ..mapping_catalog_runtime import (
    MappingCatalogCapacityError,
    MappingCatalogProjectionCache,
    MappingCatalogSearch,
    MappingCatalogSearchCoordinator,
)
from ..mapping_formula_authoring import (
    formula_allowed_names,
    mapping_formula_authoring_issues,
    saved_with_formula_issues_message,
    validate_formula_authoring,
)
from ..presenters.common import _flash, _render
from ..presenters.field_effects import selected_field_counts
from ..presenters.mapping_forms import (
    _active_mapping_definition,
    _mapping_allowed_fields,
    _mapping_datasets_from_form,
    _merge_partial_mapping_datasets,
    _related_business_keys,
)
from ..presenters.mapping_impact import (
    _mapping_return_url,
    _mapping_save_error_response,
    _transformation_impact_evidence,
    _transformation_impact_filters,
    _transformation_impact_identity,
    _transformation_impact_labels,
    _transformation_impact_row_views,
    _transformation_impact_url,
    _transformation_rule_impact_views,
)
from ..presenters.mapping_view import (
    _render_mapping,
    _render_mapping_field_catalog,
    _safe_spreadsheet_text,
)
from ..presenters.required_values import matching_table_progress
from ..presenters.supporting_review import supporting_conflict_views
from ..request_identity import request_identity
from ..security import require_csrf, require_session, run_workspace_page_read
from ..source_stage_gate import source_stage_redirect_sync
from ..supporting_diagnostics import set_diagnostic_supporting_failure
from .duplicate_rows import build_duplicate_rows_router
from .matching_company_refresh import (
    build_matching_company_refresh_router,
    check_matching_access,
    current_matching_reader_hash,
    prepare_matching_access,
)
from .matching_expectations import build_matching_expectations_router
from .relationship_choice_review import build_relationship_choice_review_router
from .required_values import build_required_values_router


@dataclass(frozen=True, slots=True, repr=False)
class _MappingRemoteStep:
    """Continue one captured command only after its local owners have closed."""

    run: Callable[[], Awaitable[Response]]


_ROW_REVIEW_FAILURE_CODE = "MAPPING_ROW_REVIEW_FAILED"
_IDENTITY_CHOICE_CAUSE_LABELS = {
    MatchingIdentityChoiceCause.REPEATED_SOURCE: "Repeated source identity",
    MatchingIdentityChoiceCause.AMBIGUOUS_IDENTITY_TARGET: "Several observed Odoo records match",
    MatchingIdentityChoiceCause.AMBIGUOUS_TARGET: "Several Odoo records match",
    MatchingIdentityChoiceCause.MISSING_TARGET: "No Odoo record matches",
    MatchingIdentityChoiceCause.AMBIGUOUS_INCOMING: (
        "Several incoming records match"
    ),
    MatchingIdentityChoiceCause.MISSING_INCOMING: "No incoming record matches",
    MatchingIdentityChoiceCause.MISSING_TARGET_AND_INCOMING: (
        "No Odoo or incoming record matches"
    ),
}


def _require_selected_company_scopes(
    context: WebContext,
    workspace_id: str,
    datasets,
    schema,
    *,
    actor: Actor,
    constant_fields: set[tuple[str, str]] | None = None,
) -> tuple:
    """Check constants and recover legacy matches from exact saved evidence.

    Older forms discarded the scope rule while retaining the encoded selected
    record. Recover it only when the current name/company lookup proves every
    choice and the unscoped lookup does not identify the text as a real name.
    The normal save command publishes the repaired mapping as a new revision.
    Already scoped source matches remain editable when lookup evidence expires;
    Check matches refreshes supporting evidence before semantic validation, and
    final comparison still proves that the exact name/company pair exists.
    """

    snapshots = {}

    def lookup(model, scope_fields):
        version = assess_odoo_operation(schema.odoo_version, OdooOperation.COMPARE)
        major = version.version.major
        policy_hash = reference_policy_hash(major) if version.allowed and major is not None else None
        if policy_hash is None:
            return None
        identity = (model, scope_fields)
        if identity not in snapshots:
            snapshots[identity] = context.supporting_lookups.current(
                workspace_id,
                relation_model=model,
                key_fields=("name",),
                scope_fields=scope_fields,
                display_field="name",
                target_hash=schema.connection_target_hash,
                read_credential_binding_hash=schema.read_credential_binding_hash,
                read_principal_hash=schema.read_principal_hash,
                read_context_hash=schema.read_context_hash,
                actor=actor,
                reference_policy_hash=policy_hash,
            )
        return snapshots[identity]

    repaired = []
    for dataset in datasets:
        relationships = []
        for relation in dataset.relationships:
            resolver = relation.resolver
            if (
                relation.value_source is RelationshipValueSource.SOURCE
                and resolver.origin is ResolverOrigin.TARGET_CATALOG
                and len(relation.source_column_keys) == 1
                and tuple(item.target_field for item in resolver.key_mappings) == ("name",)
                and resolver.value_mappings
                and not resolver.scope_mappings
            ):
                selected = {item.target_value for item in resolver.value_mappings}
                scoped = lookup(resolver.model, ("company_id",))
                available = {item.value for item in scoped.choices} if scoped else set()
                if selected <= available:
                    unscoped = lookup(resolver.model, ())
                    literal_names = {item.value for item in unscoped.choices} if unscoped else set()
                    if not selected.intersection(literal_names):
                        relation = replace(relation, resolver=replace(
                            resolver,
                            scope_mappings=(ReferenceKeyMapping(relation.source_column_keys[0], "company_id"),),
                        ))
            relationships.append(relation)
            reference = relation.constant_reference
            if (
                relation.value_source is not RelationshipValueSource.CONSTANT_EXISTING
                or (constant_fields is not None and (dataset.dataset_id, relation.target_field) not in constant_fields)
                or reference is None
                or tuple(item.target_field for item in reference.key_values)
                != ("name",)
                or tuple(item.target_field for item in reference.scope_values)
                != ("company_id",)
            ):
                continue
            snapshot = lookup(relation.resolver.model, ("company_id",))
            chosen = portable_supporting_value(
                (reference.key_values[0].value, reference.scope_values[0].value)
            )
            if snapshot is None or chosen not in {
                choice.value for choice in snapshot.choices
            }:
                raise WorkspaceError(
                    f"Choose an existing {relation.target_field} record with its "
                    "company after checking the available Odoo choices."
                )
        repaired.append(
            dataset if tuple(relationships) == dataset.relationships
            else replace(dataset, relationships=tuple(relationships))
        )
    return tuple(repaired)


def build_mapping_router(context: WebContext) -> APIRouter:
    """Build mapping editor, preview, impact, validation, and submission routes."""

    router = APIRouter()
    router.include_router(build_matching_expectations_router(context))
    router.include_router(build_duplicate_rows_router(context))
    router.include_router(build_relationship_choice_review_router(context))
    router.include_router(build_required_values_router(context))
    router.include_router(build_matching_company_refresh_router(context))
    catalog_projection_cache = MappingCatalogProjectionCache(maximum_entries=64)
    catalog_searches = MappingCatalogSearchCoordinator(maximum_editors=256)

    @router.get("/workspaces/{workspace_id}/mapping", response_class=HTMLResponse)
    async def workspace_mapping(request: Request, workspace_id: str):
        require_session(request)

        def render_mapping_page() -> Response:
            """Read and render the Match data editor in one bounded worker scope."""

            queue_wait_ms = request.state.workspace_page_queue_wait_ms
            source_redirect = source_stage_redirect_sync(request, context, workspace_id)
            if source_redirect is not None:
                return source_redirect
            active_url = _active_preparation_url(context, workspace_id)
            if active_url:
                return RedirectResponse(active_url, status_code=303)
            try:
                response = _render_mapping(request, context, workspace_id)
            except UnsupportedMappingContractError as error:
                response = _render(
                    request,
                    "mapping/unsupported.html",
                    workspace_state=context.queries.get(workspace_id),
                    workspace_navigation=None,
                    saved_mapping_contract_version=error.contract_version,
                    current_mapping_contract_version=MAPPING_CONTRACT_VERSION,
                    supported_mapping_contract_versions=tuple(
                        sorted(SUPPORTED_MAPPING_CONTRACT_VERSIONS)
                    ),
                    status_code=409,
                )
            _append_server_timing(response, "queue_wait", queue_wait_ms)
            return response

        return await run_workspace_page_read(request, render_mapping_page)

    @router.get(
        "/workspaces/{workspace_id}/mapping/rows-to-use",
        response_class=HTMLResponse,
    )
    async def review_workspace_rows_to_use(
        request: Request,
        workspace_id: str,
    ):
        """Show one bounded, server-filtered page of checked row decisions."""

        require_session(request)
        return await run_page_read(render_rows_to_use, request, workspace_id)

    def render_rows_to_use(request: Request, workspace_id: str):
        """Read checked rows and render their navigation in one local scope."""

        actor = request_identity(request, context.identity_resolver).actor
        active_url = _active_preparation_url(context, workspace_id)
        if active_url:
            return RedirectResponse(active_url, status_code=303)
        outcome = request.query_params.get("outcome", "").strip()
        if outcome not in {item.value for item in RowInclusionReviewOutcome}:
            outcome = ""
        query = request.query_params.get("q", "").strip()[:128]
        dataset_id = request.query_params.get("dataset", "").strip()[:200]
        after = _optional_nonnegative_query_int(request.query_params.get("after"))
        before = _optional_nonnegative_query_int(request.query_params.get("before"))
        try:
            snapshot, filters, page = context.row_inclusion_reviews.page(
                workspace_id,
                RowInclusionReviewFilter(
                    dataset_id=dataset_id,
                    outcome=outcome,
                    query=query,
                ),
                page_size=100,
                after=after,
                before=before,
                actor=actor,
            )
        except (ValueError, WorkspaceError) as error:
            _flash(request, str(error))
            return RedirectResponse(
                f"/workspaces/{workspace_id}/mapping",
                status_code=303,
            )
        base_parameters = {
            "dataset": filters.dataset_id,
            "outcome": filters.outcome,
            "q": filters.query,
        }

        def page_url(*, after_value=None, before_value=None) -> str:
            parameters = {
                **base_parameters,
                "after": str(after_value) if after_value is not None else "",
                "before": str(before_value) if before_value is not None else "",
            }
            encoded = urlencode(
                {name: value for name, value in parameters.items() if value}
            )
            base = f"/workspaces/{workspace_id}/mapping/rows-to-use"
            return f"{base}?{encoded}" if encoded else base

        return _render(
            request,
            "mapping/row_inclusion_review.html",
            workspace_id=workspace_id,
            workspace_state=context.queries.get(workspace_id),
            snapshot=snapshot,
            page=page,
            filters=filters,
            previous_url=(
                page_url(before_value=page.previous_before)
                if page.previous_before is not None
                else ""
            ),
            next_url=(
                page_url(after_value=page.next_after)
                if page.next_after is not None
                else ""
            ),
        )

    @router.get(
        "/workspaces/{workspace_id}/mapping/identity-choices",
        response_class=HTMLResponse,
    )
    async def review_workspace_identity_choices(
        request: Request,
        workspace_id: str,
    ):
        """Show one authorized page of protected relational identity choices."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        active_url = _active_preparation_url(context, workspace_id)
        if active_url:
            return RedirectResponse(active_url, status_code=303)
        dataset_id = request.query_params.get("dataset", "").strip()[:500]
        target_field = request.query_params.get("field", "").strip()[:200]
        cause = request.query_params.get("cause", "").strip()
        kind = request.query_params.get("kind", "unresolved")
        expected_check_id = request.query_params.get("check", "")
        group_hash = request.query_params.get("group", "")
        if cause not in {item.value for item in MatchingIdentityChoiceCause}:
            cause = ""
        after = _optional_nonnegative_query_int(request.query_params.get("after"))
        before = _optional_nonnegative_query_int(request.query_params.get("before"))
        def render_identity_choices() -> Response:
            context.workspace_access.resolve(workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_READ)
            filters = MatchingIdentityChoiceFilter(
                dataset_id=dataset_id, target_field=target_field,
                cause=cause, kind=kind, group_hash=group_hash,
            )
            selection = context.queries.get_mapping_source_selection(workspace_id)
            schema = context.queries.get_odoo_schema_catalog(workspace_id)
            governance = context.queries.get_schema_governance(workspace_id)
            draft = context.queries.get_mapping_working_draft(workspace_id)
            workspace_state = context.queries.get(workspace_id)
            if selection is None or schema is None or workspace_state is None:
                raise WorkspaceError(
                    "Choose and confirm the source and Odoo data before reviewing"
                )
            page = context.matching_order.identity_choice_review_page(
                workspace_id,
                selection,
                schema,
                governance,
                draft,
                filters,
                page_size=100,
                after=after,
                before=before,
                expected_check_id=expected_check_id,
                actor=actor,
            )
            page_context = _identity_choice_page_context(
                workspace_id,
                selection,
                schema,
                draft,
                filters,
                page,
            )
            response = _render(
                request,
                "mapping/identity_choice_review.html",
                workspace_state=workspace_state,
                workspace_id=workspace_id,
                page=page,
                rows=page_context["rows"],
                filters=filters,
                dataset_options=page_context["dataset_options"],
                field_options=page_context["field_options"],
                cause_options=page_context["cause_options"],
                previous_url=page_context["previous_url"],
                next_url=page_context["next_url"],
            )
            response.headers["Cache-Control"] = "no-store"
            return response

        try:
            return await run_page_read(render_identity_choices)
        except (ValueError, WorkspaceError) as error:
            _flash(request, str(error))
            return RedirectResponse(
                f"/workspaces/{workspace_id}/mapping",
                status_code=303,
            )

    @router.post("/workspaces/{workspace_id}/mapping/order")
    async def save_workspace_matching_order(
        request: Request,
        workspace_id: str,
    ):
        """Save or reset the isolated Stage 3 table display order."""

        require_session(request)
        form = await _mapping_request_form(request)
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "action",
                "dataset_order",
                "expected_order_version",
                "expected_check_id",
                "active_dataset_id",
            },
        )
        return await run_local_operation(save_matching_order, request, workspace_id, form)

    def save_matching_order(request: Request, workspace_id: str, form):
        """Read current order, save it and render recovery in one local scope."""

        _require_mapping_idle(context, workspace_id)
        actor = request_identity(request, context.identity_resolver).actor
        selection = context.queries.get_mapping_source_selection(workspace_id)
        if selection is None or not selection.datasets:
            raise HTTPException(status_code=422, detail="Source selection missing")
        action = _text(form, "action")
        ordered_dataset_ids = _texts(form, "dataset_order")
        try:
            expected_version = _optional_int(_text(form, "expected_order_version"))
            if action == "reset":
                context.matching_order.reset_preference(
                    workspace_id,
                    expected_version=expected_version,
                    actor=actor,
                )
                message = "Impodo's recommended table order is restored."
            else:
                if action == "apply_recommendation":
                    schema = context.queries.get_odoo_schema_catalog(workspace_id)
                    governance = context.queries.get_schema_governance(workspace_id)
                    draft = context.queries.get_mapping_working_draft(workspace_id)
                    check = context.matching_order.current_check(
                        workspace_id,
                        actor=actor,
                    )
                    if (
                        schema is None
                        or check is None
                        or not context.matching_order.check_is_current(
                            check,
                            selection,
                            schema,
                            governance,
                            draft,
                        )
                    ):
                        raise WorkspaceError(
                            "Check Odoo again before applying this recommendation"
                        )
                    if check.check_id != _text(form, "expected_check_id"):
                        raise WorkspaceError("Review the latest Odoo suggestion before applying it.")
                    ordered_dataset_ids = check.ordered_dataset_ids
                elif action.startswith("move_up:"):
                    ordered_dataset_ids = context.matching_order.move_dataset(
                        ordered_dataset_ids,
                        action.removeprefix("move_up:"),
                        direction="up",
                    )
                elif action.startswith("move_down:"):
                    ordered_dataset_ids = context.matching_order.move_dataset(
                        ordered_dataset_ids,
                        action.removeprefix("move_down:"),
                        direction="down",
                    )
                elif action != "save":
                    raise WorkspaceError("Choose a supported table-order action")
                context.matching_order.save_preference(
                    workspace_id,
                    selection,
                    ordered_dataset_ids,
                    expected_version=expected_version,
                    actor=actor,
                )
                message = (
                    "Odoo-refined recommendation applied."
                    if action == "apply_recommendation"
                    else "Custom table order saved."
                )
        except MatchingOrderVersionConflict as error:
            return _render_mapping(
                request,
                context,
                workspace_id,
                error=str(error),
                status_code=409,
            )
        except WorkspaceError as error:
            return _render_mapping(
                request,
                context,
                workspace_id,
                error=str(error),
                status_code=422,
            )
        active_dataset_id = _text(form, "active_dataset_id")
        active_dataset_index = next(
            (
                index
                for index, item in enumerate(selection.datasets)
                if item.dataset_id == active_dataset_id
            ),
            0,
        )
        _flash(request, message)
        return RedirectResponse(
            _mapping_return_url(
                request,
                workspace_id,
                mapping_dataset=active_dataset_index,
                order_move=1 if action.startswith(("move_up:", "move_down:")) else None,
            ),
            status_code=303,
        )

    @router.post("/workspaces/{workspace_id}/mapping/order/check")
    async def start_workspace_matching_order_check(
        request: Request,
        workspace_id: str,
    ):
        """Start one explicit read-only Odoo refinement of the saved draft."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        form = await _mapping_request_form(request)
        _secure_form(request, form, {"csrf_token"})
        def prepare_order_check():
            _require_mapping_idle(context, workspace_id)
            active = context.matching_order.active_check_attempt(workspace_id, actor=actor)
            if active is not None:
                return active, None, None
            selection = context.queries.get_mapping_source_selection(workspace_id)
            schema = context.queries.get_odoo_schema_catalog(workspace_id)
            governance = context.queries.get_schema_governance(workspace_id)
            draft = context.queries.get_mapping_working_draft(workspace_id)
            state = context.queries.get(workspace_id)
            if selection is None or schema is None or state is None:
                raise WorkspaceError(
                    "Choose and confirm the source and Odoo data before checking"
                )
            preference = context.matching_order.current_preference(
                workspace_id,
                actor=actor,
            )
            tie_break_order = context.matching_order.effective_preference_order(
                preference,
                (item.dataset_id for item in selection.datasets),
            )
            preparation_plan = context.queries.get_derived_entity_plan(workspace_id)
            local = context.matching_order.recommend(
                selection,
                schema,
                draft.definition if draft is not None else None,
                related_links=related_dataset_links(preparation_plan),
                derived_links=derived_consumer_links(preparation_plan),
                tie_break_order=tie_break_order,
            )
            prepared = context.matching_order.prepare_live_check(
                workspace_id,
                selection,
                schema,
                governance,
                draft,
                local,
                tie_break_order=tie_break_order,
                actor=actor,
            )
            attempt = context.matching_order.reserve_live_check(prepared)
            return attempt, prepared, state

        def start_order_check():
            attempt, prepared, state = run_local_operation_sync(prepare_order_check)
            if prepared is not None and state is not None and attempt.check_id == prepared.check_id:
                context.matching_order.start_live_check(
                    prepared,
                    lambda requirements: _read_readiness_snapshots(
                        context, state, requirements, actor=actor,
                    ),
                    local_operation=run_local_operation_sync,
                )
            return attempt

        try:
            attempt = await run_in_threadpool(start_order_check)
        except WorkspaceError as error:
            return await run_page_read(
                _render_mapping,
                request,
                context,
                workspace_id,
                error=str(error),
                status_code=422,
            )
        status_url = (
            f"/workspaces/{workspace_id}/mapping/order/check/{attempt.check_id}"
        )
        if _is_json_request(request):
            return JSONResponse(
                {
                    "check_id": attempt.check_id,
                    "status": attempt.status.value,
                    "status_url": status_url,
                },
                status_code=202,
            )
        return RedirectResponse(
            _mapping_return_url(request, workspace_id, order_check=attempt.check_id),
            status_code=303,
        )

    @router.get("/workspaces/{workspace_id}/mapping/order/check/{check_id}")
    async def workspace_matching_order_check_status(
        request: Request,
        workspace_id: str,
        check_id: str,
    ):
        """Return an aggregate-only status projection for one browser session."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        try:
            attempt = await run_page_read(
                context.matching_order.check_attempt,
                workspace_id,
                check_id,
                actor=actor,
            )
        except WorkspaceError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        return JSONResponse(
            {
                "check_id": attempt.check_id,
                "status": attempt.status.value,
                "phase": attempt.phase.value,
                "message": attempt.message,
                "progress_percent": attempt.progress_percent,
                "failure_message": attempt.failure_message,
                "terminal": attempt.terminal,
                "refresh": attempt.status
                in {
                    MatchingOrderCheckStatus.SUCCEEDED,
                    MatchingOrderCheckStatus.STALE,
                },
            }
        )

    @router.get(
        "/workspaces/{workspace_id}/mapping/field-catalog",
        response_class=HTMLResponse,
    )
    async def workspace_mapping_field_catalog(
        request: Request,
        workspace_id: str,
    ):
        """Return only the saved scalar-field catalogue for browser search."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        # Admission attaches its timing to this response when another search holds the turn.
        queued = Response()
        queued_at = 0.0
        search: MappingCatalogSearch | None = None

        def render_catalog():
            queue_wait_ms = request.state.workspace_page_queue_wait_ms
            if queued_at:
                queue_wait_ms += (perf_counter() - queued_at) * 1000
            response = _render_mapping_field_catalog(
                request, context, workspace_id, catalog_projection_cache,
            )
            _append_server_timing(response, "queue_wait", queue_wait_ms)
            return response

        def admit_catalog() -> Response:
            nonlocal search, queued_at
            _require_mapping_idle(context, workspace_id)
            search_generation = _mapping_catalog_search_generation(request)
            if search_generation is None:
                return render_catalog()
            editor_id, generation = search_generation
            work_key = (workspace_id, actor.identity.issuer, actor.identity.subject_id)
            kind = "relation" if request.query_params.get("catalog") == "relation" else "scalar"
            try:
                search = catalog_searches.register(
                    (*work_key, editor_id, kind), generation, work_key=work_key,
                )
            except MappingCatalogCapacityError:
                return Response(
                    "Field search is busy. Wait a moment and try again.",
                    status_code=503, headers={"Cache-Control": "no-store", "Retry-After": "1"},
                )
            if search is None:
                return _superseded_catalog(generation)
            if search.ready.done():
                return render_catalog()
            queued_at = perf_counter()
            return queued

        def render_waiting_search() -> Response:
            with bind_workspace_access_context(request.state.workspace_access_context):
                _require_mapping_idle(context, workspace_id)
                return render_catalog()

        try:
            response = await run_workspace_page_read(request, admit_catalog)
            if response is queued and search is not None:
                await asyncio.shield(asyncio.wrap_future(search.ready))
                if catalog_searches.is_current(search):
                    response = await run_page_read(render_waiting_search)
                    response.headers["Server-Timing"] = ", ".join(
                        (response.headers["Server-Timing"], queued.headers["Server-Timing"])
                    )
        finally:
            current = catalog_searches.finish(search) if search is not None else False
        if search is not None:
            if not current:
                superseded = _superseded_catalog(search.generation)
                superseded.headers["Server-Timing"] = response.headers.get("Server-Timing", "")
                return superseded
            response.headers["X-Impodo-Catalog-Generation"] = str(search.generation)
            response.headers["X-Impodo-Catalog-Result"] = "current"
        return response

    @router.post("/workspaces/{workspace_id}/mapping/linked-matching-fields")
    async def linked_matching_fields(request: Request, workspace_id: str):
        """Refresh saved company access before discovering linked matching fields."""

        require_session(request)
        form = await request.form()
        _secure_form(request, form, {"csrf_token", "target_model", "target_field"})
        actor = request_identity(request, context.identity_resolver).actor

        def read_inputs():
            context.schema_workspace.authorization.require(
                actor, Capability.MAPPING_EDIT, workspace_id=workspace_id,
            )
            _require_mapping_idle(context, workspace_id)
            state = context.queries.get(workspace_id)
            schema = context.queries.get_odoo_schema_catalog(workspace_id)
            if (
                state.source_mode is not SourceMode.FILE
                or schema is None
                or schema.origin is not SchemaOrigin.LIVE_API
            ):
                raise WorkspaceError("Check Odoo details before loading matching fields")
            parent = next(
                (model for model in schema.models if model.name == _text(form, "target_model")),
                None,
            )
            field = next(
                (item for item in parent.fields if item.name == _text(form, "target_field")),
                None,
            ) if parent else None
            if (
                parent is None or parent.name not in state.intended_models
                or field is None or field.type != "many2one" or not field.relation
                or field.readonly or field.exportable is False or field.company_dependent is True
                or any(model.name == field.relation for model in schema.models)
            ):
                raise WorkspaceError("Choose a current field that links to one existing Odoo record")
            access = prepare_matching_access(
                context, workspace_id, actor=actor, schema=schema,
                expected_revision=state.revision,
            )
            return access, field.relation

        try:
            access, relation_model = await run_local_operation(read_inputs)
            schema = await check_matching_access(
                context, access, actor=actor, request=request,
                trigger="LINKED_MATCHING_FIELDS",
            )
            if schema.pending_refresh is not None:
                return JSONResponse(
                    {
                        "detail": "Odoo fields or access changed. Save progress, then review the Odoo changes.",
                        "review_odoo_details": True,
                    },
                    status_code=422,
                )
            state = access.workspace
            if state.odoo_company is not None and state.odoo_company.context_hash != schema.read_context_hash:
                raise WorkspaceError(
                    "Impodo could not check the selected company. Check Odoo access under Company for this load, then retry."
                )
            fields = await run_in_threadpool(
                _supporting_matching_fields, context, state, schema, relation_model, actor=actor,
            )
        except (ConnectorError, SecretStoreError, WorkspaceError, WorkspaceStateError) as error:
            return JSONResponse({"detail": _mapping_mutation_failure_detail(error)}, status_code=422)
        return JSONResponse({"fields": fields})

    @router.post("/workspaces/{workspace_id}/mapping/value-choices")
    async def workspace_mapping_value_choices(
        request: Request,
        workspace_id: str,
    ):
        """Return bounded source and Odoo choices for the mapping dialog."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        form = await request.form()
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "kind",
                "dataset_id",
                "source_column_key",
                "target_model",
                "target_field",
                "business_key_id",
                "constant_value",
                "refresh",
                "selection_refreshes",
                "check_blank_default",
                "resolver_origin",
                "incoming_dataset_id",
            },
        )
        try:
            kind = _text(form, "kind")
            if kind not in {
                "scalar",
                "relationship",
                "constant_relationship",
            }:
                raise WorkspaceError("Choose a supported Odoo field")
            constant_value = _text(form, "constant_value").strip()
            if len(constant_value) > 10_000 or (constant_value and kind != "constant_relationship"):
                raise WorkspaceError("Choose one valid constant matching value")
            dataset_id = _text(form, "dataset_id")
            source_column_key = _text(form, "source_column_key")
            target_model = _text(form, "target_model")
            target_field = _text(form, "target_field")
            origin = _text(form, "resolver_origin") or "target_catalog"
            if origin not in {"target_catalog", "target_then_dataset"}:
                raise WorkspaceError("Choose an option that checks existing Odoo records")

            def load_source_choices():
                _require_mapping_idle(context, workspace_id)
                workspace_state = context.queries.get(workspace_id)
                selection = context.queries.get_mapping_source_selection(workspace_id)
                schema = context.queries.get_odoo_schema_catalog(workspace_id)
                governance = context.queries.get_schema_governance(workspace_id)
                if selection is None or schema is None:
                    raise WorkspaceError("Freeze the source and confirm the Odoo schema first")
                source_dataset = next(
                    (item for item in selection.datasets if item.dataset_id == dataset_id),
                    None,
                )
                if source_dataset is None or (
                    kind != "constant_relationship"
                    and source_column_key not in {item.stable_key for item in source_dataset.columns}
                ):
                    raise WorkspaceError("Choose one current source column")
                incoming = None
                if kind == "relationship" and origin == "target_then_dataset":
                    related_field = next((item for model in schema.models if model.name == target_model
                                          for item in model.fields if item.name == target_field), None)
                    draft = context.queries.get_mapping_working_draft(workspace_id)
                    incoming = incoming_value_choices(
                        context.categorical_coverage, workspace_id, selection,
                        draft.definition if draft else None,
                        context.queries.get_derived_entity_plan(workspace_id),
                        dataset_id=_text(form, "incoming_dataset_id"),
                        related_model=related_field.relation if related_field and related_field.relation else "",
                    )
                company_access = (
                    prepare_matching_access(
                        context, workspace_id, actor=actor, schema=schema,
                        expected_revision=workspace_state.revision,
                    )
                    if kind in {"relationship", "constant_relationship"}
                    and workspace_state.odoo_company is not None
                    and workspace_state.odoo_company.context_hash != schema.read_context_hash
                    else None
                )
                use_saved_scope = kind == "relationship" and any(
                    model.name == target_model and any(
                        item.name == target_field and item.type == "many2one" and item.required
                        for item in model.fields
                    ) for model in schema.models
                )
                if use_saved_scope:
                    draft = context.queries.get_mapping_working_draft(workspace_id)
                    if draft and draft.definition.source_selection_hash == selection.content_hash:
                        policy = next((item.row_inclusion for item in draft.definition.datasets
                                       if item.dataset_id == dataset_id), None)
                        if policy and (policy.conditions or policy.included_parent_field):
                            parent = (
                                context.categorical_coverage.included_parent_rows(
                                    workspace_id, draft.definition.datasets,
                                ).get(dataset_id)
                                if policy.included_parent_field else None
                            )
                            choices, blank_count = context.categorical_coverage.source_value_choices_and_blank_count(
                                workspace_id, selection, dataset_id, source_column_key, policy,
                                included_parent=parent,
                            )
                            return workspace_state, schema, governance, choices, blank_count, company_access, incoming
                choices = () if kind == "constant_relationship" else _source_value_choices(
                    context, workspace_id, dataset_id, source_column_key,
                )
                blank_count = max(0, source_dataset.row_count - sum(int(str(choice["count"])) for choice in choices))
                return workspace_state, schema, governance, choices, blank_count, company_access, incoming

            (
                workspace_state, schema, governance, source_choices, blank_count, company_access, incoming,
            ) = await run_local_operation(load_source_choices)
            model = next(
                (item for item in schema.models if item.name == target_model),
                None,
            )
            field = next(
                (
                    item
                    for item in (model.fields if model else ())
                    if item.name == target_field
                ),
                None,
            )
            if model is None or field is None:
                raise WorkspaceError("Choose one current Odoo field")
            ambiguous_values: tuple[str, ...] = ()
            target_checked_at: str | None = None
            target_choices_reused = False
            scoped_suggestions: dict[str, str] = {}
            selection_payload = {}
            combined_payload = {}
            if kind == "scalar":
                if field.type != "selection":
                    raise WorkspaceError("This Odoo field is not a choice field")
                target_choices = tuple(
                    {
                        "value": str(value),
                        "label": str(label),
                    }
                    for value, label in field.selection
                )
                target_checked_at = (schema.last_checked_at or schema.captured_at).isoformat()
                target_choices_reused = True
                if _text(form, "refresh") == "1":
                    selection_payload = await refresh_selection_choices(
                        context, workspace_id, target_model, target_field, actor=actor,
                    )
                elif _text(form, "selection_refreshes"):
                    staged = await run_local_operation(load_selection_refresh,
                        context, workspace_id, _text(form, "selection_refreshes"), actor=actor)
                    if staged:
                        staged_field = next(item for model in staged.schema.models if model.name == target_model
                            for item in model.fields if item.name == target_field)
                        target_choices = tuple({"value": code, "label": label} for code, label in staged_field.selection)
            else:
                if governance is None:
                    raise WorkspaceError(
                        "Linked record matching requires confirmed Odoo matching rules"
                    )
                related_model = field.relation
                if (
                    not related_model
                    or field.type not in {"many2one", "many2many"}
                    or (field.type == "many2many" and kind != "constant_relationship")
                ):
                    raise WorkspaceError(
                        "Value matching currently supports linked single records"
                    )
                key = next(
                    (
                        item
                        for item in _related_business_keys(
                            governance.business_keys,
                            related_model,
                            odoo_major_version=recognize_odoo_version(schema.odoo_version).major or -1,
                        )
                        if item.key_id == _text(form, "business_key_id")
                    ),
                    None,
                )
                if key is None:
                    raise WorkspaceError(
                        "Choose how the related Odoo record is identified first"
                    )
                if company_access is not None:
                    schema = await check_matching_access(context, company_access, actor=actor, request=request, trigger="LINKED_VALUE_LOOKUP")
                    if schema.pending_refresh is not None:
                        return JSONResponse(
                            {
                                "detail": "Odoo access or fields changed. Save progress, then review the changes in Odoo data.",
                                "review_odoo_details": True,
                            },
                            status_code=422,
                        )
                    company = workspace_state.odoo_company
                    if company is None or schema.read_context_hash != company.context_hash:
                        raise WorkspaceError(
                            "Impodo could not verify the selected company. Check access under Company for this load."
                        )
                    # The refreshed field can have a different company default.
                    field = next(
                        item
                        for refreshed_model in schema.models
                        if refreshed_model.name == target_model
                        for item in refreshed_model.fields
                        if item.name == target_field
                    )
                (
                    target_choices,
                    ambiguous_values,
                    checked_at,
                    target_choices_reused,
                    scoped_suggestions,
                ) = await run_in_threadpool(
                    _relationship_value_choices,
                    context,
                    workspace_state,
                    schema,
                    target_model,
                    field,
                    key,
                    refresh=_text(form, "refresh") == "1",
                    constant_key_value=constant_value if kind == "constant_relationship" else None,
                    suggest_scoped_names=kind == "relationship" and incoming is None,
                    actor=actor,
                )
                target_checked_at = checked_at.isoformat()
                if incoming is not None:
                    combined_payload = await run_in_threadpool(
                        combined_value_choices,
                        incoming, source_choices, target_choices, ambiguous_values,
                        owner_dataset_id=dataset_id, target_field=target_field,
                        related_model=related_model, scoped_key=bool(key.scope_fields),
                    )
            blank_fallback_available = (
                kind == "relationship" and field.type == "many2one"
                and field.required and not field.readonly and blank_count > 0
            )
            if _text(form, "check_blank_default") == "1":
                if not blank_fallback_available:
                    raise WorkspaceError("Choose a required linked field with blank source values")
                checked = await run_in_threadpool(
                    _refresh_mapping_odoo_defaults, context, workspace_state, schema,
                    ((target_model, (target_field,)),), actor=actor,
                )
                if checked.pending_refresh is not None:
                    raise WorkspaceError("Review the changed Odoo fields before checking this default")
                field = next(item for model in checked.models if model.name == target_model
                             for item in model.fields if item.name == target_field)
            return JSONResponse(
                {
                    "source_choices": source_choices,
                    "target_choices": target_choices,
                    "ambiguous_values": ambiguous_values,
                    "scoped_suggestions": scoped_suggestions,
                    "target_checked_at": target_checked_at,
                    "target_choices_reused": target_choices_reused,
                    **selection_payload,
                    **combined_payload,
                    "allow_blank": kind == "relationship" and not field.required,
                    "blank_source_count": blank_count if blank_fallback_available else 0,
                    "blank_odoo_default_verified": (
                        blank_fallback_available and field.create_default_present
                        and type(field.create_default_value) is int and field.create_default_value > 0
                    ),
                }
            )
        except (
            ArtifactStoreError,
            ConnectorError,
            WorkspaceStateError,
            SecretStoreError,
            SourceLoadError,
            WorkspaceError,
        ) as error:
            read_failure = classify_odoo_read_failure(error)
            return JSONResponse(
                {
                    "detail": str(error),
                    "read_credential_required": (read_failure.asks_for_read_credential),
                    "read_credential_failure_code": (
                        read_failure.code.value
                        if read_failure.asks_for_read_credential
                        else ""
                    ),
                },
                status_code=422,
            )

    @router.post("/workspaces/{workspace_id}/mapping/formula-validation")
    async def workspace_mapping_formula_validation(
        request: Request,
        workspace_id: str,
    ):
        """Return one safe-parser authoring result without changing evidence."""

        require_session(request)
        _require_mapping_idle(context, workspace_id)
        form = await _mapping_request_form(request)
        _secure_form(request, form, {"csrf_token", "dataset_id", "formula"})
        return await run_page_read(validate_formula, form, workspace_id)

    def validate_formula(form, workspace_id: str):
        """Read allowed names and parse the formula off the event loop."""

        selection = context.queries.get_mapping_source_selection(workspace_id)
        if selection is None:
            raise HTTPException(status_code=422, detail="Source selection missing")
        dataset_id = _text(form, "dataset_id")
        source_dataset = next(
            (
                dataset
                for dataset in selection.datasets
                if dataset.dataset_id == dataset_id
            ),
            None,
        )
        if source_dataset is None:
            raise HTTPException(
                status_code=422,
                detail="Choose one current source dataset",
            )
        issue = validate_formula_authoring(
            _text(form, "formula"),
            allowed_names=formula_allowed_names(source_dataset),
        )
        response = JSONResponse(
            {
                "valid": issue is None,
                "issue": issue.portable_dict() if issue is not None else None,
            }
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.get(
        "/workspaces/{workspace_id}/mapping/transformation-impact",
        response_class=HTMLResponse,
    )
    async def workspace_transformation_impact(request: Request, workspace_id: str):
        """Render one bounded page from prepared transformation evidence."""

        require_session(request)
        active_url = _active_preparation_url(context, workspace_id)
        if active_url:
            return RedirectResponse(active_url, status_code=303)
        def render_impact():
            """Read the saved review and render it within one local operation."""
            try:
                evidence = _transformation_impact_evidence(context, workspace_id)
            except WorkspaceError as error:
                return _render_mapping(
                    request,
                    context,
                    workspace_id,
                    error=str(error),
                    status_code=422,
                )
            workspace_state, revision, physical_selection, effective_selection, plan = (
                evidence
            )
            identity = _transformation_impact_identity(
                revision,
                physical_selection,
                effective_selection,
                plan,
            )
            snapshot = context.queries.get_transformation_impact_snapshot(
                workspace_id,
                identity,
            )
            (
                datasets,
                field_labels,
                field_choices,
                selection_labels,
            ) = _transformation_impact_labels(
                context, workspace_id, revision, effective_selection
            )
            filters = _transformation_impact_filters(
                dataset=request.query_params.get("dataset", ""),
                outcome=request.query_params.get("outcome", ""),
                target_field=request.query_params.get("field", ""),
                query=request.query_params.get("q", ""),
                allowed_datasets={item[0] for item in datasets},
                allowed_fields={item[0] for item in field_choices},
            )
            page = None
            previous_url = None
            next_url = None
            rows = ()
            outcome_urls = {
                outcome: _transformation_impact_url(
                    workspace_id,
                    replace(filters, outcome=outcome),
                )
                for outcome in TRANSFORMATION_IMPACT_OUTCOMES
            }
            if snapshot is not None:
                after = _optional_nonnegative_query_int(request.query_params.get("after"))
                before = (
                    None
                    if after is not None
                    else _optional_nonnegative_query_int(request.query_params.get("before"))
                )
                page = context.queries.get_transformation_impact_page(
                    workspace_id,
                    identity,
                    filters,
                    page_size=TRANSFORMATION_IMPACT_PAGE_SIZE,
                    after=after,
                    before=before,
                )
                rows = _transformation_impact_row_views(page.rows)
                if page.previous_before is not None:
                    previous_url = _transformation_impact_url(
                        workspace_id,
                        filters,
                        before=page.previous_before,
                    )
                if page.next_after is not None:
                    next_url = _transformation_impact_url(
                        workspace_id,
                        filters,
                        after=page.next_after,
                    )
            return _render(
                request,
                "workspace_transformation_impact.html",
                workspace_state=workspace_state,
                revision=revision,
                snapshot=snapshot,
                report=snapshot.report if snapshot is not None else None,
                field_counts=selected_field_counts(snapshot, filters),
                rule_impact_views=_transformation_rule_impact_views(
                    request,
                    workspace_id,
                    snapshot,
                    revision,
                    effective_selection,
                    field_labels,
                    selection_labels,
                ),
                rows=rows,
                datasets=datasets,
                field_labels=field_labels,
                field_choices=field_choices,
                filters=filters,
                impact_page=page,
                outcome_urls=outcome_urls,
                previous_url=previous_url,
                next_url=next_url,
                error=None,
            )

        return await run_page_read(render_impact)

    @router.post("/workspaces/{workspace_id}/mapping/transformation-impact/prepare")
    async def prepare_transformation_impact(request: Request, workspace_id: str):
        """Prepare one hash-bound local snapshot without contacting Odoo."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        _require_mapping_idle(context, workspace_id)
        form = await request.form()
        _secure_form(request, form, {"csrf_token"})
        return await run_local_operation(prepare_impact, request, workspace_id, actor)

    def prepare_impact(request: Request, workspace_id: str, actor: Actor):
        """Prepare changed-value evidence and render recovery in one local scope."""

        try:
            evidence = _transformation_impact_evidence(context, workspace_id)
        except WorkspaceError as error:
            return _render_mapping(
                request,
                context,
                workspace_id,
                error=str(error),
                status_code=422,
            )
        workspace_state, revision, _physical_selection, effective_selection, _plan = (
            evidence
        )

        try:
            context.transformation_impacts.prepare_snapshot(
                workspace_id,
                actor=actor,
            )
        except (OSError, ReadinessError, WorkspaceError) as error:
            (
                datasets,
                field_labels,
                field_choices,
                _selection_labels,
            ) = _transformation_impact_labels(
                context, workspace_id, revision, effective_selection
            )
            return _render(
                request,
                "workspace_transformation_impact.html",
                workspace_state=workspace_state,
                revision=revision,
                snapshot=None,
                report=None,
                rule_impact_views=(),
                rows=(),
                datasets=datasets,
                field_labels=field_labels,
                field_choices=field_choices,
                filters=TransformationImpactFilter(),
                impact_page=None,
                outcome_urls={},
                previous_url=None,
                next_url=None,
                error=str(error),
                status_code=422,
            )
        _flash(request, "The changed-value comparison is ready.")
        return RedirectResponse(
            f"/workspaces/{workspace_id}/mapping/transformation-impact",
            status_code=303,
        )

    @router.post("/workspaces/{workspace_id}/mapping/transformation-impact.csv")
    async def download_transformation_impact(request: Request, workspace_id: str):
        """Download matching persisted impact rows without recomputing them."""

        require_session(request)
        _require_mapping_idle(context, workspace_id)
        form = await request.form()
        _secure_form(
            request,
            form,
            {"csrf_token", "dataset", "outcome", "field", "q"},
        )
        try:
            evidence = _transformation_impact_evidence(context, workspace_id)
        except WorkspaceError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        _project, revision, physical_selection, effective_selection, plan = evidence
        identity = _transformation_impact_identity(
            revision,
            physical_selection,
            effective_selection,
            plan,
        )
        (
            datasets,
            _field_labels,
            field_choices,
            _selection_labels,
        ) = _transformation_impact_labels(
            context, workspace_id, revision, effective_selection
        )
        filters = _transformation_impact_filters(
            dataset=_text(form, "dataset"),
            outcome=_text(form, "outcome"),
            target_field=_text(form, "field"),
            query=_text(form, "q"),
            allowed_datasets={item[0] for item in datasets},
            allowed_fields={item[0] for item in field_choices},
        )
        if (
            context.queries.get_transformation_impact_snapshot(
                workspace_id,
                identity,
            )
            is None
        ):
            raise HTTPException(
                status_code=422,
                detail="Prepare the current transformation impact first",
            )

        hash_token = revision.definition.content_hash.removeprefix("sha256:")[:16]
        filter_token = hashlib.sha256(
            json.dumps(
                {
                    "dataset": filters.dataset,
                    "outcome": filters.outcome,
                    "field": filters.target_field,
                    "q": filters.query,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()[:12]
        scope = (
            "filtered"
            if any(
                (
                    filters.dataset,
                    filters.outcome,
                    filters.target_field,
                    filters.query,
                )
            )
            else "all"
        )
        filename = (
            f"transformation-impact-{scope}-v{revision.version}-"
            f"{hash_token}-{filter_token}.csv"
        )

        def csv_chunks():
            stream = StringIO(newline="")
            writer = csv.writer(stream)
            stream.write("\ufeff")
            writer.writerow(
                (
                    "Dataset",
                    "Excel row",
                    "Source column",
                    "Odoo target field",
                    "Raw source",
                    "Proposed value",
                    "Rules applied",
                    "Result",
                    "Message",
                )
            )
            yield stream.getvalue()
            stream.seek(0)
            stream.truncate(0)
            for index, row in enumerate(
                context.queries.iter_transformation_impact_rows(
                    workspace_id,
                    identity,
                    filters,
                ),
                start=1,
            ):
                writer.writerow(
                    tuple(
                        _safe_spreadsheet_text(value)
                        for value in (
                            row.dataset,
                            row.source_row,
                            row.source_column,
                            row.target_field,
                            row.raw_value,
                            row.proposed_value,
                            row.rules,
                            row.outcome,
                            row.message,
                        )
                    )
                )
                if index % 1_000 == 0:
                    yield stream.getvalue()
                    stream.seek(0)
                    stream.truncate(0)
            if stream.tell():
                yield stream.getvalue()

        return StreamingResponse(
            csv_chunks(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.get("/workspaces/{workspace_id}/mapping/mutation-receipts/{operation_id}")
    async def mapping_mutation_receipt(
        request: Request,
        workspace_id: str,
        operation_id: str,
    ):
        """Resolve a timed-out browser mutation without repeating its write."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor

        def read_outcome():
            try:
                receipt = context.mapping_workspace.get_mutation_receipt(
                    workspace_id, operation_id, actor=actor,
                )
            except WorkspaceError:
                receipt = None
            if receipt is None:
                return {
                    "operation_id": operation_id,
                    "status": "not_found",
                    "failure_code": "MAPPING_OPERATION_NOT_FOUND",
                    "message": "Impodo has no receipt for this operation yet.",
                }
            return _recovered_mapping_outcome(context, request, receipt, actor=actor)

        return JSONResponse(await run_page_read(read_outcome))

    @router.post("/workspaces/{workspace_id}/mapping/save")
    async def save_workspace_mapping(request: Request, workspace_id: str):
        """Run one explicit save, check, or confirmation command."""

        require_session(request)
        json_request = _is_json_request(request)
        if json_request:
            require_csrf(request, request.headers.get("x-csrf-token", ""))
        try:
            body = await read_mapping_body(request)
        except (HTTPException, ValueError) as error:
            return await run_local_operation(
                run_mapping_command, request, workspace_id, None, form_error=error,
            )
        result = await run_local_operation(run_mapping_command, request, workspace_id, body)
        if isinstance(result, _MappingRemoteStep):
            return await result.run()
        return result

    def run_mapping_command(
        request: Request,
        workspace_id: str,
        body: bytes | None,
        *,
        form_error: Exception | None = None,
    ) -> Response | _MappingRemoteStep:
        """Reserve, apply and read back one contiguous local Match data command."""

        json_request = _is_json_request(request)
        source_redirect = source_stage_redirect_sync(request, context, workspace_id)
        if source_redirect is not None:
            if json_request:
                return JSONResponse(
                    {
                        "detail": request.session.pop("flash", ""),
                        "redirect_url": source_redirect.headers["location"],
                    },
                    status_code=409,
                )
            return source_redirect
        active_url = _active_preparation_url(context, workspace_id)
        if active_url:
            message = (
                "Preparation is using this workspace's saved data. Wait for it "
                "to finish before changing field matches."
            )
            if json_request:
                return JSONResponse(
                    {"detail": message, "redirect_url": active_url},
                    status_code=409,
                )
            _flash(request, message)
            return RedirectResponse(active_url, status_code=303)
        actor = request_identity(request, context.identity_resolver).actor
        requested_dataset = _optional_nonnegative_query_int(
            request.query_params.get("mapping_dataset")
        )
        mapping_return_url = _mapping_return_url(request, workspace_id)
        operation_id = ""
        mutation_started = False
        row_review_check_started = False
        dependency_repairs = ()
        completed_receipt = None
        conflict_datasets = ()
        conflict_schema = None
        conflict_selection = None

        def recover_mapping_command(error: Exception) -> Response:
            if isinstance(error, MappingVersionConflict):
                rejected = _reject_mapping_mutation(
                    context,
                    workspace_id,
                    operation_id,
                    mutation_started=mutation_started,
                    failure_code=error.code,
                    failure_detail=str(error),
                    actor=actor,
                )
                if (
                    json_request
                    and rejected is not None
                    and rejected.state is MappingMutationState.COMMITTED
                ):
                    payload = _mapping_mutation_receipt_payload(
                        request,
                        workspace_id,
                        rejected,
                    )
                    payload.update(
                        {
                            "message": (
                                "The Odoo-field decision was saved, but checking "
                                "met a newer mapping version. Reload to continue "
                                "from the saved state."
                            ),
                            "follow_up_status": "conflict",
                        }
                    )
                    return JSONResponse(payload)
                if json_request:
                    payload = (
                        _mapping_mutation_receipt_payload(
                            request,
                            workspace_id,
                            rejected,
                        )
                        if rejected is not None
                        else {
                            "operation_id": operation_id,
                            "status": "rejected",
                            "failure_code": error.code,
                        }
                    )
                    conflict_payload: dict[str, object] = dict(payload)
                    conflict_payload.update(
                        {
                            "detail": str(error),
                            "submitted_working_draft_version": (
                                error.submitted_working_draft_version
                            ),
                            "submitted_mapping_revision_version": (
                                error.submitted_mapping_revision_version
                            ),
                            "current_working_draft_version": (
                                error.current_working_draft_version
                            ),
                            "current_mapping_revision_version": (
                                error.current_mapping_revision_version
                            ),
                            "recovery": {
                                "reload_url": _mapping_return_url(
                                    request,
                                    workspace_id,
                                ),
                                "copy_edits": True,
                            },
                        }
                    )
                    return JSONResponse(conflict_payload, status_code=409)
                request.session["mapping_error"] = str(error)
                return RedirectResponse(mapping_return_url, status_code=303)
            if isinstance(error, HTTPException):
                rejected = _reject_mapping_mutation(
                    context,
                    workspace_id,
                    operation_id,
                    mutation_started=mutation_started,
                    failure_code=f"HTTP_{error.status_code}",
                    failure_detail=str(error.detail),
                    actor=actor,
                )
                if json_request and rejected is not None:
                    payload = _mapping_mutation_receipt_payload(
                        request,
                        workspace_id,
                        rejected,
                    )
                    payload["detail"] = str(error.detail)
                    return JSONResponse(payload, status_code=error.status_code)
                return _mapping_save_error_response(
                    request,
                    workspace_id,
                    error,
                    json_request=json_request,
                )
            if isinstance(error, (SupportingPlanIncompleteError, SupportingReviewRequiredError)):
                set_diagnostic_supporting_failure(request, error)
            failure_code = (
                _ROW_REVIEW_FAILURE_CODE
                if row_review_check_started
                else _mapping_mutation_failure_code(error)
            )
            rejected = _reject_mapping_mutation(
                context,
                workspace_id,
                operation_id,
                mutation_started=mutation_started,
                failure_code=failure_code,
                failure_detail=_mapping_mutation_failure_detail(error),
                actor=actor,
            )
            if (
                json_request
                and rejected is not None
                and rejected.state is MappingMutationState.COMMITTED
            ):
                payload = _mapping_mutation_receipt_payload(
                    request,
                    workspace_id,
                    rejected,
                )
                payload["message"] = (
                    "The Match data change was saved. Reload to continue from "
                    "the committed state."
                )
                return JSONResponse(payload)
            if json_request:
                def read_rejected_versions():
                    return (
                        context.queries.get_mapping_working_draft(workspace_id),
                        context.queries.get_mapping_revision(workspace_id),
                    )
                current_working, current_revision = read_rejected_versions()
                set_diagnostic_working_draft_version(
                    request,
                    current_working.version if current_working else None,
                )
                payload = {
                    "detail": str(error),
                    "operation_id": operation_id,
                    "status": "rejected",
                    "failure_code": failure_code,
                    "expected_working_draft_version": (
                        current_working.version if current_working else None
                    ),
                    "expected_parent_version": (
                        current_revision.version if current_revision else None
                    ),
                }
                if rejected is not None:
                    payload.update(rejected.portable_dict())
                    payload["detail"] = str(error)
                if (isinstance(error, SupportingReviewRequiredError) and error.conflicts
                    and conflict_schema is not None and conflict_selection is not None):
                    payload["supporting_conflicts"] = supporting_conflict_views(
                        error.conflicts, conflict_schema, conflict_selection, workspace_id, conflict_datasets,
                    )
                if row_review_check_started:
                    payload["partial_save"] = True
                    payload["detail"] = _row_review_failure_detail(str(error))
                return JSONResponse(payload, status_code=422)
            request.session["mapping_error"] = str(error)
            return RedirectResponse(
                mapping_return_url,
                status_code=303,
            )

        def finish_mapping_response(message, completed_receipt=None):
            if json_request:
                if completed_receipt is not None:
                    payload = _mapping_mutation_receipt_payload(
                        request,
                        workspace_id,
                        completed_receipt,
                    )
                    payload.update(
                        {
                            "message": message,
                            "redirect_url": mapping_return_url,
                        }
                    )
                    return JSONResponse(payload)
                return JSONResponse(
                    _mapping_mutation_result_payload(
                        context,
                        request,
                        workspace_id,
                        operation_id,
                        message=message,
                        redirect_url=mapping_return_url,
                        actor=actor,
                    )
                )
            return RedirectResponse(
                mapping_return_url,
                status_code=303,
            )


        try:
            if form_error is not None:
                raise form_error
            if body is None:
                raise TypeError("A mapping request body is required")
            form = decode_mapping_form(request, body)

            def begin_mapping_command():
                nonlocal operation_id, mutation_started
                source = context.queries.get_mapping_source_selection_with_package(workspace_id)
                if source is None:
                    raise HTTPException(
                        status_code=422,
                        detail="Source selection missing",
                    )
                selection, package = source
                schema = context.queries.get_odoo_schema_catalog(workspace_id)
                governance = context.queries.get_schema_governance(workspace_id)
                if schema is None:
                    raise HTTPException(
                        status_code=422,
                        detail="Odoo schema missing",
                    )
                allowed = _mapping_allowed_fields(form, selection, schema)
                _secure_form(request, form, allowed)
                action = _text(form, "action")
                if action not in {
                    "save_progress",
                    "draft",
                    "confirm_rows",
                    "submit",
                    "remove_readonly",
                    "confirm_defaults",
                    "refresh_defaults",
                } and not action.startswith(("set_disposition:", "clear_disposition:")):
                    raise WorkspaceError("Choose a supported matching action")
                expected_parent = _optional_int(_text(form, "expected_parent_version"))
                expected_working_version = _optional_int(
                    _text(form, "expected_working_draft_version")
                )
                operation_id = _text(form, "operation_id") or str(uuid4())
                set_diagnostic_mapping_operation_id(request, operation_id)
                request.state.diagnostic_mapping_action = _mapping_mutation_action(action).value
                receipt = context.mapping_workspace.begin_mutation(
                    workspace_id,
                    operation_id=operation_id,
                    action=_mapping_mutation_action(action),
                    request_hash=_mapping_mutation_request_hash(form),
                    submitted_working_draft_version=expected_working_version,
                    submitted_mapping_revision_version=expected_parent,
                    actor=actor,
                )
                mutation_started = True
                access_check = (
                    prepare_matching_access(
                        context, workspace_id, actor=actor, schema=schema, verified_package=package,
                    )
                    if action == "draft" and not receipt.replayed else None
                )
                return (
                    selection,
                    schema,
                    governance,
                    action,
                    expected_parent,
                    expected_working_version,
                    operation_id,
                    receipt,
                    access_check,
                )

            (
                selection,
                schema,
                governance,
                action,
                expected_parent,
                expected_working_version,
                operation_id,
                receipt,
                access_check,
            ) = begin_mapping_command()
            conflict_schema, conflict_selection = schema, selection
            active_dataset = min(
                requested_dataset if requested_dataset is not None else 0,
                max(len(selection.datasets) - 1, 0),
            )
            mapping_return_url = (
                f"{_mapping_return_url(request, workspace_id)}"
                f"#mapping-dataset-{active_dataset}"
            )
            mutation_started = True
            if receipt.replayed:
                payload = _recovered_mapping_outcome(
                    context, request, receipt, actor=actor,
                    inputs=MappingCheckInputs(selection, schema, governance),
                )
                if json_request:
                    status_code = (
                        200
                        if receipt.state is MappingMutationState.COMMITTED
                        else (
                            409
                            if receipt.state is MappingMutationState.REJECTED
                            else 202
                        )
                    )
                    return JSONResponse(payload, status_code=status_code)
                _flash(request, str(payload["message"]))
                if receipt.action is MappingMutationAction.CHECK_MATCHES:
                    mapping_return_url = str(payload["redirect_url"])
                return RedirectResponse(mapping_return_url, status_code=303)
            if action.startswith(("set_disposition:", "clear_disposition:")):
                parts = action.split(":")
                expected_parts = 4 if parts[0] == "set_disposition" else 3
                if len(parts) != expected_parts:
                    raise WorkspaceError("The Odoo-required field decision is invalid")
                dataset_index = _optional_int(parts[1])
                if (
                    dataset_index is None
                    or dataset_index < 0
                    or dataset_index >= len(selection.datasets)
                ):
                    raise WorkspaceError("The matching table is no longer current")
                handling = (
                    TargetFieldHandling(parts[3])
                    if parts[0] == "set_disposition"
                    else None
                )
                draft = context.mapping_workspace.set_target_field_disposition(
                    workspace_id,
                    dataset_id=selection.datasets[dataset_index].dataset_id,
                    target_field=parts[2],
                    handling=handling,
                    expected_version=expected_working_version,
                    actor=actor,
                    operation_id=operation_id,
                )
                decision_base_url = _mapping_return_url(
                    request,
                    workspace_id,
                    mapping_dataset=dataset_index,
                )
                if handling is TargetFieldHandling.ODOO_DEFAULT:
                    draft, validation = _check_saved_default_decision(
                        context,
                        workspace_id,
                        draft,
                        expected_parent_version=expected_parent,
                        operation_id=operation_id,
                        actor=actor,
                    )
                    message = _checked_default_message(
                        "Odoo will choose this value.",
                        validation,
                    )
                    decision_return_url = _checked_mapping_return_url(
                        request,
                        workspace_id,
                        validation,
                        success_url=(
                            f"{decision_base_url}#mapping-dataset-{dataset_index}"
                        ),
                    )
                else:
                    message = (
                        "Saved the Odoo-required field decision. "
                        "Check matches again when ready."
                        if handling is not None
                        else "Cleared the Odoo-required field decision."
                    )
                    decision_return_url = f"{decision_base_url}#next-step-blockers"
                if json_request:
                    return JSONResponse(
                        _mapping_mutation_result_payload(
                            context,
                            request,
                            workspace_id,
                            operation_id,
                            message=message,
                            redirect_url=decision_return_url,
                            actor=actor,
                        )
                    )
                _flash(request, message)
                return RedirectResponse(decision_return_url, status_code=303)
            if action == "remove_readonly":
                working_draft, removed_count = context.mapping_workspace.remove_readonly_field_mappings(
                    workspace_id,
                    expected_version=expected_working_version,
                    actor=actor,
                    operation_id=operation_id,
                )
                message = (
                    f"Removed {removed_count} Odoo-managed field "
                    f"match{'es' if removed_count != 1 else ''}. "
                    "Check matches again when ready."
                )
                if json_request:
                    return JSONResponse(
                        _mapping_mutation_result_payload(
                            context,
                            request,
                            workspace_id,
                            operation_id,
                            message=message,
                            redirect_url=mapping_return_url,
                            actor=actor,
                        )
                    )
                _flash(request, message)
                return RedirectResponse(mapping_return_url, status_code=303)
            if action == "confirm_defaults":
                working_draft, confirmed_count = context.mapping_workspace.confirm_available_odoo_defaults(
                    workspace_id,
                    expected_version=expected_working_version,
                    actor=actor,
                    operation_id=operation_id,
                )
                working_draft, validation = _check_saved_default_decision(
                    context,
                    workspace_id,
                    working_draft,
                    expected_parent_version=expected_parent,
                    operation_id=operation_id,
                    actor=actor,
                )
                message = _checked_default_message(
                    f"Confirmed {confirmed_count} Odoo default"
                    f"{'s' if confirmed_count != 1 else ''}.",
                    validation,
                )
                decision_return_url = _checked_mapping_return_url(
                    request,
                    workspace_id,
                    validation,
                    success_url=mapping_return_url,
                )
                if json_request:
                    return JSONResponse(
                        _mapping_mutation_result_payload(
                            context,
                            request,
                            workspace_id,
                            operation_id,
                            message=message,
                            redirect_url=decision_return_url,
                            actor=actor,
                        )
                    )
                _flash(request, message)
                return RedirectResponse(decision_return_url, status_code=303)
            if action == "refresh_defaults":
                requested_fields = context.mapping_workspace.default_recovery_fields(
                    workspace_id,
                    actor=actor,
                )
                workspace_state = context.queries.get(workspace_id)
                def publish_defaults(refreshed_schema):
                    try:
                        context.mapping_workspace.current_check_inputs(
                            workspace_id, actor=actor,
                            expected=MappingCheckInputs(selection, refreshed_schema, governance),
                        )
                        if refreshed_schema.pending_refresh is not None:
                            change_count = refreshed_schema.pending_refresh.change_count
                            message = (
                                "Odoo changed since these fields were checked. Review "
                                f"{change_count} Odoo change"
                                f"{'s' if change_count != 1 else ''}; your checked "
                                "matches are preserved."
                            )
                            schema_review_url = (
                                f"/workspaces/{workspace_id}/schema#odoo-details"
                            )
                            context.mapping_workspace.complete_mutation(
                                workspace_id,
                                operation_id,
                                actor=actor,
                                content_identity=refreshed_schema.content_hash,
                            )
                            _flash(request, message)
                            if json_request:
                                return JSONResponse(
                                    _mapping_mutation_result_payload(
                                        context,
                                        request,
                                        workspace_id,
                                        operation_id,
                                        message=message,
                                        redirect_url=schema_review_url,
                                        actor=actor,
                                    )
                                )
                            return RedirectResponse(schema_review_url, status_code=303)
                        working_draft, confirmed_count = context.mapping_workspace.confirm_available_odoo_defaults(
                            workspace_id,
                            expected_version=expected_working_version,
                            actor=actor,
                            operation_id=operation_id,
                        )
                        working_draft, validation = _check_saved_default_decision(
                            context,
                            workspace_id,
                            working_draft,
                            expected_parent_version=expected_parent,
                            operation_id=operation_id,
                            actor=actor,
                        )
                        message = _checked_default_message(
                            f"Odoo will decide {confirmed_count} required field"
                            f"{'s' if confirmed_count != 1 else ''} using the defaults "
                            "checked for this target.",
                            validation,
                        )
                        decision_return_url = _checked_mapping_return_url(
                            request,
                            workspace_id,
                            validation,
                            success_url=mapping_return_url,
                        )
                        if json_request:
                            return JSONResponse(
                                _mapping_mutation_result_payload(
                                    context,
                                    request,
                                    workspace_id,
                                    operation_id,
                                    message=message,
                                    redirect_url=decision_return_url,
                                    actor=actor,
                                )
                            )
                        _flash(request, message)
                        return RedirectResponse(decision_return_url, status_code=303)

                    except (MappingVersionConflict, HTTPException, ConnectorError, SecretStoreError, ValueError, MigrationRunPlanningError, WorkspaceError) as error:
                        return recover_mapping_command(error)

                async def refresh_after_remote():
                    try:
                        refreshed_schema = await run_in_threadpool(
                            _refresh_mapping_odoo_defaults,
                            context,
                            workspace_state,
                            schema,
                            requested_fields,
                            actor=actor,
                        )
                    except (MappingVersionConflict, HTTPException, ConnectorError, SecretStoreError, ValueError, MigrationRunPlanningError, WorkspaceError) as error:
                        return await run_local_operation(recover_mapping_command, error)
                    return await run_local_operation(publish_defaults, refreshed_schema)

                return _MappingRemoteStep(refresh_after_remote)

            def prepare_mapping_datasets():
                active_definition = _active_mapping_definition(
                    context,
                    workspace_id,
                    selection,
                    schema,
                    governance,
                    for_authoring=action != "confirm_rows",
                )
                selection_refresh = load_selection_refresh(
                    context, workspace_id, _text(form, "selection_refreshes"), actor=actor,
                )
                if selection_refresh and action not in {"save_progress", "draft"}:
                    raise WorkspaceError("Check the refreshed choices before confirming matches.")
                effective_schema = selection_refresh.schema if selection_refresh else schema
                effective_governance = selection_refresh.governance if selection_refresh else governance
                if action == "confirm_rows":
                    if active_definition is None:
                        raise WorkspaceError(
                            "Check the current mapping before confirming rows"
                        )
                    return active_definition, active_definition.datasets, (), None
                access = context.workspace_access.require(
                    actor,
                    Capability.PROJECT_VIEW,
                    workspace_id=workspace_id,
                )
                fixed_controls = {}
                if (
                    active_definition is not None
                    and access.recipe_application_id is not None
                ):
                    fixed_controls = {
                        item.dataset_id: item
                        for item in active_definition.datasets
                        if len(item.effective_control_totals)
                        == len(item.control_definitions)
                    }
                datasets = _mapping_datasets_from_form(
                    form,
                    selection,
                    effective_schema,
                    effective_governance,
                    fixed_controls=fixed_controls,
                )
                constant_fields = {
                    (dataset.dataset_id, relation.target_field)
                    for dataset in datasets for relation in dataset.relationships
                    if relation.value_source is RelationshipValueSource.CONSTANT_EXISTING
                }
                datasets = _merge_partial_mapping_datasets(
                    datasets,
                    active_definition,
                    form,
                    selection,
                    schema,
                )
                datasets = _require_selected_company_scopes(
                    context, workspace_id, datasets, schema, actor=actor,
                    constant_fields=constant_fields,
                )
                dependency_repair = repair_unambiguous_incoming_dependencies(
                    datasets,
                    selection,
                    schema,
                    governance,
                )
                return (
                    active_definition,
                    dependency_repair.datasets,
                    dependency_repair.repairs,
                    selection_refresh,
                )

            (
                _active_definition,
                datasets,
                dependency_repairs,
                selection_refresh,
            ) = prepare_mapping_datasets()
            conflict_datasets = datasets
            if action == "confirm_rows":
                context.row_inclusion_reviews.confirm_current(
                    workspace_id,
                    datasets=datasets,
                    expected_revision_version=expected_parent,
                    expected_working_draft_version=expected_working_version,
                    actor=actor,
                    operation_id=operation_id,
                )
                message = "Rows to use confirmed."
                mapping_return_url = (
                    f"{_mapping_return_url(request, workspace_id, step='confirm')}#rows-to-use-review"
                )
                _flash(request, message)
            elif action == "save_progress":

                def save_progress():
                    working_draft = context.mapping_workspace.save_working_draft(
                        workspace_id,
                        datasets=datasets,
                        expected_version=expected_working_version,
                        actor=actor,
                        operation_id=operation_id,
                        schema_refresh=selection_refresh,
                    )
                    formula_issues = mapping_formula_authoring_issues(
                        working_draft.definition.datasets,
                        selection,
                    )
                    preparation_plan = context.queries.get_derived_entity_plan(
                        workspace_id
                    )
                    recommendation = context.matching_order.recommend(
                        selection,
                        schema,
                        working_draft.definition,
                        related_links=related_dataset_links(preparation_plan),
                        derived_links=derived_consumer_links(preparation_plan),
                    )
                    receipt = context.mapping_workspace.get_mutation_receipt(
                        workspace_id,
                        operation_id,
                        actor=actor,
                    )
                    if (
                        receipt is None
                        or receipt.state is not MappingMutationState.COMMITTED
                    ):
                        raise WorkspaceError(
                            "Impodo could not verify the saved Match data "
                            "operation receipt"
                        )
                    saved_validation = (
                        context.queries.get_mapping_validation(workspace_id, expected_parent)
                        if expected_parent is not None else None
                    )
                    if (
                        saved_validation is not None
                        and saved_validation.mapping_content_hash != working_draft.content_hash
                    ):
                        saved_validation = None
                    return (
                        working_draft,
                        formula_issues,
                        receipt,
                        matching_table_progress(
                            selection,
                            selection_refresh.schema if selection_refresh else schema,
                            selection_refresh.governance if selection_refresh else governance,
                            None,
                            working_draft,
                            validation=saved_validation,
                            formula_issues=formula_issues,
                            recommendation=recommendation,
                        ),
                    )

                (
                    working_draft,
                    formula_issues,
                    receipt,
                    table_progress,
                ) = save_progress()
                set_diagnostic_working_draft_version(
                    request,
                    working_draft.version,
                )
                save_message = (
                    saved_with_formula_issues_message(len(formula_issues))
                    if formula_issues
                    else "Progress saved. Check matches when ready."
                )
                save_message = _with_incoming_dependency_notice(
                    save_message,
                    dependency_repairs,
                )
                progress_return_url = (
                    f"{_mapping_return_url(request, workspace_id)}"
                    f"#mapping-dataset-{active_dataset}"
                )
                if json_request:
                    payload = _mapping_mutation_receipt_payload(
                        request,
                        workspace_id,
                        receipt,
                    )
                    payload.update(
                        {
                            "message": save_message,
                            "redirect_url": progress_return_url,
                            "saved_at": working_draft.updated_at.isoformat(),
                            "table_progress": table_progress,
                            "authoring_issues": [
                                issue.portable_dict() for issue in formula_issues
                            ],
                        }
                    )
                    return JSONResponse(payload)
                _flash(
                    request,
                    save_message,
                )
                return RedirectResponse(
                    progress_return_url,
                    status_code=303,
                )
            elif action == "draft":
                def publish_check(save_supporting_values: Callable[[], object] | None):
                    nonlocal row_review_check_started, completed_receipt, mapping_return_url
                    try:
                        if save_supporting_values is not None:
                            save_supporting_values()
                        checks_rows = any(
                            item.row_inclusion.mode is RowInclusionMode.MATCHING_ROWS for item in datasets
                        )
                        _revision, validation = context.mapping_workspace.check_definition(
                            workspace_id,
                            datasets=datasets,
                            expected_parent_version=expected_parent,
                            expected_working_draft_version=(expected_working_version),
                            actor=actor,
                            schema_refresh=selection_refresh,
                            expected_inputs=MappingCheckInputs(selection, schema, governance),
                            verify_reader_selection=lambda: access_check.verify_reader_selection(context, actor),
                            operation_id=operation_id,
                            complete_after_row_review=checks_rows,
                        )
                        row_review = None
                        if checks_rows and validation.status is not MappingValidationStatus.INVALID:
                            row_review_check_started = True
                            row_review = context.row_inclusion_reviews.check_current(
                                workspace_id,
                                actor=actor,
                                operation_id=operation_id,
                                require_check_binding=True,
                            )
                        completed_receipt = context.mapping_workspace.get_mutation_receipt(
                            workspace_id,
                            operation_id,
                            actor=actor,
                        )
                        if (
                            completed_receipt is None
                            or completed_receipt.state is not MappingMutationState.COMMITTED
                        ):
                            raise WorkspaceError(
                                "Impodo could not verify the saved Match data "
                                "operation receipt"
                            )
                        if (
                            row_review and row_review.confirmable and row_review.excluded_count
                            and context.row_inclusion_reviews.confirmed(workspace_id, row_review, actor=actor)
                        ):
                            row_review = None
                        message, mapping_return_url = _checked_mapping_result(
                            workspace_id, validation.status, row_review
                        )
                        message = _with_incoming_dependency_notice(
                            message,
                            dependency_repairs,
                        )
                        _flash(request, message)
                    except (MappingVersionConflict, HTTPException, ConnectorError, SecretStoreError, ValueError, MigrationRunPlanningError, WorkspaceError) as error:
                        return recover_mapping_command(error)
                    return finish_mapping_response(message, completed_receipt)

                async def check_after_remote():
                    nonlocal schema
                    try:
                        if access_check is not None:
                            schema = await check_matching_access(context, access_check, actor=actor, request=request)
                            if schema.pending_refresh is not None:
                                raise WorkspaceError(
                                    "Odoo fields or access changed and need review in Odoo data. "
                                    "Your matching edits are kept on this page; save progress before reviewing the changes."
                                )
                        save_supporting_values = await run_in_threadpool(
                            _capture_mapping_supporting_values,
                            context,
                            workspace_id,
                            schema,
                            datasets,
                            actor=actor,
                        )

                    except (MappingVersionConflict, HTTPException, ConnectorError, SecretStoreError, ValueError, MigrationRunPlanningError, WorkspaceError) as error:
                        return await run_local_operation(recover_mapping_command, error)
                    return await run_local_operation(publish_check, save_supporting_values)

                return _MappingRemoteStep(check_after_remote)
            else:
                submission = context.mapping_workspace.submit_current(
                    workspace_id,
                    datasets=datasets,
                    expected_version=expected_parent,
                    expected_working_draft_version=(expected_working_version),
                    warning_acknowledgements=_texts(form, "warning_acknowledgement"),
                    actor=actor,
                    operation_id=operation_id,
                )
                access = context.workspace_access.require(
                    actor,
                    Capability.MAPPING_SUBMIT,
                    workspace_id=workspace_id,
                )
                if access.recipe_application_id is not None:
                    confirmed_application = context.run_planning.confirm_application_mapping(
                        access.recipe_application_id,
                        actor=actor,
                    )
                    mapping_return_url = _confirmed_recipe_mapping_destination(
                        confirmed_application
                    )
                    if confirmed_application.status is RecipeApplicationStatus.BLOCKED:
                        message = (
                            "Field matches confirmed. Continue with the remaining "
                            "Recipe review."
                        )
                    else:
                        message = "Field matches confirmed."
                else:
                    message = "Field matches confirmed."
                    mapping_return_url = f"/workspaces/{workspace_id}/prepare"
                if mapping_return_url == f"/workspaces/{workspace_id}/prepare":
                    request.session["match_celebration"] = [
                        workspace_id, submission.mapping_content_hash,
                    ]
                message = _with_incoming_dependency_notice(
                    message,
                    dependency_repairs,
                )
                _flash(request, message)
        except (MappingVersionConflict, HTTPException, ConnectorError, SecretStoreError, ValueError, MigrationRunPlanningError, WorkspaceError) as error:
            return recover_mapping_command(error)
        return finish_mapping_response(message, completed_receipt)

    @router.post("/workspaces/{workspace_id}/mapping/transformation-impact/acknowledge")
    async def acknowledge_transformation_rule(
        request: Request,
        workspace_id: str,
    ):
        """Acknowledge one zero-match or overlap fact for the current snapshot."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        _require_mapping_idle(context, workspace_id)
        form = await request.form()
        _secure_form(request, form, {"csrf_token", "rule_fingerprint"})
        try:
            await run_local_operation(
                context.transformation_impacts.acknowledge_rule,
                workspace_id,
                _text(form, "rule_fingerprint"),
                actor=actor,
            )
        except WorkspaceError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        _flash(request, "The rule result was reviewed.")
        return RedirectResponse(
            f"/workspaces/{workspace_id}/mapping/transformation-impact",
            status_code=303,
        )

    @router.post("/workspaces/{workspace_id}/mapping/review-workbook")
    async def create_mapping_review_workbook(
        request: Request,
        workspace_id: str,
    ):
        """Create a workbook from the exact current Stage 3 check."""

        form = await request.form()
        actor = request_identity(request, context.identity_resolver).actor
        _secure_form(request, form, {"csrf_token"})
        _require_mapping_idle(context, workspace_id)
        try:
            revision, validation, selection, schema = _current_mapping_review_evidence(
                context, workspace_id
            )
            access = context.workspace_access.resolve(
                workspace_id,
                actor=actor,
                capability=Capability.PROTECTED_EVIDENCE_MANAGE,
            )
            filename = mapping_review_workbook_name(revision)
            recipe_label = _mapping_review_recipe_label(
                context,
                workspace_id,
                access,
                actor=actor,
            )
            row_projection = None
            row_projection_error = ""
            try:
                row_evidence = await run_in_threadpool(
                    context.transformation_impacts.prepare_mapping_review_rows,
                    workspace_id,
                )
                if (
                    row_evidence.effective_selection.content_hash
                    != selection.content_hash
                ):
                    raise WorkspaceError(
                        "Source data changed. Check matches again before creating "
                        "the workbook."
                    )
                row_projection = build_mapping_review_row_projection(
                    revision,
                    row_evidence.effective_selection,
                    row_evidence.physical_selection,
                    row_evidence.canonical_run.rows,
                    row_evidence.impacts,
                )
            except (
                ArtifactStoreError,
                OSError,
                ReadinessError,
                SourceLoadError,
                WorkspaceError,
                ValueError,
            ) as error:
                if any(
                    dataset.origin.value == "ODOO" for dataset in selection.datasets
                ):
                    row_projection_error = (
                        "Protected Odoo source values remain inside Impodo."
                    )
                elif (
                    isinstance(error, ReadinessError)
                    and sum(item.row_count for item in selection.datasets)
                    > MATERIALIZED_BROWSER_EVALUATION_ROW_LIMIT
                ):
                    row_projection_error = (
                        "The matching workbook cannot include row-level detail "
                        f"above {MATERIALIZED_BROWSER_EVALUATION_ROW_LIMIT:,} "
                        "source rows yet. Where applicable, use the rows-to-use "
                        "and rule-effects reviews for direct mappings up to "
                        f"{BOUNDED_DIRECT_BROWSER_EVALUATION_ROW_LIMIT:,} rows. "
                        "The rest of this workbook remains available."
                    )
                else:
                    row_projection_error = (
                        "Impodo could not produce the row preview for this "
                        "check. Review Needs attention and recreate the workbook."
                    )

            def write_workbook() -> None:
                with context.artifacts.prepare_report(
                    workspace_id,
                    access.migration_run_id,
                    filename,
                ) as workbook_path:
                    write_mapping_review_workbook(
                        revision,
                        validation,
                        selection,
                        schema,
                        workbook_path,
                        row_projection=row_projection,
                        row_projection_error=row_projection_error,
                        recipe_label=recipe_label,
                    )

            await run_in_threadpool(write_workbook)
        except (
            ArtifactStoreError,
            MappingReviewGenerationError,
            OSError,
            WorkspaceError,
        ) as error:
            return await run_page_read(
                _render_mapping,
                request,
                context,
                workspace_id,
                error=str(error),
                status_code=422,
            )
        _flash(request, "Matching review workbook created.")
        return RedirectResponse(
            f"/workspaces/{workspace_id}/mapping",
            status_code=303,
        )

    @router.get("/workspaces/{workspace_id}/mapping/review-workbook")
    async def download_mapping_review_workbook(
        request: Request,
        workspace_id: str,
    ):
        """Download only the workbook for the exact current Stage 3 check."""

        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        revision, _validation, _selection, _schema = _current_mapping_review_evidence(
            context, workspace_id
        )
        access = context.workspace_access.resolve(
            workspace_id,
            actor=actor,
            capability=Capability.PROTECTED_EVIDENCE_READ,
        )
        filename = mapping_review_workbook_name(revision)
        try:
            exists = context.artifacts.report_exists(
                workspace_id,
                access.migration_run_id,
                filename,
            )
        except ArtifactStoreError as error:
            raise HTTPException(
                status_code=404,
                detail="Matching review workbook not found",
            ) from error
        if not exists:
            raise HTTPException(
                status_code=404,
                detail="Matching review workbook not found",
            )
        return StreamingResponse(
            _mapping_review_chunks(
                context,
                workspace_id,
                access.migration_run_id,
                filename,
            ),
            media_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
            headers={
                "Content-Disposition": (
                    f'attachment; filename="impodo-{workspace_id[:8]}-'
                    'matching-review.xlsx"'
                )
            },
        )

    return router


def _superseded_catalog(generation: int) -> Response:
    return Response(
        status_code=204,
        headers={
            "Cache-Control": "no-store",
            "X-Impodo-Catalog-Generation": str(generation),
            "X-Impodo-Catalog-Result": "superseded",
        },
    )


def _mapping_catalog_search_generation(
    request: Request,
) -> tuple[str, int] | None:
    editor_value = request.query_params.get("editor_id", "").strip()
    generation_value = request.query_params.get("generation", "").strip()
    if not editor_value and not generation_value:
        return None
    if not editor_value or not generation_value:
        raise HTTPException(
            status_code=422,
            detail="Field search identity is incomplete",
        )
    try:
        editor_id = str(UUID(editor_value))
        generation = int(generation_value)
    except (ValueError, TypeError) as error:
        raise HTTPException(
            status_code=422,
            detail="Field search identity is invalid",
        ) from error
    if generation < 1 or generation > 2_147_483_647:
        raise HTTPException(
            status_code=422,
            detail="Field search generation is invalid",
        )
    return editor_id, generation


def _append_server_timing(response, name: str, duration_ms: float) -> None:
    timing = f"{name};dur={max(0.0, duration_ms):.1f}"
    existing = response.headers.get("Server-Timing", "")
    response.headers["Server-Timing"] = f"{existing}, {timing}" if existing else timing


def _confirmed_recipe_mapping_destination(application) -> str:
    """Continue through the run while another Recipe review remains."""

    if application.status is RecipeApplicationStatus.BLOCKED:
        return f"/projects/{application.project_id}/runs/{application.migration_run_id}"
    return f"/workspaces/{application.workspace_id}/prepare"


def _active_preparation_url(context: WebContext, workspace_id: str) -> str:
    manager = context.preparation_jobs
    active = manager.active(workspace_id) if manager is not None else None
    if active is None:
        return ""
    return f"/workspaces/{workspace_id}/preparation/{active.job_id}"


def _require_mapping_idle(context: WebContext, workspace_id: str) -> None:
    if _active_preparation_url(context, workspace_id):
        raise HTTPException(
            status_code=409,
            detail=(
                "Preparation is using this workspace's saved data. Wait for it "
                "to finish before reviewing or changing field matches."
            ),
        )


def _mapping_mutation_action(action: str) -> MappingMutationAction:
    if action == "save_progress":
        return MappingMutationAction.SAVE_PROGRESS
    if action == "draft":
        return MappingMutationAction.CHECK_MATCHES
    if action == "confirm_rows":
        return MappingMutationAction.CONFIRM_ROWS
    if action == "submit":
        return MappingMutationAction.CONFIRM_MATCHES
    if action == "remove_readonly":
        return MappingMutationAction.REMOVE_READONLY
    if action == "confirm_defaults":
        return MappingMutationAction.CONFIRM_DEFAULTS
    if action == "refresh_defaults":
        return MappingMutationAction.REFRESH_DEFAULTS
    if action.startswith("set_disposition:"):
        return MappingMutationAction.SET_DISPOSITION
    if action.startswith("clear_disposition:"):
        return MappingMutationAction.CLEAR_DISPOSITION
    raise WorkspaceError("Choose a supported matching action")


def _mapping_mutation_request_hash(form) -> str:
    """Bind one operation identity to exact non-secret submitted meaning."""

    pairs = sorted(
        (str(name), str(value))
        for name, value in form.multi_items()
        if name not in {"csrf_token", "operation_id"}
    )
    payload = json.dumps(pairs, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _checked_mapping_result(
    workspace_id: str,
    status: MappingValidationStatus,
    row_review: RowInclusionReviewSnapshot | None,
) -> tuple[str, str]:
    """Locate the next decision independently of the editor's previous filters."""

    path = f"/workspaces/{workspace_id}/mapping"
    if status is MappingValidationStatus.INVALID:
        return "Matches checked. Review the items that need attention.", f"{path}?step=check#next-step-blockers"
    if row_review is not None:
        rows_url = f"{path}?step=confirm#rows-to-use-review"
        if not row_review.confirmable:
            return "Matches checked. The rows-to-use result needs attention.", rows_url
        if row_review.excluded_count:
            count = row_review.included_count
            return f"Matches checked. Review and confirm {count} {'row' if count == 1 else 'rows'} to use.", rows_url
    return "Matches checked and ready to confirm.", f"{path}?step=confirm#confirm-matches"


def _recovered_mapping_outcome(
    context: WebContext,
    request: Request,
    receipt: MappingMutationReceipt,
    *,
    actor: Actor,
    inputs: MappingCheckInputs | None = None,
) -> dict[str, object]:
    """Resolve a committed check from current local evidence inside its read scope."""

    workspace_id = receipt.workspace_id
    payload = _mapping_mutation_receipt_payload(request, workspace_id, receipt)
    if receipt.action is not MappingMutationAction.CHECK_MATCHES or receipt.state is not MappingMutationState.COMMITTED:
        return payload

    try:
        result = _current_check_destination(context, receipt, inputs, actor=actor)
    except (WorkspaceError, SecretStoreError):
        result = None
    if result is not None:
        message, url = result
        payload.update(message=message, redirect_url=url)
        return payload
    reload_url = f"/workspaces/{workspace_id}/mapping?step=check"
    payload.update(
        follow_up_status="superseded",
        message="This check was saved. Reload Check and resolve to review the current matching choices.",
        redirect_url=reload_url,
        recovery={"reload_url": reload_url, "copy_edits": True},
    )
    return payload


def _current_check_destination(
    context: WebContext,
    receipt: MappingMutationReceipt,
    inputs: MappingCheckInputs | None,
    *,
    actor: Actor,
) -> tuple[str, str] | None:
    """Read current source, access, checked revision and applicable row evidence."""

    workspace_id = receipt.workspace_id
    if inputs is None:
        inputs = context.mapping_workspace.current_check_inputs(workspace_id, actor=actor)
    schema = inputs.schema
    governance = inputs.governance
    if schema.pending_refresh is not None or (
        governance is not None and governance.catalog_hash != schema.content_hash
    ):
        return None
    evidence = context.mapping_workspace.mappings.current_receipt_validation(
        receipt, source_selection_hash=inputs.selection.content_hash,
        schema_hash=governance.content_hash if governance else schema.content_hash,
        access_hash=inputs.access_hash(current_matching_reader_hash(context, workspace_id, actor=actor)),
    )
    if evidence is None:
        return None
    status, mapping_hash = evidence
    row_review = None
    if receipt.content_identity != mapping_hash:
        row_review, confirmation = context.row_inclusion_reviews.current(workspace_id, actor=actor)
        if row_review is None or row_review.snapshot_hash != receipt.content_identity:
            return None
        if confirmation is not None:
            if receipt.completed_at is None or confirmation.confirmed_at > receipt.completed_at:
                return None
            row_review = None
    return _checked_mapping_result(workspace_id, status, row_review)


def _mapping_mutation_receipt_payload(
    request: Request,
    workspace_id: str,
    receipt: MappingMutationReceipt,
) -> dict[str, object]:
    payload = receipt.portable_dict()
    payload["redirect_url"] = _mapping_return_url(request, workspace_id)
    if receipt.state is MappingMutationState.PENDING:
        payload["message"] = (
            "Impodo is still resolving this operation. Do not repeat it yet; "
            "check the save outcome again."
        )
    elif receipt.state is MappingMutationState.COMMITTED:
        completed = receipt.completed_at
        completed_label = completed.isoformat() if completed is not None else ""
        payload["saved_at"] = completed_label
        payload["message"] = (
            f"Saved {completed_label}."
            if completed_label
            else "The Match data change was saved."
        )
    elif receipt.failure_code == MappingVersionConflict.code:
        payload["detail"] = (
            "This page is out of date because newer Match data was saved. "
            "Your edits are still on this page."
        )
        payload["message"] = str(payload["detail"])
        payload["recovery"] = {
            "reload_url": _mapping_return_url(request, workspace_id),
            "copy_edits": True,
        }
    elif receipt.failure_code == _ROW_REVIEW_FAILURE_CODE:
        payload["partial_save"] = True
        payload["detail"] = _row_review_failure_detail(receipt.failure_detail)
        payload["message"] = str(payload["detail"])
    else:
        payload["message"] = receipt.failure_detail or (
            "This operation did not complete. Your edits remain on this page."
        )
    return payload


def _mapping_mutation_result_payload(
    context: WebContext,
    request: Request,
    workspace_id: str,
    operation_id: str,
    *,
    message: str,
    redirect_url: str,
    actor: Actor,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    receipt = context.mapping_workspace.get_mutation_receipt(
        workspace_id,
        operation_id,
        actor=actor,
    )
    if receipt is None or receipt.state is not MappingMutationState.COMMITTED:
        raise WorkspaceError(
            "Impodo could not verify the saved Match data operation receipt"
        )
    payload = _mapping_mutation_receipt_payload(
        request,
        workspace_id,
        receipt,
    )
    payload.update(
        {
            "message": message,
            "redirect_url": redirect_url,
        }
    )
    if extra:
        payload.update(extra)
    return payload


def _reject_mapping_mutation(
    context: WebContext,
    workspace_id: str,
    operation_id: str,
    *,
    mutation_started: bool,
    failure_code: str,
    failure_detail: str,
    actor: Actor,
) -> MappingMutationReceipt | None:
    if not mutation_started or not operation_id:
        return None
    try:
        return context.mapping_workspace.reject_mutation(
            workspace_id,
            operation_id,
            failure_code=failure_code,
            failure_detail=failure_detail,
            actor=actor,
        )
    except Exception:  # noqa: BLE001 - cleanup must preserve the command failure
        # Cleanup must never hide the original command failure. A surviving
        # PENDING receipt correctly leaves the browser outcome as unknown.
        return None


def _mapping_mutation_failure_code(error: Exception) -> str:
    if isinstance(error, SourcePreparationReadError):
        return error.failure_code
    if isinstance(error, (SupportingPlanIncompleteError, SupportingReviewRequiredError)):
        return error.failure_code
    if isinstance(error, (ConnectorError, SecretStoreError)):
        return "ODOO_READ_FAILED"
    if isinstance(error, MigrationRunPlanningError):
        return "MAPPING_CONFIRMATION_FAILED"
    if isinstance(error, ValueError):
        return "MAPPING_INPUT_INVALID"
    return "MAPPING_COMMAND_REJECTED"


def _mapping_mutation_failure_detail(error: Exception) -> str:
    if isinstance(error, (ConnectorError, SecretStoreError)):
        return (
            "Impodo could not read the required Odoo details. Check the Odoo "
            "connection and try again."
        )
    return str(error)


def _row_review_failure_detail(detail: str) -> str:
    reason = detail.strip()
    if reason and reason[-1] not in ".!?":
        reason = f"{reason}."
    reason_sentence = f" {reason}" if reason else ""
    return (
        "The field matches were saved, but Impodo could not finish checking "
        f"the rows to use.{reason_sentence} Correct the displayed problem, "
        "then select Check matches again."
    )


def _check_saved_default_decision(
    context: WebContext,
    workspace_id: str,
    working_draft: MappingWorkingDraft,
    *,
    expected_parent_version: int | None,
    operation_id: str | None = None,
    actor: Actor,
) -> tuple[MappingWorkingDraft, MappingValidationResult]:
    """Validate saved Odoo-default decisions before returning to the page."""

    def check_saved_decision():
        _revision, validation = context.mapping_workspace.check_definition(
            workspace_id,
            datasets=working_draft.definition.datasets,
            expected_parent_version=expected_parent_version,
            expected_working_draft_version=working_draft.version,
            actor=actor,
            operation_id=operation_id,
        )
        checked_draft = context.mapping_workspace.mappings.get_mapping_working_draft(
            workspace_id
        )
        if checked_draft is None:
            raise WorkspaceError("The checked matching draft is no longer available")
        return checked_draft, validation

    return check_saved_decision()


def _checked_default_message(
    action_message: str,
    validation: MappingValidationResult,
) -> str:
    if validation.status.value == "INVALID":
        return (
            f"{action_message} Matches checked. "
            "Review the remaining items that need attention."
        )
    return f"{action_message} Matches checked and ready to confirm."


def _with_incoming_dependency_notice(message: str, repairs) -> str:
    """Make an inferred incoming-table link visible to the data manager."""

    count = len(repairs)
    if not count:
        return message
    noun = "relationship" if count == 1 else "relationships"
    return (
        f"{message} Impodo linked {count} {noun} through the matching incoming table."
    )


def _checked_mapping_return_url(
    request: Request,
    workspace_id: str,
    validation: MappingValidationResult,
    *,
    success_url: str,
) -> str:
    if validation.status.value == "INVALID":
        return f"{_mapping_return_url(request, workspace_id, step='check')}#next-step-blockers"
    return success_url


def _identity_choice_page_context(
    workspace_id: str,
    selection: SourceSelection,
    schema: OdooSchemaCatalog,
    draft: MappingWorkingDraft | None,
    filters: MatchingIdentityChoiceFilter,
    page: MatchingIdentityChoicePage,
) -> dict[str, object]:
    """Project protected rows into bounded, data-manager-facing labels."""

    datasets = {item.dataset_id: item for item in selection.datasets}
    dataset_indexes = {
        item.dataset_id: index for index, item in enumerate(selection.datasets)
    }
    mappings = {
        item.dataset_id: item
        for item in (draft.definition.datasets if draft is not None else ())
    }
    models = {item.name: item for item in schema.models}

    def field_label(model_name: str, field_name: str) -> str:
        first, separator, remaining = field_name.partition(".")
        model = models.get(model_name)
        field = next(
            (
                item
                for item in (model.fields if model is not None else ())
                if item.name == first
            ),
            None,
        )
        label = field.label if field is not None else first
        if separator:
            return label + " → " + field_label(field.relation if field is not None and field.relation else "", remaining)
        return label

    row_views = []
    for row in page.rows:
        dataset = datasets.get(row.dataset_id)
        mapping = mappings.get(row.dataset_id)
        target_model = mapping.target_model if mapping is not None else ""
        related_model = models.get(row.related_model)
        dataset_index = dataset_indexes.get(row.dataset_id, 0)
        row_views.append(
            {
                "dataset_name": dataset.name if dataset is not None else row.dataset_id,
                "target_field_label": field_label(target_model, row.target_field),
                "target_field": row.target_field,
                "related_model_label": (
                    related_model.label if related_model is not None else row.related_model
                ),
                "key_values": tuple(
                    {
                        "label": field_label(row.related_model, field_name),
                        "field": field_name,
                        "value": value,
                    }
                    for field_name, value in zip(
                        row.related_fields,
                        row.key,
                        strict=True,
                    )
                ),
                "cause_label": _IDENTITY_CHOICE_CAUSE_LABELS[row.cause],
                "target_match_count": row.target_match_count,
                "incoming_match_count": row.incoming_match_count,
                "source_match_count": row.source_match_count,
                "member_origin": row.member_origin,
                "member_position": row.member_position,
                "group_url": (f"/workspaces/{workspace_id}/mapping/identity-choices?" + urlencode({
                    "kind": "duplicates", "dataset": row.dataset_id, "cause": row.cause.value,
                    "group": row.group_hash, "check": page.check_id,
                })) if row.group_hash else "",
                "edit_url": (
                    f"/workspaces/{workspace_id}/mapping?"
                    f"mapping_dataset={dataset_index}#target-identity-{dataset_index}"
                ),
            }
        )

    field_options: dict[str, str] = {}
    for mapping in mappings.values():
        model = models.get(mapping.target_model)
        labels = {
            item.name: item.label
            for item in (model.fields if model is not None else ())
        }
        for component in (*mapping.target_identity, *mapping.target_scope):
            if component.resolver is None:
                continue
            for target_field_name in component.target_fields:
                field_options.setdefault(
                    target_field_name,
                    labels.get(target_field_name, target_field_name),
                )

    base_parameters = {
        "dataset": filters.dataset_id,
        "field": filters.target_field,
        "cause": filters.cause,
        "kind": filters.kind,
        "group": filters.group_hash,
        "check": page.check_id,
    }

    def page_url(*, after_value=None, before_value=None) -> str:
        parameters = {
            **base_parameters,
            "after": str(after_value) if after_value is not None else "",
            "before": str(before_value) if before_value is not None else "",
        }
        encoded = urlencode(
            {name: value for name, value in parameters.items() if value}
        )
        base = f"/workspaces/{workspace_id}/mapping/identity-choices"
        return f"{base}?{encoded}" if encoded else base

    return {
        "workspace_id": workspace_id,
        "page": page,
        "rows": tuple(row_views),
        "filters": filters,
        "dataset_options": tuple(selection.datasets),
        "field_options": tuple(sorted(field_options.items(), key=lambda item: item[1])),
        "cause_options": tuple(
            (item.value, _IDENTITY_CHOICE_CAUSE_LABELS[item])
            for item in MatchingIdentityChoiceCause
            if (item in {MatchingIdentityChoiceCause.REPEATED_SOURCE, MatchingIdentityChoiceCause.AMBIGUOUS_IDENTITY_TARGET}) == (filters.kind == "duplicates")
        ),
        "previous_url": (
            page_url(before_value=page.previous_before)
            if page.previous_before is not None
            else ""
        ),
        "next_url": (
            page_url(after_value=page.next_after)
            if page.next_after is not None
            else ""
        ),
    }


def _current_mapping_review_evidence(context: WebContext, workspace_id: str):
    """Return one exact checked revision or reject stale Stage 3 evidence."""

    selection = context.queries.get_mapping_source_selection(workspace_id)
    schema = context.queries.get_odoo_schema_catalog(workspace_id)
    governance = context.queries.get_schema_governance(workspace_id)
    revision = context.queries.get_mapping_revision(workspace_id)
    if selection is None or schema is None or revision is None:
        raise WorkspaceError("Check matches before creating the workbook")
    validation = context.queries.get_mapping_validation(
        workspace_id,
        revision.version,
    )
    if validation is None:
        raise WorkspaceError("Check matches before creating the workbook")
    expected_schema_hash = (
        governance.content_hash if governance is not None else schema.content_hash
    )
    if (
        revision.definition.source_selection_hash != selection.content_hash
        or revision.definition.schema_hash != expected_schema_hash
        or validation.mapping_content_hash != revision.definition.content_hash
        or validation.source_selection_hash != selection.content_hash
        or validation.schema_hash != expected_schema_hash
    ):
        raise WorkspaceError(
            "Source data or Odoo fields changed. Check matches again before "
            "creating the workbook."
        )
    working = context.queries.get_mapping_working_draft(workspace_id)
    if (
        working is not None
        and working.definition.source_selection_hash == selection.content_hash
        and working.definition.schema_hash == expected_schema_hash
        and working.content_hash != revision.definition.content_hash
    ):
        raise WorkspaceError(
            "Saved field changes have not been checked. Check matches again "
            "before creating the workbook."
        )
    return revision, validation, selection, schema


def _mapping_review_recipe_label(
    context: WebContext,
    workspace_id: str,
    access,
    *,
    actor: Actor,
) -> str | None:
    """Return verified Recipe lineage for one Recipe-application workspace."""

    application_id = access.recipe_application_id
    if application_id is None:
        return None
    try:
        application = context.run_planning.repository.get_application(application_id)
        recipe = context.recipes.get(application.recipe_id, actor=actor)
    except MigrationFoundationError as error:
        raise WorkspaceError(
            "The Recipe details for this matching review could not be verified"
        ) from error
    if (
        application.workspace_id != workspace_id
        or application.project_id != access.project_id
        or recipe.project_id != access.project_id
    ):
        raise WorkspaceError(
            "The Recipe details for this matching review do not belong to this "
            "workspace"
        )
    return f"Recipe {recipe.display_name} v{application.recipe_revision}"


def _mapping_review_chunks(
    context: WebContext,
    workspace_id: str,
    run_id: str,
    filename: str,
) -> Iterator[bytes]:
    """Stream one contained workbook without loading it completely in memory."""

    with (
        context.artifacts.materialize_report(workspace_id, run_id, filename) as path,
        path.open("rb") as workbook,
    ):
        while chunk := workbook.read(64 * 1024):
            yield chunk
