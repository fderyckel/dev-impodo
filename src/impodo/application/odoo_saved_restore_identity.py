"""Resolve remembered matching choices through the shared hierarchy contract.

The saved profile contains preferences, not write authority. This boundary
preserves the ordered scope of a qualified hierarchy and rejects a pair of
unrelated direct scopes. The ordinary matching engine still verifies source
origins, destination metadata, complete paths, references, and approvals.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from impodo.domain.workspace.business_keys import (
    governed_transfer_identity,
    recommend_business_key,
)
from impodo.domain.workspace.contracts import SchemaModel
from impodo.domain.workspace.hierarchical_transfer_identity import (
    HierarchyIdentitySpec,
    hierarchy_identity_schema_problem,
)
from impodo.domain.workspace.portable_identity import direct_scoped_integer_key_problem


@dataclass(frozen=True, slots=True)
class SavedRestoreIdentity:
    """Portable matching preferences resolved against the captured model."""

    keys: tuple[str, ...]
    scopes: tuple[str, ...]
    required_keys: tuple[str, ...] = ()
    required_scopes: tuple[str, ...] = ()
    title: str = ""
    problem: str | None = None


def resolve_saved_restore_identity(
    model: SchemaModel,
    *,
    odoo_version: str,
    supplied_keys: Sequence[str],
    supplied_scopes: Sequence[str],
    scope_candidates: Mapping[str, str],
) -> SavedRestoreIdentity:
    """Use the exact governed rule or a bounded reviewed generic hierarchy."""
    governed = governed_transfer_identity(model, odoo_version=odoo_version)
    if governed is not None:
        if governed.problem:
            return SavedRestoreIdentity(tuple(supplied_keys), tuple(supplied_scopes), problem=governed.problem)
        required_keys = (
            (governed.comparison_field,) if governed.comparison_field else governed.key_fields
        )
        required_scopes = governed.hierarchy_spec.scope_fields if governed.hierarchy_spec else ()
        keys = tuple(supplied_keys) or required_keys
        scopes = tuple(supplied_scopes) or required_scopes
        problem = (
            "Keep the required matching identity for this record type"
            if (keys, scopes) != (required_keys, required_scopes)
            else saved_restore_scope_problem(model, keys, scopes, scope_candidates=scope_candidates)
        )
        return SavedRestoreIdentity(required_keys, required_scopes, required_keys, required_scopes, governed.title, problem)
    recommendation = recommend_business_key(model)
    keys = tuple(supplied_keys) or (recommendation.key_fields if recommendation else ())
    scopes = tuple(supplied_scopes)
    return SavedRestoreIdentity(
        keys, scopes,
        problem=saved_restore_scope_problem(model, keys, scopes, scope_candidates=scope_candidates),
    )


def saved_restore_scope_problem(
    model: SchemaModel,
    keys: tuple[str, ...],
    scopes: tuple[str, ...],
    *,
    scope_candidates: Mapping[str, str],
) -> str | None:
    """Admit one reviewed direct scope or a qualified parent-first hierarchy."""
    fields = {field.name: field for field in model.fields}
    first_key = fields.get(keys[0]) if keys else None
    integer_key = first_key is not None and first_key.type == "integer"
    if not scopes:
        return "A scoped integer matching key requires one exact reviewed parent" if integer_key else None
    if (
        len(scopes) > 2
        or len(set(scopes)) != len(scopes)
        or set(scopes).intersection(keys)
        or any(name not in scope_candidates for name in scopes)
    ):
        return "Review the parent or company used for matching"
    parent_name = next(iter(scopes), "")
    parent = fields.get(parent_name)
    if parent is None:
        return "Review the parent or company used for matching"
    if parent.relation != model.name:
        if len(scopes) > 1:
            return "Two matching scopes require a recursive parent first"
        if integer_key:
            if len(keys) != 1:
                return "Choose one verified integer within an existing direct parent"
            return direct_scoped_integer_key_problem(first_key, parent, parent.relation or "")
        return None
    try:
        spec = HierarchyIdentitySpec(
            model.name, keys, scopes,
            tuple(fields[name].relation or "" for name in scopes),
        )
    except (KeyError, ValueError):
        return "Review the complete hierarchy used for matching"
    return hierarchy_identity_schema_problem(spec, model.fields)
