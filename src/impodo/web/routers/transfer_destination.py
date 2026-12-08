"""Connect a separately bound destination for an Odoo-source transfer."""

from __future__ import annotations

from dataclasses import asdict
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from impodo.application.data_version.company_group_matching_rules import (
    checked_company_matching_choices,
    company_matching_rules,
)
from impodo.application.data_version.company_group_preflight import (
    company_direct_create_prepared_count,
    company_draft_keep_review_available,
    company_draft_preparation_blockers,
    reconstruct_checked_keep_review,
)
from impodo.application.data_version.company_group_review_service import (
    company_group_keep_edit_from_row,
    updated_company_group_keep_choices,
)
from impodo.application.odoo_connection_service import OdooConnectionPurpose
from impodo.application.odoo_read_failures import OdooReadCredentialMissingError
from impodo.application.shared.secrets import SecretStoreError
from impodo.domain.odoo.company import MAX_ODOO_COMPANY_CONTEXTS
from impodo.domain.odoo.company_transfer import OdooCompanyTransferScopeError
from impodo.domain.odoo.contracts import ConnectorError
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBindingError,
    OdooDatabaseBindingRole,
)
from impodo.domain.odoo_source_capture import require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationNotFoundError,
    require_hash,
    require_uuid,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import AuthorizationError, Capability
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import (
    SourceMode,
    WorkspaceStateError,
    transfer_destination_identity_hash,
    transfer_destination_workspace,
)

from ..company_destination_review import (
    CompanyDestinationReviewKey,
    CompanyDestinationReviewStore,
)
from ..composition.database_bindings import (
    frozen_database_guard,
    review_database_binding,
)
from ..composition.page_reads import run_local_operation, run_page_read
from ..context import WebContext
from ..forms import _revision, _secure_form, _text, read_bounded_urlencoded_form
from ..presenters.common import _flash, _render
from ..presenters.company_destination import (
    company_destination_href,
    company_destination_review_view,
    company_review_record,
    company_review_record_position,
)
from ..request_identity import request_identity
from ..security import require_session
from ..target_credentials import (
    TargetCredentialRemovalReason,
    TargetCredentialRole,
    audit_removed_target_credentials,
    audit_stored_target_credential,
    delete_target_credential,
    get_target_credential,
    get_target_credential_status,
    store_target_credential,
)


def destination_credential_persistent(form) -> bool:
    storage = _text(form, "read_api_key_storage")
    if storage == "vault":
        return True
    if storage == "session":
        return False
    raise SecretStoreError("Choose how long Impodo should keep the destination key")


def _has_frozen_source(context: WebContext, workspace_id: str) -> bool:
    try:
        return context.queries.get_source_selection(workspace_id) is not None
    except WorkspaceError:
        return False


def _render_destination(
    request: Request,
    context: WebContext,
    workspace_state,
    *,
    error: str | None = None,
    status_code: int = 200,
    company_access=None,
):
    destination_target = (
        transfer_destination_workspace(workspace_state)
        if workspace_state.destination_configured
        else None
    )
    return _render(
        request,
        "workspace_transfer_destination.html",
        workspace_state=workspace_state,
        company_access=company_access,
        destination_connection=(
            context.remote_connections.get(
                destination_target,
                OdooConnectionPurpose.TARGET_READ,
            )
            if destination_target is not None
            else None
        ),
        destination_credential_status=get_target_credential_status(
            context.secret_store,
            workspace_state,
            TargetCredentialRole.DESTINATION_TRANSFER,
        ),
        disable_default_read_credential_prompt=True,
        error=error,
        status_code=status_code,
    )


def build_transfer_destination_router(context: WebContext) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/workspaces/{workspace_id}/transfer-destination",
        response_class=HTMLResponse,
    )
    async def transfer_destination_form(request: Request, workspace_id: str):
        require_session(request)
        return await run_page_read(
            render_transfer_destination_form,
            request,
            workspace_id,
        )

    def render_transfer_destination_form(
        request: Request,
        workspace_id: str,
    ):
        """Read and render Transfer destination in one bounded worker scope."""

        workspace_state = context.queries.get(workspace_id)
        if (
            workspace_state.source_mode is not SourceMode.ODOO
            or not _has_frozen_source(context, workspace_id)
        ):
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        return _render_destination(request, context, workspace_state)

    @router.post("/workspaces/{workspace_id}/transfer-destination")
    async def transfer_destination(request: Request, workspace_id: str):
        form = await request.form()
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "revision",
                "odoo_connection_mode",
                "odoo_base_url",
                "odoo_database",
                "read_api_key",
                "read_api_key_storage",
            },
        )
        identity = request_identity(request, context.identity_resolver)
        actor = identity.actor
        current = context.queries.get(workspace_id)
        if (
            current.source_mode is not SourceMode.ODOO
            or not _has_frozen_source(context, workspace_id)
        ):
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        destination_target = None
        try:
            previous_target_hash = transfer_destination_identity_hash(current)
            workspace_state = context.workspace_states.configure_transfer_destination(
                workspace_id,
                actor=actor,
                expected_revision=_revision(form),
                odoo_connection_mode=_text(form, "odoo_connection_mode"),
                odoo_base_url=_text(form, "odoo_base_url"),
                odoo_database=_text(form, "odoo_database"),
            )
            await run_in_threadpool(
                review_database_binding, context, workspace_state,
                OdooDatabaseBindingRole.DESTINATION,
                actor=actor, scope=identity.organization_scope,
                authorization_receipt=identity.authorization,
                base_url=workspace_state.destination_odoo_base_url,
                database=workspace_state.destination_odoo_database,
            )
            destination_target_hash = transfer_destination_identity_hash(
                workspace_state
            )
            if previous_target_hash and previous_target_hash != destination_target_hash:
                receipt = delete_target_credential(
                    context.secret_store,
                    current,
                    TargetCredentialRole.DESTINATION_TRANSFER,
                    reason=TargetCredentialRemovalReason.TARGET_CHANGED,
                )
                if receipt is not None:
                    audit_removed_target_credentials(
                        context.workspace_states,
                        current,
                        (receipt,),
                        actor=actor,
                    )
                context.remote_connections.clear(
                    workspace_id,
                    OdooConnectionPurpose.TARGET_READ,
                )

            submitted_key = _text(form, "read_api_key")
            if submitted_key:
                credential = store_target_credential(
                    context.secret_store,
                    workspace_state,
                    TargetCredentialRole.DESTINATION_TRANSFER,
                    submitted_key,
                    persistent=destination_credential_persistent(form),
                )
                audit_stored_target_credential(
                    context.workspace_states,
                    workspace_state,
                    TargetCredentialRole.DESTINATION_TRANSFER,
                    credential,
                    actor=actor,
                )
            else:
                credential = get_target_credential(
                    context.secret_store,
                    workspace_state,
                    TargetCredentialRole.DESTINATION_TRANSFER,
                )
            if credential is None:
                raise OdooReadCredentialMissingError(
                    "Enter the API key that will be used for this destination transfer"
                )

            destination_target = transfer_destination_workspace(workspace_state)
            guard = await run_in_threadpool(
                frozen_database_guard, context, destination_target,
                actor=actor, role=OdooDatabaseBindingRole.DESTINATION,
                capability=Capability.EXPORT_PLAN_APPROVE,
            )
            await run_in_threadpool(guard)
            result = await run_in_threadpool(
                context.odoo_connection_tests.test_read,
                destination_target,
                credential.secret,
                purpose=OdooConnectionPurpose.TARGET_READ,
            )
            await run_in_threadpool(guard)
            checked = context.remote_connections.mark_checked(
                destination_target,
                result.fingerprint,
                result.read_identity,
                purpose=OdooConnectionPurpose.TARGET_READ,
            )
            if not checked.ready:
                raise WorkspaceStateError(
                    checked.support_code
                    or "The destination connection check did not complete"
                )
            workspace_state = context.workspace_states.verify_transfer_destination(
                workspace_id,
                actor=actor,
                expected_revision=workspace_state.revision,
                target_hash=result.connection.identity_hash,
                credential_binding_hash=credential.binding_hash,
                read_principal_hash=result.read_identity.principal_hash,
                odoo_version=result.fingerprint.odoo_version,
            )
        except (
            ConnectorError,
            SecretStoreError,
            WorkspaceError,
            WorkspaceStateError,
        ) as error:
            workspace_state = context.queries.get(workspace_id)
            if destination_target is None and workspace_state.destination_configured:
                destination_target = transfer_destination_workspace(workspace_state)
            if destination_target is not None:
                context.remote_connections.mark_error(
                    destination_target,
                    error,
                    purpose=OdooConnectionPurpose.TARGET_READ,
                )
            return _render_destination(
                request,
                context,
                workspace_state,
                error=str(error),
                status_code=422,
            )
        _flash(
            request,
            "Destination Odoo connection verified. Nothing was changed in Odoo.",
        )
        return RedirectResponse(
            f"/workspaces/{workspace_id}/transfer-destination#destination-connected",
            status_code=303,
        )

    _register_group_destination_routes(router, context)
    return router


_GROUP_DESTINATION = "/projects/{project_id}/company-transfer/{source_workspace_id}/destination"
GROUP_DESTINATION_CHECK_ERRORS = (
    MigrationFoundationError, WorkspaceStateError, WorkspaceError,
    OdooDatabaseBindingError, OdooCompanyTransferScopeError, ConnectorError, SecretStoreError,
)


async def read_group_destination_form(request: Request, *, company_mapping: bool = False):
    require_session(request)
    return await read_bounded_urlencoded_form(
        request, maximum_bytes=6 * 1024 * 1024 if company_mapping else 64 * 1024,
        maximum_fields=MAX_ODOO_COMPANY_CONTEXTS + 10,
    )


def require_group_destination_form(request, form, fields: set[str], *, repeated: str | None = None) -> None:
    """Reject forged, repeated single-value, or oversized choice controls."""
    allowed = fields | {"csrf_token"}
    if repeated is not None:
        allowed.add(repeated)
    _secure_form(request, form, allowed)
    if any(
        len(form.getlist(name)) != 1 or not isinstance(form.get(name), str)
        for name in fields | {"csrf_token"}
    ):
        raise HTTPException(status_code=422, detail="The company review form is incomplete")
    if repeated is not None and len(form.getlist(repeated)) > MAX_ODOO_COMPANY_CONTEXTS:
        raise HTTPException(status_code=422, detail="The company choice list exceeds the supported limit")


def group_destination_ordinals(form, review) -> tuple[int | None, ...]:
    view = company_destination_review_view(review)
    choices = {item.name: item.ordinal for item in view.choices} if view.searchable else {}
    selected = []
    for value in form.getlist("destination_company"):
        if value == "":
            selected.append(None)
        elif view.searchable and isinstance(value, str) and value in choices:
            selected.append(choices[value])
        elif not view.searchable and isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 4 and 1 <= int(value) <= MAX_ODOO_COMPANY_CONTEXTS:
            selected.append(int(value))
        else:
            raise MigrationConflictError("Choose destination companies from the checked list.")
    return tuple(selected)


async def read_group_matching_form(request: Request):
    """Read the same bounded exact matching form for either source origin."""
    require_session(request)
    form = await read_bounded_urlencoded_form(request, maximum_bytes=1024 * 1024, maximum_fields=8192)
    fixed = {"csrf_token", "mapping_receipt_hash", "metadata_hash", "operation_id", "expected_revision"}
    repeated = {"primary_key", "second_key", "third_key", "first_scope", "second_scope", "handling"}
    _secure_form(request, form, fixed | repeated)
    if any(len(form.getlist(name)) != 1 for name in fixed):
        raise HTTPException(status_code=422, detail="The matching review is incomplete")
    return form


def group_matching_form_choices(form, rules):
    """Translate one matching choice per reviewed model through the common validator."""
    repeated = {"primary_key", "second_key", "third_key", "first_scope", "second_scope", "handling"}
    rows = {name: form.getlist(name) for name in repeated}
    if any(len(values) != len(rules) or any(not isinstance(value, str) for value in values) for values in rows.values()):
        raise MigrationConflictError("Choose matching rules for every reviewed model")
    return checked_company_matching_choices(rules, tuple(
        (
            tuple(str(rows[name][i]) for name in ("primary_key", "second_key", "third_key") if rows[name][i]),
            tuple(str(rows[name][i]) for name in ("first_scope", "second_scope") if rows[name][i]),
            str(rows["handling"][i]),
        )
        for i in range(len(rules))
    ))


async def read_group_review_action_form(request: Request, action: str):
    """Validate the exact single-action consent form for either group origin."""
    if action not in {"prepare", "preflight", "approve", "execute", "recover"}:
        raise HTTPException(status_code=404, detail="Unknown company review action")
    form = await read_group_destination_form(request)
    fields = {"mapping_receipt_hash", "draft_hash", "draft_revision", "review_operation_id"}
    if action == "preflight":
        fields.add("compilation_hash")
    elif action == "approve":
        fields.update({"preflight_operation_id", "preflight_hash", "confirm_approval"})
    elif action == "execute":
        fields.update({"preflight_operation_id", "preflight_hash", "approval_hash", "confirm_execute"})
    elif action == "recover":
        fields.update({"approval_hash", "confirm_recover"})
    require_group_destination_form(request, form, fields)
    return form, fields


async def submit_group_review_action(
    context: WebContext, group, key, form, fields, action: str, *,
    href: str, load_packet, open_mapping, prepare_inputs,
):
    """Enqueue the same reviewed prepare/check/consent/load/recovery contract.

    Source-origin adapters supply exact local inputs and current protected
    mapping. All action authority and write gates remain in the shared service.
    """
    jobs = context.company_group_review_jobs
    if jobs is None:
        raise HTTPException(status_code=404, detail="Company review unavailable")
    try:
        op = require_uuid(_text(form, "review_operation_id"), "operation_id")
        saved, desc, _, draft = await run_in_threadpool(load_packet)
        if (
            draft is None
            or _text(form, "mapping_receipt_hash") != saved.receipt.content_hash
            or _text(form, "draft_hash") != draft.revision.content_hash
            or _text(form, "draft_revision") != str(draft.revision.revision)
        ):
            raise MigrationConflictError("The group draft changed")
        owner = draft.revision.request.owner
        revision = draft.revision.revision
        if action == "recover":
            execution = await run_in_threadpool(
                group.execution.current_status, key.project_id, owner.group_id,
                actor=key.actor, expected_draft_revision=revision,
            )
            if (
                execution.stage not in {"GROUP_NATIVE_DISPATCH_STARTED", "GROUP_NATIVE_DISPATCH_VERIFIED"}
                or execution.approval_hash != _text(form, "approval_hash")
                or _text(form, "confirm_recover") != "yes"
            ):
                raise MigrationConflictError("Verify only the exact original execution")
        else:
            review = await run_in_threadpool(
                group.approvals.current_review, key.project_id, owner.group_id,
                actor=key.actor, expected_draft_revision=revision,
            )
            if action == "prepare":
                if await run_in_threadpool(company_draft_preparation_blockers, draft):
                    raise MigrationConflictError("This checked draft is not qualified for group preparation")
            elif action == "preflight":
                if review.compilation is None or _text(form, "compilation_hash") != review.compilation.content_hash:
                    raise MigrationConflictError("The prepared group changed")
            elif (
                review.preflight is None
                or _text(form, "preflight_operation_id") != review.preflight.request.operation_id
                or _text(form, "preflight_hash") != review.preflight.content_hash
                or not review.can_approve
            ):
                raise MigrationConflictError("A current checked review is required")
            elif action == "approve" and _text(form, "confirm_approval") != "yes":
                raise MigrationConflictError("Explicit consent is required")
            elif action == "execute":
                execution = await run_in_threadpool(
                    group.execution.current_status, key.project_id, owner.group_id,
                    actor=key.actor, expected_draft_revision=revision,
                )
                if (
                    review.approval is None
                    or review.approval.content_hash != _text(form, "approval_hash")
                    or _text(form, "confirm_execute") != "yes"
                    or not draft.revision.request.totals.logical_updates
                    or execution.stage not in {None, "INTENT_RESERVED"}
                    or (execution.stage is not None and execution.approval_hash != review.approval.content_hash)
                ):
                    raise MigrationConflictError("Confirm only the current approved group with no previously started load")
        # Supply only form-bound control data to the job manager. Source
        # values remain protected, and the operation independently fences
        # current source, mapping, draft and destination before any reads.
        request_hash = content_hash({"action": action, **{field: _text(form, field) for field in fields}})
        mapping_hash = saved.receipt.content_hash
        acceptance = desc.acceptance
        required_columns = {d.dataset_id: tuple(c.stable_key for c in d.columns) for d in desc.datasets}
        compile_id = str(uuid5(UUID(owner.group_id), f"compile:{draft.revision.content_hash}"))
        preflight_id = _text(form, "preflight_operation_id") if action in {"approve", "execute"} else None
        preflight_hash = _text(form, "preflight_hash") if action in {"approve", "execute"} else None
        approval_hash = _text(form, "approval_hash") if action in {"execute", "recover"} else None

        def execute(cancelled):
            require_not_cancelled(cancelled)
            current = open_mapping()
            if current is None or current.receipt.content_hash != mapping_hash:
                raise MigrationConflictError("The company mapping changed")
            inputs = prepare_inputs(owner.destination_workspace_id, required_columns, cancelled)
            if inputs.projection.receipt.acceptance != acceptance:
                raise MigrationConflictError("The accepted company source changed")
            require_not_cancelled(cancelled)
            if action == "prepare":
                group.children.prepare_checked_draft(
                    group.source, inputs, current.mapping, group.matching,
                    actor=key.actor, group_id=owner.group_id,
                    expected_draft_revision=revision, operation_id=compile_id,
                    cancellation=cancelled,
                )
            elif action == "preflight":
                group.approvals.check_and_record(
                    inputs, current.mapping, actor=key.actor, group_id=owner.group_id,
                    expected_draft_revision=revision, operation_id=op,
                    cancellation=cancelled,
                )
            elif action == "approve" and preflight_id is not None and preflight_hash is not None:
                group.approvals.approve(
                    inputs, current.mapping, actor=key.actor, group_id=owner.group_id,
                    expected_draft_revision=revision,
                    preflight_operation_id=preflight_id,
                    expected_preflight_hash=preflight_hash,
                )
            elif action == "execute" and preflight_id is not None and preflight_hash is not None and approval_hash is not None:
                group.execution.execute(
                    inputs, current.mapping, actor=key.actor, group_id=owner.group_id,
                    expected_draft_revision=revision,
                    preflight_operation_id=preflight_id,
                    expected_preflight_hash=preflight_hash,
                    expected_approval_hash=approval_hash,
                )
            elif action == "recover" and approval_hash is not None:
                group.execution.recover(
                    inputs, current.mapping, actor=key.actor, group_id=owner.group_id,
                    expected_draft_revision=revision, expected_approval_hash=approval_hash,
                )

        jobs.submit(operation_id=op, owner=key, request_hash=request_hash, execute=execute, phase=action)
    except GROUP_DESTINATION_CHECK_ERRORS as error:
        raise HTTPException(status_code=422, detail="The group review changed or is incomplete. Reload the matching review before continuing.") from error
    return RedirectResponse(f"{href}/matching/progress/{op}", status_code=303)

def group_review_status_packet(group, key, draft):
    """Read both value-free ledger statuses in one bounded local phase."""
    if draft is None:
        return None, None, False
    owner = draft.revision.request.owner
    revision = draft.revision.revision
    try:
        review = group.approvals.current_review(
            key.project_id, owner.group_id, actor=key.actor,
            expected_draft_revision=revision,
        )
    except AuthorizationError:
        return None, None, True
    execution = None
    if review.compilation is not None:
        try:
            execution = group.execution.current_status(
                key.project_id, owner.group_id, actor=key.actor,
                expected_draft_revision=revision,
            )
        except AuthorizationError:
            pass  # Only a permitted load operator may see or act on execution.
    return review, execution, False


def _register_group_destination_routes(router: APIRouter, context: WebContext) -> None:
    """Expose only accepted group Stage 4; ordinary route guards remain unchanged."""
    reviews = CompanyDestinationReviewStore()

    async def group_owner_context(request: Request, project_id: str, source_workspace_id: str):
        require_session(request)
        identity = request_identity(request, context.identity_resolver)
        group = context.company_transfer_group
        if group is None:
            raise HTTPException(status_code=404, detail="Company transfer unavailable")

        def authorized_project():
            project = context.project_queries.get_visible_project(
                project_id, scope=identity.organization_scope,
                authorization=identity.authorization,
                capability=Capability.PROJECT_EDIT,
            )
            owner = context.workspace_access.require(
                identity.actor, Capability.PROTECTED_EVIDENCE_READ,
                workspace_id=source_workspace_id,
            )
            if owner.project_id != project.project_id:
                raise HTTPException(status_code=404, detail="Company source not found")
            return project

        project = await run_page_read(authorized_project)
        key = CompanyDestinationReviewKey(
            identity.actor, str(request.session.get("csrf_token", "")),
            project.project_id, source_workspace_id,
        )
        return identity, group, project, key

    async def read_status(group, key):
        try:
            return await run_in_threadpool(group.destination_setup.status, key.workspace_id, actor=key.actor)
        except GROUP_DESTINATION_CHECK_ERRORS as error:
            raise HTTPException(status_code=409, detail="Open the exact accepted company source/project and review its destination authority before continuing.") from error

    async def render(request, group, project, status, key, *, error=None, status_code=200, connection_values=None):
        review = reviews.current(key, status)
        if status.ready_to_check_companies:
            try:
                receipt = await run_in_threadpool(group.mapping_selection.current_receipt, key.workspace_id, actor=key.actor)
                if receipt is None:
                    if review is not None and (review.receipt is not None or review.expected_revision is not None):
                        review = None
                elif review is None or (
                    review.receipt != receipt
                    and (review.receipt is not None or review.expected_revision != receipt.revision)
                ):
                    # Same-process refresh compares the value-free current
                    # receipt and already-checked status. A restart or a new
                    # receipt authenticates the protected selection again.
                    saved = await run_in_threadpool(group.mapping_selection.open_current, receipt, actor=key.actor)
                    review = reviews.remember_saved(key, saved)
                if review is not None and not review.current_for(status):
                    raise MigrationConflictError("This company review changed. Reload before continuing.")
            except GROUP_DESTINATION_CHECK_ERRORS as saved_error:
                error = str(saved_error)
                status_code = 409
                review = None
        return _render(
            request, "transfer/company_destination.html", project=project,
            group_status=status,
            source_company_count=len(status.source_scope.choice.selected.companies),
            group_review=company_destination_review_view(review) if review is not None else None,
            group_destination_href=company_destination_href(project.project_id, key.workspace_id),
            source_workspace_id=key.workspace_id,
            group_save_available=context.saved_odoo_company_archive is not None,
            group_matching_available=(
                status.source_scope.authoring is not None
                and context.company_group_review_jobs is not None
            ),
            connection_values=connection_values or {}, error=error,
            status_code=status_code,
        )

    def require_current_form(form, status) -> None:
        if (
            _revision(form) != status.workspace.revision
            or _text(form, "acceptance_request_hash") != status.acceptance_request_hash
        ):
            raise MigrationConflictError("This company review changed. Reload before continuing.")

    @router.get(_GROUP_DESTINATION, response_class=HTMLResponse)
    async def group_destination_page(request: Request, project_id: str, source_workspace_id: str):
        _, group, project, key = await group_owner_context(request, project_id, source_workspace_id)
        return await render(request, group, project, await read_status(group, key), key)

    @router.post(_GROUP_DESTINATION + "/connection")
    async def group_destination_connection(request: Request, project_id: str, source_workspace_id: str):
        form = await read_group_destination_form(request)
        require_group_destination_form(request, form, {"acceptance_request_hash", "revision", "odoo_connection_mode", "odoo_base_url", "odoo_database", "read_api_key", "read_api_key_storage"})
        identity, group, project, key = await group_owner_context(request, project_id, source_workspace_id)
        values = {name: _text(form, name) for name in ("odoo_connection_mode", "odoo_base_url", "odoo_database", "read_api_key_storage")}
        try:
            # The setup service itself authenticates the exact submitted
            # acceptance and revision. Avoid a duplicate status read on success.
            discovery = await run_in_threadpool(
                group.destination_setup.check_and_save, source_workspace_id,
                expected_acceptance_request_hash=_text(form, "acceptance_request_hash"),
                expected_revision=_revision(form),
                connection_mode=values["odoo_connection_mode"], base_url=values["odoo_base_url"],
                database=values["odoo_database"], api_key=_text(form, "read_api_key"),
                persistent=destination_credential_persistent(form), actor=identity.actor,
                scope=identity.organization_scope, authorization_receipt=identity.authorization,
            )
            reviews.remember(key, discovery)
        except GROUP_DESTINATION_CHECK_ERRORS as error:
            return await render(request, group, project, await read_status(group, key), key, error=str(error), status_code=422, connection_values=values)
        _flash(request, "Destination checked. Review the companies together.")
        return RedirectResponse(company_destination_href(project_id, source_workspace_id), status_code=303)

    @router.post(_GROUP_DESTINATION + "/companies")
    async def group_destination_companies(request: Request, project_id: str, source_workspace_id: str):
        form = await read_group_destination_form(request)
        require_group_destination_form(request, form, {"acceptance_request_hash", "revision"})
        identity, group, project, key = await group_owner_context(request, project_id, source_workspace_id)
        status = await read_status(group, key)
        try:
            require_current_form(form, status)
            binding = status.destination_binding
            if binding is None or not status.ready_to_check_companies:
                raise WorkspaceStateError("The checked destination key and database review are required.")
            saved = await run_in_threadpool(group.mapping_selection.current, source_workspace_id, actor=identity.actor)
            discovery = await run_in_threadpool(
                group.mapping.discover, source_workspace_id, binding, actor=identity.actor,
            )
            reviews.remember(key, discovery, expected_revision=saved.receipt.revision if saved else None)
        except GROUP_DESTINATION_CHECK_ERRORS as error:
            return await render(request, group, project, status, key, error=str(error), status_code=422)
        return RedirectResponse(company_destination_href(project_id, source_workspace_id), status_code=303)

    @router.post(_GROUP_DESTINATION + "/mapping")
    async def group_destination_mapping(request: Request, project_id: str, source_workspace_id: str):
        form = await read_group_destination_form(request, company_mapping=True)
        require_group_destination_form(request, form, {"acceptance_request_hash", "revision", "review_token", "mapping_operation_id", "expected_mapping_revision"}, repeated="destination_company")
        identity, group, project, key = await group_owner_context(request, project_id, source_workspace_id)
        review = None
        selected = ()
        try:
            review = reviews.require_submission(key, _text(form, "review_token"))
            if (
                _revision(form) != review.discovery.destination_workspace_revision
                or _text(form, "acceptance_request_hash") != review.discovery.acceptance_request_hash
                or _text(form, "mapping_operation_id") != review.operation_id
                or _text(form, "expected_mapping_revision") != str(review.expected_revision or 0)
            ):
                raise MigrationConflictError("This company review changed. Reload before continuing.")
            # The exact cached discovery is only a candidate. The mapping
            # service admits current source, binding, key and revision itself.
            selected = group_destination_ordinals(form, review)
            pairs = review.pairs(selected)
            saved = await run_in_threadpool(
                group.mapping_selection.confirm, review.discovery, pairs,
                actor=identity.actor, expected_revision=review.expected_revision,
                operation_id=review.operation_id,
            )
            try:
                reviews.record(key, review, selected, saved)
            except MigrationConflictError:
                # Another local review may replace this transient packet after
                # the durable commit. Reopen the committed selection on GET.
                pass
        except GROUP_DESTINATION_CHECK_ERRORS as error:
            if review is not None and len(selected) == len(review.discovery.source_scope.choice.selected.companies):
                try:
                    reviews.record(key, review, selected, None)
                except MigrationConflictError:
                    pass
            return await render(request, group, project, await read_status(group, key), key, error=str(error), status_code=422)
        _flash(request, "Company matches checked and saved together.")
        return RedirectResponse(company_destination_href(project_id, source_workspace_id), status_code=303)


    def matching_packet(group, key):
        saved = group.mapping_selection.current(key.workspace_id, actor=key.actor)
        if saved is None:
            raise MigrationConflictError("Confirm every company match first")
        owner = saved.receipt.request.owner
        description = group.source.describe(
            key.workspace_id, actor=key.actor,
            expected_acceptance_request_hash=saved.receipt.request.acceptance.request_hash,
        )
        if owner.project_id != key.project_id or description.acceptance != saved.receipt.request.acceptance:
            raise MigrationConflictError("The accepted company source changed")
        try:
            draft = group.drafts.load(owner.project_id, owner.group_id, actor=key.actor)
        except MigrationNotFoundError:
            draft = None
        if draft is not None and draft.revision.request.mapping_selection_receipt_hash != saved.receipt.content_hash:
            raise MigrationConflictError("The checked group no longer matches this saved company selection")
        return saved, description, company_matching_rules(description), draft


    def saved_record_row(group, key, draft, record):
        """Read one authenticated storage page, never a raw destination record."""
        page, offset = company_review_record_position(draft.manifest, record)
        rows = group.drafts.read_page(
            key.project_id, draft.revision.request.owner.group_id, page,
            actor=key.actor, revision=draft.revision.revision,
        )
        return rows[offset]

    def require_keep_draft_edit(group, key, draft):
        if not company_draft_keep_review_available(draft):
            raise MigrationConflictError("This company review does not support an exact KEEP revision")
        group.drafts.require_review_edit_allowed(
            key.project_id, draft.revision.request.owner.group_id, actor=key.actor,
            expected_draft_revision=draft.revision.revision,
            expected_draft_hash=draft.revision.content_hash,
        )

    def saved_record_details(group, key, saved, desc, draft, record, field_page):
        """Read one protected storage page for the exact current record cursor."""
        row = saved_record_row(group, key, draft, record)
        try:
            require_keep_draft_edit(group, key, draft)
        except (AuthorizationError, MigrationConflictError):
            editable = False
        else:
            editable = True
        return company_review_record(
            row, desc, saved.mapping, record_number=record,
            record_count=draft.manifest.row_count, revision=draft.revision.revision,
            draft_hash=draft.revision.content_hash, field_page=field_page, editable=editable,
        )

    @router.get(_GROUP_DESTINATION + "/matching", response_class=HTMLResponse)
    async def group_matching_page(
        request: Request, project_id: str, source_workspace_id: str,
        review_record: int | None = None, field_page: int = 1,
        review_draft_hash: str | None = None,
    ):
        _, group, project, key = await group_owner_context(request, project_id, source_workspace_id)
        jobs = context.company_group_review_jobs
        if jobs is None:
            raise HTTPException(status_code=404, detail="Company matching unavailable")
        if active := jobs.active(key):
            return RedirectResponse(
                company_destination_href(project_id, source_workspace_id) + f"/matching/progress/{active.operation_id}",
                status_code=303,
            )
        try:
            saved, desc, rules, draft = await run_in_threadpool(matching_packet, group, key)
            if review_record is not None:
                if draft is None or draft.revision.content_hash != review_draft_hash:
                    raise MigrationConflictError("The saved group review changed")
                if not 1 <= review_record <= draft.manifest.row_count or field_page < 1:
                    raise HTTPException(status_code=422, detail="Choose an available saved record")
                details = await run_in_threadpool(
                    saved_record_details, group, key, saved, desc, draft,
                    review_record, field_page,
                )
                return _render(
                    request, "transfer/company_group_matching.html", project=project,
                    matching_href=company_destination_href(project_id, source_workspace_id) + "/matching",
                    review_details=details,
                    mapping_receipt_hash=saved.receipt.content_hash,
                    keep_operation_id=str(uuid4()),
                )
            if review_draft_hash is not None or field_page != 1:
                raise HTTPException(status_code=422, detail="Choose a saved record before inspecting fields")
            review, execution, review_unavailable = await run_local_operation(
                group_review_status_packet, group, key, draft
            )
            blockers = (
                await run_in_threadpool(company_draft_preparation_blockers, draft)
                if draft is not None and (review is None or review.compilation is None) else ()
            )
            prepared_direct_creates = (
                await run_in_threadpool(company_direct_create_prepared_count, draft)
                if draft is not None and "GROUP_DIRECT_CREATE_PREPARED_NATIVE_UNQUALIFIED" in blockers else 0
            )
        except GROUP_DESTINATION_CHECK_ERRORS as error:
            raise HTTPException(status_code=409, detail="Confirm the exact company mapping and authored source before choosing matching rules.") from error
        load_available = bool(
            draft is not None and draft.revision.request.totals.logical_updates
            and review is not None and review.approval is not None
            and execution is not None and execution.stage in {None, "INTENT_RESERVED"}
        )
        return _render(
            request, "transfer/company_group_matching.html", project=project,
            matching_href=company_destination_href(project_id, source_workspace_id) + "/matching",
            destination_href=company_destination_href(project_id, source_workspace_id),
            rules=rules, draft=draft, review=review, review_unavailable=review_unavailable,
            execution=execution, preparation_blockers=blockers,
            direct_create_prepared_count=prepared_direct_creates,
            review_details=None,
            odoo_change_boundary=load_available,
            mapping_receipt_hash=saved.receipt.content_hash,
            metadata_hash=desc.content_hash, operation_id=str(uuid4()),
            review_operation_id=str(uuid4()),
            expected_revision=draft.revision.revision if draft else 0,
        )

    @router.post(_GROUP_DESTINATION + "/matching")
    async def group_matching_start(request: Request, project_id: str, source_workspace_id: str):
        form = await read_group_matching_form(request)
        _, group, _, key = await group_owner_context(request, project_id, source_workspace_id)
        jobs = context.company_group_review_jobs
        if jobs is None:
            raise HTTPException(status_code=404, detail="Company matching unavailable")
        try:
            op = _text(form, "operation_id")
            require_uuid(op, "operation_id")
            saved, desc, rules, draft = await run_in_threadpool(matching_packet, group, key)
            mapping_hash = saved.receipt.content_hash
            revision = _text(form, "expected_revision")
            if _text(form, "mapping_receipt_hash") != mapping_hash or _text(form, "metadata_hash") != desc.content_hash:
                raise MigrationConflictError("The company review changed. Reload before checking.")
            choices = group_matching_form_choices(form, rules)
            request_hash = content_hash({"mapping_selection": mapping_hash, "metadata": desc.content_hash, "revision": revision, "choices": [asdict(choice) for choice in choices]})
            existing_job = jobs.get(op, key)
            if existing_job is None and revision != str(draft.revision.revision if draft else 0):
                raise MigrationConflictError("The checked group changed. Reload before checking.")
            if existing_job is None and draft is not None:
                try:
                    execution = await run_in_threadpool(
                        group.execution.current_status, key.project_id,
                        draft.revision.request.owner.group_id, actor=key.actor,
                        expected_draft_revision=draft.revision.revision,
                    )
                except AuthorizationError:
                    execution = None  # A matching-only actor retains the existing service checks.
                if execution is not None and execution.stage is not None:
                    raise MigrationConflictError("The group already owns an original execution")
            expected_revision = int(revision) or None
            owner = saved.receipt.request.owner
            # Freeze only metadata and rule choices; the worker reopens the
            # current mapping itself before it reads any protected rows.
            required_columns = {d.dataset_id: tuple(c.stable_key for c in d.columns) for d in desc.datasets}
            accepted = desc.acceptance

            def execute(cancelled):
                require_not_cancelled(cancelled)
                current = group.mapping_selection.current(key.workspace_id, actor=key.actor)
                if current is None or current.receipt.content_hash != mapping_hash:
                    raise MigrationConflictError("The company mapping changed before matching")
                inputs = group.source.prepare(
                    key.workspace_id, actor=key.actor, matching_workspace_id=owner.destination_workspace_id,
                    required_columns=required_columns, cancellation=cancelled,
                )
                if inputs.projection.receipt.acceptance != accepted:
                    raise MigrationConflictError("The accepted company source changed before matching")
                checked = group.matching.check(
                    actor=key.actor, inputs=inputs, mapping=current.mapping,
                    choices=choices, cancellation=cancelled,
                )
                require_not_cancelled(cancelled)
                group.drafts.save_checked(
                    inputs, current.mapping, checked, actor=key.actor, group_id=owner.group_id,
                    operation_id=op, expected_revision=expected_revision,
                    mapping_selection_receipt_hash=mapping_hash,
                )

            jobs.submit(operation_id=op, owner=key, request_hash=request_hash, execute=execute)
        except GROUP_DESTINATION_CHECK_ERRORS as error:
            raise HTTPException(status_code=422, detail="The company matching request changed or is incomplete. Return to matching rules and try again.") from error
        return RedirectResponse(company_destination_href(project_id, source_workspace_id) + f"/matching/progress/{op}", status_code=303)

    @router.post(_GROUP_DESTINATION + "/matching/records/{record}/keep")
    async def group_keep_start(
        request: Request, project_id: str, source_workspace_id: str, record: int
    ):
        """Save one explicit, exact existing-record KEEP decision as a new draft."""
        form = await read_group_destination_form(request)
        fields = {
            "review_operation_id", "mapping_receipt_hash", "draft_hash",
            "draft_revision", "comparison_hash", "effect_key", "keep_choice",
        }
        require_group_destination_form(request, form, fields)
        _, group, _, key = await group_owner_context(request, project_id, source_workspace_id)
        jobs = context.company_group_review_jobs
        if jobs is None:
            raise HTTPException(status_code=404, detail="Company review unavailable")
        try:
            op = require_uuid(_text(form, "review_operation_id"), "operation_id")
            choice = _text(form, "keep_choice")
            if choice not in {"keep", "undo"}:
                raise MigrationConflictError("Choose an available KEEP decision")
            for name in ("mapping_receipt_hash", "draft_hash", "comparison_hash"):
                require_hash(_text(form, name), name)
            submitted_effect = _text(form, "effect_key")
            if submitted_effect != "membership":
                require_hash(submitted_effect, "company_effect_key")
            request_hash = content_hash({
                "action": "keep", "record": record,
                **{name: _text(form, name) for name in fields},
            })
            href = company_destination_href(project_id, source_workspace_id)
            if existing := jobs.get(op, key):
                if existing.phase != "keep" or existing.request_hash != request_hash:
                    raise MigrationConflictError("The company review request meaning changed")
                return RedirectResponse(f"{href}/matching/progress/{op}", status_code=303)
            saved, desc, _, draft = await run_in_threadpool(matching_packet, group, key)
            if (
                draft is None or not 1 <= record <= draft.manifest.row_count
                or _text(form, "mapping_receipt_hash") != saved.receipt.content_hash
                or _text(form, "draft_hash") != draft.revision.content_hash
                or _text(form, "draft_revision") != str(draft.revision.revision)
            ):
                raise MigrationConflictError("The saved company review changed")
            await run_in_threadpool(require_keep_draft_edit, group, key, draft)
            row = await run_in_threadpool(saved_record_row, group, key, draft, record)
            edit = company_group_keep_edit_from_row(
                row, comparison_hash=_text(form, "comparison_hash"),
                effect_key=None if submitted_effect == "membership" else submitted_effect,
                keep=choice == "keep",
            )
            owner = saved.receipt.request.owner
            revision, draft_hash = draft.revision.revision, draft.revision.content_hash
            mapping_hash, acceptance = saved.receipt.content_hash, desc.acceptance
            required_columns = {d.dataset_id: tuple(c.stable_key for c in d.columns) for d in desc.datasets}

            def execute(cancelled):
                require_not_cancelled(cancelled)
                group.drafts.require_review_edit_allowed(
                    key.project_id, owner.group_id, actor=key.actor,
                    expected_draft_revision=revision, expected_draft_hash=draft_hash,
                )
                current = group.mapping_selection.current(key.workspace_id, actor=key.actor)
                if current is None or current.receipt.content_hash != mapping_hash:
                    raise MigrationConflictError("The company mapping changed")
                inputs = group.source.prepare(
                    key.workspace_id, actor=key.actor,
                    matching_workspace_id=owner.destination_workspace_id,
                    required_columns=required_columns, cancellation=cancelled,
                )
                if inputs.projection.receipt.acceptance != acceptance:
                    raise MigrationConflictError("The accepted company source changed")
                view, rows = group.drafts.load_review_rows(
                    key.project_id, owner.group_id, actor=key.actor, revision=revision,
                )
                if view.revision.content_hash != draft_hash:
                    raise MigrationConflictError("The saved company review changed")
                checked = reconstruct_checked_keep_review(
                    view, rows, inputs, current.mapping, group.matching,
                    actor=key.actor, cancellation=cancelled,
                )
                choices = updated_company_group_keep_choices(
                    checked.candidate, checked.review, edit, cancellation=cancelled,
                )
                require_not_cancelled(cancelled)
                group.drafts.save_checked(
                    inputs, current.mapping, checked, actor=key.actor, group_id=owner.group_id,
                    operation_id=op, expected_revision=revision, keep_choices=choices,
                    mapping_selection_receipt_hash=mapping_hash,
                )

            jobs.submit(operation_id=op, owner=key, request_hash=request_hash, execute=execute, phase="keep")
        except GROUP_DESTINATION_CHECK_ERRORS as error:
            raise HTTPException(status_code=422, detail="This company KEEP review changed. Reload the saved record before editing.") from error
        return RedirectResponse(f"{href}/matching/progress/{op}", status_code=303)

    @router.post(_GROUP_DESTINATION + "/matching/review/{action}")
    async def group_review_start(
        request: Request, project_id: str, source_workspace_id: str, action: str
    ):
        """Queue a separately confirmed group review, load or original recovery."""
        form, fields = await read_group_review_action_form(request, action)
        _, group, _, key = await group_owner_context(request, project_id, source_workspace_id)
        return await submit_group_review_action(
            context, group, key, form, fields, action,
            href=company_destination_href(project_id, source_workspace_id),
            load_packet=lambda: matching_packet(group, key),
            open_mapping=lambda: group.mapping_selection.current(key.workspace_id, actor=key.actor),
            prepare_inputs=lambda workspace_id, required_columns, cancelled: group.source.prepare(
                key.workspace_id, actor=key.actor, matching_workspace_id=workspace_id,
                required_columns=required_columns, cancellation=cancelled,
            ),
        )

    @router.get(_GROUP_DESTINATION + "/matching/progress/{operation_id}", response_class=HTMLResponse)
    async def group_matching_progress(request: Request, project_id: str, source_workspace_id: str, operation_id: str):
        _, _, project, key = await group_owner_context(request, project_id, source_workspace_id)
        href = company_destination_href(project_id, source_workspace_id) + "/matching"
        jobs = context.company_group_review_jobs
        job = jobs.get(operation_id, key) if jobs is not None else None
        if job is None or job.status == "SUCCEEDED":
            return RedirectResponse(href, status_code=303)
        return _render(
            request, "transfer/company_group_matching_progress.html", project=project,
            job=job, matching_href=href, odoo_change_boundary=job.phase == "execute",
        )
