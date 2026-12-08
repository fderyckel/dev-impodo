"""Odoo transfer review and exact export-plan approval."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from impodo.application.transfer_review_service import TransferReviewService
from impodo.domain.shared.access import Capability
from impodo.domain.workspace.destination_matching import (
    DESTINATION_CREATE_ONLY_HANDLINGS,
    DESTINATION_NO_WRITE_HANDLINGS,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_review import (
    TRANSFER_HIERARCHY_UPSERT_POLICY,
    TransferReviewApproval,
)
from impodo.domain.workspace.workbench import SourceMode, WorkspaceStateError

from ..composition.page_reads import run_page_read
from ..context import WebContext
from ..forms import _revision, _secure_form, _text
from ..presenters.common import _flash, _render
from ..request_identity import request_identity
from ..security import require_session


def _current_evidence(context: WebContext, workspace_id: str):
    selection = context.queries.get_source_selection(workspace_id)
    schema = context.queries.get_odoo_schema_catalog(workspace_id)
    if selection is None or schema is None:
        raise WorkspaceError("Freeze the Odoo source before reviewing the transfer")
    return selection, schema


def _dataset_rows(package):
    if package is None:
        return ()
    relations: dict[str, list] = {item.dataset_id: [] for item in package.datasets}
    for item in package.relationships:
        relations[item.owner_dataset_id].append(item)
    return tuple(
        {
            "dataset": item,
            "relationships": tuple(relations[item.dataset_id]),
        }
        for item in package.datasets
    )


def _render_review(
    request: Request,
    workspace_state,
    selection,
    schema,
    *,
    error: str | None = None,
    status_code: int = 200,
    step: str | None = None,
):
    current = workspace_state.transfer_review_current(
        source_selection_hash=selection.content_hash,
        source_schema_hash=schema.content_hash,
    )
    approved = workspace_state.transfer_review_approved(
        source_selection_hash=selection.content_hash,
        source_schema_hash=schema.content_hash,
    )
    package = workspace_state.transfer_review_package
    match_plan = workspace_state.destination_match_plan
    alias_counts = (
        {item.dataset_id: item.identity_alias_count for item in package.datasets}
        if current and package is not None
        else {
            item.dataset_id: item.binding.alias_count
            for item in match_plan.identity_alias_bindings
        }
        if match_plan is not None
        else {}
    )
    alias_rows = tuple(
        {"label": item.model_label, "count": alias_counts[item.dataset_id]}
        for item in (match_plan.model_matches if match_plan is not None else ())
        if alias_counts.get(item.dataset_id, 0)
    )
    selected_step = step or request.query_params.get("step", "contents")
    if selected_step not in {"contents", "approve"}:
        selected_step = "contents"
    return _render(
        request,
        "workspace_transfer_review.html",
        workspace_state=workspace_state,
        source_selection=selection,
        source_schema=schema,
        transfer_review_package=package,
        transfer_review_step=selected_step,
        transfer_review_current=current,
        transfer_review_approved=approved,
        transfer_review_stale=package is not None and not current,
        transfer_review_approval=(
            workspace_state.transfer_review_approval if approved else None
        ),
        transfer_review_dataset_rows=_dataset_rows(package if current else None),
        transfer_identity_alias_rows=alias_rows,
        transfer_match_models=(
            workspace_state.destination_match_plan.model_matches
            if workspace_state.destination_match_plan is not None else ()
        ),
        disable_default_read_credential_prompt=True,
        error=error,
        status_code=status_code,
    )


def build_transfer_review_router(context: WebContext) -> APIRouter:
    router = APIRouter()
    service = TransferReviewService()

    @router.get(
        "/workspaces/{workspace_id}/transfer-review",
        response_class=HTMLResponse,
    )
    async def transfer_review_form(request: Request, workspace_id: str):
        require_session(request)
        return await run_page_read(
            render_transfer_review_form,
            request,
            workspace_id,
        )

    def render_transfer_review_form(
        request: Request,
        workspace_id: str,
    ) -> Response:
        """Read and render Transfer review in one bounded worker scope."""

        workspace_state = context.queries.get(workspace_id)
        if workspace_state.source_mode is not SourceMode.ODOO:
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        try:
            selection, schema = _current_evidence(context, workspace_id)
        except WorkspaceError:
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        if not workspace_state.transfer_order_ready(
            source_selection_hash=selection.content_hash,
            source_schema_hash=schema.content_hash,
        ):
            return RedirectResponse(
                f"/workspaces/{workspace_id}/transfer-order",
                status_code=303,
            )
        return _render_review(
            request,
            workspace_state,
            selection,
            schema,
        )

    @router.post("/workspaces/{workspace_id}/transfer-review/build")
    async def build_transfer_review(request: Request, workspace_id: str):
        form = await request.form()
        workspace_state = context.queries.get(workspace_id)
        match_plan = workspace_state.destination_match_plan
        _secure_form(
            request,
            form,
            {"csrf_token", "revision"}
            | {
                f"policy_{item.dataset_id}"
                for item in (match_plan.model_matches if match_plan else ())
            },
        )
        actor = request_identity(request, context.identity_resolver).actor
        try:
            selection, schema = _current_evidence(context, workspace_id)
        except WorkspaceError as error:
            _flash(request, str(error))
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        try:
            expected_revision = _revision(form)
            if expected_revision != workspace_state.revision:
                raise WorkspaceStateError(
                    "The workspace changed in another request; reload before continuing"
                )
            order_plan = workspace_state.transfer_order_plan
            if match_plan is None or order_plan is None:
                raise WorkspaceError("Complete the current transfer order first")
            model_policies = {
                item.model: (
                    "reuse_only"
                    if item.destination_handling in DESTINATION_NO_WRITE_HANDLINGS
                    else "create_if_missing"
                    if item.destination_handling in DESTINATION_CREATE_ONLY_HANDLINGS
                    else "upsert"
                    if item.hierarchy_update_only
                    else TRANSFER_HIERARCHY_UPSERT_POLICY
                    if item.hierarchy_update_or_create
                    else _text(form, f"policy_{item.dataset_id}")
                    or "create_if_missing"
                )
                for item in match_plan.model_matches
            }
            access = context.workspace_access.resolve(
                workspace_id,
                actor=actor,
                capability=Capability.PROJECT_EDIT,
            )
            package = service.build(
                workspace_state,
                match_plan,
                order_plan,
                run_id=access.migration_run_id,
                data_version_id=access.data_version_id,
                built_by=actor.identity,
                model_policies=model_policies,
            )
            workspace_state = context.workspace_states.save_transfer_review_package(
                workspace_id,
                actor=actor,
                expected_revision=expected_revision,
                package=package,
            )
        except (WorkspaceError, WorkspaceStateError, PermissionError, ValueError) as error:
            return _render_review(
                request,
                context.queries.get(workspace_id),
                selection,
                schema,
                error=str(error),
                status_code=422,
                step="contents",
            )
        _flash(request, "Transfer review package is ready. Nothing was sent to Odoo.")
        return RedirectResponse(
            f"/workspaces/{workspace_id}/transfer-review?step=contents#review-package",
            status_code=303,
        )

    @router.post("/workspaces/{workspace_id}/transfer-review/approve")
    async def approve_transfer_review(request: Request, workspace_id: str):
        form = await request.form()
        _secure_form(
            request,
            form,
            {"csrf_token", "revision", "confirmation", "reason"},
        )
        actor = request_identity(request, context.identity_resolver).actor
        workspace_state = context.queries.get(workspace_id)
        try:
            selection, schema = _current_evidence(context, workspace_id)
        except WorkspaceError as error:
            _flash(request, str(error))
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        try:
            expected_revision = _revision(form)
            if expected_revision != workspace_state.revision:
                raise WorkspaceStateError(
                    "The workspace changed in another request; reload before continuing"
                )
            if _text(form, "confirmation") != "approve":
                raise WorkspaceStateError(
                    "Confirm the exact transfer scope before approving it"
                )
            reason = _text(form, "reason")
            if len(reason) > 2_000:
                raise WorkspaceStateError("The approval note is too long")
            package = workspace_state.transfer_review_package
            if package is None or not workspace_state.transfer_review_current(
                source_selection_hash=selection.content_hash,
                source_schema_hash=schema.content_hash,
            ):
                raise WorkspaceStateError("Build the current review package first")
            approval = TransferReviewApproval.approve(
                package,
                approval_id=str(uuid4()),
                actor=actor,
                approved_at=datetime.now(UTC),
                reason=reason,
            )
            workspace_state = context.workspace_states.approve_transfer_review(
                workspace_id,
                actor=actor,
                expected_revision=expected_revision,
                approval=approval,
            )
        except (WorkspaceError, WorkspaceStateError, PermissionError, ValueError) as error:
            return _render_review(
                request,
                context.queries.get(workspace_id),
                selection,
                schema,
                error=str(error),
                status_code=422,
                step="approve",
            )
        _flash(
            request,
            "Exact transfer package approved. No destination write has started.",
        )
        return RedirectResponse(
            f"/workspaces/{workspace_id}/transfer-review?step=approve#review-package",
            status_code=303,
        )

    return router
