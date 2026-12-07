"""Immutable reviewed model metadata for protected company capture evidence."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields
from typing import Any

from impodo.domain.odoo_source_capture import OdooSourceCaptureConfigurationError
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    UniqueConstraintMetadata,
)
from impodo.domain.workspace.contracts import SchemaField, SchemaModel

_MODEL = re.compile(r"[a-z_][a-z0-9_.]{0,127}")
_FIELD = re.compile(r"[a-z_][a-z0-9_]{0,127}")
_FIELD_KEYS = frozenset(item.name for item in fields(FieldMetadata))
_OPTIONAL_STRINGS = ("relation", "relation_field", "currency_field")
_OPTIONAL_BOOLEANS = (
    "stored",
    "computed",
    "has_inverse",
    "related",
    "translated",
    "company_dependent",
    "searchable",
    "sortable",
    "exportable",
)


def _schema_error() -> OdooSourceCaptureConfigurationError:
    return OdooSourceCaptureConfigurationError(
        "Reviewed company model metadata is invalid."
    )


def _is_optional_string(value: object) -> bool:
    return value is None or isinstance(value, str)


def _field_is_valid(value: FieldMetadata) -> bool:
    return (
        isinstance(value.name, str)
        and _FIELD.fullmatch(value.name) is not None
        and isinstance(value.type, str)
        and bool(value.type)
        and isinstance(value.label, str)
        and type(value.required) is bool
        and type(value.readonly) is bool
        and all(_is_optional_string(getattr(value, key)) for key in _OPTIONAL_STRINGS)
        and all(
            getattr(value, key) is None or type(getattr(value, key)) is bool
            for key in _OPTIONAL_BOOLEANS
        )
        and isinstance(value.selection, tuple)
        and all(
            isinstance(pair, tuple)
            and len(pair) == 2
            and all(isinstance(part, str) for part in pair)
            for pair in value.selection
        )
        and (
            value.digits is None
            or (
                isinstance(value.digits, tuple)
                and len(value.digits) == 2
                and all(type(part) is int for part in value.digits)
            )
        )
    )


def _constraint_order(value: UniqueConstraintMetadata) -> tuple[str, str]:
    return value.name, value.definition


def _restore_field(raw: Any) -> FieldMetadata:
    if (
        not isinstance(raw, dict)
        or set(raw) != _FIELD_KEYS
        or not isinstance(raw["selection"], list)
        or any(not isinstance(pair, list) for pair in raw["selection"])
    ):
        raise _schema_error()
    digits = raw["digits"]
    if digits is not None and not isinstance(digits, list):
        raise _schema_error()
    return FieldMetadata(
        **{
            **raw,
            "selection": tuple(tuple(pair) for pair in raw["selection"]),
            "digits": None if digits is None else tuple(digits),
        }
    )


def _restore_constraint(raw: Any) -> UniqueConstraintMetadata:
    if not isinstance(raw, dict) or set(raw) != {"name", "definition"}:
        raise _schema_error()
    return UniqueConstraintMetadata(raw["name"], raw["definition"])


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _schema_error()
    return result


@dataclass(frozen=True, slots=True, repr=False)
class CompanyCaptureModelSchema:
    """Complete normalized model descriptors, without runtime defaults or record IDs.

    Metadata includes names and labels and stays in the protected planning path.
    The portable manifest binds only its content hash; no credential or live
    read provenance is invented when converting this historic schema for matching.
    """

    odoo_major: int
    model: str
    description: str | None
    fields: tuple[FieldMetadata, ...]
    unique_constraints: tuple[UniqueConstraintMetadata, ...]

    def __post_init__(self) -> None:
        if (
            type(self.odoo_major) is not int
            or odoo_source_policy(self.odoo_major) is None
            or not isinstance(self.model, str)
            or _MODEL.fullmatch(self.model) is None
            or not _is_optional_string(self.description)
            or not isinstance(self.fields, tuple)
            or not self.fields
            or any(
                not isinstance(item, FieldMetadata) or not _field_is_valid(item)
                for item in self.fields
            )
            or not isinstance(self.unique_constraints, tuple)
            or any(
                not isinstance(item, UniqueConstraintMetadata)
                or not isinstance(item.name, str)
                or not item.name
                or not isinstance(item.definition, str)
                or not item.definition
                for item in self.unique_constraints
            )
        ):
            raise _schema_error()
        names = tuple(value.name for value in self.fields)
        if names != tuple(sorted(set(names))) or self.unique_constraints != tuple(
            sorted(set(self.unique_constraints), key=_constraint_order)
        ):
            raise _schema_error()

    @classmethod
    def from_model_metadata(
        cls, odoo_major: int, metadata: ModelMetadata
    ) -> CompanyCaptureModelSchema:
        """Normalize the complete metadata actually returned for a model."""
        if any(name != item.name for name, item in metadata.fields.items()):
            raise _schema_error()
        return cls(
            odoo_major,
            metadata.model,
            metadata.description,
            tuple(value for _, value in sorted(metadata.fields.items())),
            tuple(sorted(metadata.unique_constraints, key=_constraint_order)),
        )

    def _payload(self) -> dict[str, object]:
        return {"contract_version": 1, **asdict(self)}

    @property
    def content_hash(self) -> str:
        """Bind the exact deterministic qualified model metadata."""
        return content_hash(self._payload())

    def to_protected_json(self) -> str:
        """Serialize only for protected authenticated evidence storage."""
        return canonical_json(self._payload())

    @classmethod
    def from_protected_json(cls, value: str) -> CompanyCaptureModelSchema:
        """Restore exactly the current typed schema contract, without defaults."""
        try:
            raw = json.loads(value, object_pairs_hook=_unique_json_object)
            if (
                not isinstance(raw, dict)
                or set(raw)
                != {
                    "contract_version",
                    "odoo_major",
                    "model",
                    "description",
                    "fields",
                    "unique_constraints",
                }
                or type(raw["contract_version"]) is not int
                or raw["contract_version"] != 1
                or not isinstance(raw["fields"], list)
                or not isinstance(raw["unique_constraints"], list)
            ):
                raise _schema_error()
            return cls(
                raw["odoo_major"],
                raw["model"],
                raw["description"],
                tuple(_restore_field(item) for item in raw["fields"]),
                tuple(_restore_constraint(item) for item in raw["unique_constraints"]),
            )
        except (TypeError, ValueError, KeyError) as error:
            raise _schema_error() from error

    def to_schema_model(self) -> SchemaModel:
        """Project exact descriptors to the shared matching model surface."""
        return SchemaModel(
            name=self.model,
            label=self.description or self.model,
            fields=tuple(SchemaField(**asdict(value)) for value in self.fields),
            unique_constraints=self.unique_constraints,
        )
