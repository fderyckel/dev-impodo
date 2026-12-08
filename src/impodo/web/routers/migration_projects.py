"""Expose the Project business root and optional Recipe publication."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from impodo.adapters.odoo.local_stack import LocalStackError
from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
)
from impodo.application.data_version.company_mapping_selection_contracts import (
    company_mapping_group_id,
)
from impodo.application.shared.identity import ResolvedRequestIdentity
from impodo.application.shared.secrets import SecretStoreError
from impodo.domain.data_version.models import DataVersionPurpose, DataVersionState
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationNotFoundError,
)
from impodo.domain.project.models import MigrationProjectStatus
from impodo.domain.run.models import MigrationRunPurpose, MigrationRunState
from impodo.domain.shared.access import Actor, AuthorizationError, Capability
from impodo.domain.workspace.workbench import SourceMode

from ...domain.recipe.models import RecipeError, RecipeIntegrityError
from ..company_destination_review import CompanyDestinationReviewKey
from ..composition.page_reads import run_local_operation, run_page_read
from ..context import WebContext
from ..forms import _form_values, _revision, _secure_form, _text
from ..presenters.common import _flash, _render
from ..presenters.company_destination import company_destination_project_action
from ..presenters.project_history import project_authoring_history
from ..presenters.project_outcome import project_outcome_snapshot
from ..presenters.project_overview import project_overview_action
from ..presenters.project_saved_data import (
    active_saved_data_action,
    project_saved_data_overview,
    saved_data_action,
)
from ..presenters.project_workspace_action import ProjectOverviewAction
from ..presenters.recipes import build_recipe_change_view, build_recipe_definition_view
from ..request_identity import request_identity
from ..security import require_session
from ..target_credentials import (
    TargetCredentialRemovalReason,
    delete_target_credentials,
)
from .company_archive_destination import company_archive_destination_href
from .recipe_revision import build_recipe_revision_router, can_revise_recipe


def build_migration_projects_router(context: WebContext) -> APIRouter:
    """Build Project-native list, creation, overview, and publication routes."""

    router = APIRouter()
    router.include_router(build_recipe_revision_router(context))

    @router.get("/projects", response_class=HTMLResponse)
    async def project_list(request: Request):
        require_session(request)
        identity = request_identity(request, context.identity_resolver)
        projects = await run_page_read(
            context.project_queries.list_visible_project_summaries,
            scope=identity.organization_scope,
            authorization=identity.authorization,
        )
        return _render(
            request,
            "project_list.html",
            projects=projects,
        )

    @router.get("/projects/new", response_class=HTMLResponse)
    async def new_project_form(request: Request):
        require_session(request)
        return _render(
            request,
            "project_new.html",
            values={"creation_request_id": str(uuid4())},
        )

    @router.post("/projects/new")
    async def new_project(request: Request):
        form = await request.form()
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "creation_request_id",
                "display_name",
                "migration_purpose",
                "source_mode",
                "source_system_identity",
            },
        )
        identity = request_identity(request, context.identity_resolver)
        values = _form_values(form)
        try:
            bundle = await run_local_operation(
                context.project_authoring.create,
                actor=identity.actor,
                display_name=values.get("display_name", ""),
                migration_purpose=values.get("migration_purpose", ""),
                source_mode=values.get("source_mode", SourceMode.FILE.value),
                source_system_identity=values.get("source_system_identity", ""),
                creation_request_id=values.get("creation_request_id", ""),
            )
        except MigrationFoundationError as error:
            return _render(
                request,
                "project_new.html",
                values=values,
                error=str(error),
                status_code=422,
            )
        return RedirectResponse(
            f"/projects/{bundle.project.project_id}",
            status_code=303,
        )

    @router.get("/projects/{project_id}", response_class=HTMLResponse)
    async def project_overview(request: Request, project_id: str):
        require_session(request)
        identity = request_identity(request, context.identity_resolver)
        return await run_page_read(
            _render_project_overview,
            request,
            context,
            project_id,
            identity=identity,
        )

    @router.get(
        "/projects/{project_id}/recipes/{recipe_id}",
        response_class=HTMLResponse,
    )
    async def recipe_detail(
        request: Request,
        project_id: str,
        recipe_id: str,
        version: int | None = None,
    ):
        require_session(request)
        identity = request_identity(request, context.identity_resolver)
        return await run_page_read(
            _render_recipe_detail,
            request,
            context,
            project_id,
            recipe_id,
            version,
            identity=identity,
        )

    @router.post("/projects/{project_id}/delete")
    async def delete_project(request: Request, project_id: str):
        form = await request.form()
        _secure_form(request, form, {"csrf_token", "revision"})
        identity = request_identity(request, context.identity_resolver)
        await run_page_read(
            context.project_queries.get_visible_project,
            project_id,
            scope=identity.organization_scope,
            authorization=identity.authorization,
            capability=Capability.PROJECT_DELETE,
        )
        expected_revision = _revision(form)
        workspaces = context.migration_workspaces.list_for_project(
            project_id,
            actor=identity.actor,
        )
        workspace_states = tuple(
            context.queries.get(item.workspace_id) for item in workspaces
        )
        credential_owners = {
            owner.workspace_id: owner
            for owner in (
                context.target_credential_workspace(
                    item.workspace_id,
                    workspace_state=item,
                    actor=identity.actor,
                )
                for item in workspace_states
            )
        }
        recipes = context.recipes.list(project_id, actor=identity.actor)
        data_versions = context.data_versions.list(
            project_id,
            actor=identity.actor,
        )
        try:
            for item in workspaces:
                workspace_id = item.workspace_id
                if (
                    context.preparation_jobs is not None
                    and context.preparation_jobs.active(workspace_id) is not None
                ):
                    raise MigrationConflictError(
                        "Preparation is still running. Wait for it to finish before "
                        "deleting this project."
                    )
                if (
                    context.odoo_capture_jobs is not None
                    and context.odoo_capture_jobs.active(workspace_id) is not None
                ):
                    raise MigrationConflictError(
                        "An Odoo capture is still running. Wait for it to finish "
                        "before deleting this project."
                    )
                if (
                    context.load_jobs is not None
                    and context.load_jobs.active(workspace_id) is not None
                ):
                    raise MigrationConflictError(
                        "An Odoo load is still running. Wait for it to finish before "
                        "deleting this project."
                    )
                context.local_stack.forget_workspace(workspace_id)
            deleted = await run_in_threadpool(
                context.migration_projects.delete,
                project_id,
                actor=identity.actor,
                expected_revision=expected_revision,
            )
        except AuthorizationError:
            return await run_page_read(
                _render_project_overview,
                request,
                context,
                project_id,
                identity=identity,
                error="You are not authorized to delete this project.",
                status_code=403,
            )
        except (LocalStackError, MigrationFoundationError) as error:
            return await run_page_read(
                _render_project_overview,
                request,
                context,
                project_id,
                identity=identity,
                error=str(error),
                status_code=422,
            )

        cleanup_error = None
        try:
            for owner in credential_owners.values():
                delete_target_credentials(
                    context.secret_store,
                    owner,
                    reason=TargetCredentialRemovalReason.PROJECT_DELETED,
                )
            for item in workspaces:
                context.secret_store.delete(
                    f"workspace:{item.workspace_id}:protected:comparison-v2"
                )
            for item in data_versions:
                context.secret_store.delete(
                    f"data-version:{item.data_version_id}:protected:origin-v2"
                )
            for item in recipes:
                context.secret_store.delete(
                    f"{item.recipe_id}:protected:recipe-v1"
                )
            context.secret_store.delete(
                f"{project_id}:protected:project-evidence-v1"
            )
        except SecretStoreError as error:
            cleanup_error = error

        for item in workspaces:
            context.remote_connections.clear(item.workspace_id)
            if context.preparation_jobs is not None:
                context.preparation_jobs.delete_workspace_history(item.workspace_id)
        if cleanup_error is None:
            _flash(request, f'Deleted project "{deleted.display_name}".')
        else:
            _flash(
                request,
                f'Deleted project "{deleted.display_name}", but Impodo could not '
                "remove every stored Odoo key. Review this computer's secure "
                "credential storage.",
            )
        return RedirectResponse("/projects", status_code=303)

    @router.post("/projects/{project_id}/recipes")
    async def publish_recipe(request: Request, project_id: str):
        form = await request.form()
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "operation_id",
                "data_version_id",
                "workspace_id",
                "recipe_id",
                "expected_recipe_revision",
                "display_name",
                "business_purpose",
            },
        )
        identity = request_identity(request, context.identity_resolver)
        await run_page_read(
            context.project_queries.get_visible_project,
            project_id,
            scope=identity.organization_scope,
            authorization=identity.authorization,
            capability=Capability.RECIPE_PUBLISH,
        )
        recipe_id = _text(form, "recipe_id") or None
        expected = _text(form, "expected_recipe_revision")
        try:
            published = await run_local_operation(
                context.recipe_publication.publish,
                project_id=project_id,
                data_version_id=_text(form, "data_version_id"),
                workspace_id=_text(form, "workspace_id"),
                recipe_id=recipe_id,
                expected_recipe_revision=(int(expected) if expected else None),
                display_name=_text(form, "display_name"),
                business_purpose=_text(form, "business_purpose"),
                operation_id=_text(form, "operation_id"),
                actor=identity.actor,
            )
        except (MigrationFoundationError, RecipeError, ValueError) as error:
            return await run_page_read(
                _render_project_overview,
                request,
                context,
                project_id,
                identity=identity,
                error=str(error),
                status_code=422,
                recipe_workspace_id=_text(form, "workspace_id"),
            )
        if recipe_id is not None and published.revision.version == int(expected):
            message = (
                f"{published.recipe.display_name} Recipe v"
                f"{published.revision.version} already contains these rules."
            )
        else:
            message = (
                f"Saved {published.recipe.display_name} as Recipe v"
                f"{published.revision.version}."
            )
        _flash(request, message)
        return RedirectResponse(
            f"/projects/{project_id}#recipe-{published.recipe.recipe_id}",
            status_code=303,
        )

    return router


def _render_recipe_detail(
    request: Request,
    context: WebContext,
    project_id: str,
    recipe_id: str,
    version: int | None,
    *,
    identity: ResolvedRequestIdentity,
):
    """Render one Recipe only after its parent Project is visible."""

    project = context.project_queries.get_visible_project(
        project_id,
        scope=identity.organization_scope,
        authorization=identity.authorization,
    )
    recipe = context.recipes.get(recipe_id, actor=identity.actor)
    if recipe.project_id != project.project_id:
        raise MigrationNotFoundError("Recipe not found")
    revisions = context.recipes.revisions(recipe_id, actor=identity.actor)
    selected_version = (
        version if version is not None else recipe.current_recipe_revision
    )
    revision = next(
        (item for item in revisions if item.version == selected_version),
        None,
    )
    if revision is None:
        raise MigrationNotFoundError("Recipe revision not found")
    envelope = context.recipes.read_revision(
        recipe_id,
        selected_version,
        actor=identity.actor,
    )
    change_summary = None
    provenance = envelope.get("provenance")
    base_version = provenance.get("revision_base_version") if isinstance(provenance, Mapping) else None
    if type(base_version) is int and 1 <= base_version < selected_version:
        try:
            base = context.recipes.read_revision(recipe_id, base_version, actor=identity.actor)
        except (MigrationNotFoundError, RecipeIntegrityError):
            base = {}
        before, after = base.get("recipe"), envelope.get("recipe")
        if isinstance(before, Mapping) and isinstance(after, Mapping):
            change_summary = build_recipe_change_view(before, after)
    else:
        base_version = None
    return _render(
        request,
        "project_recipe_detail.html",
        project=project,
        recipe=recipe,
        revision=revision,
        revisions=tuple(
            sorted(revisions, key=lambda item: item.version, reverse=True)
        ),
        recipe_view=build_recipe_definition_view(envelope),
        can_revise=recipe.archived_at is None and can_revise_recipe(identity.actor),
        change_summary=change_summary,
        base_version=base_version,
    )


def _accepted_company_overview_action(
    context: WebContext,
    project_id: str,
    source_workspace_id: str,
    *,
    actor: Actor,
    session_token: str,
) -> ProjectOverviewAction:
    """Read one selected group's value-free local control status, never its rows."""
    base = company_destination_project_action(project_id, source_workspace_id, actor=actor)
    group = context.company_transfer_group
    if group is None or base.href is None:
        return base
    jobs = context.company_group_review_jobs
    active = jobs.active(
        CompanyDestinationReviewKey(actor, session_token, project_id, source_workspace_id)
    ) if jobs is not None else None
    if active is not None:
        return company_destination_project_action(
            project_id, source_workspace_id, actor=actor, active=active
        )
    try:
        mapping = group.mapping_selection.current_receipt(source_workspace_id, actor=actor)
        if mapping is None:
            return base
        group_id = company_mapping_group_id(source_workspace_id)
        draft = group.drafts.load_revision(project_id, group_id, actor=actor)
        if (
            draft.request.owner != mapping.request.owner
            or draft.request.mapping_selection_receipt_hash != mapping.content_hash
        ):
            return base
    except (AuthorizationError, MigrationFoundationError):
        return base
    # The actual destination and source authorities are reauthenticated on
    # entry to matching. This landing page presents recorded control evidence
    # only and does not read protected row artifacts or contact either Odoo.
    review = execution = None
    try:
        review = group.approvals.current_review(
            project_id, group_id, actor=actor, expected_draft_revision=draft.revision
        )
        if review.compilation is not None:
            execution = group.execution.current_status(
                project_id, group_id, actor=actor, expected_draft_revision=draft.revision
            )
    except AuthorizationError:
        pass  # A user who cannot perform this action sees only prior permitted status.
    except MigrationFoundationError:
        return base
    return company_destination_project_action(
        project_id, source_workspace_id, actor=actor, has_saved_draft=True,
        review=review, execution=execution,
    )


def _render_project_overview(
    request: Request,
    context: WebContext,
    project_id: str,
    *,
    identity: ResolvedRequestIdentity,
    error: str | None = None,
    status_code: int = 200,
    recipe_workspace_id: str = "",
):
    """Load bounded registry projections; never open one database per row."""

    project = context.project_queries.get_visible_project(
        project_id,
        scope=identity.organization_scope,
        authorization=identity.authorization,
    )
    data_versions = context.data_versions.list(project_id, actor=identity.actor)
    runs = context.migration_runs.list(project_id, actor=identity.actor)
    workspaces = context.migration_workspaces.list_for_project(
        project_id,
        actor=identity.actor,
    )
    recipes = context.recipes.list(project_id, actor=identity.actor)
    cutover_selection = context.cutover_plans.repository.current_selection(project_id)
    production_bindings = context.production_runs.production_runs.list_for_project(
        project_id
    )
    test_bindings = {
        item.migration_run_id: item
        for item in context.test_runs.list(project_id, actor=identity.actor)
    }
    data_version_by_id = {
        item.data_version_id: item for item in data_versions
    }
    # Archive-origin AUTHORING versions have no ordinary authoring run. Ask
    # the value-free archive registry only when one such version exists; the
    # usual live/file overview does not pay an additional lookup.
    authoring_versions = {
        run.data_version_id for run in runs
        if run.purpose is MigrationRunPurpose.AUTHORING
        and run.migration_run_id != CompanyArchiveRestoreCoordinator.identity(run.data_version_id, "run")
    }
    archive_candidates = {
        version.data_version_id for version in data_versions
        if version.purpose is DataVersionPurpose.AUTHORING
        and version.state is DataVersionState.FROZEN
        and version.data_version_id not in authoring_versions
    }
    archive_sources = {}
    archive = context.saved_odoo_company_archive
    if archive_candidates and archive is not None and identity.actor.has(Capability.PROTECTED_EVIDENCE_READ):
        try:
            archive_sources = archive.project_restore_sources(project_id, actor=identity.actor)
        except AuthorizationError:
            pass
    archive_hrefs = {
        version_id: company_archive_destination_href(project_id, version_id)
        for version_id in archive_sources if version_id in archive_candidates
    } if (
        project.status not in {MigrationProjectStatus.CLOSED, MigrationProjectStatus.ARCHIVED}
        and identity.actor.has(Capability.PROJECT_EDIT)
        and context.company_transfer_group is not None
    ) else {}
    # These deterministic group-only coordinator identities never enter
    # ordinary Test/Recipe navigation, including for view-only actors.
    coordinator_runs = {
        CompanyArchiveRestoreCoordinator.identity(version_id, "run")
        for version_id in archive_candidates
    }
    if coordinator_runs:
        runs = tuple(run for run in runs if run.migration_run_id not in coordinator_runs)
        workspaces = tuple(item for item in workspaces if item.migration_run_id not in coordinator_runs)
    run_by_id = {item.migration_run_id: item for item in runs}
    workspace_by_id = {item.workspace_id: item for item in workspaces}
    saved_data_overview = project_saved_data_overview(
        context,
        project_id,
        workspace_ids=tuple(workspace_by_id),
    )
    if saved_data_overview and saved_data_overview.internal_workspace_ids:
        workspaces = tuple(
            item
            for item in workspaces
            if item.workspace_id not in saved_data_overview.internal_workspace_ids
        )
    accepted_group_sources = (
        context.company_transfer_group.destination_setup.project_sources(project_id, actor=identity.actor)
        if context.company_transfer_group is not None and any(
            item.state is DataVersionState.FROZEN and item.purpose is DataVersionPurpose.AUTHORING
            for item in data_versions
        ) else {}
    )
    # Group-owned child workspaces cannot be opened as ordinary authoring or
    # Recipe sources or Test-run actions. Keep only each group's exact accepted
    # source and its owner run in the ordinary project overview.
    if accepted_group_sources:
        source_run_ids = {
            workspace_by_id[workspace_id].migration_run_id
            for workspace_id in accepted_group_sources.values()
            if workspace_id in workspace_by_id
        }
        runs = tuple(
            run for run in runs
            if run.data_version_id not in accepted_group_sources
            or run.migration_run_id in source_run_ids
        )
        run_by_id = {item.migration_run_id: item for item in runs}
        workspaces = tuple(
            item for item in workspaces
            if item.data_version_id not in accepted_group_sources
            or item.workspace_id == accepted_group_sources[item.data_version_id]
        )
    correction_journeys = context.corrections.project_overview_journeys(
        project_id, workspaces=workspace_by_id,
    )
    history = project_authoring_history(workspaces, data_version_by_id, run_by_id, correction_journeys)
    if accepted_group_sources:
        history = replace(history, recipe_sources=tuple(
            item for item in history.recipe_sources if item.data_version_id not in accepted_group_sources
        ))
    authoring_workspace = next(iter(history.open_workspaces), None)
    selected_recipe_workspace = recipe_workspace_id or request.query_params.get(
        "recipe_workspace", ""
    )
    recipe_source = next(
        (
            item
            for item in history.recipe_sources
            if item.workspace_id == selected_recipe_workspace
        ),
        None,
    )
    if selected_recipe_workspace and recipe_source is None:
        error = "Choose an eligible rules source in this data project."
        status_code = 422
    authoring_data_version = (
        data_version_by_id[authoring_workspace.data_version_id]
        if authoring_workspace
        else None
    )
    completed_production_setups = (
        context.production_runs.completed_activations(project_id, actor=identity.actor)
        if production_bindings
        else frozenset()
    )

    protected_results = identity.actor.has(Capability.PROTECTED_EVIDENCE_READ)
    overview_action = active_saved_data_action(saved_data_overview, project)
    if overview_action is not None:
        source = None
        if authoring_workspace and authoring_data_version:
            try:
                source = context.data_versions.repository.draft_source_summary(
                    authoring_data_version, authoring_workspace.workspace_id
                )
            except MigrationNotFoundError:
                pass
        source_mode = source[0] if source else None
    else:
        accepted_company_action = (
            _accepted_company_overview_action(
                context, project_id, authoring_workspace.workspace_id, actor=identity.actor,
                session_token=str(request.session.get("csrf_token", "")),
            )
            if authoring_workspace is not None and accepted_group_sources.get(authoring_workspace.data_version_id) == authoring_workspace.workspace_id
            else None
        )
        workspace_action = project_overview_action(
            project=project,
            authoring_workspace=authoring_workspace,
            authoring_data_version=authoring_data_version,
            runs=runs,
            workspaces=workspaces,
            correction_journeys=correction_journeys,
            test_bindings=test_bindings,
            production_bindings=production_bindings,
            completed_production_setups=completed_production_setups,
            workspace_snapshot=lambda workspace_id: project_outcome_snapshot(
                context,
                workspace_by_id[workspace_id],
                context.navigation.get_for_workspace(workspace_id, actor=identity.actor),
                actor=identity.actor,
            ),
            draft_source=context.data_versions.repository.draft_source_summary,
            active_jobs=context,
            protected_results=protected_results,
            accepted_company_action=accepted_company_action,
        )
        if archive_hrefs and authoring_workspace is None and not any(
            run.purpose is not MigrationRunPurpose.AUTHORING
            and run.state not in {MigrationRunState.COMPLETED, MigrationRunState.CLOSED}
            for run in runs
        ):
            latest = max(
                (data_version_by_id[version_id] for version_id in archive_hrefs),
                key=lambda version: (version.updated_at, version.version_number),
            )
            workspace_action = ProjectOverviewAction(
                "current", "Preparation", "Prepare archived company destination",
                f"Data version {latest.version_number} · Accepted archive source",
                "Continue archive preparation", archive_hrefs[latest.data_version_id], SourceMode.ODOO,
            )
        source_mode = workspace_action.source_mode
        overview_action = saved_data_action(
            workspace_action, saved_data_overview, project, context=context, actor=identity.actor,
        )
    recipe_draft = None
    recipe_recovery = None
    if recipe_source is not None:
        recipe_draft = context.recipe_publication.draft(
            project_id=project_id,
            data_version_id=recipe_source.data_version_id,
            workspace_id=recipe_source.workspace_id,
            actor=identity.actor,
        )
        if recipe_draft.issues:
            recipe_recovery = _recipe_recovery_view(
                recipe_draft.issues[0],
                recipe_source.workspace_id,
            )
    return _render(
        request,
        "project_business_overview.html",
        project=project,
        data_versions=data_versions,
        archive_preparation_hrefs=archive_hrefs,
        runs=runs,
        recipes=recipes,
        cutover_selection=cutover_selection,
        test_bindings=test_bindings,
        production_bindings=production_bindings,
        completed_production_setups=completed_production_setups,
        open_authoring_workspaces=history.open_workspaces,
        saved_load_workspaces=history.saved_loads if protected_results else (),
        overview_action=overview_action,
        saved_data_overview=saved_data_overview,
        odoo_source_workspace_id=(
            authoring_workspace.workspace_id
            if authoring_workspace and source_mode is SourceMode.ODOO
            else None
        ),
        production_runs=run_by_id,
        authoring_workspace=authoring_workspace,
        recipe_draft=recipe_draft,
        recipe_sources=history.recipe_sources,
        recipe_source=recipe_source,
        recipe_recovery=recipe_recovery,
        publication_operation_id=str(uuid4()),
        error=error,
        status_code=status_code,
    )


def _recipe_recovery_view(issue, workspace_id: str) -> dict[str, str]:
    recovery = {
        "source-data": ("Review source data", f"/workspaces/{workspace_id}/sources"),
        "odoo-data": ("Review Odoo data", f"/workspaces/{workspace_id}/schema"),
        "match-data": ("Review field matches", f"/workspaces/{workspace_id}/mapping"),
        "prepare-data": ("Prepare data again", f"/workspaces/{workspace_id}/prepare"),
        "new-project": ("Create a new data project", "/projects/new"),
    }
    label, href = recovery[issue.recovery_step.value]
    return {
        "label": label,
        "href": href,
        "reference": issue.logical_id,
    }
