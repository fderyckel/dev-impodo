"""Company choices inside the existing Source data workflow.

Only a reviewed ordinary source can start a group capture. The same bounded
background queue handles capture and publication; no job form contains Odoo IDs.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from secrets import token_urlsafe
from threading import RLock
from time import monotonic
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from impodo.application.odoo_capture_job_service import (
    OdooCaptureJobNotFoundError,
    OdooCaptureJobStateError,
)
from impodo.application.shared.secrets import SecretStoreError
from impodo.application.workspace.access import WorkspaceAccessContext
from impodo.application.workspace.odoo_capture_jobs import (
    OdooCaptureJob,
    OdooCaptureJobStatus,
    OdooCapturePhase,
    OdooCaptureProgress,
)
from impodo.domain.data_version.models import DataVersionState
from impodo.domain.odoo.company import MAX_ODOO_COMPANY_CONTEXTS
from impodo.domain.odoo.company_transfer import OdooCompanyTransferScopeError
from impodo.domain.odoo.contracts import ConnectorError
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureError,
    require_not_cancelled,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import WorkspaceStateError
from impodo.web.composition.company_source_capture import (
    CompanySourceCaptureRuntime,
    CompanySourceDiscovery,
    CompanySourceStatus,
)
from impodo.web.composition.page_reads import run_local_operation, run_page_read
from impodo.web.context import WebContext
from impodo.web.forms import read_bounded_urlencoded_form
from impodo.web.presenters.company_destination import company_destination_href
from impodo.web.presenters.navigation import build_odoo_capture_workspace_navigation
from impodo.web.request_identity import request_identity
from impodo.web.security import require_csrf, require_session
from impodo.web.target_credentials import (
    TargetCredentialRole,
    audit_stored_target_credential,
    store_target_credential,
)

_GROUP_SOURCE = "/projects/{project_id}/company-transfer/{workspace_id}/source"
_ERRORS = (
    ConnectorError, MigrationFoundationError, OdooSourceCaptureError,
    OdooCompanyTransferScopeError, WorkspaceStateError, WorkspaceError,
    SecretStoreError, OdooCaptureJobStateError,
)


def company_source_href(project_id: str, workspace_id: str) -> str:
    return f"/projects/{project_id}/company-transfer/{workspace_id}/source"


@dataclass(frozen=True, slots=True, repr=False)
class _Owner:
    actor: Actor
    access: WorkspaceAccessContext
    name: str
    session: str


@dataclass(frozen=True, slots=True, repr=False)
class _Review:
    owner: _Owner
    selection_hash: str
    discovery: CompanySourceDiscovery = field(repr=False)
    expires_at: float


class _ReviewStore:
    """One short-lived opaque token per checked actor/browser/workspace."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._entries: dict[str, _Review] = {}

    def remember(self, owner: _Owner, selection_hash: str, discovery: CompanySourceDiscovery) -> str:
        token = token_urlsafe(32)
        now = monotonic()
        with self._lock:
            self._entries = {
                key: item for key, item in self._entries.items()
                if item.expires_at > now and item.owner != owner
            }
            if len(self._entries) >= 32:
                self._entries.pop(next(iter(self._entries)))
            self._entries[token] = _Review(owner, selection_hash, discovery, now + 900)
        return token

    def require(self, owner: _Owner, token: str) -> _Review:
        with self._lock:
            review = self._entries.get(token)
            if review is None or review.owner != owner or review.expires_at <= monotonic():
                raise MigrationConflictError("The company review changed or expired. Check the source companies again.")
            return review


def _selected_ids(review: _Review, values: list[object]) -> tuple[int, ...]:
    companies = review.discovery.access.companies
    if not 2 <= len(values) <= len(companies):
        raise MigrationConflictError("Select at least two source companies for a group capture.")
    ordinals = []
    for value in values:
        if not isinstance(value, str) or not value.isascii() or not value.isdigit() or len(value) > 4 or not 1 <= int(value) <= len(companies):
            raise MigrationConflictError("Choose source companies from the checked list.")
        ordinals.append(int(value))
    if len(set(ordinals)) != len(ordinals):
        raise MigrationConflictError("Select each source company only once.")
    return tuple(companies[index - 1].company.company_id for index in ordinals)


def _check_revision(status: CompanySourceStatus, submitted_revision: str) -> None:
    if str(status.package.revision) != submitted_revision:
        raise MigrationConflictError("The source company choice changed. Reload the page.")


def _capture_work(runtime, owner, data_versions, *, status, review=None, selected=(), renewal=False):
    """Capture and accept exact reviewed evidence in the existing background worker."""
    workspace_id = owner.access.workspace_id
    actor = owner.actor

    def work(cancel, progress):
        def phase(value):
            progress(OdooCaptureProgress(value, 0, 0, 0, 0, 0))

        require_not_cancelled(cancel)
        current = runtime.status(workspace_id, actor=actor)
        if current.package.content_hash != status.package.content_hash or current.package.revision != status.package.revision:
            raise MigrationConflictError("The company choice changed before capture began.")
        package = current.package
        if review is not None:
            package = runtime.save_reviewed_choice(
                review.discovery, selected, expected_selection_set_hash=review.selection_hash, actor=actor,
            )
            selection_hash = review.selection_hash
        else:
            scope = current.scope
            if scope is None or scope.authoring is None:
                raise MigrationConflictError("Choose and review the source companies first.")
            selection_hash = scope.authoring.selection_set_hash
            if renewal:
                discovery = runtime.discover(workspace_id, actor=actor)
                package = runtime.renew_reviewed_choice(discovery, expected_selection_set_hash=selection_hash, actor=actor)
        require_not_cancelled(cancel)
        if not package.datasets:
            phase(OdooCapturePhase.VERIFYING)
            plans = runtime.prepare_reviewed(
                workspace_id, expected_selection_set_hash=selection_hash,
                expected_package_revision=package.revision, actor=actor, cancellation=cancel,
            )
            phase(OdooCapturePhase.READING)
            package = runtime.publish_reviewed(
                workspace_id, plans, expected_selection_set_hash=selection_hash,
                actor=actor, cancellation=cancel,
            )
        require_not_cancelled(cancel)
        phase(OdooCapturePhase.FINALIZING)
        data_version = data_versions.get(package.data_version_id, actor=actor)
        receipt = package.company_acceptance
        if receipt is not None:
            # Interrupted registry acceptance reuses its persisted operation;
            # a new ID would be a competing freeze rather than recovery.
            data_revision = receipt.expected_data_version_revision
            package_revision = receipt.package_revision
            operation = receipt.operation_id
        else:
            data_revision = data_version.optimistic_revision
            package_revision = package.revision
            operation = str(uuid5(NAMESPACE_URL, f"impodo:company-source-acceptance:{package.data_version_id}:{data_revision}:{package_revision}:{package.content_hash}"))
        phase(OdooCapturePhase.PUBLISHING)
        runtime.accept(
            workspace_id, expected_data_version_revision=data_revision,
            expected_package_revision=package_revision, operation_id=operation,
            actor=actor, cancellation=cancel,
        )
        return operation
    return work


def group_capture_progress_url(job: OdooCaptureJob) -> str:
    return f"{company_source_href(job.access_context.project_id, job.workspace_id)}/capture/{job.job_id}"


def group_capture_payload(job: OdooCaptureJob) -> dict[str, object]:
    """No fabricated row counters for the coarse bounded group pipeline."""
    return {
        "job_id": job.job_id, "status": job.status.value, "phase": job.phase.value,
        "message": job.message, "progress_percent": job.progress_percent,
        "cancel_requested": job.cancel_requested, "failure_message": job.failure_message,
        "completed_rows": 0, "total_rows": 0, "page_count": 0,
        "relationship_check_page_count": 0, "response_bytes": 0, "normalized_bytes": 0,
        "redirect_url": company_destination_href(job.access_context.project_id, job.workspace_id)
        if job.status is OdooCaptureJobStatus.SUCCEEDED else "",
    }


def register_company_source_routes(
    router: APIRouter, context: WebContext, *, render_page: Callable[..., HTMLResponse],
    flash: Callable[[Request, str], None],
) -> None:
    reviews = _ReviewStore()

    async def authorized(request: Request, project_id: str, workspace_id: str, *, include_version: bool = True):
        require_session(request)
        identity = request_identity(request, context.identity_resolver)
        runtime = context.company_source_capture
        manager = context.odoo_capture_jobs
        if runtime is None or manager is None:
            raise HTTPException(status_code=404, detail="Company source unavailable")

        def read():
            project = context.project_queries.get_visible_project(
                project_id, scope=identity.organization_scope,
                authorization=identity.authorization, capability=Capability.PROJECT_EDIT,
            )
            access = context.workspace_access.require(identity.actor, Capability.SOURCE_CAPTURE, workspace_id=workspace_id)
            if access.project_id != project.project_id or access.recipe_application_id is not None or access.run_purpose != "AUTHORING":
                raise HTTPException(status_code=404, detail="Company source not found")
            data_version = context.data_versions.get(access.data_version_id, actor=identity.actor) if include_version else None
            return _Owner(identity.actor, access, project.display_name, str(request.session.get("csrf_token", ""))), data_version
        owner, data_version = await run_page_read(read)
        return runtime, manager, owner, data_version

    async def secure_form(request: Request, fields: set[str], repeated: str | None = None):
        require_session(request)
        form = await read_bounded_urlencoded_form(request, maximum_bytes=64 * 1024, maximum_fields=MAX_ODOO_COMPANY_CONTEXTS + 10)
        allowed = fields | {"csrf_token"}
        if repeated:
            allowed.add(repeated)
        if any(name not in allowed for name, _value in form.multi_items()):
            raise HTTPException(status_code=422, detail="Unexpected form fields")
        require_csrf(request, str(form.get("csrf_token", "")))
        if any(len(form.getlist(name)) != 1 or not isinstance(form.get(name), str) for name in fields | {"csrf_token"}):
            raise HTTPException(status_code=422, detail="Review the complete company choice form")
        return form

    async def status_for(runtime: CompanySourceCaptureRuntime, owner: _Owner):
        return await run_in_threadpool(runtime.status, owner.access.workspace_id, actor=owner.actor)

    def render(request, owner, status, *, review=None, token=None, error=None, status_code=200):
        return render_page(
            request, "workspace_company_source.html", project_name=owner.name,
            project_id=owner.access.project_id, workspace_id=owner.access.workspace_id,
            source_href=company_source_href(owner.access.project_id, owner.access.workspace_id),
            group_status=status, review=review, review_token=token,
            error=error, status_code=status_code,
        )

    @router.get(_GROUP_SOURCE, response_class=HTMLResponse)
    async def source(request: Request, project_id: str, workspace_id: str):
        runtime, manager, owner, data_version = await authorized(request, project_id, workspace_id)
        active = manager.active(workspace_id)
        if active and active.group_capture:
            return RedirectResponse(group_capture_progress_url(active), status_code=303)
        try:
            status = await status_for(runtime, owner)
        except _ERRORS as error:
            return render(request, owner, None, error=str(error), status_code=422)
        if data_version is not None and data_version.state is DataVersionState.FROZEN and status.package.company_acceptance is not None:
            return RedirectResponse(company_destination_href(project_id, workspace_id), status_code=303)
        if status.scope is None:
            return RedirectResponse(f"/workspaces/{workspace_id}/sources", status_code=303)
        return render(request, owner, status)

    @router.post(_GROUP_SOURCE + "/check", response_class=HTMLResponse)
    async def check_companies(request: Request, project_id: str, workspace_id: str):
        form = await secure_form(request, {"selection_hash"})
        runtime, manager, owner, data_version = await authorized(request, project_id, workspace_id)
        status = None
        try:
            status = await status_for(runtime, owner)
            if data_version is None or data_version.state is not DataVersionState.DRAFT or status.scope is not None or manager.active(workspace_id):
                raise MigrationConflictError("Continue the current source capture instead.")
            selection_hash = str(form.get("selection_hash", ""))
            discovery = await run_in_threadpool(runtime.discover_reviewed, workspace_id,
                expected_selection_set_hash=selection_hash, expected_package_revision=status.package.revision, actor=owner.actor)
            token = reviews.remember(owner, selection_hash, discovery)
            return render(request, owner, status, review=discovery, token=token)
        except _ERRORS as error:
            return render(request, owner, status, error=str(error), status_code=422)

    @router.post(_GROUP_SOURCE + "/capture")
    async def capture(request: Request, project_id: str, workspace_id: str):
        form = await secure_form(request, {"review_token"}, repeated="company")
        runtime, manager, owner, data_version = await authorized(request, project_id, workspace_id)
        status = None
        try:
            review = reviews.require(owner, str(form.get("review_token", "")))
            selected = _selected_ids(review, list(form.getlist("company")))
            status = await status_for(runtime, owner)
            if data_version is None or data_version.state is not DataVersionState.DRAFT or status.scope is not None or status.package.revision != review.discovery.package_revision:
                raise MigrationConflictError("The source company review changed. Check again.")
            job = manager.enqueue_group(workspace_id, owner.name,
                _capture_work(runtime, owner, context.data_versions, status=status, review=review, selected=selected), access_context=owner.access)
        except _ERRORS as error:
            return render(request, owner, status, error=str(error), status_code=422)
        return RedirectResponse(group_capture_progress_url(job), status_code=303)

    @router.post(_GROUP_SOURCE + "/resume")
    async def resume(request: Request, project_id: str, workspace_id: str):
        form = await secure_form(request, {"package_revision", "read_api_key", "remember_read_api_key"})
        runtime, manager, owner, data_version = await authorized(request, project_id, workspace_id)
        status = None
        try:
            status = await status_for(runtime, owner)
            _check_revision(status, str(form.get("package_revision", "")))
            if status.scope is None or data_version is None or data_version.state is not DataVersionState.DRAFT:
                raise MigrationConflictError("Open the current company source draft.")
            active = manager.active(workspace_id)
            if active:
                if not active.group_capture:
                    raise OdooCaptureJobStateError("Another capture is already running for this source.")
                return RedirectResponse(group_capture_progress_url(active), status_code=303)
            key = str(form.get("read_api_key", ""))
            renewal = not status.credential_matches and not status.package.datasets
            if key:
                if status.package.datasets:
                    raise MigrationConflictError("Published source evidence can be accepted without Odoo.")
                def save_key():
                    workspace = context.queries.get(workspace_id)
                    credential = store_target_credential(context.secret_store, workspace, TargetCredentialRole.READ, key,
                        persistent=str(form.get("remember_read_api_key", "")) == "1")
                    audit_stored_target_credential(context.workspace_states, workspace, TargetCredentialRole.READ, credential, actor=owner.actor)
                await run_local_operation(save_key)
                renewal = True
            job = manager.enqueue_group(workspace_id, owner.name,
                _capture_work(runtime, owner, context.data_versions, status=status, renewal=renewal), access_context=owner.access)
        except _ERRORS as error:
            return render(request, owner, status, error=str(error), status_code=422)
        return RedirectResponse(group_capture_progress_url(job), status_code=303)

    async def get_job(request, project_id, workspace_id, job_id):
        _, manager, owner, _ = await authorized(request, project_id, workspace_id, include_version=False)
        try:
            job = manager.get(workspace_id, job_id)
        except OdooCaptureJobNotFoundError as error:
            raise HTTPException(status_code=404, detail="Company capture job not found") from error
        if not job.group_capture or job.access_context != owner.access:
            raise HTTPException(status_code=404, detail="Company capture job not found")
        return manager, job

    @router.get(_GROUP_SOURCE + "/capture/{job_id}", response_class=HTMLResponse)
    async def progress(request: Request, project_id: str, workspace_id: str, job_id: str):
        _, job = await get_job(request, project_id, workspace_id, job_id)
        return render_page(request, "workspace_odoo_capture_progress.html",
            workspace_state=SimpleNamespace(workspace_id=job.workspace_id, name=job.migration_project_name, registered_at=True),
            workspace_navigation=build_odoo_capture_workspace_navigation(job),
            migration_context={"project_id": project_id, "workspace_id": workspace_id,
                               "data_version_id": job.access_context.data_version_id,
                               "migration_run_id": job.access_context.migration_run_id},
            job=job, failure_message=job.failure_message,
            group_source_href=company_source_href(project_id, workspace_id),
            group_capture_href=group_capture_progress_url(job),
            group_destination_href=company_destination_href(project_id, workspace_id),
        )

    @router.get(_GROUP_SOURCE + "/capture/{job_id}/status")
    async def poll(request: Request, project_id: str, workspace_id: str, job_id: str):
        _, job = await get_job(request, project_id, workspace_id, job_id)
        return JSONResponse(group_capture_payload(job))

    @router.post(_GROUP_SOURCE + "/capture/{job_id}/cancel")
    async def cancel(request: Request, project_id: str, workspace_id: str, job_id: str):
        await secure_form(request, set())
        manager, job = await get_job(request, project_id, workspace_id, job_id)
        manager.cancel(workspace_id, job_id)
        flash(request, "Impodo will stop at the next safe capture boundary.")
        return RedirectResponse(group_capture_progress_url(job), status_code=303)
