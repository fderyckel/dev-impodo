"""Common web helpers."""

from __future__ import annotations

import re
from time import perf_counter

from fastapi import Request

from impodo.domain.shared.access import Capability
from impodo.domain.workspace.workbench import (
    OdooConnectionMode,
    WorkspaceState,
    WorkspaceStatus,
)

from ..context import WebContext
from ..request_identity import request_identity
from ..target_credentials import (
    TargetCredentialRole,
    get_target_credential_status,
)
from .concepts import CONCEPTS, CONCEPTS_BY_SLUG
from .navigation import build_workspace_navigation
from .setup import build_workspace_setup_view
from .user_help import (
    DECISION_HELP_BY_ID,
    USER_HELP_BY_ID,
    USER_HELP_GROUPS,
    page_help_for_template,
)


def render_page(
    request: Request,
    template_name: str,
    *,
    status_code: int = 200,
    **context,
):
    """Render a page with the shared navigation, help and error presentation."""
    raw_error = context.get("error")
    if raw_error:
        plain_error, support_error = _plain_ui_error(str(raw_error))
        context["error"] = plain_error
        if context.get("support_error") is None:
            context["support_error"] = support_error
    workspace_state = context.get("workspace_state")
    supplied_navigation_facts = context.pop("_workspace_navigation_facts", None)
    supplied_navigation_read_ms = context.pop("_navigation_read_ms", None)
    supplied_read_credential_status = context.pop("_read_credential_status", None)
    application = request.app.state.context
    actor = request_identity(request, application.identity_resolver).actor
    prompt_error = request.session.pop("read_credential_error", None)
    if (
        isinstance(workspace_state, WorkspaceState)
        and workspace_state.odoo_connection_mode is OdooConnectionMode.REMOTE
        and not context.get("disable_default_read_credential_prompt")
    ):
        credential_owner = application.target_credential_workspace(
            workspace_state.workspace_id,
            workspace_state=workspace_state,
            actor=actor,
        )
        access = getattr(request.state, "workspace_access_context", None)
        if access is None or access.workspace_id != workspace_state.workspace_id:
            access = application.workspace_access.resolve(
                workspace_state.workspace_id,
                actor=actor,
                capability=Capability.PROJECT_VIEW,
            )
        # Reuse only the exact owner and target already checked by this renderer.
        if (
            supplied_read_credential_status is not None
            and supplied_read_credential_status[0] == credential_owner
        ):
            credential_status = supplied_read_credential_status[1]
        else:
            credential_status = get_target_credential_status(
                application.secret_store,
                credential_owner,
                TargetCredentialRole.READ,
            )
        query = f"?{request.url.query}" if request.url.query else ""
        explicitly_required = bool(context.get("read_credential_required"))
        context["read_credential_prompt"] = {
            "action_href": (
                f"/projects/{access.project_id}/"
                f"workspaces/{workspace_state.workspace_id}/"
                "target/read-credential/quick"
            ),
            "available": credential_status.available,
            "auto_open": explicitly_required or prompt_error is not None,
            "error": prompt_error,
            "required": (
                explicitly_required
                or (raw_error is not None and not credential_status.available)
            ),
            "resume": str(context.get("read_credential_resume", "stay")),
            "resume_action": str(
                context.get("read_credential_resume_action", "")
            ),
            "return_to": f"{request.url.path}{query}",
            "status_label": credential_status.label,
            "guidance": credential_status.guidance,
            "storage": (
                "session"
                if credential_status.availability.value == "SESSION"
                else "vault"
            ),
        }
    workspace_view = None
    timings: dict[str, float] = {}
    if isinstance(workspace_state, WorkspaceState) and (
        "workspace_navigation" not in context or "migration_context" not in context
    ):
        started = perf_counter()
        workspace_view = application.workspace_views.get(
            workspace_state.workspace_id,
            actor=actor,
        )
        timings["owner_read"] = (perf_counter() - started) * 1000
    if (
        isinstance(workspace_state, WorkspaceState)
        and "workspace_navigation" not in context
    ):
        if workspace_view is None:
            raise RuntimeError(
                "Workspace navigation requires the current workspace view"
            )
        if supplied_navigation_facts is None:
            started = perf_counter()
            navigation_facts = application.navigation.get(
                workspace_state,
                actor=actor,
            )
            timings["navigation_read"] = (perf_counter() - started) * 1000
        else:
            navigation_facts = supplied_navigation_facts
            if supplied_navigation_read_ms is not None:
                timings["navigation_read"] = float(supplied_navigation_read_ms)
        started = perf_counter()
        continuation_binding = context.get("correction_binding")
        if continuation_binding is None and workspace_view.migration_run.purpose.value == "AUTHORING":
            continuation_binding = application.corrections.binding_for_successor(workspace_state.workspace_id)
        context["workspace_navigation"] = build_workspace_navigation(
            navigation_facts,
            workspace_state,
            template_name,
            current_path=request.url.path,
            migration_project_name=workspace_view.migration_project.display_name,
            workspace_view=workspace_view,
            run_setup_complete=context.get("activation_complete"),
            fresh_data_complete=context.get("fresh_data_complete"),
            schema_journey=context.get("schema_journey"),
            mapping_step=(
                context["mapping_journey"]["step"]
                if "mapping_journey" in context
                else request.query_params.get("step")
                if template_name == "mapping/page.html"
                else None
            ),
            review_step=(
                context["final_review_journey"]["step"]
                if "final_review_journey" in context
                else request.query_params.get("step")
                if template_name in {
                    "workspace_summary.html", "workspace_quality_cause.html",
                }
                else None
            ),
            transfer_review_step=context.get("transfer_review_step"),
            continuation=continuation_binding is not None,
            continuation_plan_ready=bool(continuation_binding and continuation_binding.current_plan),
        )
        timings["navigation_present"] = (perf_counter() - started) * 1000
    if (
        isinstance(workspace_state, WorkspaceState)
        and workspace_state.status is WorkspaceStatus.DRAFT
    ):
        setup_view = build_workspace_setup_view(workspace_state, template_name)
        context.setdefault("setup_steps", setup_view.steps)
        context.setdefault(
            "setup_current_requirements",
            setup_view.current_requirements,
        )
        context.setdefault("setup_recovery_steps", setup_view.recovery_steps)
        context["setup_attention_requested"] = bool(
            context.get("setup_attention_requested")
            or request.query_params.get("blocked") == "1"
        )
    if (
        isinstance(workspace_state, WorkspaceState)
        and "migration_context" not in context
    ):
        if workspace_view is None:
            raise RuntimeError(
                "Migration context requires the current workspace view"
            )
        context["workspace_view"] = workspace_view
        context["workspace_id"] = workspace_view.migration_workspace.workspace_id
        context["migration_project"] = workspace_view.migration_project
        context["migration_workspace"] = workspace_view.migration_workspace
        context["data_version"] = workspace_view.data_version
        context["migration_run"] = workspace_view.migration_run
        context["migration_context"] = workspace_view
    values = {
        "csrf_token": request.session.get("csrf_token", ""),
        "diagnostics_available": (
            request.app.state.diagnostic_recorder is not None
        ),
        "flash": request.session.pop("flash", None),
        "concepts": CONCEPTS,
        "concepts_by_slug": CONCEPTS_BY_SLUG,
        "page_help_target": page_help_for_template(template_name),
        "user_help_by_id": USER_HELP_BY_ID,
        "user_help_groups": USER_HELP_GROUPS,
        "decision_help_by_id": DECISION_HELP_BY_ID,
        **context,
    }
    started = perf_counter()
    response = request.app.state.templates.TemplateResponse(
        request=request,
        name=template_name,
        context=values,
        status_code=status_code,
    )
    timings["template_render"] = (perf_counter() - started) * 1000
    if timings:
        response.headers["Server-Timing"] = ", ".join(
            f"{name};dur={duration:.3f}"
            for name, duration in timings.items()
        )
    return response


def _plain_ui_error(message: str) -> tuple[str, str | None]:
    """Keep implementation details out of the default data-manager message."""
    raw = message.strip()
    if not raw:
        return "Please review the page and try again.", None

    lowered = raw.lower()
    technical_markers = (
        "sha256",
        "hash",
        "uuid",
        "run_id",
        "lifecycle_version",
        "dataset_id",
        "catalog",
        "schema",
        "snapshot",
        "traceback",
        "valueerror",
        "keyerror",
        "http ",
        "odoo.conf",
        "127.0.0.1",
        "postgres",
    )
    has_technical_code = bool(re.search(r"\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+){1,}\b", raw))
    concurrency_message = any(
        item in lowered
        for item in ("changed in another request", "reload before", "out of date")
    )
    stored_quality_error = "stored quality evidence" in lowered
    if (
        not has_technical_code
        and not concurrency_message
        and not stored_quality_error
        and not any(item in lowered for item in technical_markers)
    ):
        return raw, None

    if "csrf" in lowered:
        plain = "This page has expired. Refresh it, review your choices, and try again."
    elif stored_quality_error:
        plain = (
            "Impodo could not reopen the saved prepared-data review. "
            "Nothing was sent to Odoo and your saved project was not changed. "
            "Restart Impodo and try Compare with Odoo again. If it still fails, "
            "contact support."
        )
    elif concurrency_message or any(
        item in lowered for item in ("revision", "version", "stale", "changed since")
    ):
        plain = "This page is out of date. Reload it, review the latest information, and try again."
    elif "capture plans do not match the prepared schema" in lowered:
        plain = (
            "Impodo could not finish preparing the capture plans. "
            "Reload the page and try saving again. If it still fails, "
            "contact support with the details below."
        )
    elif "odoo" in lowered and re.search(r"\bhttp\s+429\b", lowered):
        plain = (
            "Odoo is limiting requests. Wait before trying this action again. "
            "Impodo will respect the remaining cooldown."
        )
    elif "odoo" in lowered and re.search(r"\bhttp\s+404\b", lowered):
        plain = (
            "The requested Odoo operation was not available. Review Support details "
            "for the record type and operation before checking again."
        )
    elif any(item in lowered for item in ("odoo", "connection", "database", "postgres")):
        plain = "Impodo could not check Odoo. Confirm that Odoo is available and review the connection details before trying again."
    elif any(item in lowered for item in ("mapping", "field", "business key")):
        plain = "Impodo could not check these data matches. Review the selected fields and try again."
    elif any(
        marker in lowered
        for marker in (
            "has an empty column header at",
            "has data in column",
        )
    ) and "source file" in lowered:
        snapshot_prefix = "Impodo could not create the immutable source snapshot: "
        plain = (
            raw.removeprefix(snapshot_prefix)
            if raw.startswith(snapshot_prefix)
            else raw
        )
    elif any(
        item in lowered
        for item in (
            "artifact_path_too_long",
            "immutable source snapshot",
            "immutable prepared snapshot",
        )
    ):
        plain = (
            "Impodo could not save the protected copy of these tables. "
            "Your source files and saved project are unchanged. "
            "Contact support before trying again."
        )
    elif any(item in lowered for item in ("source", "file", "table", "dataset", "catalog")):
        plain = "The saved source information no longer matches this Data version. Check the source files again before continuing."
    else:
        plain = "Impodo could not complete this action. Your saved project information is unchanged; review the page and try again."
    return plain, raw


def _workspace_error(
    request: Request,
    context: WebContext,
    workspace_id: str,
    template_name: str,
    error: Exception,
    **extra,
):
    workspace_state = context.queries.get(workspace_id)
    return _render(
        request,
        template_name,
        workspace_state=workspace_state,
        error=str(error),
        status_code=422,
        **extra,
    )


def flash_message(request: Request, message: str) -> None:
    """Store the next page message in the current operator session."""
    request.session["flash"] = message


# Existing routes and the public API share these implementations.
_render = render_page
_flash = flash_message
