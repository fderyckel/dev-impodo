"""Expose reusable Odoo capture settings, immutable versions, and restore actions.

Local page reads finish before source-company discovery or remote checks.
Every mutation checks the project owner and CSRF before accepting bounded
technical field choices. Captured versions remain usable without source access.
"""

from __future__ import annotations

import json
import math
import tempfile
from collections import OrderedDict
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile

from impodo.application.data_version.source_packages import SourcePackageState
from impodo.application.destination_matching_service import (
    destination_match_scope_candidates,
)
from impodo.application.odoo_saved_cleanup import (
    preview_retired_cleanup,
    record_retired_cleanup_plan,
)
from impodo.application.odoo_saved_company_archive import OdooSavedCompanyArchiveService
from impodo.application.odoo_saved_data_jobs import SavedOdooActionError
from impodo.application.odoo_saved_data_retention import (
    close_saved_internal_capture,
    internal_capture_workbench_revision,
    require_internal_capture_close_authority,
    require_saved_version_retirement_authority,
    retire_saved_version,
    saved_version_retention_impact,
)
from impodo.application.odoo_saved_data_service import SavedOdooDataService
from impodo.application.odoo_saved_restore_identity import (
    resolve_saved_restore_identity,
)
from impodo.domain.data_version.models import DataVersionState
from impodo.domain.odoo_relationship_scope import OdooRelationshipCaptureAction
from impodo.domain.odoo_restore import (
    RestoreFieldRule,
    RestoreLinkPolicy,
    RestoreValuePolicy,
    compile_odoo_restore,
)
from impodo.domain.odoo_saved_company_data import SavedOdooCompanySetWorkflowError
from impodo.domain.odoo_saved_data import (
    RetiredSavedOdooArchiveError,
    SavedOdooRestoreProfile,
    saved_identity_alias_rule_owner,
)
from impodo.domain.odoo_saved_data_retention import SavedOdooVersionRetiredError
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    MigrationNotFoundError,
    require_uuid,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import AuthorizationError, Capability
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_identity_aliases import (
    DestinationIdentityAliasRule,
    ProtectedIdentityAliasRulesReference,
    is_composite_identity_alias_field,
)
from impodo.web.composition.page_reads import run_local_operation, run_page_read
from impodo.web.composition.saved_odoo_data import (
    saved_capture_access,
    saved_source_companies,
)
from impodo.web.composition.saved_odoo_restore import (
    restore_saved_odoo_data,
    saved_identity_alias_rules,
)
from impodo.web.context import WebContext
from impodo.web.forms import _revision, _secure_form, _text
from impodo.web.presenters.common import _flash, _render
from impodo.web.presenters.identity_alias_forms import (
    identity_alias_form_drafts,
    identity_alias_form_fields,
    identity_alias_form_rows,
    parse_identity_alias_drafts,
)
from impodo.web.request_identity import request_identity
from impodo.web.routers.company_archive_destination import (
    company_archive_destination_href,
)
from impodo.web.security import require_csrf, require_session

_UPLOAD_LIMIT = 100 * 1024 * 1024
_BASE_RESTORE_FIELDS = {
    "csrf_token",
    "operation_id",
    "version_number",
    "profile_id",
    "profile_hash",
    "replace_identity_aliases",
    "odoo_connection_mode",
    "odoo_base_url",
    "odoo_database",
    "destination_company_name",
    "api_key",
    "policy_default",
    "confirm_restore",
    "action",
}
_SAFE_ERRORS = (WorkspaceError, MigrationFoundationError, ValueError)


def _service(context: WebContext) -> SavedOdooDataService:
    service = context.saved_odoo_data
    if service is None:
        raise HTTPException(503, "Saved Odoo data is unavailable in this deployment")
    return service


def _company_archive(context: WebContext) -> OdooSavedCompanyArchiveService:
    archive = context.saved_odoo_company_archive
    if archive is None:
        raise HTTPException(503, "Multi-company saved data is unavailable")
    return archive


def _company_source(context: WebContext, project_id: str, workspace_id: str, actor):
    """Read only the source package discriminator and exact accepted revision."""
    owner = context.migration_workspaces.get(workspace_id, actor=actor)
    if owner.project_id != project_id:
        raise HTTPException(404, "Odoo source workspace not found")
    package = context.data_version_source_projection.packages.repository.get_source_package(
        owner.data_version_id
    )
    if package is None or package.odoo_company_scope is None:
        return None
    if package.project_id != project_id or package.company_archive_acceptance is not None:
        raise HTTPException(409, "Open an authored multi-company source capture")
    context.workspace_access.require(
        actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=workspace_id
    )
    acceptance = package.company_acceptance
    if package.state is SourcePackageState.FROZEN and acceptance is not None:
        package.require_company_acceptance(acceptance)
        if acceptance.source_workspace_id != workspace_id:
            raise HTTPException(409, "Open the exact accepted source workspace")
        return {
            "workspace_id": workspace_id,
            "acceptance_request_hash": acceptance.request_hash,
            "data_version_revision": acceptance.expected_data_version_revision + 1,
        }
    return {"workspace_id": workspace_id}


def _company_page_data(
    request: Request, context: WebContext, project_id: str, *,
    source_workspace_id: str | None = None, group_id: str | None = None,
    version_number: int | None = None,
):
    """Project only local metadata; never discover Odoo or scan captured rows."""
    if not (source_workspace_id or group_id):
        return None
    project = _visible_project(request, context, project_id)
    actor = request_identity(request, context.identity_resolver).actor
    source = _company_source(context, project_id, source_workspace_id, actor) if source_workspace_id else None
    if source is None and group_id is None:
        return None
    archive = _company_archive(context)
    saved = archive.saved_data
    definition = latest = version = None
    if group_id:
        definition, latest = saved.repository.get_latest_company_version(project_id, group_id)
        version = latest
        if version_number is not None and version_number != latest.version_number:
            _, version = saved.repository.get_company_version(project_id, group_id, version_number)
        owner = context.workspace_access.require(
            actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=version.workspace_id,
        )
        if (owner.project_id, owner.data_version_id) != (project_id, version.data_version_id):
            raise HTTPException(404, "Saved company version not found")
    return {
        "project": project, "definitions": _service(context).repository.list_definitions(project_id),
        "company_page": True, "company_source": source, "company_definition": definition,
        "company_latest": latest, "company_version": version, "operation_id": str(uuid4()),
        "read_recovery_available": context.saved_odoo_read_use_recovery is not None,
    }


def _capture_workspace_has_active_job(context: WebContext, workspace_id: str) -> bool:
    """Inspect live job managers; durable registry intents are checked separately."""
    return (
        (context.odoo_capture_jobs is not None
         and context.odoo_capture_jobs.active(workspace_id) is not None)
        or (context.preparation_jobs is not None
            and context.preparation_jobs.active(workspace_id) is not None)
        or (context.preflight_jobs is not None
            and context.preflight_jobs.active(workspace_id, session_only=True) is not None)
        or (context.load_jobs is not None and context.load_jobs.active(workspace_id) is not None)
        or context.correction_jobs.active(workspace_id) is not None
    )


def _location(project_id: str, saved_data_id: str | None = None, **query: str) -> str:
    parameters = {"selected": saved_data_id, **query} if saved_data_id else query
    suffix = urlencode({name: value for name, value in parameters.items() if value})
    return f"/projects/{project_id}/saved-odoo-data" + (f"?{suffix}" if suffix else "")


def _positive(value: str, label: str) -> int:
    try:
        result = int(value)
    except ValueError as error:
        raise HTTPException(422, f"Choose a valid {label}") from error
    if result < 1:
        raise HTTPException(422, f"Choose a valid {label}")
    return result


def _visible_project(request: Request, context: WebContext, project_id: str):
    identity = request_identity(request, context.identity_resolver)
    return context.project_queries.get_visible_project(
        project_id,
        scope=identity.organization_scope,
        authorization=identity.authorization,
    )


def _owned_source(context: WebContext, project_id: str, workspace_id: str, actor):
    owner = context.migration_workspaces.get(workspace_id, actor=actor)
    if owner.project_id != project_id:
        raise HTTPException(404, "Odoo source workspace not found")
    return context.queries.get(workspace_id)


def _singleton_form(request: Request, form: FormData, allowed: set[str], repeated=()):
    _secure_form(request, form, allowed)
    for name in allowed - set(repeated):
        if len(form.getlist(name)) > 1:
            raise HTTPException(422, "Repeated form fields are not accepted")


def _source_rows(context: WebContext, workspace_id: str, settings: dict):
    schema = context.queries.get_odoo_schema_catalog(workspace_id)
    selection = context.queries.get_source_selection(workspace_id)
    if schema is None:
        return (), (), {}, ()
    captured: dict[str, set[str]] = {}
    if selection is not None:
        for dataset in selection.datasets:
            if isinstance(dataset.source, OdooSourceBinding):
                captured[dataset.source.model] = {
                    column.source_name for column in dataset.columns
                }
    else:
        for plan in context.queries.get_current_odoo_capture_selections(workspace_id):
            captured[plan.model] = set(plan.field_names)
    scope = context.queries.get_current_odoo_relationship_scope(workspace_id)
    scope_candidates = (
        destination_match_scope_candidates(selection, schema, scope)
        if selection is not None
        else {}
    )
    scopes_by_model = (
        {
            dataset.source.model: scope_candidates.get(dataset.dataset_id, ())
            for dataset in selection.datasets
            if isinstance(dataset.source, OdooSourceBinding)
        }
        if selection is not None
        else {}
    )
    if scope is not None:
        for decision in scope.decisions:
            if (
                decision.source_model in captured
                and decision.relation_model in captured
                and decision.action
                in {
                    OdooRelationshipCaptureAction.CAPTURE_LINKED,
                    OdooRelationshipCaptureAction.PRESERVE_LINKED,
                    OdooRelationshipCaptureAction.MATCH_EXISTING,
                }
            ):
                captured[decision.source_model].add(decision.field_name)
    rows, key_rows, types, coverage = [], [], {}, []
    for model in schema.models:
        names = captured.get(model.name, set())
        capability = compile_odoo_restore(
            model,
            model,
            source_version=schema.odoo_version,
            destination_version=schema.odoo_version,
            creates_expected=False,
        )
        writable = {item.source.name for item in capability.fields}
        available_scopes = dict(scopes_by_model.get(model.name, ()))
        identity = resolve_saved_restore_identity(
            model, odoo_version=schema.odoo_version,
            supplied_keys=settings.get("keys", {}).get(model.name, ()),
            supplied_scopes=settings.get("scopes", {}).get(model.name, ()),
            scope_candidates=available_scopes,
        )
        keys, matching_scopes = identity.keys, identity.scopes
        names.update(
            name for name, _label in scopes_by_model.get(model.name, ())
            if name in matching_scopes
        )
        rules = {
            item["source_field"]: item
            for item in settings.get("rules", {}).get(model.name, [])
        }
        candidates = []
        for field in model.fields:
            if field.name not in names or (
                field.name not in writable and field.type != "one2many"
            ):
                if field.company_dependent is True:
                    reason = "Company-dependent values are outside the current automatic restore capability."
                elif field.type == "binary":
                    reason = (
                        "Binary content and attachments are outside this saved scope."
                    )
                elif field.readonly:
                    reason = "Odoo supplies this read-only field."
                elif field.computed is True and field.has_inverse is not True:
                    reason = "Odoo generates this field from other values."
                elif field.related is True:
                    reason = "This field is derived from related data."
                elif field.translated is True and field.name not in writable:
                    reason = "Translated values are outside the current automatic restore capability."
                elif field.name not in names:
                    reason = "This field was not selected in the capture configuration."
                else:
                    reason = "Captured for reference; the current field capability does not allow automatic restoration."
                coverage.append(
                    {
                        "model": model.name,
                        "name": field.name,
                        "label": field.label,
                        "reason": reason,
                    }
                )
            if field.name not in names:
                continue
            types[(model.name, field.name)] = field.type
            rule = rules.get(field.name, {})
            rows.append(
                {
                    "model": model.name,
                    "name": field.name,
                    "label": field.label,
                    "type": field.type,
                    "is_identity": field.name in (*keys, *matching_scopes),
                    "policy": rule.get("policy", "use_saved"),
                    "target_name": rule.get("target_field") or field.name,
                    "excluded": rule.get("excluded", False),
                    "link_policy": rule.get("link_policy", "replace"),
                }
            )
            if field.type in {"char", "text", "integer", "selection"}:
                candidates.append({"name": field.name, "label": field.label})
        alias_keys = keys if len(keys) > 1 else ()
        by_name = {field.name: field for field in model.fields}
        composite_alias_eligible = bool(
            alias_keys
            and all(is_composite_identity_alias_field(by_name.get(key)) for key in alias_keys)
        )
        candidate_order = {key: rank for rank, key in enumerate(keys)}
        candidates.sort(key=lambda item: candidate_order.get(item["name"], len(keys)))
        key_rows.append(
            {
                "model": model.name,
                "label": model.label,
                "selected": keys,
                "fields": tuple(candidates),
                "scope_fields": tuple(
                    {"name": name, "label": label}
                    for name, label in scopes_by_model.get(model.name, ())
                ),
                "selected_scope": matching_scopes[0] if matching_scopes else "",
                "selected_extra_scope": matching_scopes[1] if len(matching_scopes) > 1 else "",
                "hierarchy_external_scope_fields": tuple(
                    {"name": name, "label": label}
                    for name, label in available_scopes.items()
                    if by_name[name].relation != model.name
                ) if any(by_name[name].relation == model.name for name in available_scopes) else (),
                "required_keys": identity.required_keys,
                "required_scopes": identity.required_scopes,
                "identity_title": identity.title,
                "identity_problem": identity.problem,
                "_identity_model": model,
                "_identity_version": schema.odoo_version,
                "identity_alias_prefix": f"identity_alias__{model.name}",
                "identity_alias_eligible": bool(scope is not None and model.name in scope.reference_models)
                and not matching_scopes and (len(keys) == 1 or composite_alias_eligible),
                "identity_alias_key_fields": alias_keys,
                "identity_alias_key_order": canonical_json(alias_keys),
                "identity_alias_component_labels": tuple(by_name[key].label if key in by_name else key for key in alias_keys),
                "identity_alias_rows": identity_alias_form_rows(key_fields=alias_keys),
                "identity_alias_present": False,
            }
        )
    return tuple(rows), tuple(key_rows), types, tuple(coverage)


def _page_data(
    request: Request,
    context: WebContext,
    project_id: str,
    *,
    selected=None,
    source_workspace_id=None,
    profile_id=None,
    version_number=None,
    job_id=None,
    expected_profile_hash=None,
    alias_command=False,
    alias_edit=False,
):
    project = _visible_project(request, context, project_id)
    actor = request_identity(request, context.identity_resolver).actor
    service = _service(context)
    definitions = service.repository.list_definitions(project.project_id)
    try:
        definition = (
            service.get(project.project_id, selected, actor=actor) if selected else None
        )
    except SavedOdooCompanySetWorkflowError as error:
        raise HTTPException(409, str(error)) from error
    versions = (
        service.repository.list_versions(project.project_id, definition.saved_data_id)
        if definition
        else ()
    )
    profiles = (
        service.repository.list_restore_profiles(
            project.project_id, definition.saved_data_id
        )
        if definition
        else ()
    )
    profile = (
        service.repository.get_restore_profile(
            project.project_id, definition.saved_data_id, profile_id
        )
        if definition and profile_id
        else None
    )
    settings = json.loads(profile.settings_json) if profile else {}
    if profile is not None and expected_profile_hash is not None and (
        settings.get("identity_alias_rules") is not None or alias_edit or expected_profile_hash
    ) and expected_profile_hash != profile.content_hash:
        raise HTTPException(409, "The saved destination changed in another request. Reload and review its reference mappings before continuing.")
    alias_rules = ()
    alias_problem = None
    alias_rebind_required = False
    if profile is not None and definition is not None and settings.get("identity_alias_rules") is not None:
        access = context.workspace_access.resolve(
            definition.source_workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_READ,
        )
        if access.project_id != project.project_id:
            raise HTTPException(404, "Saved reference mappings not found")
        if alias_command:
            context.workspace_access.resolve(
                definition.source_workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_MANAGE,
            )
        try:
            reference = ProtectedIdentityAliasRulesReference.from_dict(settings["identity_alias_rules"])
            if reference.owner_key != saved_identity_alias_rule_owner(profile, definition):
                raise WorkspaceError("The source or matching choices changed. Review and replace the saved reference mappings.")
            alias_rules = saved_identity_alias_rules(context, profile, definition, actor=actor, manage=alias_command)
        except _SAFE_ERRORS as problem:
            alias_problem = str(problem)
            alias_rebind_required = True
    source_id = source_workspace_id or (
        definition.source_workspace_id if definition else None
    )
    source = (
        _owned_source(context, project.project_id, source_id, actor)
        if source_id
        else None
    )
    version = None
    chosen_version = (
        version_number
        if version_number is not None
        else definition.latest_version
        if definition
        else None
    )
    if definition and chosen_version is not None:
        version = service.repository.get_version(
            project.project_id,
            definition.saved_data_id,
            _positive(str(chosen_version), "saved data version"),
        )
    evidence_workspace = (
        version.workspace_id if version else source.workspace_id if source else None
    )
    field_rows, key_rows, types, coverage = (
        _source_rows(context, evidence_workspace, settings)
        if evidence_workspace
        else ((), (), {}, ())
    )
    aliases_by_model = {rule.model: rule for rule in alias_rules}
    visible_alias_models = {row["model"]: row for row in key_rows}
    if set(aliases_by_model) - set(visible_alias_models) or any(
        rule.key_fields != tuple(visible_alias_models[model]["selected"])
        or not visible_alias_models[model]["identity_alias_eligible"]
        for model, rule in aliases_by_model.items() if model in visible_alias_models
    ):
        alias_problem = "Some saved reference mappings no longer match this version's record types or identifiers. Review the entered values and confirm their replacement."
        alias_rebind_required = True
    for row in key_rows:
        rule = aliases_by_model.get(row["model"])
        if rule is not None:
            alias_keys = rule.key_fields if len(rule.key_fields) > 1 else ()
            labels = {field["name"]: field["label"] for field in row["fields"]}
            row["identity_alias_key_fields"] = alias_keys
            row["identity_alias_key_order"] = canonical_json(alias_keys)
            row["identity_alias_component_labels"] = tuple(labels.get(key, key) for key in alias_keys)
            row["identity_alias_rows"] = identity_alias_form_rows(rule.aliases, key_fields=alias_keys)
            row["identity_alias_present"] = True
    job = (
        context.saved_odoo_jobs.get(
            project.project_id, definition.saved_data_id, job_id
        )
        if job_id and definition and context.saved_odoo_jobs
        else None
    )
    values = (
        {
            "profile_id": profile.profile_id,
            "odoo_connection_mode": profile.connection_mode,
            "odoo_base_url": profile.base_url,
            "odoo_database": profile.database,
            "destination_company_name": profile.company_name,
            "profile_hash": profile.content_hash,
        }
        if profile
        else {}
    )
    if version:
        values["version_number"] = str(version.version_number)
    return {
        "project": project,
        "definitions": definitions,
        "definition": definition,
        "versions": versions,
        "profiles": profiles,
        "source_workspace": source,
        "source_companies": (),
        "field_rows": field_rows,
        "key_rows": key_rows,
        "job": job,
        "error": None,
        "operation_id": getattr(job, "operation_id", "")
        if job
        and job.status == "FAILED"
        and job.kind == "UPDATE"
        and getattr(job, "operation_id", "")
        else str(uuid4()),
        "restore_values": values,
        "schema_issues": (),
        "identity_alias_problem": alias_problem,
        "identity_alias_count": sum(len(rule.aliases) for rule in alias_rules),
        "identity_alias_rebind_required": alias_rebind_required,
        "default_rows": (),
        "coverage_rows": coverage[:500],
        "coverage_total": len(coverage),
        "configuration_values": {
            "all_fields": json.loads(definition.config_json).get("all_fields", False)
        }
        if definition
        else {},
        "_field_types": types,
        "_profile_hash": profile.content_hash if profile else "",
        "_identity_alias_rules": alias_rules,
        "_actor": actor,
    }


def _render_page(request: Request, values: dict, *, status_code=200):
    public = {key: value for key, value in values.items() if not key.startswith("_")}
    return _render(
        request, "project_saved_odoo_data.html", status_code=status_code, **public
    )


def _safe_values(form: FormData) -> dict[str, str]:
    return {
        key: value
        for key, value in form.items()
        if isinstance(value, str)
        and key not in {"csrf_token", "api_key", "package_password", "confirm_restore"}
    }


def _restore_form_values(form: FormData, field_rows) -> dict[str, object]:
    values: dict[str, object] = dict(_safe_values(form))
    for row in field_rows:
        name = f"exclude__{row['model']}__{row['name']}"
        values[name] = _text(form, name) == "yes"
    return values


def _temporary():
    root = Path(tempfile.gettempdir()) / "impodo-trials"
    root.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix="saved-odoo-", dir=root)


def _default_value(value: str, field_type: str, label: str):
    if field_type == "boolean":
        if value not in {"true", "false"}:
            raise WorkspaceError(f"Choose Yes or No for {label}")
        return value == "true"
    if field_type in {"integer", "float", "monetary"}:
        try:
            number = int(value) if field_type == "integer" else float(value)
        except ValueError as error:
            raise WorkspaceError(f"Enter a valid number for {label}") from error
        if isinstance(number, float) and not math.isfinite(number):
            raise WorkspaceError(f"Enter a finite number for {label}")
        return number
    if field_type in {"many2one", "many2many", "one2many"}:
        raise WorkspaceError(
            f"Choose the required related record for {label} in destination setup, then check again"
        )
    return value


def _restore_fields(values: dict) -> tuple[set[str], set[str]]:
    allowed, repeated = set(_BASE_RESTORE_FIELDS), set()
    for row in values["field_rows"]:
        suffix = f"{row['model']}__{row['name']}"
        allowed.update(
            {
                f"policy__{suffix}",
                f"links__{suffix}",
                f"target__{suffix}",
                f"exclude__{suffix}",
            }
        )
    for row in values["key_rows"]:
        name = f"keys__{row['model']}"
        allowed.add(name)
        allowed.add(f"scope__{row['model']}")
        allowed.add(f"scope_extra__{row['model']}")
        repeated.add(name)
        allowed.update(identity_alias_form_fields(
            row["identity_alias_prefix"], len(row["identity_alias_rows"]),
            key_fields=row.get("identity_alias_key_fields", ()),
        ))
    for row in values["default_rows"]:
        suffix = f"{row['model']}__{row['name']}"
        allowed.update({f"default_provider__{suffix}", f"default_value__{suffix}"})
    return allowed, repeated


def _profile_from_form(
    context: WebContext,
    project_id: str,
    saved_data_id: str,
    form: FormData,
    values: dict,
) -> SavedOdooRestoreProfile:
    repository = _service(context).repository
    profile_id = _text(form, "profile_id")
    previous = (
        repository.get_restore_profile(project_id, saved_data_id, profile_id)
        if profile_id
        else None
    )
    settings = json.loads(previous.settings_json) if previous else {}
    alias_edit = any(
        name.startswith("identity_alias__") and not name.endswith("_key_fields")
        and isinstance(value, str) and value.strip()
        for name, value in form.multi_items()
    )
    protected_rules = settings.get("identity_alias_rules")
    alias_access = None
    if protected_rules is not None or alias_edit:
        if previous is not None and _text(form, "profile_hash") != previous.content_hash:
            raise WorkspaceError("The saved destination changed. Reload and review its reference mappings before continuing.")
        definition = values["definition"]
        actor = values["_actor"]
        alias_access = context.workspace_access.resolve(
            definition.source_workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_READ,
        )
        if alias_access.project_id != project_id:
            raise WorkspaceError("The saved reference mappings belong to another project")
        context.workspace_access.resolve(
            definition.source_workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_MANAGE,
        )
        if values.get("identity_alias_rebind_required") and _text(form, "replace_identity_aliases") != "yes":
            raise WorkspaceError("Confirm that the entered values replace the unavailable saved reference mappings")
    policy = RestoreValuePolicy(_text(form, "policy_default") or "use_saved")
    keys = dict(settings.get("keys", {}))
    scopes = dict(settings.get("scopes", {}))
    for row in values["key_rows"]:
        name = f"keys__{row['model']}"
        submitted = tuple(str(value) for value in form.getlist(name))
        if submitted:
            candidates = {field["name"] for field in row["fields"]}
            if (
                len(submitted) > 3
                or len(set(submitted)) != len(submitted)
                or not set(submitted) <= candidates
            ):
                raise WorkspaceError(
                    "Choose up to three distinct captured matching fields for each model"
                )
            keys[row["model"]] = submitted
        elif row["selected"]:
            keys[row["model"]] = row["selected"]
        scope_name = f"scope__{row['model']}"
        extra_name = f"scope_extra__{row['model']}"
        if scope_name in form or extra_name in form:
            selected_scope = _text(form, scope_name)
            extra_scope = _text(form, extra_name)
            if extra_scope and not selected_scope:
                raise WorkspaceError("Select a hierarchy parent before an additional scope")
            scopes[row["model"]] = tuple(value for value in (selected_scope, extra_scope) if value)
        elif row.get("required_scopes"):
            scopes[row["model"]] = row["required_scopes"]
        identity = resolve_saved_restore_identity(
            row["_identity_model"],
            odoo_version=row["_identity_version"],
            supplied_keys=keys.get(row["model"], ()),
            supplied_scopes=scopes.get(row["model"], ()),
            scope_candidates={field["name"]: field["label"] for field in row["scope_fields"]},
        )
        if identity.problem:
            raise WorkspaceError(f"{row['label']}: {identity.problem}")
        keys[row["model"]], scopes[row["model"]] = identity.keys, identity.scopes
    rules: dict[str, list[dict[str, object]]] = {}
    for row in values["field_rows"]:
        model, field = row["model"], row["name"]
        suffix = f"{model}__{field}"
        target = (
            _text(form, f"target__{suffix}").strip() or row.get("target_name") or field
        )
        is_identity = field in (*keys.get(model, ()), *scopes.get(model, ()))
        rule = RestoreFieldRule(
            field,
            target_field=target if target != field else None,
            policy=RestoreValuePolicy.USE_SAVED
            if is_identity
            else RestoreValuePolicy(_text(form, f"policy__{suffix}") or policy.value),
            link_policy=RestoreLinkPolicy.REPLACE
            if is_identity
            else RestoreLinkPolicy(
                _text(form, f"links__{suffix}") or row.get("link_policy", "replace")
            ),
            excluded=_text(form, f"exclude__{suffix}") == "yes",
        )
        if is_identity and (rule.excluded or rule.target_field is not None):
            raise WorkspaceError(
                "Matching fields cannot be excluded or renamed by an ordinary field policy"
            )
        rules.setdefault(model, []).append(rule.to_dict())
    defaults = dict(settings.get("defaults", {}))
    for row in values["default_rows"]:
        model, field = row["model"], row["name"]
        suffix = f"{model}__{field}"
        provider = _text(form, f"default_provider__{suffix}")
        if not provider:
            continue
        if provider not in {"fixed_value", "odoo_default"}:
            raise WorkspaceError("Choose an available provider for each required field")
        if provider == "odoo_default" and not row.get("has_odoo_default"):
            raise WorkspaceError("This required field has no checked Odoo default")
        default = (
            None
            if provider == "odoo_default"
            else _default_value(
                _text(form, f"default_value__{suffix}"),
                row.get("type", "char"),
                row["label"],
            )
        )
        defaults.setdefault(model, {})[field] = {"provider": provider, "value": default}
    now = datetime.now(UTC)
    database = _text(form, "odoo_database") or (previous.database if previous else "")
    company = _text(form, "destination_company_name") or (
        previous.company_name if previous else ""
    )
    profile = SavedOdooRestoreProfile(
        profile_id=previous.profile_id if previous else str(uuid4()),
        project_id=project_id,
        saved_data_id=saved_data_id,
        label=previous.label if previous else f"{database} · {company}"[:300],
        revision=previous.revision if previous else 1,
        connection_mode=_text(form, "odoo_connection_mode")
        or (previous.connection_mode if previous else "REMOTE"),
        base_url=_text(form, "odoo_base_url")
        or (previous.base_url if previous else ""),
        database=database,
        company_name=company,
        credential_workspace_id=previous.credential_workspace_id if previous else None,
        settings_json=canonical_json(
            {"rules": rules, "defaults": defaults, "keys": keys, "scopes": scopes}
        ),
        created_at=previous.created_at if previous else now,
        updated_at=now,
    )
    rules_by_model = {
        rule.model: rule for rule in values.get("_identity_alias_rules", ())
    } if not values.get("identity_alias_rebind_required") else {}
    for row in values["key_rows"]:
        prefix = row["identity_alias_prefix"]
        alias_keys = tuple(row.get("identity_alias_key_fields", ()))
        if row["model"] in rules_by_model and not identity_alias_form_fields(
            prefix, len(row["identity_alias_rows"]), key_fields=alias_keys,
        ).issubset(form):
            raise WorkspaceError(
                "The saved destination value mapping form is incomplete. Reload and review its matching choices before continuing."
            )
        if not any(name.startswith(prefix + "_") for name in form):
            continue
        aliases = parse_identity_alias_drafts(identity_alias_form_drafts(
            form, prefix=prefix, slots=len(row["identity_alias_rows"]),
            key_fields=alias_keys,
        ), key_fields=alias_keys)
        if aliases:
            selected = tuple(keys.get(row["model"], ()))
            if (
                alias_keys != selected if alias_keys else len(selected) != 1
            ):
                raise WorkspaceError("Check the new matching fields before entering composite reference mappings. Clear the current mappings or restore their reviewed field order.")
            if not row["identity_alias_eligible"] or scopes.get(row["model"]):
                raise WorkspaceError("Reference mappings require qualified identifiers, no parent scope, and existing destination records only")
            rules_by_model[row["model"]] = DestinationIdentityAliasRule(
                row["model"], tuple(keys[row["model"]]), aliases,
            )
        else:
            rules_by_model.pop(row["model"], None)
    reusable_rules = tuple(rules_by_model[model] for model in sorted(rules_by_model))
    if reusable_rules:
        if alias_access is None:
            raise WorkspaceError("Protected reference mapping access is required")
        owner_key = saved_identity_alias_rule_owner(profile, values["definition"])
        old_reference = (
            ProtectedIdentityAliasRulesReference.from_dict(protected_rules)
            if protected_rules is not None and not values.get("identity_alias_rebind_required")
            else None
        )
        if old_reference is not None and old_reference.owner_key == owner_key and reusable_rules == values.get("_identity_alias_rules", ()):
            reference = old_reference
        else:
            reference = context.destination_identity_aliases.put_rules(
                alias_access.project_id, owner_key=owner_key, values=reusable_rules,
            )
        revised_settings = json.loads(profile.settings_json)
        revised_settings["identity_alias_rules"] = reference.to_dict()
        profile = replace(profile, settings_json=canonical_json(revised_settings))
    return profile


def build_saved_odoo_data_router(context: WebContext) -> APIRouter:
    """Build project-scoped capture, refresh, restore, and package endpoints."""

    router = APIRouter()
    # This bounded cache contains checked field metadata, never credentials or
    # connections. A new runtime check still validates every requested write.
    checked_reviews: OrderedDict[tuple[str, str, str, int], dict] = OrderedDict()

    def page(request, project_id, **options):
        values = _page_data(request, context, project_id, **options)
        definition = values["definition"]
        profile_id = values["restore_values"].get("profile_id", "")
        number = int(values["restore_values"].get("version_number", "0"))
        if definition and profile_id:
            review = checked_reviews.get(
                (project_id, definition.saved_data_id, profile_id, number)
            )
            if review and review.get("_profile_hash") == values["_profile_hash"]:
                values.update(review)
        return values

    @router.get("/projects/{project_id}/saved-odoo-data")
    async def saved_data_page(
        request: Request,
        project_id: str,
        selected: str | None = None,
        profile: str | None = None,
        source_workspace_id: str | None = None,
        version: int | None = None,
        job: str | None = None,
        unchanged: str | None = None,
        group: str | None = None,
        compare: str | None = None,
    ):
        require_session(request)
        if group is not None and selected is not None:
            raise HTTPException(422, "Choose one saved set")

        def read():
            company_page = _company_page_data(
                request, context, project_id, source_workspace_id=source_workspace_id,
                group_id=group, version_number=version,
            )
            if company_page is not None and selected is not None:
                raise HTTPException(409, "Choose a multi-company saved set for this capture")
            return company_page or page(
                request, project_id, selected=selected, profile_id=profile,
                source_workspace_id=source_workspace_id, version_number=version, job_id=job,
            )

        values = await run_page_read(read)
        if values.get("company_page"):
            if compare is not None:
                if compare != "yes" or group is None or version is None or version < 2:
                    raise HTTPException(422, "Choose two consecutive saved company versions")
                actor = request_identity(request, context.identity_resolver).actor
                try:
                    values["company_comparison"] = await run_in_threadpool(
                        _company_archive(context).saved_data.compare_previous,
                        project_id, group, version, actor=actor,
                    )
                except _SAFE_ERRORS:
                    values["error"] = "These retained versions could not be compared."
                    return await run_page_read(_render_page, request, values, status_code=422)
            return await run_page_read(_render_page, request, values)
        if source_workspace_id:
            actor = request_identity(request, context.identity_resolver).actor
            try:
                values["source_companies"] = await run_in_threadpool(
                    saved_source_companies, context, source_workspace_id, actor=actor
                )
            except _SAFE_ERRORS as error:
                values["error"] = str(error)
        if unchanged == "yes":
            _flash(
                request,
                "The destination already matches this saved data version. No records needed changing.",
            )
        return await run_page_read(_render_page, request, values)

    @router.post("/projects/{project_id}/saved-odoo-data/retain-company-capture")
    async def retain_company_capture(request: Request, project_id: str):
        form = await request.form()
        _singleton_form(request, form, {
            "csrf_token", "workspace_id", "label", "operation_id",
            "acceptance_request_hash", "data_version_revision",
            "group", "revision", "latest_version_hash",
        })
        actor = request_identity(request, context.identity_resolver).actor
        saved = _company_archive(context).saved_data
        workspace_id = require_uuid(_text(form, "workspace_id"), "workspace_id")
        group = _text(form, "group")

        def admit():
            _visible_project(request, context, project_id)
            source = _company_source(context, project_id, workspace_id, actor)
            if source is None or "acceptance_request_hash" not in source:
                raise HTTPException(409, "Open an accepted multi-company capture")

        await run_local_operation(admit)
        try:
            choices = {
                "actor": actor,
                "operation_id": require_uuid(_text(form, "operation_id"), "operation_id"),
                "expected_acceptance_request_hash": _text(form, "acceptance_request_hash"),
                "expected_data_version_revision": _positive(
                    _text(form, "data_version_revision"), "accepted data revision",
                ),
            }
            if group:
                definition, _ = await run_in_threadpool(
                    saved.refresh, project_id, group, workspace_id,
                    expected_revision=_revision(form),
                    expected_latest_version_hash=_text(form, "latest_version_hash"),
                    **choices,
                )
            else:
                definition, _ = await run_in_threadpool(
                    saved.retain, workspace_id, label=_text(form, "label"), **choices,
                )
        except _SAFE_ERRORS:
            values = await run_page_read(
                _company_page_data, request, context, project_id,
                source_workspace_id=workspace_id, group_id=group or None,
            )
            if values is None:
                raise HTTPException(409, "Review a fresh multi-company capture")
            values["error"] = (
                "The accepted capture or saved configuration changed, or the complete evidence could not be retained. Review the exact source and try again."
            )
            return await run_page_read(_render_page, request, values, status_code=422)
        _flash(request, "Multi-company capture saved.")
        return RedirectResponse(_location(project_id, group=definition.saved_data_id), 303)

    @router.post("/projects/{project_id}/saved-odoo-data/{saved_data_id}/start-company-refresh")
    async def start_company_refresh(request: Request, project_id: str, saved_data_id: str):
        form = await request.form()
        _singleton_form(request, form, {"csrf_token", "revision", "latest_version_hash"})
        actor = request_identity(request, context.identity_resolver).actor
        saved = _company_archive(context).saved_data

        def start():
            _visible_project(request, context, project_id)
            definition, latest = saved.repository.get_latest_company_version(project_id, saved_data_id)
            if (
                definition.revision != _revision(form)
                or latest.content_hash != _text(form, "latest_version_hash")
            ):
                raise WorkspaceError("The saved version changed. Review the latest capture.")
            owner = context.workspace_access.require(
                actor, Capability.SOURCE_CONFIGURE, workspace_id=latest.workspace_id,
            )
            if (owner.project_id, owner.data_version_id) != (project_id, latest.data_version_id):
                raise HTTPException(404, "Saved company source not found")
            return context.odoo_source_restarts.start_company(
                latest.workspace_id, actor=actor,
                expected_acceptance_request_hash=latest.acceptance_request_hash,
                expected_data_version_revision=latest.data_version_revision,
            )

        try:
            successor = await run_local_operation(start)
        except _SAFE_ERRORS:
            values = await run_page_read(_company_page_data, request, context, project_id, group_id=saved_data_id)
            if values is None:
                raise HTTPException(409, "Review a saved company capture")
            values["error"] = "A fresh source capture could not be started. Review the latest saved version."
            return await run_page_read(_render_page, request, values, status_code=422)
        if successor.data_version.state is DataVersionState.FROZEN:
            _flash(request, "The new multi-company capture is frozen and ready to save.")
            return RedirectResponse(
                _location(project_id, group=saved_data_id, source_workspace_id=successor.workspace.workspace_id),
                303,
            )
        _flash(request, "Review source access, models, fields and companies for your new capture.")
        return RedirectResponse(f"/workspaces/{successor.workspace.workspace_id}/target", 303)

    @router.post("/projects/{project_id}/saved-odoo-data/configure")
    async def configure_saved_data(request: Request, project_id: str):
        form = await request.form()
        _singleton_form(
            request,
            form,
            {
                "csrf_token",
                "workspace_id",
                "label",
                "source_company_id",
                "all_fields",
                "operation_id",
                "saved_data_id",
                "revision",
            },
        )
        identity = request_identity(request, context.identity_resolver)
        actor = identity.actor
        workspace_id = _text(form, "workspace_id")
        def admit():
            _visible_project(request, context, project_id)
            if _company_source(context, project_id, workspace_id, actor) is not None:
                raise HTTPException(409, "Save this accepted capture through the multi-company workflow")
        await run_local_operation(admit)
        selected = _text(form, "saved_data_id") or None
        companies = ()
        try:
            companies = await run_in_threadpool(
                saved_source_companies, context, workspace_id, actor=actor
            )
            matches = tuple(
                item
                for item in companies
                if str(item.company_id) == _text(form, "source_company_id")
            )
            if len(matches) != 1:
                raise WorkspaceError(
                    "Choose one company fetched from the source Odoo database"
                )
            service = _service(context)
            if selected:
                state = await run_page_read(
                    _owned_source, context, project_id, workspace_id, actor
                )
                if state.odoo_company != matches[0]:
                    raise WorkspaceError(
                        "Save a separate configuration for another source company"
                    )
                definition = await run_local_operation(
                    service.revise,
                    project_id,
                    selected,
                    workspace_id,
                    actor=actor,
                    expected_revision=_revision(form),
                    label=_text(form, "label"),
                    all_fields="all_fields" in form,
                )
            else:
                definition = await run_in_threadpool(
                    service.configure,
                    workspace_id,
                    actor=actor,
                    label=_text(form, "label"),
                    source_company=matches[0],
                    all_fields="all_fields" in form,
                    operation_id=require_uuid(
                        _text(form, "operation_id"), "operation_id"
                    ),
                    access_factory=lambda fresh, base: saved_capture_access(
                        context, fresh, base, actor=actor,
                        scope=identity.organization_scope,
                        authorization_receipt=identity.authorization,
                    ),
                )
        except _SAFE_ERRORS as error:
            values = await run_page_read(
                page,
                request,
                project_id,
                selected=selected,
                source_workspace_id=workspace_id,
            )
            submitted = _safe_values(form)
            submitted["all_fields"] = "yes" if "all_fields" in form else ""
            values.update(
                error=str(error),
                configuration_values=submitted,
                source_companies=companies,
            )
            return await run_page_read(_render_page, request, values, status_code=422)
        _flash(
            request,
            "Capture configuration saved. Use Update saved data to download its records.",
        )
        return RedirectResponse(_location(project_id, definition.saved_data_id), 303)

    @router.get("/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/compare")
    async def compare_saved_data(request: Request, project_id: str, saved_data_id: str, version_number: int):
        require_session(request)
        if version_number < 1:
            raise HTTPException(422, "Choose a valid saved version")
        comparison_service = context.saved_odoo_version_comparison
        if comparison_service is None:
            raise HTTPException(503, "Saved version comparison is unavailable in this deployment")

        def compare_page():
            project = _visible_project(request, context, project_id)
            actor = request_identity(request, context.identity_resolver).actor
            try:
                comparison = comparison_service.compare_previous(
                    project.project_id, saved_data_id, version_number, actor=actor,
                )
            except SavedOdooCompanySetWorkflowError as error:
                raise HTTPException(409, str(error)) from error
            return _render(request, "saved_odoo_data/comparison.html", project=project,
                saved_data_id=saved_data_id, comparison=comparison)

        return await run_page_read(compare_page)

    def retention_page(request, project_id, saved_data_id, version_number, *, error=None, status_code=200):
        project = _visible_project(request, context, project_id)
        actor = request_identity(request, context.identity_resolver).actor
        service = _service(context)
        try:
            impact = saved_version_retention_impact(
                service, project.project_id, saved_data_id, version_number, actor=actor,
            )
        except SavedOdooCompanySetWorkflowError as problem:
            raise HTTPException(409, str(problem)) from problem
        try:
            require_saved_version_retirement_authority(service, project.project_id, actor=actor)
        except AuthorizationError:
            retirement_authorized = False
        else:
            retirement_authorized = True
        jobs = context.saved_odoo_jobs
        active = jobs.active(project.project_id, saved_data_id) if jobs is not None else None
        workspace_active = (
            retirement_authorized
            and _capture_workspace_has_active_job(context, impact.workspace_id)
        )
        close_blocker = impact.references.internal_capture_close_blocker
        workbench_revision = None
        if (
            retirement_authorized and active is None and not workspace_active
            and impact.references.internal_capture_workspace_revision is not None
        ):
            try:
                require_internal_capture_close_authority(service, project.project_id, actor=actor)
                workbench_revision = internal_capture_workbench_revision(
                    service, context.workspace_states,
                    project.project_id, impact.workspace_id, actor=actor,
                )
            except AuthorizationError:
                close_blocker = "You do not have permission to close capture workspaces."
            except _SAFE_ERRORS as problem:
                close_blocker = str(problem)
        return _render(
            request, "saved_odoo_data/retention.html", project=project,
            saved_data_id=saved_data_id, impact=impact,
            retirement_authorized=retirement_authorized, retirement_job_active=active is not None,
            capture_workspace_job_active=workspace_active,
            capture_close_blocker=close_blocker, capture_workbench_revision=workbench_revision,
            retirement_operation_id=str(uuid4()), error=error, status_code=status_code,
            read_recovery_available=context.saved_odoo_read_use_recovery is not None,
        )

    @router.get("/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/retention")
    async def saved_data_retention(
        request: Request, project_id: str, saved_data_id: str, version_number: int,
    ):
        require_session(request)
        if version_number < 1:
            raise HTTPException(422, "Choose a valid saved version")
        return await run_page_read(retention_page, request, project_id, saved_data_id, version_number)

    @router.get("/projects/{project_id}/saved-odoo-data/{saved_data_id}/retired")
    async def retired_saved_data(request: Request, project_id: str, saved_data_id: str, offset: int = 0):
        require_session(request)
        if offset < 0:
            raise HTTPException(422, "Choose a valid retired-version page")

        def page():
            project = _visible_project(request, context, project_id)
            actor = request_identity(request, context.identity_resolver).actor
            service = _service(context)
            require_saved_version_retirement_authority(service, project_id, actor=actor)
            versions = service.repository.list_retired_versions(project_id, saved_data_id, limit=25, offset=offset)
            return _render(
                request, "saved_odoo_data/retired.html", project=project, saved_data_id=saved_data_id,
                retired_versions=versions, next_offset=offset + 25 if len(versions) == 25 else None,
                previous_offset=max(0, offset - 25) if offset else None,
            )

        return await run_page_read(page)

    def cleanup_review_page(
        request, project_id, saved_data_id, version_number, *,
        plan_id=None, error=None, status_code=200,
    ):
        project = _visible_project(request, context, project_id)
        actor = request_identity(request, context.identity_resolver).actor
        service = _service(context)
        require_saved_version_retirement_authority(service, project_id, actor=actor)
        plan = None
        if plan_id is not None:
            plan = service.repository.get_retired_cleanup_plan(
                project_id, saved_data_id, version_number, require_uuid(plan_id, "plan_id"),
            )
            owner = service.access.require(
                actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=plan.preview.context.workspace_id,
            )
            if (owner.project_id, owner.data_version_id) != (project_id, plan.preview.context.data_version_id):
                raise HTTPException(404, "Saved cleanup review was not found")
        try:
            preview = preview_retired_cleanup(service, project_id, saved_data_id, version_number, actor=actor)
        except _SAFE_ERRORS:
            # No internal paths, storage keys or partial inventory are shown.
            preview = None
            error = error or "The exact isolated retired evidence could not be verified. Keep all retained evidence protected."
            status_code = 422
        return _render(
            request, "saved_odoo_data/cleanup_review.html", project=project,
            saved_data_id=saved_data_id, version_number=version_number,
            preview=preview, plan=plan, operation_id=str(uuid4()),
            plan_current=bool(preview and plan and preview.content_hash == plan.preview.content_hash),
            error=error, status_code=status_code,
        )

    @router.get("/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/cleanup-review")
    async def saved_cleanup_review(
        request: Request, project_id: str, saved_data_id: str, version_number: int, plan: str | None = None,
    ):
        require_session(request)
        if version_number < 1:
            raise HTTPException(422, "Choose a valid retired version")
        return await run_page_read(
            cleanup_review_page, request, project_id, saved_data_id, version_number, plan_id=plan,
        )

    @router.post("/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/cleanup-review")
    async def record_saved_cleanup_review(request: Request, project_id: str, saved_data_id: str, version_number: int):
        form = await request.form()
        _singleton_form(request, form, {"csrf_token", "preview_hash", "operation_id", "confirm_review"})
        if version_number < 1 or _text(form, "confirm_review") != "yes":
            raise HTTPException(422, "Confirm the exact metadata-only review")
        actor = request_identity(request, context.identity_resolver).actor

        def command():
            _visible_project(request, context, project_id)
            return record_retired_cleanup_plan(
                _service(context), project_id, saved_data_id, version_number,
                expected_preview_hash=_text(form, "preview_hash"),
                operation_id=require_uuid(_text(form, "operation_id"), "operation_id"), actor=actor,
            )

        try:
            plan = await run_local_operation(command)
        except _SAFE_ERRORS:
            return await run_page_read(
                cleanup_review_page, request, project_id, saved_data_id, version_number,
                error="The review changed or could not be recorded. Check a fresh review; no evidence was released.",
                status_code=422,
            )
        return RedirectResponse(
            f"/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/cleanup-review?plan={plan.operation_id}",
            303,
        )

    @router.post("/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/close-capture")
    async def close_saved_capture(request: Request, project_id: str, saved_data_id: str, version_number: int):
        form = await request.form()
        _singleton_form(request, form, {
            "csrf_token", "revision", "version_hash", "workspace_revision",
            "workbench_revision", "confirm_capture_close",
        })
        if version_number < 1 or _text(form, "confirm_capture_close") != "yes":
            raise HTTPException(422, "Confirm the exact internal capture before closing it")
        actor = request_identity(request, context.identity_resolver).actor
        retention_url = f"/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/retention"

        def require_idle(workspace_id: str) -> None:
            jobs = context.saved_odoo_jobs
            if (jobs is not None and jobs.active(project_id, saved_data_id) is not None
                or _capture_workspace_has_active_job(context, workspace_id)):
                raise WorkspaceError("Wait for the current saved data or workspace action to finish")

        def command() -> None:
            _visible_project(request, context, project_id)
            close_saved_internal_capture(
                _service(context), context.migration_workspaces, context.workspace_states,
                project_id, saved_data_id, version_number,
                expected_revision=_revision(form), expected_version_hash=_text(form, "version_hash"),
                expected_workspace_revision=int(_text(form, "workspace_revision")),
                expected_workbench_revision=int(_text(form, "workbench_revision")),
                require_idle=require_idle, actor=actor,
            )

        try:
            await run_local_operation(command)
        except _SAFE_ERRORS as error:
            try:
                return await run_page_read(
                    retention_page, request, project_id, saved_data_id, version_number,
                    error=str(error), status_code=422,
                )
            except (SavedOdooVersionRetiredError, MigrationNotFoundError):
                _flash(request, "The selected version is no longer available. Review the saved versions.")
                return RedirectResponse(_location(project_id, saved_data_id) + "#saved-data-versions", 303)
        _flash(request, "Internal capture closed. Its saved version remains available. Review retirement separately.")
        return RedirectResponse(retention_url, 303)

    @router.post("/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/retire")
    async def retire_saved_data(
        request: Request, project_id: str, saved_data_id: str, version_number: int,
    ):
        form = await request.form()
        _singleton_form(request, form, {
            "csrf_token", "revision", "version_hash", "operation_id", "capture_workspace_id", "confirm_retirement",
        })
        if version_number < 1 or _text(form, "confirm_retirement") != "yes":
            raise HTTPException(422, "Confirm the exact saved version before retiring it")
        actor = request_identity(request, context.identity_resolver).actor

        def command():
            _visible_project(request, context, project_id)
            service = _service(context)
            require_saved_version_retirement_authority(service, project_id, actor=actor)
            jobs = context.saved_odoo_jobs
            if jobs is not None and jobs.active(project_id, saved_data_id) is not None:
                raise WorkspaceError("Wait for the current saved data action before retiring a version")
            workspace_id = require_uuid(_text(form, "capture_workspace_id"), "capture_workspace_id")
            return retire_saved_version(
                service, project_id, saved_data_id, version_number,
                expected_revision=_revision(form),
                expected_version_hash=_text(form, "version_hash"),
                operation_id=require_uuid(_text(form, "operation_id"), "operation_id"),
                actor=actor,
                expected_workspace_id=workspace_id,
                capture_job_active=_capture_workspace_has_active_job(context, workspace_id),
            )

        try:
            await run_local_operation(command)
        except _SAFE_ERRORS as error:
            try:
                return await run_page_read(
                    retention_page, request, project_id, saved_data_id, version_number,
                    error=str(error), status_code=422,
                )
            except (SavedOdooVersionRetiredError, MigrationNotFoundError):
                # If another request already retired the selected version, the
                # details page is no longer available. Offer fresh choices.
                _flash(request, "The selected version is no longer available. Review the saved versions.")
                return RedirectResponse(_location(project_id, saved_data_id) + "#saved-data-versions", 303)
        _flash(request, f"Saved version {version_number} retired. Its capture remains retained; no disk space was reclaimed.")
        return RedirectResponse(_location(project_id, saved_data_id) + "#saved-data-versions", 303)

    @router.post("/projects/{project_id}/saved-odoo-data/{saved_data_id}/update")
    async def update_saved_data(request: Request, project_id: str, saved_data_id: str):
        form = await request.form()
        _singleton_form(request, form, {"csrf_token", "revision", "operation_id"})
        identity = request_identity(request, context.identity_resolver)
        actor = identity.actor

        def prepare():
            _visible_project(request, context, project_id)
            service = _service(context)
            definition = service.get(project_id, saved_data_id, actor=actor)
            context.workspace_access.require(
                actor,
                Capability.SOURCE_CAPTURE,
                workspace_id=definition.source_workspace_id,
            )
            if definition.revision != _revision(form):
                raise WorkspaceError(
                    "The configuration changed. Reload before updating saved data."
                )
            service.require_refresh_source(
                project_id, saved_data_id, actor=actor,
                expected_revision=_revision(form),
            )
            return service

        try:
            service = await run_local_operation(prepare)
            operation_id = require_uuid(_text(form, "operation_id"), "operation_id")
        except _SAFE_ERRORS as error:
            values = await run_page_read(
                page, request, project_id, selected=saved_data_id
            )
            values["error"] = str(error)
            return await run_page_read(_render_page, request, values, status_code=422)
        jobs = context.saved_odoo_jobs
        if jobs is None:
            raise HTTPException(503, "Saved Odoo data actions are unavailable")

        def work(progress):
            service.refresh(
                project_id,
                saved_data_id,
                actor=actor,
                expected_revision=_revision(form),
                operation_id=operation_id,
                access_factory=lambda fresh, base: saved_capture_access(
                    context, fresh, base, actor=actor,
                    scope=identity.organization_scope,
                    authorization_receipt=identity.authorization,
                ),
                progress=progress,
            )
            return _location(project_id, saved_data_id)

        job = jobs.enqueue(
            project_id,
            saved_data_id,
            kind="UPDATE",
            work=work,
            operation_id=operation_id,
        )
        return RedirectResponse(
            _location(project_id, saved_data_id, job=job.job_id), 303
        )

    def remember_check(project_id, saved_data_id, version_number, result):
        service = _service(context)
        profile = service.repository.get_restore_profile(
            project_id, saved_data_id, result.profile_id
        )
        review = {
            "_profile_hash": profile.content_hash,
            "schema_issues": tuple({"message": message} for message in result.issues),
        }
        for name in ("field_rows", "default_rows"):
            rows = getattr(result, name, ())
            if rows:
                review[name] = rows
        checked_reviews[
            (project_id, saved_data_id, profile.profile_id, version_number)
        ] = review
        while len(checked_reviews) > 64:
            checked_reviews.popitem(last=False)

    @router.post("/projects/{project_id}/saved-odoo-data/{saved_data_id}/restore")
    async def restore_saved_data(request: Request, project_id: str, saved_data_id: str):
        form = await request.form()
        require_csrf(request, _text(form, "csrf_token"))
        identity = request_identity(request, context.identity_resolver)
        actor = identity.actor
        version_number = _positive(_text(form, "version_number"), "saved data version")
        profile_id = _text(form, "profile_id") or None
        values = await run_page_read(
            page,
            request,
            project_id,
            selected=saved_data_id,
            profile_id=profile_id,
            version_number=version_number,
            expected_profile_hash=_text(form, "profile_hash") if profile_id else None,
            alias_command=True,
            alias_edit=any(
                name.startswith("identity_alias__") and not name.endswith("_key_fields")
                and isinstance(value, str) and value.strip()
                for name, value in form.multi_items()
            ),
        )
        allowed, repeated = _restore_fields(values)
        _singleton_form(request, form, allowed, repeated)
        action = _text(form, "action")
        if action not in {"check", "restore"}:
            raise HTTPException(422, "Choose Check destination or Restore all")
        context.authorization.require(
            actor,
            Capability.PREFLIGHT_RUN
            if action == "check"
            else Capability.EXPORT_PLAN_EXECUTE,
            project_id=project_id,
        )
        if action == "restore" and _text(form, "confirm_restore") != "yes":
            raise HTTPException(
                422, "Confirm the destination and authorize Restore all"
            )
        try:
            operation_id = require_uuid(_text(form, "operation_id"), "operation_id")
            profile = await run_local_operation(
                _profile_from_form, context, project_id, saved_data_id, form, values
            )
            api_key = _text(form, "api_key")
            if action == "check":
                result = await run_in_threadpool(
                    restore_saved_odoo_data,
                    context,
                    project_id,
                    saved_data_id,
                    version_number,
                    actor=actor,
                    scope=identity.organization_scope,
                    authorization_receipt=identity.authorization,
                    operation_id=operation_id,
                    profile=profile,
                    api_key=api_key,
                    progress=lambda _percent, _message: None,
                    check_only=True,
                )
                await run_local_operation(
                    remember_check, project_id, saved_data_id, version_number, result
                )
                values = await run_page_read(
                    page,
                    request,
                    project_id,
                    selected=saved_data_id,
                    profile_id=result.profile_id,
                    version_number=version_number,
                )
                if not result.issues:
                    _flash(
                        request,
                        "Destination checked. Review the choices, then confirm Restore all.",
                    )
                return await run_page_read(
                    _render_page,
                    request,
                    values,
                    status_code=422 if result.issues else 200,
                )
            jobs = context.saved_odoo_jobs
            if jobs is None:
                raise HTTPException(503, "Saved Odoo data actions are unavailable")

            def work(progress):
                result = restore_saved_odoo_data(
                    context,
                    project_id,
                    saved_data_id,
                    version_number,
                    actor=actor,
                    scope=identity.organization_scope,
                    authorization_receipt=identity.authorization,
                    operation_id=operation_id,
                    profile=profile,
                    api_key=api_key,
                    progress=progress,
                )
                if not result.verified:
                    from impodo.web.composition.page_reads import (
                        run_local_operation_sync,
                    )

                    run_local_operation_sync(
                        remember_check,
                        project_id,
                        saved_data_id,
                        version_number,
                        result,
                    )
                    raise SavedOdooActionError(
                        "The restore needs destination decisions. Review the saved check before retrying.",
                        redirect_url=result.redirect_url,
                    )
                return result.redirect_url

            job = jobs.enqueue(project_id, saved_data_id, kind="RESTORE", work=work)
            return RedirectResponse(
                _location(project_id, saved_data_id, job=job.job_id), 303
            )
        except _SAFE_ERRORS as error:
            message = str(error)
            if _text(form, "api_key") and _text(form, "api_key") in message:
                message = "The destination check could not complete. Review its connection and access, then try again."
            values.update(
                error=message,
                restore_values=_restore_form_values(form, values["field_rows"]),
            )
            values["key_rows"] = tuple(
                {
                    **row,
                    "selected": tuple(form.getlist(f"keys__{row['model']}"))
                    or row["selected"],
                }
                for row in values["key_rows"]
            )
            return await run_page_read(_render_page, request, values, status_code=422)

    @router.post(
        "/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/download"
    )
    async def download_saved_data(
        request: Request, project_id: str, saved_data_id: str, version_number: int
    ):
        form = await request.form()
        _singleton_form(request, form, {
            "csrf_token", "package_password", "include_destination_profiles", "company_set",
        })
        include = _text(form, "include_destination_profiles")
        company_set = _text(form, "company_set")
        if include not in {"", "yes"} or company_set not in {"", "yes"}:
            raise HTTPException(422, "Invalid saved destination package choice")
        if company_set and include:
            raise HTTPException(422, "Multi-company packages contain source evidence only")
        await run_page_read(_visible_project, request, context, project_id)
        archive = context.saved_odoo_archive
        company_archive = _company_archive(context) if company_set else None
        if archive is None and company_archive is None:
            raise HTTPException(503, "Saved data package download is unavailable")
        actor = request_identity(request, context.identity_resolver).actor
        temporary = _temporary()
        transferred = False
        try:
            destination = Path(temporary.name) / "saved.impodo"
            if company_archive is not None:
                path = await run_in_threadpool(
                    company_archive.export_version, project_id, saved_data_id, version_number,
                    destination=destination, password=_text(form, "package_password"), actor=actor,
                )
            elif archive is not None:
                path = await run_in_threadpool(
                    archive.export_version, project_id, saved_data_id, version_number,
                    destination=destination, password=_text(form, "package_password"), actor=actor,
                    include_profiles=include == "yes",
                )
            else:
                raise HTTPException(503, "Saved data package download is unavailable")
            response = FileResponse(
                path,
                filename=f"saved-odoo-v{version_number}.impodo",
                media_type="application/octet-stream",
                background=BackgroundTask(temporary.cleanup),
            )
            transferred = True
            return response
        except _SAFE_ERRORS:
            if company_set:
                values = await run_page_read(
                    _company_page_data, request, context, project_id,
                    group_id=saved_data_id, version_number=version_number,
                )
                if values is None:
                    raise HTTPException(409, "Choose a multi-company saved version")
            else:
                values = await run_page_read(page, request, project_id, selected=saved_data_id)
            values["error"] = (
                "The saved package could not be created. Check its password and retained data, or uncheck saved destinations to download only the source records."
                if include == "yes"
                else "The saved package could not be created. Check its password and retained data, then try again."
            )
            return await run_page_read(_render_page, request, values, status_code=422)
        finally:
            if not transferred:
                temporary.cleanup()

    def protected_reads_page(request, project_id, saved_data_id, version_number, *, offset=0, error=None, status_code=200):
        project = _visible_project(request, context, project_id)
        actor = request_identity(request, context.identity_resolver).actor
        recovery = context.saved_odoo_read_use_recovery
        if recovery is None:
            raise HTTPException(503, "Protected saved-data read recovery is unavailable")
        uses = recovery.review(project_id, saved_data_id, version_number, actor=actor, limit=51, offset=offset)
        return _render(
            request, "saved_odoo_data/protected_reads.html", project=project,
            saved_data_id=saved_data_id, version_number=version_number, uses=uses[:50],
            next_offset=offset + 50 if len(uses) > 50 else None,
            previous_offset=max(0, offset - 50) if offset else None,
            error=error, status_code=status_code,
        )

    @router.get("/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/protected-reads")
    async def protected_reads(request: Request, project_id: str, saved_data_id: str, version_number: int, offset: int = 0):
        require_session(request)
        if version_number < 1 or offset < 0:
            raise HTTPException(422, "Choose a saved version and valid page")
        return await run_page_read(protected_reads_page, request, project_id, saved_data_id, version_number, offset=offset)

    @router.post("/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/protected-reads/{use_id}/recover")
    async def recover_saved_read(request: Request, project_id: str, saved_data_id: str, version_number: int, use_id: str):
        form = await request.form()
        _singleton_form(request, form, {"csrf_token", "evidence_hash", "confirm_recovery"})
        if version_number < 1 or _text(form, "confirm_recovery") != "yes":
            raise HTTPException(422, "Confirm the exact saved-data read recovery")
        await run_page_read(_visible_project, request, context, project_id)
        actor = request_identity(request, context.identity_resolver).actor
        recovery = context.saved_odoo_read_use_recovery
        if recovery is None:
            raise HTTPException(503, "Protected saved-data read recovery is unavailable")
        try:
            await run_in_threadpool(
                recovery.recover, project_id, saved_data_id, version_number, use_id,
                expected_evidence_hash=_text(form, "evidence_hash"), actor=actor,
            )
        except _SAFE_ERRORS:
            return await run_page_read(
                protected_reads_page, request, project_id, saved_data_id, version_number,
                error="The exact inactive holder could not be verified. Its protected read remains pinned.",
                status_code=422,
            )
        _flash(request, "Inactive saved-data read released with a recorded proof. No saved records were deleted.")
        return RedirectResponse(
            f"/projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/protected-reads", 303,
        )

    @router.post("/projects/{project_id}/saved-odoo-data/import")
    async def import_saved_data(request: Request, project_id: str):
        form = await request.form(max_files=1, max_fields=4)
        _singleton_form(
            request, form, {"csrf_token", "package_file", "package_password", "company_set"}
        )
        company_set = _text(form, "company_set")
        if company_set not in {"", "yes"}:
            raise HTTPException(422, "Choose the saved package type")
        project = await run_page_read(_visible_project, request, context, project_id)
        archive = context.saved_odoo_archive
        company_archive = _company_archive(context) if company_set else None
        if archive is None and company_archive is None:
            raise HTTPException(503, "Saved data package import is unavailable")
        actor = request_identity(request, context.identity_resolver).actor
        upload = form.get("package_file")
        if not isinstance(upload, UploadFile):
            raise HTTPException(422, "Choose a saved Odoo data package")
        def authorize_import():
            capabilities = (
                Capability.PROJECT_EDIT, Capability.DATA_VERSION_CREATE, Capability.DATA_VERSION_EDIT,
                Capability.PROTECTED_EVIDENCE_READ, Capability.PROTECTED_EVIDENCE_MANAGE,
            ) if company_archive is not None else (Capability.SOURCE_CONFIGURE, Capability.DATA_VERSION_CREATE)
            for capability in capabilities:
                context.authorization.require(actor, capability, project_id=project_id)
        retained_company_package = False
        try:
            await run_local_operation(authorize_import)
            with _temporary() as directory:
                path = Path(directory) / "upload.impodo"
                size = 0
                with path.open("xb") as target:
                    while chunk := await upload.read(1024 * 1024):
                        size += len(chunk)
                        if size > _UPLOAD_LIMIT:
                            raise HTTPException(
                                413,
                                "The saved data package exceeds the upload size limit",
                            )
                        await run_in_threadpool(target.write, chunk)
                if not size:
                    raise WorkspaceError("Choose a non-empty saved data package")
                if company_archive is not None:
                    retained = await run_in_threadpool(
                        company_archive.retain_import, project_id, path,
                        password=_text(form, "package_password"), actor=actor,
                    )
                    retained_company_package = True
                    accepted_package = await run_in_threadpool(
                        company_archive.accept_source_import_current_or_resume, project_id, retained.import_id,
                        actor=actor, expected_import_hash=retained.content_hash,
                        expected_project_revision=project.optimistic_revision,
                    )
                    _flash(request, "Multi-company package imported and frozen as a local data version.")
                    return RedirectResponse(
                        company_archive_destination_href(project_id, accepted_package.data_version_id), 303,
                    )
                if archive is None:
                    raise HTTPException(503, "Saved data package import is unavailable")
                definition = await run_in_threadpool(
                    archive.import_version, project_id, path,
                    password=_text(form, "package_password"), actor=actor,
                )
        except _SAFE_ERRORS as error:
            values = await run_page_read(page, request, project_id)
            values["error"] = (
                "The protected company package was retained but its local data version could not be frozen. Import the same package again to resume."
                if retained_company_package
                else str(error) if isinstance(error, RetiredSavedOdooArchiveError)
                else "This file is a multi-company package. Select the multi-company package option and import it again."
                if isinstance(error, SavedOdooCompanySetWorkflowError)
                else "The saved package could not be opened. Check its password and use a complete package downloaded from Impodo."
            )
            return await run_page_read(_render_page, request, values, status_code=422)
        finally:
            await upload.close()
        _flash(
            request,
            "Saved data package imported. Choose its destination to restore it.",
        )
        return RedirectResponse(_location(project_id, definition.saved_data_id), 303)

    return router
