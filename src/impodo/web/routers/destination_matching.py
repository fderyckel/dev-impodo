"""Destination matching for frozen Odoo-source transfers."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from math import isfinite

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from impodo.application.destination_matching_service import (
    DestinationMatchingService,
    DestinationMatchKeyChoice,
    destination_governed_key_choices,
    destination_match_key_candidates,
    destination_match_scope_candidates,
    selected_governed_transfer_problems,
)
from impodo.application.shared.secrets import SecretStoreError
from impodo.domain.mapping.contracts import (
    MAX_ROW_INCLUSION_CONDITIONS,
    MAX_VALUE_MAPPINGS,
    RowInclusionMode,
    RowInclusionPolicy,
    ValueMapping,
)
from impodo.domain.mapping.create_field_policy import CREATE_FIXED_VALUE_TYPES
from impodo.domain.odoo.contracts import ConnectorError
from impodo.domain.odoo_relationship_scope import OdooRelationshipScope
from impodo.domain.odoo_source_scope import (
    RelatedDataHandling,
    propose_related_odoo_data,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.business_keys import (
    governed_transfer_identity_shape_problem,
    recommend_business_key,
)
from impodo.domain.workspace.destination_matching import (
    DESTINATION_HANDLINGS,
    DestinationCreateFieldDecision,
    carry_destination_create_field_reviews,
    choose_destination_create_field_provider,
    confirm_destination_create_field_defaults,
    confirm_destination_row_inclusion,
    set_destination_field_exclusion,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.portable_identity import direct_scoped_integer_key_problem
from impodo.domain.workspace.transfer_identity_aliases import (
    is_composite_identity_alias_field,
)
from impodo.domain.workspace.workbench import (
    SourceMode,
    WorkspaceStateError,
    transfer_destination_workspace,
)

from ..composition.page_reads import (
    run_local_operation,
    run_local_operation_sync,
    run_page_read,
)
from ..context import WebContext
from ..forms import _revision, _secure_form
from ..presenters.common import _flash, _render
from ..presenters.identity_alias_forms import (
    identity_alias_drafts_present,
    identity_alias_form_drafts,
    identity_alias_form_fields,
    identity_alias_form_rows,
    identity_alias_slot_count,
    parse_identity_alias_drafts,
)
from ..presenters.mapping_forms import _row_inclusion_from_form
from ..presenters.mapping_view import _row_inclusion_slots
from ..request_identity import request_identity
from ..security import require_session
from ..target_credentials import (
    TargetCredentialRole,
    get_target_credential,
    get_target_credential_status,
)


class _IdentityAliasEvidenceUnavailable(WorkspaceError):
    """Keep missing protected rules on their owning matching decision page."""


def _matching_evidence(context: WebContext, workspace_id: str):
    selection = context.queries.get_source_selection(workspace_id)
    schema = context.queries.get_odoo_schema_catalog(workspace_id)
    if selection is None or schema is None:
        raise WorkspaceError("Freeze the Odoo source before matching the destination")
    return selection, schema


def _identity_alias_access(context: WebContext, workspace_id: str, *, actor: Actor, manage: bool = False):
    """Authorize protected reference rules before reading or checking raw keys."""

    access = context.workspace_access.resolve(
        workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_READ,
    )
    if manage:
        context.workspace_access.resolve(
            workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_MANAGE,
        )
    return access


def _identity_aliases(context: WebContext, state, *, actor: Actor, access=None):
    """Open exact reference rules only inside the authorized local operation."""

    plan = state.destination_match_plan
    if plan is None or not plan.identity_alias_bindings:
        return {}
    owner = access or _identity_alias_access(context, state.workspace_id, actor=actor)
    try:
        evidence = context.destination_identity_aliases.read(owner.project_id, plan)
    except (WorkspaceError, ValueError) as error:
        raise _IdentityAliasEvidenceUnavailable("The saved reference mappings are unavailable. Enter replacement values or explicitly clear them.") from error
    if evidence is None:
        raise _IdentityAliasEvidenceUnavailable("The saved reference mappings are unavailable. Enter replacement values or explicitly clear them.")
    return {item.dataset_id: item.aliases for item in evidence.values}


def _replayed_identity_aliases(context: WebContext, state, *, actor: Actor):
    """Admit protected rules before a command rechecks source or target keys."""

    if state.destination_match_plan is None or not state.destination_match_plan.identity_alias_bindings:
        return {}
    access = _identity_alias_access(context, state.workspace_id, actor=actor, manage=True)
    return _identity_aliases(context, state, actor=actor, access=access)


def _matching_command_evidence(context: WebContext, workspace_id: str, *, actor: Actor, alias_edit: bool = False, replace_aliases: bool = False):
    """Read current command admission and source evidence in one local scope."""

    selection, schema = _matching_evidence(context, workspace_id)
    state = context.queries.get(workspace_id)
    previous = state.destination_match_plan
    access = (
        _identity_alias_access(context, workspace_id, actor=actor, manage=True)
        if alias_edit or previous is not None and previous.identity_alias_bindings
        else None
    )
    aliases = {} if replace_aliases else _identity_aliases(context, state, actor=actor, access=access)
    return state, selection, schema, aliases


def _matching_source_evidence(context: WebContext, workspace_id: str, selection, *, actor: Actor):
    """Read all requested protected origins and the current scope in one local phase."""
    origins = context.odoo_provenance.read_current_origins_by_dataset(
        workspace_id, actor=actor, dataset_ids=(dataset.dataset_id for dataset in selection.datasets),
    )
    return origins, context.queries.get_current_odoo_relationship_scope(workspace_id)


def _publish_checked_matching(context: WebContext, workspace_id: str, plan, previous, *, actor: Actor, expected_revision: int):
    """Carry reviewed choices and publish protected evidence and its plan locally."""
    access = None
    if previous is not None:
        previous_evidence = None
        if previous.create_field_evidence_id is not None:
            access = context.workspace_access.resolve(
                workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_MANAGE,
            )
            previous_evidence = context.destination_create_fields.read(access.project_id, previous)
        plan = carry_destination_create_field_reviews(plan, previous, previous_evidence)
    if plan.create_field_evidence is not None and access is None:
        access = context.workspace_access.resolve(
            workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_MANAGE,
        )
    plan = context.destination_create_fields.put(access.project_id if access is not None else "", plan)
    if plan.identity_alias_bindings:
        owner = _identity_alias_access(context, workspace_id, actor=actor, manage=True)
        plan = context.destination_identity_aliases.put(owner.project_id, plan)
    return context.workspace_states.save_destination_match_plan(
        workspace_id, actor=actor, expected_revision=expected_revision, plan=plan,
    )


def _choice_value(dataset_id: str, source_column_key: str) -> str:
    return f"{dataset_id}::{source_column_key}"


def _render_row_rule_review(request: Request, context: WebContext, workspace_id: str):
    """Render one protected decision page with one bulk source projection."""

    actor = request_identity(request, context.identity_resolver).actor
    context.workspace_access.resolve(
        workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_READ
    )
    workspace = context.queries.get(workspace_id)
    selection, schema = _matching_evidence(context, workspace_id)
    plan = workspace.destination_match_plan
    if plan is None or not workspace.destination_match_current(
        source_selection_hash=selection.content_hash, source_schema_hash=schema.content_hash
    ):
        return RedirectResponse(f"/workspaces/{workspace_id}/destination-matching", status_code=303)
    selected_id = request.query_params.get("dataset_id", "")
    outcome = request.query_params.get("outcome", "all")
    if outcome not in {"all", "included", "excluded", "cannot_evaluate"}:
        raise HTTPException(status_code=422, detail="Choose a current row decision filter.")
    matches = tuple(item for item in plan.model_matches if item.row_inclusion.mode is RowInclusionMode.MATCHING_ROWS)
    match = next((item for item in matches if item.dataset_id == selected_id), matches[0] if matches else None)
    rows = []
    columns = ()
    total = 0
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Choose a valid row page.") from error
    if match is not None:
        dataset = next(item for item in selection.datasets if item.dataset_id == match.dataset_id)
        keys = tuple(dict.fromkeys(item.source_column_key for item in match.row_inclusion.conditions))
        labels = {item.stable_key: item.source_name for item in dataset.columns}
        columns = tuple(labels[key] for key in keys)
        excluded, blocked = set(match.rule_excluded_source_row_numbers), set(match.rule_blocked_source_row_numbers)
        decisions = tuple(
            (number, "excluded" if number in excluded else "cannot_evaluate" if number in blocked else "included")
            for number in range(1, match.frozen_source_row_count + 1)
        )
        filtered = tuple(item for item in decisions if outcome == "all" or item[1] == outcome)
        total = len(filtered)
        page = min(page, max(1, (total + 99) // 100))
        values = context.categorical_coverage.source_condition_rows(workspace_id, dataset.dataset_id, keys)
        if len(values) != match.frozen_source_row_count:
            raise WorkspaceError("The frozen source rows changed. Check destination matching again.")
        rows = [{"number": number, "outcome": decision, "values": values[number - 1]} for number, decision in filtered[(page - 1) * 100:page * 100]]
    return _render(
        request, "workspace_transfer_row_review.html", workspace_state=workspace,
        row_matches=matches, selected_match=match, row_outcome=outcome, row_columns=columns,
        row_decisions=rows, row_total=total, row_page=page,
        row_has_next=page * 100 < total,
    )


def _confirm_row_rules(context: WebContext, workspace_id: str, form, actor: Actor):
    """Confirm exact checked rows in one bounded local command."""

    workspace = context.queries.get(workspace_id)
    selection, schema = _matching_evidence(context, workspace_id)
    plan = workspace.destination_match_plan
    if plan is None or not workspace.destination_match_current(
        source_selection_hash=selection.content_hash, source_schema_hash=schema.content_hash
    ):
        raise WorkspaceError("Check the current destination rows before confirming.")
    if form.get("confirmation") != "confirm":
        raise WorkspaceError("Confirm the checked rows to use before continuing.")
    confirmed = confirm_destination_row_inclusion(
        plan, expected_plan_hash=str(form.get("match_plan_hash", ""))
    )
    return context.workspace_states.save_destination_match_plan(
        workspace_id, actor=actor, expected_revision=_revision(form), plan=confirmed
    )


def _uses_odoo_default(item: dict[str, object]) -> bool:
    decision = item.get("decision")
    return (
        isinstance(decision, DestinationCreateFieldDecision)
        and decision.provider_kind == "odoo_default"
    )


def _row_rule_fields(selection) -> set[str]:
    """Allow only the shared eight-condition builder for each frozen table."""

    fields: set[str] = set()
    for index, _dataset in enumerate(selection.datasets):
        fields.update({f"row_inclusion_mode_{index}", f"row_inclusion_join_{index}"})
        fields.update(
            f"row_inclusion_{name}_{index}_{slot}"
            for slot in range(MAX_ROW_INCLUSION_CONDITIONS)
            for name in ("condition_id", "source", "operator", "value", "type")
        )
    return fields


def _parse_choices(form, selection) -> tuple[DestinationMatchKeyChoice, ...]:
    choices: list[DestinationMatchKeyChoice] = []
    policies = {
        dataset.dataset_id: _row_inclusion_from_form(
            form, dataset_index=index,
            source_columns={column.stable_key for column in dataset.columns},
        )
        for index, dataset in enumerate(selection.datasets)
    }
    extras: dict[str, list[str]] = {}
    scopes: dict[str, tuple[str, ...]] = {}
    handlings: dict[str, str] = {}
    for raw in form.getlist("destination_handling"):
        dataset_id, separator, handling = str(raw).partition("::")
        if (
            not separator
            or not dataset_id
            or handling not in DESTINATION_HANDLINGS
            or dataset_id in handlings
        ):
            raise WorkspaceStateError(
                "Choose one destination handling for each source table"
            )
        handlings[dataset_id] = handling
    for raw in form.getlist("match_key_extra"):
        if not raw:
            continue
        dataset_id, separator, source_column_key = str(raw).partition("::")
        if not separator or not dataset_id or not source_column_key:
            raise WorkspaceStateError("Choose current matching fields")
        extras.setdefault(dataset_id, []).append(source_column_key)
    for raw in form.getlist("match_scope"):
        if not raw:
            continue
        dataset_id, separator, field_name = str(raw).partition("::")
        if not separator or not dataset_id or not field_name or dataset_id in scopes:
            raise WorkspaceStateError("Choose one parent or company for each matching rule")
        scopes[dataset_id] = (field_name,)
    for raw in form.getlist("match_scope_extra"):
        if not raw:
            continue
        dataset_id, separator, field_name = str(raw).partition("::")
        prior = scopes.get(dataset_id, ())
        if not separator or not dataset_id or not field_name or len(prior) != 1 or field_name in prior:
            raise WorkspaceStateError("Choose one parent and at most one additional hierarchy scope")
        scopes[dataset_id] = (*prior, field_name)
    for raw in form.getlist("match_key"):
        dataset_id, separator, source_column_key = str(raw).partition("::")
        if not separator or not dataset_id or not source_column_key:
            raise WorkspaceStateError("Choose one matching field for each source table")
        destination_handling = handlings.pop(dataset_id, None)
        if destination_handling is None:
            raise WorkspaceStateError(
                "Choose one destination handling for each source table"
            )
        choices.append(
            DestinationMatchKeyChoice(
                dataset_id=dataset_id,
                source_column_key=source_column_key,
                additional_source_column_keys=tuple(extras.pop(dataset_id, ())),
                destination_handling=destination_handling,
                row_inclusion=policies.get(dataset_id, RowInclusionPolicy()),
                scope_fields=scopes.pop(dataset_id, ()),
            )
        )
    if extras or handlings or scopes:
        raise WorkspaceStateError("Matching fields do not belong to a selected table")
    return tuple(choices)


def _composite_alias_form_keys(workspace_state) -> dict[str, tuple[str, ...]]:
    """Use the previously checked ordered columns, not unverified browser choices."""

    previous = workspace_state.destination_match_plan
    return {
        item.dataset_id: item.source_column_keys
        for item in (previous.model_matches if previous is not None else ())
        if len(item.source_column_keys) > 1
    }


def _matching_rows(
    workspace_state,
    selection,
    schema,
    relationship_scope: OdooRelationshipScope | None = None,
    submitted_choices: tuple[DestinationMatchKeyChoice, ...] = (),
    identity_aliases_by_dataset: dict[str, tuple[ValueMapping, ...]] | None = None,
    identity_alias_drafts=None,
):
    candidates = destination_match_key_candidates(selection, schema)
    scope_candidates = destination_match_scope_candidates(selection, schema, relationship_scope)
    governed_by_dataset = destination_governed_key_choices(selection, schema)
    identity_problems = selected_governed_transfer_problems(selection, schema)
    schema_models = {item.name: item for item in schema.models}
    model_labels = {name: item.label for name, item in schema_models.items()}
    # An unsuccessful check has no result for the submitted choices. Keep any
    # saved evidence unchanged, but do not present it as the failed check's result.
    plan = None if submitted_choices or identity_alias_drafts is not None or identity_problems or _unqualified_governed_identity_plan(workspace_state, schema) else workspace_state.destination_match_plan
    submitted_by_dataset = {item.dataset_id: item for item in submitted_choices}
    composite_alias_keys = _composite_alias_form_keys(workspace_state)
    selected_by_dataset = (
        {item.dataset_id: item.source_column_keys for item in plan.model_matches}
        if plan is not None
        else {}
    )
    result_by_dataset = (
        {item.dataset_id: item for item in plan.model_matches}
        if plan is not None
        else {}
    )
    reuse_destination_models = {
        item.relation_model
        for item in propose_related_odoo_data(
            schema.models,
            include_selected=True,
        )
        if item.handling is RelatedDataHandling.REUSE_DESTINATION
    }
    reference_models = (
        relationship_scope.reference_models
        if relationship_scope is not None
        else frozenset()
    )
    create_if_missing_models = (
        relationship_scope.create_if_missing_models
        if relationship_scope is not None
        else frozenset()
    )
    relationship_fields_by_model: dict[str, set[str]] = {}
    if plan is not None:
        for relation in plan.relationship_matches:
            relationship_fields_by_model.setdefault(relation.model, set()).add(
                relation.field_name
            )
    rows = []
    for dataset_index, dataset in enumerate(selection.datasets):
        model = (
            dataset.source.model
            if isinstance(dataset.source, OdooSourceBinding)
            else ""
        )
        available = tuple(
            {
                "stable_key": stable_key,
                "field_name": field_name,
                "label": label,
                "value": _choice_value(dataset.dataset_id, stable_key),
            }
            for stable_key, field_name, label in candidates.get(dataset.dataset_id, ())
        )
        model_fields = {field.name: field for field in schema_models[model].fields} if model in schema_models else {}
        text_fields = {
            field.name
            for field in model_fields.values()
            if field.type in {"char", "text", "selection"}
        }
        governed_identity = governed_by_dataset.get(dataset.dataset_id)
        selected_keys = selected_by_dataset.get(dataset.dataset_id, ())
        submitted = submitted_by_dataset.get(dataset.dataset_id)
        available_scopes = tuple(
            {
                "field_name": field_name,
                "label": label,
                "value": _choice_value(dataset.dataset_id, field_name),
                "recursive": model_fields[field_name].relation == model,
            }
            for field_name, label in scope_candidates.get(dataset.dataset_id, ())
        )
        selected_scopes = (
            submitted.scope_fields
            if submitted is not None
            else result_by_dataset[dataset.dataset_id].scope_fields
            if dataset.dataset_id in result_by_dataset
            else ()
        )
        recursive_scope_fields = {candidate["field_name"] for candidate in available_scopes if candidate["recursive"]}
        direct_integer_scopes_by_field = {
            key_name: {
                candidate["field_name"] for candidate in available_scopes
                if not candidate["recursive"] and direct_scoped_integer_key_problem(
                    key_field, model_fields[candidate["field_name"]],
                    model_fields[candidate["field_name"]].relation or "",
                ) is None
            }
            for item in available
            for key_name in (item["field_name"],)
            for key_field in (model_fields[key_name],)
            if key_field.type == "integer" and workspace_state.saved_restore_generation_id is None
        }
        direct_integer_fields = {name for name, scopes in direct_integer_scopes_by_field.items() if scopes}
        primary_candidates = tuple(item for item in available if item["field_name"] in text_fields or bool(recursive_scope_fields) or item["field_name"] in direct_integer_fields)
        if submitted is None and dataset.dataset_id not in result_by_dataset and governed_identity is None and model in schema_models:
            recommendation = recommend_business_key(schema_models[model])
            if recommendation is not None and recommendation.scope_fields and (
                recommendation.scope_fields[0] in recursive_scope_fields
                or (
                    len(recommendation.scope_fields) == len(recommendation.key_fields) == 1
                    and recommendation.scope_fields[0] in direct_integer_scopes_by_field.get(recommendation.key_fields[0], ())
                )
            ):
                available_fields = {item["field_name"]: item["stable_key"] for item in available}
                if set(recommendation.key_fields).issubset(available_fields) and set(recommendation.scope_fields).issubset(item["field_name"] for item in available_scopes):
                    selected_keys = tuple(available_fields[name] for name in recommendation.key_fields)
                    selected_scopes = recommendation.scope_fields
        hierarchical_identity = bool(
            (governed_identity is not None and governed_identity.hierarchical_identity)
            or (selected_scopes and selected_scopes[0] in recursive_scope_fields)
        )
        if submitted is not None:
            submitted_keys = submitted.source_column_keys
            if (
                1 <= len(submitted_keys) <= 3
                and submitted_keys[0]
                in {item["stable_key"] for item in primary_candidates}
                and set(submitted_keys).issubset(
                    item["stable_key"] for item in available
                )
            ):
                selected_keys = submitted_keys
        governed_keys = (
            governed_identity.source_column_keys
            if governed_identity is not None
            else ()
        )
        if governed_keys and selected_keys[: len(governed_keys)] != governed_keys:
            selected_keys = governed_keys
        elif not governed_keys and (
            not selected_keys
            or selected_keys[0]
            not in {item["stable_key"] for item in primary_candidates}
        ):
            selected_keys = (
                (primary_candidates[0]["stable_key"],) if primary_candidates else ()
            )
        additional_candidates = tuple(
            item for item in available if item["stable_key"] not in governed_keys
        )
        optional_start = len(governed_keys) if governed_keys else 1
        optional_slots = (
            0 if governed_identity is not None else max(0, 3 - optional_start)
        )
        row_inclusion = (
            submitted.row_inclusion
            if submitted is not None
            else result_by_dataset[dataset.dataset_id].row_inclusion
            if dataset.dataset_id in result_by_dataset
            else RowInclusionPolicy()
        )
        alias_keys = composite_alias_keys.get(dataset.dataset_id, ())
        by_stable_key = {item["stable_key"]: item for item in available}
        aliases = (identity_aliases_by_dataset or {}).get(dataset.dataset_id, ())
        alias_drafts = (identity_alias_drafts or {}).get(dataset.dataset_id)
        composite_alias_eligible = bool(
            alias_keys
            and selected_keys == alias_keys
            and all(
                (candidate := by_stable_key.get(key)) is not None
                and is_composite_identity_alias_field(model_fields.get(candidate["field_name"]))
                for key in alias_keys
            )
        )
        rows.append(
            {
                "dataset": dataset,
                "model": model,
                "model_label": model_labels.get(model) or dataset.name,
                "candidates": available,
                "primary_candidates": primary_candidates,
                "direct_integer_key_available": bool(direct_integer_fields),
                "selected_keys": selected_keys,
                "scope_candidates": available_scopes,
                "hierarchy_external_candidates": tuple(item for item in available_scopes if not item["recursive"]) if recursive_scope_fields else (),
                "selected_scopes": selected_scopes,
                "governed_identity": governed_identity,
                "governed_identity_problem": identity_problems.get(dataset.dataset_id),
                "governed_identity_required": (
                    dataset.dataset_id in governed_by_dataset or dataset.dataset_id in identity_problems
                ),
                "hierarchical_identity": hierarchical_identity,
                "governed_form_values": tuple(
                    _choice_value(dataset.dataset_id, key) for key in governed_keys
                ),
                "additional_candidates": additional_candidates,
                "optional_identifiers": tuple(
                    {
                        "number": optional_start + index + 1,
                        "selected_key": (
                            selected_keys[optional_start + index]
                            if len(selected_keys) > optional_start + index
                            else ""
                        ),
                    }
                    for index in range(optional_slots)
                ),
                "result": result_by_dataset.get(dataset.dataset_id),
                "row_inclusion_view": {
                    "source": dataset,
                    "active": True,
                    "mapping": None,
                    "row_inclusion_policy": row_inclusion,
                    "row_inclusion_slots": _row_inclusion_slots(
                        dataset.dataset_id,
                        row_inclusion,
                    ),
                },
                "identity_issue_rows": (),
                "excluded_identity_rows": (),
                "identity_issue_error": None,
                "identity_scope_guidance": None,
                "identity_alias_prefix": f"identity_alias_{dataset_index}",
                "identity_alias_present": bool(aliases)
                or identity_alias_drafts_present(alias_drafts or (), key_fields=alias_keys),
                "identity_alias_eligible": not selected_scopes and not hierarchical_identity and (
                    composite_alias_eligible if alias_keys else len(selected_keys) == 1
                ),
                "identity_alias_key_fields": alias_keys,
                "identity_alias_key_order": canonical_json(alias_keys),
                "identity_alias_component_labels": tuple(
                    by_stable_key[key]["label"] if key in by_stable_key else key
                    for key in alias_keys
                ),
                "identity_alias_rows": identity_alias_form_rows(
                    aliases, drafts=alias_drafts, key_fields=alias_keys,
                ),
                "relationship_fields": relationship_fields_by_model.get(model, set()),
                "destination_handling_locked": (
                    model in reference_models or model in create_if_missing_models
                ),
                "destination_handling_locked_reason": (
                    "match_existing"
                    if model in reference_models
                    else "preserve_linked"
                    if model in create_if_missing_models
                    else None
                ),
                "destination_handling": (
                    "reference_only"
                    if model in reference_models
                    else "reuse_or_create"
                    if model in create_if_missing_models
                    else submitted.destination_handling
                    if submitted is not None and (not hierarchical_identity or submitted.destination_handling != "transfer")
                    else result_by_dataset[dataset.dataset_id].destination_handling
                    if dataset.dataset_id in result_by_dataset
                    else (
                        "reference_only"
                        if model in reuse_destination_models
                        else "reuse_only"
                        if hierarchical_identity
                        else "transfer"
                    )
                ),
            }
        )
    return tuple(rows)


def _unqualified_governed_identity_plan(workspace_state, schema) -> bool:
    """Require a fresh mandatory identity check when its saved shape changed."""
    plan = workspace_state.destination_match_plan
    return bool(
        plan is not None and any(
            governed_transfer_identity_shape_problem(
                model=item.model, odoo_version=schema.odoo_version,
                key_fields=item.key_fields, scope_fields=item.scope_fields,
            ) is not None for item in plan.model_matches
        )
    )


def _render_matching(
    request: Request,
    context: WebContext,
    workspace_state,
    selection,
    schema,
    *,
    actor: Actor,
    error: str | None = None,
    status_code: int = 200,
    company_access=None,
    submitted_choices: tuple[DestinationMatchKeyChoice, ...] = (),
    identity_alias_drafts=None,
    identity_alias_replace_confirmed=False,
):
    unchecked = bool(submitted_choices) or identity_alias_drafts is not None or _unqualified_governed_identity_plan(workspace_state, schema)
    current = not unchecked and workspace_state.destination_match_current(
        source_selection_hash=selection.content_hash,
        source_schema_hash=schema.content_hash,
    )
    ready = not unchecked and workspace_state.destination_match_ready(
        source_selection_hash=selection.content_hash,
        source_schema_hash=schema.content_hash,
    )
    alias_error = None
    aliases = {}
    try:
        aliases = _identity_aliases(context, workspace_state, actor=actor)
    except PermissionError as alias_problem:
        raise HTTPException(403, "Protected reference mapping access is required") from alias_problem
    except (WorkspaceError, ValueError) as alias_problem:
        alias_error = str(alias_problem)
    rows = _matching_rows(
        workspace_state,
        selection,
        schema,
        context.queries.get_current_odoo_relationship_scope(
            workspace_state.workspace_id
        ),
        submitted_choices=submitted_choices,
        identity_aliases_by_dataset=aliases,
        identity_alias_drafts=identity_alias_drafts,
    )
    identity_blocked = any(row["governed_identity_problem"] for row in rows)
    if identity_blocked:
        current = False
        ready = False
    for row in rows:
        result = row["result"]
        if result is None or not (
            result.source_blank_row_count
            or result.source_duplicate_key_count
            or result.excluded_source_row_numbers
        ):
            continue
        if result.scope_fields:
            row["identity_scope_guidance"] = (
                "Review the identifier together with its linked parent or company in source data."
            )
            continue
        try:
            row["identity_issue_rows"] = (
                context.categorical_coverage.source_identity_issue_rows(
                    workspace_state.workspace_id,
                    result.dataset_id,
                    result.source_column_keys,
                    excluded_row_numbers=result.excluded_source_row_numbers,
                )
            )
            if result.excluded_source_row_numbers:
                excluded_numbers = set(result.excluded_source_row_numbers)
                row["excluded_identity_rows"] = tuple(
                    issue
                    for issue in context.categorical_coverage.source_identity_issue_rows(
                        workspace_state.workspace_id,
                        result.dataset_id,
                        result.source_column_keys,
                        maximum_rows=result.frozen_source_row_count,
                    )
                    if issue.row_number in excluded_numbers
                )
        except WorkspaceError as identity_error:
            row["identity_issue_error"] = str(identity_error)
    create_field_rows: dict[str, list[dict[str, object]]] = {}
    create_field_evidence_error = None
    plan = None if unchecked or identity_blocked else workspace_state.destination_match_plan
    if plan is not None and plan.create_field_evidence_id is not None:
        try:
            access = context.workspace_access.resolve(
                workspace_state.workspace_id,
                actor=actor,
                capability=Capability.PROTECTED_EVIDENCE_READ,
            )
            protected = context.destination_create_fields.read(
                access.project_id,
                plan,
            )
            protected_by_key = {
                item.key: item for item in (protected.values if protected else ())
            }
            decisions_by_key = {item.key: item for item in plan.create_field_decisions}
            labels_by_model = {
                item.model: item.model_label for item in plan.model_matches
            }
            for protected_value in protected_by_key.values():
                decision = decisions_by_key.get(protected_value.key)
                create_field_rows.setdefault(protected_value.dataset_id, []).append(
                    {
                        "decision": decision,
                        "evidence": protected_value,
                        "model_label": labels_by_model.get(
                            protected_value.model, protected_value.model
                        ),
                        "value": protected_value.display_value or "Needs decision",
                        "form_value": (
                            f"{protected_value.model}::{protected_value.field_name}"
                        ),
                        "fixed_supported": (
                            protected_value.field_type in CREATE_FIXED_VALUE_TYPES
                        ),
                        "reference_supported": bool(
                            protected_value.reference_candidates
                        ),
                        "incoming_reference_supported": bool(
                            protected_value.incoming_reference_candidates
                        ),
                    }
                )
        except (PermissionError, WorkspaceError) as evidence_error:
            create_field_evidence_error = str(evidence_error)
    return _render(
        request,
        "workspace_destination_matching.html",
        workspace_state=workspace_state,
        company_access=company_access,
        company_action=f"/workspaces/{workspace_state.workspace_id}/destination-matching/company",
        source_selection=selection,
        source_schema=schema,
        matching_rows=rows,
        matching_can_check=bool(rows)
        and all(
            row["governed_identity"] is not None
            or (not row["governed_identity_required"] and row["primary_candidates"])
            for row in rows
        ),
        match_plan=plan,
        matching_choices_retained=unchecked,
        match_plan_current=current,
        match_plan_ready=ready,
        match_plan_create_defaults_pending=bool(
            plan is not None and not plan.create_field_defaults_complete
        ),
        match_plan_stale=(
            plan is not None and not current
        ),
        destination_credential_status=get_target_credential_status(
            context.secret_store,
            workspace_state,
            TargetCredentialRole.DESTINATION_TRANSFER,
        ),
        disable_default_read_credential_prompt=True,
        create_field_rows=create_field_rows,
        default_create_field_rows={
            dataset_id: [item for item in items if _uses_odoo_default(item)]
            for dataset_id, items in create_field_rows.items()
            if any(_uses_odoo_default(item) for item in items)
        },
        create_default_evidence_error=create_field_evidence_error,
        identity_alias_evidence_error=alias_error,
        identity_alias_replace_confirmed=identity_alias_replace_confirmed,
        error=error,
        status_code=status_code,
    )


def build_destination_matching_router(context: WebContext) -> APIRouter:
    router = APIRouter()
    service = DestinationMatchingService(context.categorical_coverage, local_operation=run_local_operation_sync)

    @router.get("/workspaces/{workspace_id}/destination-matching/rows-to-use", response_class=HTMLResponse)
    async def review_rows_to_use(request: Request, workspace_id: str):
        require_session(request)
        return await run_page_read(_render_row_rule_review, request, context, workspace_id)

    @router.post("/workspaces/{workspace_id}/destination-matching/rows-to-use/confirm")
    async def confirm_rows_to_use(request: Request, workspace_id: str):
        form = await request.form()
        _secure_form(request, form, {"csrf_token", "revision", "match_plan_hash", "confirmation"})
        actor = request_identity(request, context.identity_resolver).actor
        try:
            await run_local_operation(_confirm_row_rules, context, workspace_id, form, actor)
        except (PermissionError, WorkspaceError, WorkspaceStateError, ValueError) as error:
            error_message = str(error)

            def render_error():
                workspace = context.queries.get(workspace_id)
                selection, schema = _matching_evidence(context, workspace_id)
                return _render_matching(
                    request, context, workspace, selection, schema,
                    actor=actor, error=error_message, status_code=422,
                )
            return await run_page_read(render_error)
        _flash(request, "Rows to use confirmed for this exact source and rule.")
        return RedirectResponse(f"/workspaces/{workspace_id}/destination-matching#matching-results", status_code=303)

    @router.get(
        "/workspaces/{workspace_id}/destination-matching",
        response_class=HTMLResponse,
    )
    async def destination_matching_form(request: Request, workspace_id: str):
        require_session(request)
        return await run_page_read(
            render_destination_matching_form,
            request,
            workspace_id,
        )

    def render_destination_matching_form(
        request: Request,
        workspace_id: str,
    ):
        """Read and render Destination matching in one bounded worker scope."""

        actor = request_identity(request, context.identity_resolver).actor
        workspace_state = context.queries.get(workspace_id)
        if (
            workspace_state.source_mode is not SourceMode.ODOO
            or not workspace_state.destination_verified
        ):
            return RedirectResponse(
                f"/workspaces/{workspace_id}/transfer-destination",
                status_code=303,
            )
        try:
            selection, schema = _matching_evidence(context, workspace_id)
        except WorkspaceError:
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        return _render_matching(
            request,
            context,
            workspace_state,
            selection,
            schema,
            actor=actor,
        )

    @router.post("/workspaces/{workspace_id}/destination-matching")
    async def check_destination_matching(request: Request, workspace_id: str):
        form = await request.form()
        require_session(request)
        actor = request_identity(request, context.identity_resolver).actor
        alias_edit = any(
            name.startswith("identity_alias_") and not name.endswith("_key_fields")
            and isinstance(value, str) and value.strip()
            for name, value in form.multi_items()
        )
        replace_aliases = str(form.get("replace_identity_aliases", "")) == "yes"
        try:
            workspace_state, selection, schema, aliases = await run_page_read(
                _matching_command_evidence, context, workspace_id, actor=actor,
                alias_edit=alias_edit or replace_aliases, replace_aliases=replace_aliases,
            )
        except PermissionError as error:
            raise HTTPException(403, "Protected reference mapping access is required") from error
        except _IdentityAliasEvidenceUnavailable as error:
            message = str(error)
            def render_alias_repair():
                state = context.queries.get(workspace_id)
                selected, source_schema = _matching_evidence(context, workspace_id)
                previous_plan = state.destination_match_plan
                alias_keys = _composite_alias_form_keys(state)
                counts = {
                    item.dataset_id: min(item.binding.alias_count + 1, MAX_VALUE_MAPPINGS)
                    for item in (previous_plan.identity_alias_bindings if previous_plan is not None else ())
                }
                try:
                    drafts = {
                        dataset.dataset_id: identity_alias_form_drafts(
                            form, prefix=f"identity_alias_{index}", slots=counts.get(dataset.dataset_id, 1),
                            key_fields=alias_keys.get(dataset.dataset_id, ()),
                        )
                        for index, dataset in enumerate(selected.datasets)
                    }
                except ValueError:
                    drafts = {}
                return _render_matching(request, context, state, selected, source_schema,
                    actor=actor, error=message, status_code=422, identity_alias_drafts=drafts)
            return await run_page_read(render_alias_repair)
        except WorkspaceError:
            return RedirectResponse(f"/workspaces/{workspace_id}/sources", status_code=303)
        composite_alias_keys = _composite_alias_form_keys(workspace_state)
        alias_slots = {
            dataset.dataset_id: identity_alias_slot_count(aliases.get(dataset.dataset_id, ()))
            for dataset in selection.datasets
        }
        if replace_aliases and workspace_state.destination_match_plan is not None:
            for binding in workspace_state.destination_match_plan.identity_alias_bindings:
                alias_slots[binding.dataset_id] = min(binding.binding.alias_count + 1, MAX_VALUE_MAPPINGS)
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "revision",
                "match_key",
                "match_key_extra",
                "match_scope",
                "match_scope_extra",
                "destination_handling",
                "replace_identity_aliases",
            } | _row_rule_fields(selection) | {
                name for index, dataset in enumerate(selection.datasets)
                for name in identity_alias_form_fields(
                    f"identity_alias_{index}", alias_slots[dataset.dataset_id],
                    key_fields=composite_alias_keys.get(dataset.dataset_id, ()),
                )
            },
        )
        if (
            workspace_state.source_mode is not SourceMode.ODOO
            or not workspace_state.destination_verified
        ):
            return RedirectResponse(
                f"/workspaces/{workspace_id}/transfer-destination",
                status_code=303,
            )
        choices: tuple[DestinationMatchKeyChoice, ...] = ()
        alias_drafts = {}
        try:
            expected_revision = _revision(form)
            if expected_revision != workspace_state.revision:
                raise WorkspaceStateError(
                    "The workspace changed in another request; reload before continuing"
                )
            for index, dataset in enumerate(selection.datasets):
                prefix = f"identity_alias_{index}"
                alias_keys = composite_alias_keys.get(dataset.dataset_id, ())
                if aliases.get(dataset.dataset_id) and not identity_alias_form_fields(
                    prefix, alias_slots[dataset.dataset_id], key_fields=alias_keys,
                ).issubset(form):
                    raise WorkspaceStateError(
                        "The destination value mapping form is incomplete. Reload this page and review its mapping values before checking again."
                    )
                alias_drafts[dataset.dataset_id] = identity_alias_form_drafts(
                    form, prefix=prefix, slots=alias_slots[dataset.dataset_id],
                    key_fields=alias_keys,
                )
            choices = _parse_choices(form, selection)
            for item in choices:
                alias_keys = composite_alias_keys.get(item.dataset_id, ())
                if identity_alias_drafts_present(alias_drafts.get(item.dataset_id, ()), key_fields=alias_keys) and (
                    alias_keys != item.source_column_keys
                    if alias_keys else len(item.source_column_keys) > 1
                ):
                    raise WorkspaceStateError(
                        "Check the new matching fields before entering composite reference mappings. Clear the current mappings or restore their reviewed field order."
                    )
            choices = tuple(replace(item, identity_aliases=parse_identity_alias_drafts(
                alias_drafts.get(item.dataset_id, ()),
                key_fields=composite_alias_keys.get(item.dataset_id, ()),
            )) for item in choices)
            previous = workspace_state.destination_match_plan
            choice_keys = {item.dataset_id: item.source_column_keys for item in choices}
            choice_scopes = {item.dataset_id: item.scope_fields for item in choices}
            exclusions = {
                item.dataset_id: item.excluded_source_row_numbers
                for item in (previous.model_matches if previous is not None else ())
                if item.excluded_source_row_numbers
                and choice_keys.get(item.dataset_id) == item.source_column_keys
                and choice_scopes.get(item.dataset_id) == item.scope_fields
            }
            credential = get_target_credential(
                context.secret_store,
                workspace_state,
                TargetCredentialRole.DESTINATION_TRANSFER,
            )
            if credential is None:
                raise SecretStoreError(
                    "Return to the destination connection and enter its transfer key"
                )
            models = tuple(
                sorted(
                    item.source.model
                    for item in selection.datasets
                    if isinstance(item.source, OdooSourceBinding)
                )
            )
            destination = replace(
                transfer_destination_workspace(workspace_state),
                intended_models=models,
            )
            identity = await run_in_threadpool(
                context.read_identity_probe,
                destination,
                credential.secret,
                models,
            )
            source_origins, relationship_scope = await run_local_operation(
                _matching_source_evidence, context, workspace_id, selection, actor=actor,
            )
            plan = await run_in_threadpool(
                service.check,
                workspace_state,
                selection,
                schema,
                choices,
                api_key=credential.secret,
                credential_binding_hash=credential.binding_hash,
                read_identity=identity,
                reader=context.destination_match_reader,
                allow_hierarchy_updates=True,
                allow_scoped_integer_keys=True,
                allow_incoming_direct_scope=True,
                allow_populated_hierarchy_scope=True,
                allow_composite_identity_aliases=True,
                recorded_by=actor.identity.display_name,
                source_origins=source_origins,
                excluded_source_rows=exclusions,
                row_inclusion_confirmation_hash=(
                    previous.row_inclusion_confirmation_hash if previous else None
                ),
                relationship_scope=relationship_scope,
            )
            workspace_state = await run_local_operation(
                _publish_checked_matching, context, workspace_id, plan, previous,
                actor=actor, expected_revision=expected_revision,
            )
        except (
            ConnectorError,
            SecretStoreError,
            PermissionError,
            WorkspaceError,
            WorkspaceStateError,
            ValueError,
        ) as error:
            error_message = str(error)

            def render_check_error():
                """Keep retained choices and failure rendering in one local read."""

                return _render_matching(
                    request,
                    context,
                    context.queries.get(workspace_id),
                    selection,
                    schema,
                    actor=actor,
                    error=error_message,
                    status_code=422,
                    submitted_choices=choices,
                    identity_alias_drafts=alias_drafts,
                    identity_alias_replace_confirmed=replace_aliases,
                )

            return await run_page_read(render_check_error)
        _flash(
            request,
            (
                "Destination matching is ready. Nothing was changed in Odoo."
                if workspace_state.destination_match_ready(
                    source_selection_hash=selection.content_hash,
                    source_schema_hash=schema.content_hash,
                )
                else (
                    "Destination matching was checked. Complete the remaining "
                    "decisions below."
                    if workspace_state.destination_match_plan is not None and workspace_state.destination_match_plan.ready
                    else "Destination matching was checked. Review the blockers below."
                )
            ),
        )
        return RedirectResponse(
            f"/workspaces/{workspace_id}/destination-matching#matching-results",
            status_code=303,
        )

    @router.post("/workspaces/{workspace_id}/destination-matching/defaults")
    async def confirm_destination_defaults(request: Request, workspace_id: str):
        form = await request.form()
        _secure_form(
            request,
            form,
            {"csrf_token", "revision", "match_plan_hash", "default_field"},
        )
        actor = request_identity(request, context.identity_resolver).actor
        workspace_state = context.queries.get(workspace_id)
        try:
            selection, schema = _matching_evidence(context, workspace_id)
        except WorkspaceError as error:
            _flash(request, str(error))
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        try:
            expected_revision = _revision(form)
            plan = workspace_state.destination_match_plan
            if (
                expected_revision != workspace_state.revision
                or plan is None
                or str(form.get("match_plan_hash", "")) != plan.content_hash
                or not workspace_state.destination_match_current(
                    source_selection_hash=selection.content_hash,
                    source_schema_hash=schema.content_hash,
                )
            ):
                raise WorkspaceStateError(
                    "The destination matching check changed. Reload before confirming defaults."
                )
            selected: set[tuple[str, str]] = set()
            for raw in form.getlist("default_field"):
                model, separator, field_name = str(raw).partition("::")
                if not separator or not model or not field_name:
                    raise WorkspaceStateError("Choose the current Odoo defaults")
                selected.add((model, field_name))
            access = context.workspace_access.resolve(
                workspace_id,
                actor=actor,
                capability=Capability.PROTECTED_EVIDENCE_MANAGE,
            )
            evidence = await run_in_threadpool(
                context.destination_create_fields.read,
                access.project_id,
                plan,
            )
            if evidence is None:
                raise WorkspaceStateError("No Odoo defaults are waiting for review")
            confirmed = confirm_destination_create_field_defaults(
                plan,
                evidence,
                selected,
            )
            workspace_state = context.workspace_states.save_destination_match_plan(
                workspace_id,
                actor=actor,
                expected_revision=expected_revision,
                plan=confirmed,
            )
        except (
            PermissionError,
            WorkspaceError,
            WorkspaceStateError,
            ValueError,
        ) as error:
            return _render_matching(
                request,
                context,
                context.queries.get(workspace_id),
                selection,
                schema,
                actor=actor,
                error=str(error),
                status_code=422,
            )
        _flash(
            request,
            "The current destination defaults are confirmed for new records only.",
        )
        return RedirectResponse(
            f"/workspaces/{workspace_id}/destination-matching#matching-results",
            status_code=303,
        )

    @router.post("/workspaces/{workspace_id}/destination-matching/create-fields")
    async def choose_destination_create_field(request: Request, workspace_id: str):
        form = await request.form()
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "revision",
                "match_plan_hash",
                "field_key",
                "provider",
                "source_field",
                "fixed_value",
                "reference_choice",
                "incoming_reference_choice",
            },
        )
        actor = request_identity(request, context.identity_resolver).actor
        workspace_state = context.queries.get(workspace_id)
        try:
            selection, schema = _matching_evidence(context, workspace_id)
        except WorkspaceError as error:
            _flash(request, str(error))
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        try:
            expected_revision = _revision(form)
            plan = workspace_state.destination_match_plan
            if (
                expected_revision != workspace_state.revision
                or plan is None
                or str(form.get("match_plan_hash", "")) != plan.content_hash
                or not workspace_state.destination_match_current(
                    source_selection_hash=selection.content_hash,
                    source_schema_hash=schema.content_hash,
                )
            ):
                raise WorkspaceStateError(
                    "The destination matching check changed. Reload before choosing a value."
                )
            model, separator, field_name = str(form.get("field_key", "")).partition(
                "::"
            )
            if not separator or not model or not field_name:
                raise WorkspaceStateError("Choose a current required field")
            provider = str(form.get("provider", ""))
            access = context.workspace_access.resolve(
                workspace_id,
                actor=actor,
                capability=Capability.PROTECTED_EVIDENCE_MANAGE,
            )
            evidence = await run_in_threadpool(
                context.destination_create_fields.read,
                access.project_id,
                plan,
            )
            if evidence is None:
                raise WorkspaceStateError("No create-only field is waiting for review")
            protected = next(
                (item for item in evidence.values if item.key == (model, field_name)),
                None,
            )
            if protected is None:
                raise WorkspaceStateError("The required field is no longer current")
            chosen = choose_destination_create_field_provider(
                plan,
                evidence,
                model=model,
                field_name=field_name,
                provider_kind=provider,
                fixed_value=(
                    _parse_fixed_create_value(
                        protected.field_type,
                        str(form.get("fixed_value", "")),
                    )
                    if provider == "fixed_value"
                    else None
                ),
                source_field_name=(
                    str(form.get("source_field", ""))
                    if provider == "source_field"
                    else None
                ),
                reference_choice_hash=(
                    str(form.get("reference_choice", ""))
                    if provider == "existing_reference"
                    else None
                ),
                incoming_reference_choice_hash=(
                    str(form.get("incoming_reference_choice", ""))
                    if provider == "incoming_reference"
                    else None
                ),
            )
            chosen = await run_in_threadpool(
                context.destination_create_fields.put,
                access.project_id,
                chosen,
            )
            context.workspace_states.save_destination_match_plan(
                workspace_id,
                actor=actor,
                expected_revision=expected_revision,
                plan=chosen,
            )
        except (
            PermissionError,
            WorkspaceError,
            WorkspaceStateError,
            ValueError,
        ) as error:
            return _render_matching(
                request,
                context,
                context.queries.get(workspace_id),
                selection,
                schema,
                actor=actor,
                error=str(error),
                status_code=422,
            )
        _flash(request, "The create-only field choice is saved for new records.")
        return RedirectResponse(
            f"/workspaces/{workspace_id}/destination-matching#matching-results",
            status_code=303,
        )

    @router.post("/workspaces/{workspace_id}/destination-matching/field-scope")
    async def choose_destination_field_scope(request: Request, workspace_id: str):
        form = await request.form()
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "revision",
                "match_plan_hash",
                "field_key",
                "field_action",
            },
        )
        actor = request_identity(request, context.identity_resolver).actor
        workspace_state = context.queries.get(workspace_id)
        try:
            selection, schema = _matching_evidence(context, workspace_id)
        except WorkspaceError as error:
            _flash(request, str(error))
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        try:
            expected_revision = _revision(form)
            plan = workspace_state.destination_match_plan
            if (
                expected_revision != workspace_state.revision
                or plan is None
                or str(form.get("match_plan_hash", "")) != plan.content_hash
                or not workspace_state.destination_match_current(
                    source_selection_hash=selection.content_hash,
                    source_schema_hash=schema.content_hash,
                )
            ):
                raise WorkspaceStateError(
                    "The destination matching check changed. Reload before changing field scope."
                )
            model, separator, field_name = str(form.get("field_key", "")).partition(
                "::"
            )
            if not separator or not model or not field_name:
                raise WorkspaceStateError("Choose a current destination field issue")
            action = str(form.get("field_action", ""))
            if action not in {"exclude", "restore"}:
                raise WorkspaceStateError("Choose whether to put the field aside")
            updated = set_destination_field_exclusion(
                plan,
                model=model,
                field_name=field_name,
                excluded=action == "exclude",
            )
            context.workspace_states.save_destination_match_plan(
                workspace_id,
                actor=actor,
                expected_revision=expected_revision,
                plan=updated,
            )
        except (
            PermissionError,
            WorkspaceError,
            WorkspaceStateError,
            ValueError,
        ) as error:
            return _render_matching(
                request,
                context,
                context.queries.get(workspace_id),
                selection,
                schema,
                actor=actor,
                error=str(error),
                status_code=422,
            )
        _flash(
            request,
            (
                f"{field_name} is put aside and will not be written to the destination."
                if action == "exclude"
                else f"{field_name} is included again and must be resolved before writing."
            ),
        )
        return RedirectResponse(
            f"/workspaces/{workspace_id}/destination-matching#matching-results",
            status_code=303,
        )

    @router.post("/workspaces/{workspace_id}/destination-matching/record-scope")
    async def choose_destination_record_scope(request: Request, workspace_id: str):
        form = await request.form()
        _secure_form(
            request,
            form,
            {
                "csrf_token",
                "revision",
                "match_plan_hash",
                "dataset_id",
                "row_number",
                "record_action",
            },
        )
        actor = request_identity(request, context.identity_resolver).actor
        def read_record_scope():
            return context.queries.get(workspace_id), *_matching_evidence(context, workspace_id)

        try:
            workspace_state, selection, schema = await run_page_read(read_record_scope)
        except WorkspaceError as error:
            _flash(request, str(error))
            return RedirectResponse(
                f"/workspaces/{workspace_id}/sources",
                status_code=303,
            )
        try:
            expected_revision = _revision(form)
            previous = workspace_state.destination_match_plan
            if (
                expected_revision != workspace_state.revision
                or previous is None
                or str(form.get("match_plan_hash", "")) != previous.content_hash
                or not workspace_state.destination_match_current(
                    source_selection_hash=selection.content_hash,
                    source_schema_hash=schema.content_hash,
                )
            ):
                raise WorkspaceStateError(
                    "The destination matching check changed. Reload before changing record scope."
                )
            dataset_id = str(form.get("dataset_id", ""))
            try:
                row_number = int(str(form.get("row_number", "")))
            except ValueError as error:
                raise WorkspaceStateError(
                    "Choose a current affected source record"
                ) from error
            action = str(form.get("record_action", ""))
            if action not in {"exclude", "restore"}:
                raise WorkspaceStateError(
                    "Choose whether to put the source record aside"
                )
            current = next(
                (
                    item
                    for item in previous.model_matches
                    if item.dataset_id == dataset_id
                ),
                None,
            )
            if (
                current is None
                or not 1 <= row_number <= current.frozen_source_row_count
            ):
                raise WorkspaceStateError("Choose a current affected source record")
            exclusions = {
                item.dataset_id: set(item.excluded_source_row_numbers)
                for item in previous.model_matches
                if item.excluded_source_row_numbers
            }
            selected_rows = exclusions.setdefault(dataset_id, set())
            if action == "exclude":
                selected_rows.add(row_number)
            elif row_number not in selected_rows:
                raise WorkspaceStateError(
                    "Choose a source record that is currently put aside"
                )
            else:
                selected_rows.remove(row_number)
            exclusions = {
                key: tuple(sorted(numbers))
                for key, numbers in exclusions.items()
                if numbers
            }
            aliases = await run_page_read(_replayed_identity_aliases, context, workspace_state, actor=actor)
            choices = tuple(
                DestinationMatchKeyChoice(
                    dataset_id=item.dataset_id,
                    source_column_key=item.source_column_key,
                    additional_source_column_keys=item.source_column_keys[1:],
                    destination_handling=item.destination_handling,
                    row_inclusion=item.row_inclusion,
                    scope_fields=item.scope_fields,
                    identity_aliases=aliases.get(item.dataset_id, ()),
                )
                for item in previous.model_matches
            )
            credential = get_target_credential(
                context.secret_store,
                workspace_state,
                TargetCredentialRole.DESTINATION_TRANSFER,
            )
            if credential is None:
                raise SecretStoreError(
                    "Return to the destination connection and enter its transfer key"
                )
            models = tuple(sorted(item.model for item in previous.model_matches))
            destination = replace(
                transfer_destination_workspace(workspace_state),
                intended_models=models,
            )
            identity = await run_in_threadpool(
                context.read_identity_probe,
                destination,
                credential.secret,
                models,
            )
            source_origins, relationship_scope = await run_local_operation(
                _matching_source_evidence, context, workspace_id, selection, actor=actor,
            )
            plan = await run_in_threadpool(
                service.check,
                workspace_state,
                selection,
                schema,
                choices,
                api_key=credential.secret,
                credential_binding_hash=credential.binding_hash,
                read_identity=identity,
                reader=context.destination_match_reader,
                allow_hierarchy_updates=True,
                allow_scoped_integer_keys=True,
                allow_incoming_direct_scope=True,
                allow_populated_hierarchy_scope=True,
                allow_composite_identity_aliases=True,
                recorded_by=actor.identity.display_name,
                source_origins=source_origins,
                excluded_source_rows=exclusions,
                row_inclusion_confirmation_hash=previous.row_inclusion_confirmation_hash,
                relationship_scope=relationship_scope,
            )
            await run_local_operation(
                _publish_checked_matching, context, workspace_id, plan, previous,
                actor=actor, expected_revision=expected_revision,
            )
        except (
            ConnectorError,
            SecretStoreError,
            PermissionError,
            WorkspaceError,
            WorkspaceStateError,
            ValueError,
        ) as error:
            message = str(error)
            return await run_page_read(
                lambda: _render_matching(
                    request, context, context.queries.get(workspace_id), selection, schema,
                    actor=actor, error=message, status_code=422,
                )
            )
        _flash(
            request,
            (
                "The source record is put aside for this transfer."
                if action == "exclude"
                else "The source record is included again and its identity must be resolved."
            ),
        )
        return RedirectResponse(
            f"/workspaces/{workspace_id}/destination-matching#matching-results",
            status_code=303,
        )

    return router


def _parse_fixed_create_value(field_type: str, raw: str):
    if field_type == "boolean":
        if raw not in {"true", "false"}:
            raise ValueError("Choose Yes or No")
        return raw == "true"
    if field_type == "integer":
        try:
            return int(raw)
        except ValueError as error:
            raise ValueError("Enter a whole number") from error
    if field_type in {"float", "monetary"}:
        try:
            value = float(raw)
        except ValueError as error:
            raise ValueError("Enter a number") from error
        if not isfinite(value):
            raise ValueError("Enter a finite number")
        return value
    if field_type == "date":
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError as error:
            raise ValueError("Enter a valid date") from error
    if field_type == "datetime":
        try:
            return datetime.fromisoformat(raw).isoformat(sep=" ")
        except ValueError as error:
            raise ValueError("Enter a valid date and time") from error
    if field_type in {"char", "text", "html", "selection"} and raw.strip():
        return raw
    raise ValueError("Enter a value supported by this destination field")
