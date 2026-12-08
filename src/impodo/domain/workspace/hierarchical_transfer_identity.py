"""Build portable existing hierarchy references from reviewed identity evidence.

A hierarchy has one recursive parent relationship and optionally one other
relationship whose observed value is either explicitly blank on every node or
a qualified, uniquely matching external reference for every node.
The caller qualifies the actual metadata and reviewed scope. The identities
preserve exact scalar values; Odoo IDs remain ephemeral reconstruction keys.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from impodo.domain.hierarchy import MAX_PARENT_DEPTH
from impodo.domain.odoo.field_capabilities import is_editable_scalar_field
from impodo.domain.odoo_provenance import OdooOriginBatch, OdooRelationshipOriginColumn
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.models import (
    BusinessReference,
    FieldMetadata,
    TargetRecord,
    portable_value,
)
from impodo.domain.workspace.contracts import SchemaField

_FIELD = re.compile(r"[a-z_][a-z0-9_]*")
_MODEL = re.compile(r"[a-z_][a-z0-9_.]*")


class HierarchyTransferIdentityError(ValueError):
    """The complete hierarchy cannot establish a reviewed portable identity."""


def _valid_fields(key_fields: Sequence[str], scope_fields: Sequence[str]) -> bool:
    fields = (*key_fields, *scope_fields)
    return (
        1 <= len(key_fields) <= 3
        and 1 <= len(scope_fields) <= 2
        and all(
            isinstance(field, str) and _FIELD.fullmatch(field) is not None
            for field in fields
        )
        and len(set(fields)) == len(fields)
        and not {"id", "write_date"}.intersection(fields)
    )


def is_hierarchical_identity_scope(
    *,
    key_fields: Sequence[str],
    scope_fields: Sequence[str],
    scope_dataset_ids: Sequence[str],
    dataset_id: str,
) -> bool:
    """Recognize the bounded recursive dataset scope, without model conventions."""
    ids = tuple(scope_dataset_ids)
    return (
        _valid_fields(key_fields, scope_fields)
        and len(ids) == len(scope_fields)
        and all(isinstance(value, str) and value.strip() for value in ids)
        and ids[0] == dataset_id
        and len(set(ids)) == len(ids)
    )


@dataclass(frozen=True, slots=True)
class HierarchyIdentitySpec:
    """Ordered scalar key, self-parent scope, and optional external scope."""

    model: str
    key_fields: tuple[str, ...]
    scope_fields: tuple[str, ...]
    scope_models: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            not _valid_fields(self.key_fields, self.scope_fields)
            or len(self.scope_models) != len(self.scope_fields)
            or not all(
                isinstance(item, str) and _MODEL.fullmatch(item) is not None
                for item in self.scope_models
            )
            or self.scope_models[0] != self.model
            or len(set(self.scope_models)) != len(self.scope_models)
        ):
            raise HierarchyTransferIdentityError(
                "The reviewed hierarchy identity shape is invalid"
            )


def is_hierarchy_update_scalar_field(field: SchemaField | FieldMetadata | None) -> bool:
    """Admit qualified stored values without editable projection side effects."""

    return bool(
        field is not None
        and is_editable_scalar_field(field)
        and field.stored is True
        and field.computed is not True
    )


def hierarchy_identity_schema_problem(
    spec: HierarchyIdentitySpec,
    fields: Sequence[SchemaField | FieldMetadata]
    | Mapping[str, SchemaField | FieldMetadata],
    *,
    require_exportable: bool = True,
) -> str | None:
    """Require captured searchable stored scalar and nullable native scope fields."""
    by_name = (
        fields
        if isinstance(fields, Mapping)
        else {field.name: field for field in fields}
    )

    for name in spec.key_fields:
        field = by_name.get(name)
        if (
            field is None
            or not _eligible_hierarchy_field(field, require_exportable=require_exportable)
            or field.type not in {"char", "text", "selection", "integer"}
            or field.relation is not None
        ):
            return f"The hierarchy key field {name} needs verified stored, searchable text, selection or integer metadata."
    for name, relation in zip(spec.scope_fields, spec.scope_models, strict=True):
        field = by_name.get(name)
        if (
            field is None
            or not _eligible_hierarchy_field(field, require_exportable=require_exportable)
            or field.type != "many2one"
            or field.relation != relation
            or field.required
        ):
            return f"The hierarchy scope field {name} needs a verified nullable, stored Many2one relationship."
    return None


def _eligible_hierarchy_field(
    field: SchemaField | FieldMetadata | None, *, require_exportable: bool,
) -> bool:
    return bool(
        field is not None
        and field.stored is True
        and field.searchable is True
        and field.company_dependent is False
        and field.related is not True
        and (not require_exportable or field.exportable is True)
    )


def hierarchy_external_scope_key_problem(
    key_fields: Sequence[str],
    fields: Sequence[SchemaField | FieldMetadata] | Mapping[str, SchemaField | FieldMetadata],
    *,
    require_exportable: bool = True,
) -> str | None:
    """Qualify an independently existing, unscoped external reference key."""
    if (
        not 1 <= len(key_fields) <= 3
        or len(set(key_fields)) != len(key_fields)
        or any(_FIELD.fullmatch(name) is None for name in key_fields)
        or {"id", "write_date"}.intersection(key_fields)
    ):
        return "Choose one to three qualified external hierarchy scope key fields"
    by_name = fields if isinstance(fields, Mapping) else {field.name: field for field in fields}
    for name in key_fields:
        field = by_name.get(name)
        if (
            field is None
            or not _eligible_hierarchy_field(field, require_exportable=require_exportable)
            or field.type not in {"char", "text", "selection"}
            or field.relation is not None
        ):
            return f"The external hierarchy scope key field {name} needs verified stored, searchable text or selection metadata."
    return None


def has_populated_hierarchy_external_scope(
    spec: HierarchyIdentitySpec, origins: Sequence[OdooOriginBatch],
) -> bool:
    """Recognize populated captured scope without assuming a field/model name."""
    return len(spec.scope_fields) == 2 and any(
        members
        for batch in origins
        for column in batch.relationships
        if column.field_name == spec.scope_fields[1]
        for members in column.values
    )


def _qualified_external_reference(
    reference: object, spec: HierarchyIdentitySpec, key_fields: tuple[str, ...],
) -> bool:
    return (
        len(spec.scope_fields) == 2
        and 1 <= len(key_fields) <= 3
        and len(set(key_fields)) == len(key_fields)
        and isinstance(reference, BusinessReference)
        and reference.model == spec.scope_models[1]
        and reference.target_fields == key_fields
        and not reference.scope
        and not reference.target_scope_fields
        and len(reference.key) == len(key_fields)
        and all(isinstance(value, str) and value.strip() for value in reference.key)
    )


def hierarchy_external_scope_targets(
    spec: HierarchyIdentitySpec,
    references: Sequence[BusinessReference],
    records: Sequence[TargetRecord],
    *,
    key_fields: tuple[str, ...],
) -> dict[int, BusinessReference]:
    """Bind all referenced external keys to distinct current target IDs exactly once."""
    if len(spec.scope_fields) != 2 or not key_fields:
        raise HierarchyTransferIdentityError("The external hierarchy scope identity is invalid")
    by_key: dict[tuple[object, ...], list[int]] = {}
    identifiers: set[int] = set()
    for record in records:
        if (
            record.model != spec.scope_models[1]
            or type(record.odoo_id) is not int or record.odoo_id <= 0
            or record.odoo_id in identifiers
        ):
            raise HierarchyTransferIdentityError("The external hierarchy scope records changed")
        identifiers.add(record.odoo_id)
        key = tuple(record.values.get(field) for field in key_fields)
        if any(not isinstance(value, str) or not value.strip() for value in key):
            raise HierarchyTransferIdentityError("The destination external hierarchy scope key is incomplete")
        by_key.setdefault(key, []).append(record.odoo_id)
    result: dict[int, BusinessReference] = {}
    for reference in set(references):
        if not _qualified_external_reference(reference, spec, key_fields):
            raise HierarchyTransferIdentityError("The external hierarchy scope identity is invalid")
        matches = by_key.get(reference.key, ())
        if len(matches) != 1:
            raise HierarchyTransferIdentityError(
                "The external hierarchy scope must match exactly one existing destination record"
            )
        identifier = matches[0]
        if identifier in result and result[identifier] != reference:
            raise HierarchyTransferIdentityError("The external hierarchy scope destination identity is ambiguous")
        result[identifier] = reference
    return result


def _key(
    values: Sequence[object], spec: HierarchyIdentitySpec
) -> tuple[str | int, ...]:
    if len(values) != len(spec.key_fields):
        raise HierarchyTransferIdentityError("The hierarchy key evidence is incomplete")
    result: list[str | int] = []
    for value in values:
        if isinstance(value, str) and value.strip() or type(value) is int:
            result.append(value)
        else:
            raise HierarchyTransferIdentityError(
                "A hierarchy key is blank or unavailable"
            )
    return tuple(result)


def hierarchy_identity_token(
    spec: HierarchyIdentitySpec, reference: BusinessReference, *,
    external_key_fields: tuple[str, ...] = (),
) -> str:
    """Encode the complete portable hierarchy, with external keys admitted explicitly."""
    current: BusinessReference | None = reference
    depth = 0
    while current is not None:
        depth += 1
        if (
            depth > MAX_PARENT_DEPTH
            or current.model != spec.model
            or current.target_fields != spec.key_fields
            or current.target_scope_fields != spec.scope_fields
            or len(current.scope) != len(spec.scope_fields)
            or (
                not _qualified_external_reference(current.scope[1], spec, external_key_fields)
                if external_key_fields and len(current.scope) == 2
                else any(value is not None for value in current.scope[1:]) or bool(external_key_fields)
            )
        ):
            raise HierarchyTransferIdentityError(
                "The portable hierarchy identity is invalid"
            )
        _key(current.key, spec)
        parent = current.scope[0]
        if parent is not None and not isinstance(parent, BusinessReference):
            raise HierarchyTransferIdentityError(
                "The portable hierarchy parent is invalid"
            )
        current = parent
    return canonical_json(
        {
            "identity": reference.key[0] if len(reference.key) == 1 else reference.key,
            "scope": portable_value(reference.scope),
        }
    )


def captured_hierarchy_references(
    spec: HierarchyIdentitySpec,
    *,
    key_rows: Sequence[Sequence[object]],
    origins: tuple[OdooOriginBatch, ...],
    external_scopes: Sequence[BusinessReference] | None = None,
    external_key_fields: tuple[str, ...] = (),
) -> tuple[BusinessReference, ...]:
    """Reconstruct one portable reference per contiguous captured row ordinal."""
    if (external_scopes is None) != (not external_key_fields) or (
        external_scopes is not None and len(external_scopes) != len(key_rows)
    ):
        raise HierarchyTransferIdentityError("The captured external hierarchy scope is incomplete")
    rows: dict[int, tuple[tuple[str | int, ...], int | None, BusinessReference | None]] = {}
    ordered_ids: list[int] = []
    for batch in sorted(origins, key=lambda item: item.first_row_ordinal):
        if batch.first_row_ordinal != len(ordered_ids) + 1:
            raise HierarchyTransferIdentityError(
                "The captured hierarchy row order is incomplete"
            )
        columns = tuple(
            _required_origin_column(batch, field, relation)
            for field, relation in zip(
                spec.scope_fields, spec.scope_models, strict=True
            )
        )
        parent = columns[0]
        for offset, identifier in enumerate(batch.odoo_ids):
            ordinal = len(ordered_ids)
            if ordinal >= len(key_rows) or identifier in rows:
                raise HierarchyTransferIdentityError(
                    "The captured hierarchy rows are inconsistent"
                )
            external = external_scopes[ordinal] if external_scopes is not None else None
            if external_scopes is None:
                if any(column.values[offset] for column in columns[1:]):
                    raise HierarchyTransferIdentityError(
                        "A hierarchy scope required to be blank is populated"
                    )
            elif (
                len(columns) != 2 or len(columns[1].values[offset]) != 1
                or not _qualified_external_reference(external, spec, external_key_fields)
            ):
                raise HierarchyTransferIdentityError("Every hierarchy row must have a qualified external scope")
            members = parent.values[offset]
            rows[identifier] = (
                _key(key_rows[ordinal], spec),
                members[0] if members else None,
                external,
            )
            ordered_ids.append(identifier)
    if len(ordered_ids) != len(key_rows):
        raise HierarchyTransferIdentityError(
            "The captured hierarchy rows are incomplete"
        )
    references = _hierarchy_references(spec, rows)
    tokens = {
        hierarchy_identity_token(spec, reference, external_key_fields=external_key_fields)
        for reference in references.values()
    }
    if len(tokens) != len(references):
        raise HierarchyTransferIdentityError(
            "The captured hierarchy has duplicate identities"
        )
    return tuple(references[identifier] for identifier in ordered_ids)


def hierarchy_record_references(
    spec: HierarchyIdentitySpec,
    records: Sequence[TargetRecord],
    *,
    external_targets: Mapping[int, BusinessReference] | None = None,
    external_key_fields: tuple[str, ...] = (),
) -> dict[int, BusinessReference]:
    """Resolve complete target rows, retaining distinct ambiguous target IDs."""
    if (external_targets is None) != (not external_key_fields):
        raise HierarchyTransferIdentityError("The destination external hierarchy scope is incomplete")
    rows: dict[int, tuple[tuple[str | int, ...], int | None, BusinessReference | None]] = {}
    for record in records:
        values = record.values
        identifier = record.odoo_id
        if (
            record.model != spec.model
            or type(identifier) is not int
            or identifier <= 0
            or identifier in rows
            or not {*spec.key_fields, *spec.scope_fields}.issubset(values)
        ):
            raise HierarchyTransferIdentityError(
                "The destination hierarchy evidence is incomplete"
            )
        external = None
        if external_targets is None:
            if any(
                values[field] is not None and values[field] is not False
                for field in spec.scope_fields[1:]
            ):
                raise HierarchyTransferIdentityError(
                    "A destination hierarchy scope required to be blank is populated"
                )
        else:
            if len(spec.scope_fields) != 2:
                raise HierarchyTransferIdentityError("The destination external hierarchy scope is invalid")
            scope_id = _native_parent_id(values[spec.scope_fields[1]])
            external = external_targets.get(scope_id) if scope_id is not None else None
            if not _qualified_external_reference(external, spec, external_key_fields):
                raise HierarchyTransferIdentityError("The destination hierarchy external scope is missing or changed")
        rows[identifier] = (
            _key(tuple(values[field] for field in spec.key_fields), spec),
            _native_parent_id(values[spec.scope_fields[0]]),
            external,
        )
    return _hierarchy_references(spec, rows)


def _required_origin_column(
    batch: OdooOriginBatch,
    field_name: str,
    relation_model: str,
) -> OdooRelationshipOriginColumn:
    column = next(
        (item for item in batch.relationships if item.field_name == field_name), None
    )
    if (
        column is None
        or column.kind != "many2one"
        or column.relation_model != relation_model
    ):
        raise HierarchyTransferIdentityError(
            f"The captured hierarchy {field_name} evidence is missing or incompatible. Freeze the source again."
        )
    return column


def _native_parent_id(value: object) -> int | None:
    if value is None or value is False:
        return None
    if (
        isinstance(value, (tuple, list))
        and len(value) == 2
        and isinstance(value[1], str)
    ):
        value = value[0]
    if type(value) is not int or value <= 0:
        raise HierarchyTransferIdentityError(
            "The destination parent relationship is invalid"
        )
    return value


def _hierarchy_references(
    spec: HierarchyIdentitySpec,
    rows: Mapping[int, tuple[tuple[str | int, ...], int | None, BusinessReference | None]],
) -> dict[int, BusinessReference]:
    references: dict[int, BusinessReference] = {}
    depths: dict[int, int] = {}
    visiting: set[int] = set()

    def visit(identifier: int, traversed: int) -> BusinessReference:
        if identifier in visiting:
            raise HierarchyTransferIdentityError("The hierarchy contains a cycle")
        if traversed > MAX_PARENT_DEPTH:
            raise HierarchyTransferIdentityError(
                "The hierarchy exceeds the supported depth"
            )
        if identifier in references:
            return references[identifier]
        if identifier not in rows:
            raise HierarchyTransferIdentityError(
                "A hierarchy ancestor is missing or inaccessible"
            )
        visiting.add(identifier)
        key, parent_id, external = rows[identifier]
        parent = visit(parent_id, traversed + 1) if parent_id is not None else None
        depth = depths[parent_id] + 1 if parent_id is not None else 1
        if depth > MAX_PARENT_DEPTH:
            raise HierarchyTransferIdentityError(
                "The hierarchy exceeds the supported depth"
            )
        reference = BusinessReference(
            model=spec.model,
            key=key,
            scope=(parent, *((external,) if len(spec.scope_fields) == 2 else ())),
            target_fields=spec.key_fields,
            target_scope_fields=spec.scope_fields,
        )
        references[identifier] = reference
        depths[identifier] = depth
        visiting.remove(identifier)
        return reference

    for identifier in rows:
        visit(identifier, 1)
    return references
