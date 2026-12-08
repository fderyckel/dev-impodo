"""Metadata-only group rule review over shared model-neutral candidate helpers."""

from __future__ import annotations

from dataclasses import dataclass

from impodo.application.data_version.company_source_projection import (
    CompanySourceMatchingDescription,
)
from impodo.application.destination_matching_service import (
    DestinationMatchKeyChoice,
    destination_governed_key_choices,
    destination_match_key_candidates,
    destination_match_scope_candidates,
    selected_governed_transfer_problems,
)
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.workspace.business_keys import (
    governed_transfer_identity,
    recommend_business_key,
)


@dataclass(frozen=True, slots=True)
class CompanyMatchingRule:
    dataset_id: str
    model: str
    label: str
    count: int
    candidates: tuple[tuple[str, str, str], ...]
    scopes: tuple[tuple[str, str], ...]
    fixed_keys: tuple[str, ...]
    fixed_scopes: tuple[str, ...]
    recommended_keys: tuple[str, ...]
    recommended_scopes: tuple[str, ...]
    handling_options: tuple[tuple[str, str], ...]
    problem: str | None


def company_matching_rules(
    description: CompanySourceMatchingDescription,
) -> tuple[CompanyMatchingRule, ...]:
    """Do not synthesize an ordinary source selection or unreviewed relationship."""
    authoring = description.scope.authoring
    if authoring is None:
        raise MigrationConflictError(
            "Complete the company source authoring review first"
        )
    keys = destination_match_key_candidates(description, description)
    scopes = destination_match_scope_candidates(
        description, description, authoring.relationship_scope
    )
    governed = destination_governed_key_choices(description, description)
    problems = selected_governed_transfer_problems(description, description)
    schemas = {model.name: model for model in description.models}
    result = []
    for dataset in description.datasets:
        model = schemas[dataset.name]
        admitted = set(authoring.admitted_relationship_fields(model.name))
        candidates = keys[dataset.dataset_id]
        available_scopes = tuple(
            item for item in scopes[dataset.dataset_id] if item[0] in admitted
        )
        mandatory = governed.get(dataset.dataset_id)
        profile = governed_transfer_identity(
            model, odoo_version=description.odoo_version
        )
        recommendation = recommend_business_key(model)
        by_field = {name: key for key, name, _ in candidates}
        fixed_keys = mandatory.source_column_keys if mandatory else ()
        fixed_scopes = (
            tuple(item.field_name for item in mandatory.components if item.scope)
            if mandatory
            else ()
        )
        suggested = (
            tuple(by_field.get(name, "") for name in recommendation.key_fields)
            if recommendation
            else ()
        )
        recommended_keys = (
            suggested if suggested and all(suggested) and len(suggested) <= 3 else ()
        )
        recommended_scopes = (
            recommendation.scope_fields
            if recommendation
            and set(recommendation.scope_fields)
            <= {name for name, _ in available_scopes}
            else ()
        )
        problem = problems.get(dataset.dataset_id)
        if not (candidates or fixed_keys):
            problem = "No retained scalar matching key is available."
        if not set(fixed_scopes) <= {name for name, _ in available_scopes}:
            problem = "The required relationship identity is not in the authored source scope."
        # A hierarchy model has additional native write modes not offered by
        # this compact review. Read-only reuse is its conservative default.
        handling = (
            (("reuse_only", "Use existing records only"),)
            if profile is not None
            and (profile.required_reference_only or profile.hierarchy_spec is not None)
            else (
                ("transfer", "Create or update"),
                ("reuse_or_create", "Use existing or create"),
                ("reuse_only", "Use existing records only"),
            )
        )
        result.append(
            CompanyMatchingRule(
                dataset.dataset_id,
                model.name,
                model.label,
                dataset.row_count,
                candidates,
                available_scopes,
                fixed_keys,
                fixed_scopes,
                recommended_keys,
                recommended_scopes,
                handling,
                problem,
            )
        )
    return tuple(result)


def checked_company_matching_choices(
    rules: tuple[CompanyMatchingRule, ...],
    submitted: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...],
) -> tuple[DestinationMatchKeyChoice, ...]:
    """Require every rendered rule in order and allow only exact offered choices."""
    if len(rules) != len(submitted) or not rules:
        raise MigrationConflictError("Choose matching rules for every captured model")
    choices = []
    for rule, (keys, scopes, handling) in zip(rules, submitted, strict=True):
        if not keys:
            raise MigrationConflictError("Choose a matching key for every model")
        primary, *additional = keys
        if (
            rule.problem is not None
            or len(keys) > 3
            or len(set(keys)) != len(keys)
            or (rule.fixed_keys and keys != rule.fixed_keys)
            or (
                not rule.fixed_keys
                and not set(keys) <= {key for key, _, _ in rule.candidates}
            )
            or (rule.fixed_keys and scopes != rule.fixed_scopes)
            or len(scopes) > 2
            or len(set(scopes)) != len(scopes)
            or not set(scopes) <= {field for field, _ in rule.scopes}
            or handling not in {item[0] for item in rule.handling_options}
        ):
            raise MigrationConflictError(
                "Choose only the reviewed matching rules and retained relationships"
            )
        choices.append(
            DestinationMatchKeyChoice(
                rule.dataset_id,
                primary,
                tuple(additional),
                handling,
                scope_fields=scopes,
            )
        )
    return tuple(choices)
