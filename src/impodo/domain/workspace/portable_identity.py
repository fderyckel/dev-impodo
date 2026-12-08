"""Ephemeral, exact scalar identities for Odoo-to-Odoo transfer rows."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence

from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.models import BusinessReference, FieldMetadata, portable_value
from impodo.domain.workspace.contracts import SchemaField
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.portable_key import portable_components, portable_identity

__all__ = (
    "captured_scope_references",
    "direct_scope_creation_problem",
    "direct_scoped_integer_key_problem",
    "portable_components",
    "portable_identity",
    "record_identity",
    "scoped_identity",
    "scoped_integer_components",
    "scoped_record_identity",
)


def record_identity(values: Mapping[str, object], fields: Sequence[str]) -> str:
    return portable_identity(tuple(values.get(field) for field in fields))


def scoped_identity(
    values: Sequence[object], scope: Sequence[BusinessReference] = (),
    *, integer_key: bool = False,
) -> str:
    """Keep legacy scalar keys and bind scoped keys to portable related values."""

    if integer_key:
        if len(scope) != 1:
            raise WorkspaceError("An integer matching key requires one exact reviewed parent")
        return canonical_json({
            "identity": scoped_integer_components(values),
            "scope": portable_value(tuple(scope)),
        })
    key = portable_identity(values)
    if not key or not scope:
        return key
    return canonical_json({"identity": key, "scope": portable_value(tuple(scope))})


def scoped_record_identity(
    values: Mapping[str, object], fields: Sequence[str], scope_fields: Sequence[str],
    scope_references: Mapping[int, BusinessReference],
    *, integer_key: bool = False,
) -> str:
    """Translate instance-bound relation IDs only inside the current target read."""

    references: list[BusinessReference] = []
    for field in scope_fields:
        value = values.get(field)
        if isinstance(value, (tuple, list)) and value:
            value = value[0]
        if type(value) is not int or value not in scope_references:
            return ""
        references.append(scope_references[value])
    return scoped_identity(
        tuple(values.get(field) for field in fields), references, integer_key=integer_key,
    )


def scoped_integer_components(values: Sequence[object]) -> tuple[int, ...]:
    """Require one native integer, preserving zero and never coercing text or bool."""
    if len(values) != 1 or type(values[0]) is not int:
        raise WorkspaceError("A scoped integer matching key must have an exact nonblank integer value")
    return (values[0],)


def direct_scoped_integer_key_problem(
    key: SchemaField | FieldMetadata | None,
    scope: SchemaField | FieldMetadata | None,
    parent_model: str,
    *, require_exportable: bool = True,
) -> str | None:
    """Admit only qualified native fields, never computed or instance-ID keys."""
    if (
        key is None or key.name in {"id", "write_date"} or key.type != "integer"
        or key.relation is not None or not _qualified_scope_field(key, require_exportable)
    ):
        return "The scoped integer key needs verified stored, searchable integer metadata."
    if (
        scope is None or scope.type != "many2one" or scope.relation != parent_model
        or not parent_model or not _qualified_scope_field(scope, require_exportable)
    ):
        return "The integer matching scope needs a verified stored, searchable Many2one parent."
    return None


def _qualified_scope_field(
    field: SchemaField | FieldMetadata | None, require_exportable: bool,
) -> bool:
    return bool(
        field is not None and field.stored is True and field.searchable is True
        and field.company_dependent is False and field.related is not True
        and field.computed is not True
        and (not require_exportable or field.exportable is True)
    )


def direct_scope_creation_problem(
    key: SchemaField | FieldMetadata | None,
    scope: SchemaField | FieldMetadata | None,
    parent_key: SchemaField | FieldMetadata | None,
    parent_model: str,
    *, require_exportable: bool = True,
) -> str | None:
    """Require native, writable one-level identity fields before parent creation."""
    text_types = {"char", "text", "selection"}
    for field, kinds in ((key, text_types | {"integer"}), (parent_key, text_types)):
        if (
            field is None or field.name in {"id", "write_date"} or field.type not in kinds
            or field.relation is not None or field.readonly
            or not _qualified_scope_field(field, require_exportable)
        ):
            return "Creating a matching-scope parent needs verified writable, stored, searchable scalar keys."
    if (
        scope is None or scope.type != "many2one" or scope.relation != parent_model
        or scope.readonly or not _qualified_scope_field(scope, require_exportable)
    ):
        return "Creating a matching-scope parent needs a verified writable, stored, searchable Many2one scope."
    return None


def captured_scope_references(
    *, parent_model: str, parent_fields: tuple[str, ...],
    parent_values: Sequence[Sequence[object]], parent_origins: tuple[OdooOriginBatch, ...],
    owner_origins: tuple[OdooOriginBatch, ...], scope_field: str, owner_row_count: int,
    excluded_parent_rows: Sequence[int] = (), excluded_owner_rows: Sequence[int] = (),
) -> tuple[tuple[BusinessReference, ...], ...]:
    """Replace captured parent IDs with their reviewed portable scalar identities."""

    parent_ids: list[int] = []
    for batch in sorted(parent_origins, key=lambda item: item.first_row_ordinal):
        if batch.first_row_ordinal != len(parent_ids) + 1:
            raise WorkspaceError("The captured matching-scope parent rows are incomplete")
        parent_ids.extend(batch.odoo_ids)
    if len(parent_ids) != len(parent_values) or len(set(parent_ids)) != len(parent_ids):
        raise WorkspaceError("The captured matching-scope parent rows are inconsistent")
    excluded_parents = set(excluded_parent_rows)
    keys = [portable_identity(row) for row in parent_values]
    counts = Counter(key for index, key in enumerate(keys, 1) if index not in excluded_parents)
    parents = {
        identifier: BusinessReference(parent_model, portable_components(values), target_fields=parent_fields)
        for index, (identifier, values, key) in enumerate(zip(parent_ids, parent_values, keys, strict=True), 1)
        if index not in excluded_parents and key and counts[key] == 1
    }
    result: list[tuple[BusinessReference, ...]] = []
    excluded_owners = set(excluded_owner_rows)
    for batch in sorted(owner_origins, key=lambda item: item.first_row_ordinal):
        if batch.first_row_ordinal != len(result) + 1:
            raise WorkspaceError("The captured matching-scope relationship rows are incomplete")
        columns = tuple(column for column in batch.relationships if column.field_name == scope_field)
        if len(columns) != 1 or columns[0].kind != "many2one" or columns[0].relation_model != parent_model:
            raise WorkspaceError("The captured matching-scope relationship is unavailable or changed")
        for members in columns[0].values:
            if len(result) + 1 in excluded_owners:
                result.append(())
            elif len(members) != 1 or members[0] not in parents:
                raise WorkspaceError("The matching scope is blank or its captured parent identity is missing or ambiguous")
            else:
                result.append((parents[members[0]],))
    if len(result) != owner_row_count:
        raise WorkspaceError("The captured matching-scope relationship rows are inconsistent")
    return tuple(result)
