"""Prepare the destination of a receiver-owned multi-company archive.

Reuses the collective destination form, protected selection store and reviewed
destination services. This route grants no archived-source row-write authority.
"""

from __future__ import annotations

from dataclasses import asdict
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
)
from impodo.application.data_version.company_group_matching_rules import (
    company_matching_rules,
)
from impodo.application.data_version.source_packages import SourcePackageState
from impodo.domain.odoo_source_capture import require_not_cancelled
from impodo.domain.project.foundation import MigrationConflictError, require_uuid
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Capability

from ..company_destination_review import (
    CompanyDestinationReviewKey,
    CompanyDestinationReviewStore,
)
from ..composition.page_reads import run_page_read
from ..context import WebContext
from ..forms import form_revision, form_text
from ..presenters.common import flash_message, render_page
from ..presenters.company_destination import (
    company_destination_review_view,
    company_review_record,
    company_review_record_position,
)
from ..request_identity import request_identity
from ..security import require_session
from .transfer_destination import (
    GROUP_DESTINATION_CHECK_ERRORS,
    destination_credential_persistent,
    group_destination_ordinals,
    group_matching_form_choices,
    read_group_destination_form,
    read_group_matching_form,
    require_group_destination_form,
)

_PATH = "/projects/{project_id}/company-archive/{data_version_id}/destination"


def company_archive_destination_href(project_id: str, data_version_id: str) -> str:
    """Navigate to archive preparation without treating it as a source workspace."""
    return f"/projects/{project_id}/company-archive/{data_version_id}/destination"


def build_company_archive_destination_router(context: WebContext) -> APIRouter:
    """Expose explicit archive-origin setup and exact durable company mapping."""
    router = APIRouter()
    reviews = CompanyDestinationReviewStore()

    async def admit(request, project_id, data_version_id):
        require_session(request)
        identity = request_identity(request, context.identity_resolver)
        group, archive = context.company_transfer_group, context.saved_odoo_company_archive
        if group is None or archive is None:
            raise HTTPException(404, "Company archive preparation is unavailable")

        def read():
            project = context.project_queries.get_visible_project(
                project_id, scope=identity.organization_scope,
                authorization=identity.authorization, capability=Capability.PROJECT_EDIT,
            )
            context.authorization.require(identity.actor, Capability.PROTECTED_EVIDENCE_READ, project_id=project_id)
            data = context.data_versions.get(data_version_id, actor=identity.actor)
            if data.project_id != project.project_id:
                raise HTTPException(404, "Accepted company archive not found")
            package = context.data_version_source_projection.packages.repository.get_source_package(data_version_id)
            if (
                package is None or package.project_id != project.project_id
                or package.data_version_id != data.data_version_id
                or package.state is not SourcePackageState.FROZEN
                or package.company_archive_acceptance is None
            ):
                raise HTTPException(404, "Accepted company archive not found")
            return project, package.company_archive_acceptance.request_hash

        project, acceptance_hash = await run_page_read(read)
        key = CompanyDestinationReviewKey(
            identity.actor, str(request.session.get("csrf_token", "")), project.project_id,
            CompanyArchiveRestoreCoordinator.identity(data_version_id, "workspace"),
        )
        return identity, group, archive, project, key, acceptance_hash

    async def status(identity, group, project_id, data_version_id, acceptance_hash):
        return await run_in_threadpool(
            group.destination_setup.status_archive, project_id, data_version_id,
            actor=identity.actor, expected_acceptance_request_hash=acceptance_hash,
            scope=identity.organization_scope, authorization_receipt=identity.authorization,
        )

    async def render(request, identity, group, project, data_version_id, key, acceptance_hash,
                     *, error=None, status_code=200, connection_values=None):
        href = company_archive_destination_href(project.project_id, data_version_id)
        try:
            current = await status(identity, group, project.project_id, data_version_id, acceptance_hash)
        except MigrationConflictError as exc:
            if str(exc) != "Complete the archive restore coordinator first":
                raise HTTPException(409, "Review the exact accepted company archive before continuing") from exc
            return render_page(
                request, "project_archive_destination.html", project=project,
                acceptance_request_hash=acceptance_hash, archive_destination_href=href,
                error=error, status_code=status_code,
            )
        except GROUP_DESTINATION_CHECK_ERRORS as exc:
            raise HTTPException(409, "Review the current archive destination authority") from exc
        review = reviews.current(key, current)
        if current.ready_to_check_companies:
            try:
                receipt = await run_in_threadpool(
                    group.mapping_selection.current_archive_receipt, project.project_id, data_version_id,
                    actor=identity.actor, expected_acceptance_request_hash=acceptance_hash,
                )
                if receipt is None:
                    if review is not None and (review.receipt is not None or review.expected_revision is not None):
                        review = None
                elif review is None or (
                    review.receipt != receipt
                    and (review.receipt is not None or review.expected_revision != receipt.revision)
                ):
                    saved = await run_in_threadpool(group.mapping_selection.open_current, receipt, actor=identity.actor)
                    review = reviews.remember_saved(key, saved)
                if review is not None and not review.current_for(current):
                    raise MigrationConflictError("The company review changed")
            except GROUP_DESTINATION_CHECK_ERRORS:
                error, status_code, review = "Recheck the exact archive destination and company choices.", 409, None
        return render_page(
            request, "transfer/company_destination.html", project=project,
            archive_preparation=True, group_status=current,
            source_company_count=len(current.source_scope.choice.selected.companies),
            group_review=company_destination_review_view(review) if review is not None else None,
            group_destination_href=href, source_workspace_id=key.workspace_id,
            group_save_available=False,
            group_matching_available=(current.source_scope.authoring is not None and context.company_group_review_jobs is not None),
            connection_values=connection_values or {}, error=error, status_code=status_code,
        )

    @router.get(_PATH, response_class=HTMLResponse)
    async def archive_destination(request: Request, project_id: str, data_version_id: str):
        identity, group, _, project, key, acceptance_hash = await admit(request, project_id, data_version_id)
        return await render(request, identity, group, project, data_version_id, key, acceptance_hash)

    @router.post(_PATH + "/prepare")
    async def archive_prepare(request: Request, project_id: str, data_version_id: str):
        form = await read_group_destination_form(request)
        require_group_destination_form(request, form, {"acceptance_request_hash", "revision"})
        identity, group, archive, project, key, acceptance_hash = await admit(request, project_id, data_version_id)
        try:
            if form_text(form, "acceptance_request_hash") != acceptance_hash:
                raise MigrationConflictError("The archive changed")
            await run_in_threadpool(
                archive.prepare_restore_coordinator_current_or_resume, project_id, data_version_id,
                actor=identity.actor, expected_acceptance_request_hash=acceptance_hash,
                expected_project_revision=form_revision(form),
            )
        except GROUP_DESTINATION_CHECK_ERRORS:
            return await render(request, identity, group, project, data_version_id, key, acceptance_hash,
                                error="The archive preparation changed. Review and try again.", status_code=422)
        return RedirectResponse(company_archive_destination_href(project_id, data_version_id), 303)

    @router.post(_PATH + "/connection")
    async def archive_connection(request: Request, project_id: str, data_version_id: str):
        form = await read_group_destination_form(request)
        require_group_destination_form(request, form, {"acceptance_request_hash", "revision", "odoo_connection_mode", "odoo_base_url", "odoo_database", "read_api_key", "read_api_key_storage"})
        identity, group, _, project, key, acceptance_hash = await admit(request, project_id, data_version_id)
        values = {name: form_text(form, name) for name in ("odoo_connection_mode", "odoo_base_url", "odoo_database", "read_api_key_storage")}
        try:
            if form_text(form, "acceptance_request_hash") != acceptance_hash:
                raise MigrationConflictError("The archive changed")
            discovery = await run_in_threadpool(
                group.destination_setup.check_and_save_archive, project_id, data_version_id,
                expected_acceptance_request_hash=acceptance_hash, expected_revision=form_revision(form),
                connection_mode=values["odoo_connection_mode"], base_url=values["odoo_base_url"],
                database=values["odoo_database"], api_key=form_text(form, "read_api_key"),
                persistent=destination_credential_persistent(form), actor=identity.actor,
                scope=identity.organization_scope, authorization_receipt=identity.authorization,
            )
            reviews.remember(key, discovery)
        except GROUP_DESTINATION_CHECK_ERRORS:
            return await render(request, identity, group, project, data_version_id, key, acceptance_hash,
                                error="Check the separate destination database and key.", status_code=422,
                                connection_values=values)
        return RedirectResponse(company_archive_destination_href(project_id, data_version_id), 303)

    @router.post(_PATH + "/companies")
    async def archive_companies(request: Request, project_id: str, data_version_id: str):
        form = await read_group_destination_form(request)
        require_group_destination_form(request, form, {"acceptance_request_hash", "revision"})
        identity, group, _, project, key, acceptance_hash = await admit(request, project_id, data_version_id)
        try:
            current = await status(identity, group, project_id, data_version_id, acceptance_hash)
            if (
                not current.ready_to_check_companies or current.destination_binding is None
                or form_text(form, "acceptance_request_hash") != acceptance_hash
                or form_revision(form) != current.workspace.revision
            ):
                raise MigrationConflictError("The archive destination changed")
            receipt = await run_in_threadpool(
                group.mapping_selection.current_archive_receipt, project_id, data_version_id,
                actor=identity.actor, expected_acceptance_request_hash=acceptance_hash,
            )
            discovery = await run_in_threadpool(
                group.mapping.discover_archive, project_id, data_version_id, current.destination_binding,
                actor=identity.actor, expected_acceptance_request_hash=acceptance_hash,
            )
            reviews.remember(key, discovery, expected_revision=receipt.revision if receipt else None)
        except GROUP_DESTINATION_CHECK_ERRORS:
            return await render(request, identity, group, project, data_version_id, key, acceptance_hash,
                                error="Recheck the destination companies.", status_code=422)
        return RedirectResponse(company_archive_destination_href(project_id, data_version_id), 303)

    @router.post(_PATH + "/mapping")
    async def archive_mapping(request: Request, project_id: str, data_version_id: str):
        form = await read_group_destination_form(request, company_mapping=True)
        require_group_destination_form(request, form, {"acceptance_request_hash", "revision", "review_token", "mapping_operation_id", "expected_mapping_revision"}, repeated="destination_company")
        identity, group, _, project, key, acceptance_hash = await admit(request, project_id, data_version_id)
        try:
            review = reviews.require_submission(key, form_text(form, "review_token"))
            if (
                form_text(form, "acceptance_request_hash") != acceptance_hash
                or review.discovery.acceptance_request_hash != acceptance_hash
                or form_revision(form) != review.discovery.destination_workspace_revision
                or form_text(form, "mapping_operation_id") != review.operation_id
                or form_text(form, "expected_mapping_revision") != str(review.expected_revision or 0)
            ):
                raise MigrationConflictError("The archive company review changed")
            selected = group_destination_ordinals(form, review)
            saved = await run_in_threadpool(
                group.mapping_selection.confirm, review.discovery, review.pairs(selected),
                actor=identity.actor, expected_revision=review.expected_revision, operation_id=review.operation_id,
            )
            try:
                reviews.record(key, review, selected, saved)
            except MigrationConflictError:
                pass  # Exact committed mapping is reopened on GET.
        except GROUP_DESTINATION_CHECK_ERRORS:
            return await render(request, identity, group, project, data_version_id, key, acceptance_hash,
                                error="Choose one distinct destination company for each reviewed source company.", status_code=422)
        flash_message(request, "Archive company matches saved. No record load approved.")
        return RedirectResponse(company_archive_destination_href(project_id, data_version_id), 303)

    def matching_packet(group, key, data_version_id, acceptance_hash):
        saved = group.mapping_selection.current_archive(
            key.project_id, data_version_id, actor=key.actor,
            expected_acceptance_request_hash=acceptance_hash,
        )
        if saved is None:
            raise MigrationConflictError("Confirm every archive company match first")
        desc = group.source.describe_archive(
            key.project_id, data_version_id, actor=key.actor,
            expected_acceptance_request_hash=acceptance_hash,
        )
        if saved.receipt.request.acceptance != desc.acceptance:
            raise MigrationConflictError("The accepted archive changed")
        draft = group.drafts.current_archive(
            key.project_id, data_version_id, actor=key.actor,
            expected_acceptance_request_hash=acceptance_hash,
        )
        if draft is not None and draft.revision.request.mapping_selection_receipt_hash != saved.receipt.content_hash:
            raise MigrationConflictError("The archived group no longer matches its company selection")
        return saved, desc, company_matching_rules(desc), draft

    @router.get(_PATH + "/matching", response_class=HTMLResponse)
    async def archive_matching_page(
        request: Request, project_id: str, data_version_id: str,
        review_record: int | None = None, field_page: int = 1,
        review_draft_hash: str | None = None,
    ):
        _, group, _, project, key, acceptance_hash = await admit(request, project_id, data_version_id)
        jobs = context.company_group_review_jobs
        if jobs is None:
            raise HTTPException(404, "Archive matching unavailable")
        href = company_archive_destination_href(project_id, data_version_id)
        if active := jobs.active(key):
            return RedirectResponse(f"{href}/matching/progress/{active.operation_id}", 303)
        try:
            saved, desc, rules, draft = await run_in_threadpool(
                matching_packet, group, key, data_version_id, acceptance_hash
            )
            if review_record is not None:
                if draft is None or draft.revision.content_hash != review_draft_hash:
                    raise MigrationConflictError("The saved archive draft changed")
                if not 1 <= review_record <= draft.manifest.row_count or field_page < 1:
                    raise HTTPException(422, "Choose an available archived record")
                page, offset = company_review_record_position(draft.manifest, review_record)
                rows = await run_in_threadpool(
                    group.drafts.read_page, project_id, draft.revision.request.owner.group_id, page,
                    actor=key.actor, revision=draft.revision.revision,
                )
                details = company_review_record(
                    rows[offset], desc, saved.mapping, record_number=review_record,
                    record_count=draft.manifest.row_count, revision=draft.revision.revision,
                    draft_hash=draft.revision.content_hash, field_page=field_page,
                )
                return render_page(
                    request, "transfer/company_group_matching.html", project=project,
                    archive_preparation=True, matching_href=href + "/matching", review_details=details,
                )
            if review_draft_hash is not None or field_page != 1:
                raise HTTPException(422, "Choose an archived record before inspecting fields")
        except GROUP_DESTINATION_CHECK_ERRORS as exc:
            raise HTTPException(409, "Confirm the exact archive company mapping and accepted source first") from exc
        return render_page(
            request, "transfer/company_group_matching.html", project=project,
            archive_preparation=True, matching_href=href + "/matching", destination_href=href,
            rules=rules, draft=draft, review=None, review_unavailable=True,
            execution=None, preparation_blockers=(), review_details=None,
            odoo_change_boundary=False, mapping_receipt_hash=saved.receipt.content_hash,
            metadata_hash=desc.content_hash, operation_id=str(uuid4()), review_operation_id=str(uuid4()),
            expected_revision=draft.revision.revision if draft else 0,
        )

    @router.post(_PATH + "/matching")
    async def archive_matching_start(request: Request, project_id: str, data_version_id: str):
        form = await read_group_matching_form(request)
        _, group, _, _, key, acceptance_hash = await admit(request, project_id, data_version_id)
        jobs = context.company_group_review_jobs
        if jobs is None:
            raise HTTPException(404, "Archive matching unavailable")
        try:
            operation_id = require_uuid(form_text(form, "operation_id"), "operation_id")
            saved, desc, rules, draft = await run_in_threadpool(
                matching_packet, group, key, data_version_id, acceptance_hash
            )
            mapping_hash = saved.receipt.content_hash
            revision = form_text(form, "expected_revision")
            if form_text(form, "mapping_receipt_hash") != mapping_hash or form_text(form, "metadata_hash") != desc.content_hash:
                raise MigrationConflictError("The archive matching choices changed")
            choices = group_matching_form_choices(form, rules)
            request_hash = content_hash({
                "archive_acceptance": acceptance_hash, "mapping_selection": mapping_hash,
                "metadata": desc.content_hash, "revision": revision,
                "choices": [asdict(choice) for choice in choices],
            })
            if jobs.get(operation_id, key) is None and revision != str(draft.revision.revision if draft else 0):
                raise MigrationConflictError("The checked archive group changed")
            expected_revision = int(revision) or None
            owner = saved.receipt.request.owner
            required_columns = {dataset.dataset_id: tuple(column.stable_key for column in dataset.columns) for dataset in desc.datasets}
            acceptance = desc.acceptance

            def execute(cancelled):
                require_not_cancelled(cancelled)
                current = group.mapping_selection.current_archive(
                    project_id, data_version_id, actor=key.actor,
                    expected_acceptance_request_hash=acceptance_hash,
                )
                if current is None or current.receipt.content_hash != mapping_hash:
                    raise MigrationConflictError("The archive company mapping changed before matching")
                inputs = group.source.prepare_archive(
                    project_id, data_version_id, actor=key.actor,
                    expected_acceptance_request_hash=acceptance_hash,
                    matching_workspace_id=owner.destination_workspace_id,
                    required_columns=required_columns, cancellation=cancelled,
                )
                if inputs.projection.receipt.acceptance != acceptance:
                    raise MigrationConflictError("The accepted archive changed before matching")
                checked = group.matching.check(
                    actor=key.actor, inputs=inputs, mapping=current.mapping,
                    choices=choices, cancellation=cancelled,
                )
                require_not_cancelled(cancelled)
                group.drafts.save_checked(
                    inputs, current.mapping, checked, actor=key.actor, group_id=owner.group_id,
                    operation_id=operation_id, expected_revision=expected_revision,
                    mapping_selection_receipt_hash=mapping_hash,
                )

            jobs.submit(operation_id=operation_id, owner=key, request_hash=request_hash, execute=execute)
        except GROUP_DESTINATION_CHECK_ERRORS as exc:
            raise HTTPException(422, "The archive matching request changed or is incomplete") from exc
        href = company_archive_destination_href(project_id, data_version_id)
        return RedirectResponse(f"{href}/matching/progress/{operation_id}", 303)

    @router.get(_PATH + "/matching/progress/{operation_id}", response_class=HTMLResponse)
    async def archive_matching_progress(request: Request, project_id: str, data_version_id: str, operation_id: str):
        _, _, _, project, key, _ = await admit(request, project_id, data_version_id)
        href = company_archive_destination_href(project_id, data_version_id) + "/matching"
        jobs = context.company_group_review_jobs
        job = jobs.get(operation_id, key) if jobs is not None else None
        if job is None or job.status == "SUCCEEDED":
            return RedirectResponse(href, 303)
        return render_page(
            request, "transfer/company_group_matching_progress.html", project=project,
            job=job, matching_href=href, odoo_change_boundary=False,
        )

    return router
