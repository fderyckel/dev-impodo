"""Define portable workspace evidence shared by source, Odoo, and Match data.

Layer: domain contracts at the package root.

The types form the handoff from confirmed source structure to frozen datasets,
then to target-bound Odoo schema catalogs and recoverable mapping work. They
are immutable, JSON-serializable, and contain no source rows, credentials, or
numeric Odoo IDs.

See ``docs/architecture/python-code-map.md``,
``docs/developer/contracts/evidence-lifecycle.md``, and
``tests/integration/duckdb/test_workspace.py``.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, cast

from impodo.domain.mapping.contracts import MappingDefinition
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import UniqueConstraintMetadata
from impodo.domain.source_binding import (
    SourceBinding,
    SourceOriginKind,
    source_binding_from_dict,
)

WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION = 2


class SourceDatasetSet(Protocol):
    """Expose dataset shape without inventing an owning workspace identity."""

    @property
    def datasets(self) -> tuple[SourceDataset, ...]: ...


@dataclass(frozen=True, slots=True)
class SourceConfiguration:
    """Confirmed parsing and table choices for one source file catalog."""

    file_id: str
    source_sha256: str
    catalog_hash: str
    encoding: str | None
    delimiter: str | None
    selected_table_keys: tuple[str, ...]
    warnings_acknowledged: bool
    confirmed_at: datetime
    confirmed_by: str

    def to_json(self) -> str:
        """Serialize the complete hash-bound confirmation deterministically."""

        return canonical_json(asdict(self))

    @classmethod
    def from_json(cls, value: str) -> SourceConfiguration:
        """Restore one stored confirmation without reinterpreting its catalog."""

        payload = json.loads(value)
        return cls(
            file_id=str(payload["file_id"]),
            source_sha256=str(payload["source_sha256"]),
            catalog_hash=str(payload["catalog_hash"]),
            encoding=payload["encoding"],
            delimiter=payload["delimiter"],
            selected_table_keys=tuple(payload["selected_table_keys"]),
            warnings_acknowledged=bool(payload["warnings_acknowledged"]),
            confirmed_at=datetime.fromisoformat(payload["confirmed_at"]),
            confirmed_by=str(payload["confirmed_by"]),
        )


@dataclass(frozen=True, slots=True)
class SourceDatasetColumn:
    """Identify one frozen source column independently of its display name.

    ``ordinal`` plus ``stable_key`` are the mapping identity; ``source_name``
    remains human evidence and ``candidate_type`` is inspection guidance, not a
    guaranteed runtime type.
    """

    ordinal: int
    source_name: str
    stable_key: str
    candidate_type: str


@dataclass(frozen=True, slots=True)
class SourceDataset:
    """Bind one dataset and its columns to exact discriminated source evidence."""

    dataset_id: str
    name: str
    source: SourceBinding
    row_count: int
    columns: tuple[SourceDatasetColumn, ...]

    @property
    def origin(self) -> SourceOriginKind:
        return self.source.origin

    @property
    def source_evidence_hash(self) -> str:
        return self.source.source_evidence_hash

    def to_dict(self) -> dict[str, object]:
        return {
            "dataset_id": self.dataset_id,
            "name": self.name,
            "source": self.source.to_dict(),
            "row_count": self.row_count,
            "columns": [asdict(column) for column in self.columns],
        }


@dataclass(frozen=True, slots=True)
class SourceSelection:
    """Freeze the complete source dataset set consumed by later work.

    A new version replaces the current pointer but does not mutate historical
    mappings or runs. ``content_hash`` binds dataset identities, source/catalog
    hashes, parsing choices, row counts, and column contracts.
    """

    selection_id: str
    version: int
    data_version_id: str
    created_at: datetime
    created_by: str
    datasets: tuple[SourceDataset, ...]
    content_hash: str

    @property
    def origins(self) -> frozenset[SourceOriginKind]:
        return frozenset(dataset.origin for dataset in self.datasets)

    def to_json(self) -> str:
        """Serialize the full frozen selection as deterministic portable JSON."""

        return canonical_json(
            {
                "contract_version": WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
                "selection_id": self.selection_id,
                "version": self.version,
                "data_version_id": self.data_version_id,
                "created_at": self.created_at.isoformat(),
                "created_by": self.created_by,
                "datasets": [dataset.to_dict() for dataset in self.datasets],
                "content_hash": self.content_hash,
            }
        )

    @classmethod
    def from_json(cls, value: str) -> SourceSelection:
        """Restore a frozen selection without reopening source artifacts."""

        payload = json.loads(value)
        payload = _require_exact_fields(
            payload,
            {
                "contract_version",
                "selection_id",
                "version",
                "data_version_id",
                "created_at",
                "created_by",
                "datasets",
                "content_hash",
            },
            "source selection",
        )
        if (
            payload["contract_version"]
            != WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION
        ):
            raise ValueError("Stored source selection uses an unsupported contract")
        datasets = tuple(
            _source_dataset_from_dict(item) for item in payload["datasets"]
        )
        return cls(
            selection_id=payload["selection_id"],
            version=int(payload["version"]),
            data_version_id=payload["data_version_id"],
            created_at=datetime.fromisoformat(payload["created_at"]),
            created_by=payload["created_by"],
            datasets=datasets,
            content_hash=payload["content_hash"],
        )


def canonical_mapping_source_selection(
    selection: SourceSelection,
) -> SourceSelection:
    """Project a frozen selection into stable mapping dataset identity order."""

    datasets = tuple(sorted(selection.datasets, key=lambda item: item.dataset_id))
    return replace(
        selection,
        datasets=datasets,
        content_hash=content_hash(
            {
                "contract_version": WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
                "datasets": [item.to_dict() for item in datasets],
                "data_version_id": selection.data_version_id,
                "version": selection.version,
            }
        ),
    )


def _source_dataset_from_dict(value: object) -> SourceDataset:
    value = _require_exact_fields(
        value,
        {"dataset_id", "name", "source", "row_count", "columns"},
        "source dataset",
    )
    return SourceDataset(
        dataset_id=value["dataset_id"],
        name=value["name"],
        source=source_binding_from_dict(value["source"]),
        row_count=int(value["row_count"]),
        columns=tuple(_source_column_from_dict(item) for item in value["columns"]),
    )


def _source_column_from_dict(value: object) -> SourceDatasetColumn:
    value = _require_exact_fields(
        value,
        {"ordinal", "source_name", "stable_key", "candidate_type"},
        "source column",
    )
    return SourceDatasetColumn(
        ordinal=int(value["ordinal"]),
        source_name=value["source_name"],
        stable_key=value["stable_key"],
        candidate_type=value["candidate_type"],
    )


def _require_exact_fields(
    value: object,
    expected: set[str],
    label: str,
) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"Stored {label} does not match the current contract")
    return cast(dict[str, Any], value)


@dataclass(frozen=True, slots=True)
class SchemaField:
    """Describe one captured Odoo field needed for mapping and validation."""

    name: str
    label: str
    type: str
    required: bool
    readonly: bool
    relation: str | None
    relation_field: str | None
    selection: tuple[tuple[str, str], ...]
    stored: bool | None = None
    computed: bool | None = None
    has_inverse: bool | None = None
    related: bool | None = None
    translated: bool | None = None
    company_dependent: bool | None = None
    searchable: bool | None = None
    sortable: bool | None = None
    exportable: bool | None = None
    digits: tuple[int, int] | None = None
    currency_field: str | None = None
    create_default_present: bool = False
    create_default_value: bool | int | float | str | None = None


@dataclass(frozen=True, slots=True)
class SchemaModel:
    """Describe one permitted Odoo model and its captured field surface."""

    name: str
    label: str
    fields: tuple[SchemaField, ...]
    unique_constraints: tuple[UniqueConstraintMetadata, ...] = ()


@dataclass(frozen=True, slots=True)
class OdooModelSummary:
    """One concrete, persistent model advertised by the connected Odoo."""

    name: str
    label: str
    modules: tuple[str, ...]
    state: str


@dataclass(frozen=True, slots=True)
class OdooModelCatalog:
    """Lightweight model choices discovered from one exact Odoo target."""

    workspace_id: str
    connection_target_hash: str
    policy_hash: str
    captured_at: datetime
    captured_by: str
    connection_mode: str
    database: str
    odoo_version: str
    models: tuple[OdooModelSummary, ...]
    content_hash: str
    read_credential_binding_hash: str
    read_principal_hash: str
    read_permission_hash: str
    read_context_hash: str

    def to_json(self) -> str:
        """Serialize the target-bound persistent-model choices."""

        return canonical_json(
            {
                "contract_version": WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
                **asdict(self),
            }
        )

    @classmethod
    def from_json(cls, value: str) -> OdooModelCatalog:
        """Restore model choices without contacting the target again."""

        payload = json.loads(value)
        if (
            payload.pop("contract_version", None)
            != WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION
        ):
            raise ValueError("Stored Odoo model catalogue uses an unsupported contract")
        return cls(
            workspace_id=payload["workspace_id"],
            connection_target_hash=payload["connection_target_hash"],
            policy_hash=payload["policy_hash"],
            captured_at=datetime.fromisoformat(payload["captured_at"]),
            captured_by=payload["captured_by"],
            connection_mode=payload["connection_mode"],
            database=payload["database"],
            odoo_version=payload["odoo_version"],
            models=tuple(
                OdooModelSummary(
                    name=model["name"],
                    label=model["label"],
                    modules=tuple(model["modules"]),
                    state=model["state"],
                )
                for model in payload["models"]
            ),
            content_hash=payload["content_hash"],
            read_credential_binding_hash=payload["read_credential_binding_hash"],
            read_principal_hash=payload["read_principal_hash"],
            read_permission_hash=payload["read_permission_hash"],
            read_context_hash=payload["read_context_hash"],
        )


class SchemaOrigin(StrEnum):
    """How the current schema catalog was obtained."""

    LIVE_API = "LIVE_API"
    LOCAL_MANUAL = "LOCAL_MANUAL"
    HISTORICAL_SEED = "HISTORICAL_SEED"


@dataclass(frozen=True, slots=True)
class OdooSchemaChange:
    """Describe one bounded, data-manager-visible schema difference."""

    kind: str
    model_name: str
    model_label: str
    field_name: str | None
    field_label: str | None
    description: str


@dataclass(frozen=True, slots=True)
class OdooSchemaRefreshCandidate:
    """Hold checked Odoo details that are not current until confirmation."""

    candidate_id: str
    checked_at: datetime
    checked_by: str
    expected_current_content_hash: str
    semantic_hash: str
    connection_target_hash: str
    policy_hash: str
    connection_mode: str
    database: str
    odoo_version: str
    models: tuple[SchemaModel, ...]
    content_hash: str
    origin: SchemaOrigin
    read_credential_binding_hash: str
    read_principal_hash: str
    read_permission_hash: str
    read_context_hash: str
    change_count: int
    changes: tuple[OdooSchemaChange, ...]


@dataclass(frozen=True, slots=True)
class OdooSchemaCatalog:
    """Hold the exact permitted-model Odoo schema captured for mapping.

    ``connection_target_hash`` binds the configured endpoint/database identity;
    ``content_hash`` binds the governed schema capture and remains stable when
    only supplemental create-default evidence is refreshed. ``origin``
    distinguishes authenticated/live evidence from an explicitly unverified
    local draft that cannot support submission.
    """

    workspace_id: str
    policy_hash: str
    captured_at: datetime
    captured_by: str
    connection_mode: str
    database: str
    odoo_version: str
    models: tuple[SchemaModel, ...]
    content_hash: str
    origin: SchemaOrigin
    read_credential_binding_hash: str
    read_principal_hash: str
    read_permission_hash: str
    read_context_hash: str
    connection_target_hash: str
    last_checked_at: datetime | None = None
    last_checked_by: str | None = None
    pending_refresh: OdooSchemaRefreshCandidate | None = None

    def to_json(self) -> str:
        """Serialize the complete captured schema and provenance deterministically."""

        return canonical_json(
            {
                "contract_version": WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
                **asdict(self),
            }
        )

    @classmethod
    def from_json(cls, value: str) -> OdooSchemaCatalog:
        """Restore captured metadata without making another Odoo request."""

        payload = json.loads(value)
        if (
            payload.pop("contract_version", None)
            != WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION
        ):
            raise ValueError("Stored Odoo schema uses an unsupported contract")
        pending_payload = payload.get("pending_refresh")
        return cls(
            workspace_id=payload["workspace_id"],
            policy_hash=payload["policy_hash"],
            captured_at=datetime.fromisoformat(payload["captured_at"]),
            captured_by=payload["captured_by"],
            connection_mode=payload["connection_mode"],
            database=payload["database"],
            odoo_version=payload["odoo_version"],
            models=_schema_models_from_payload(payload["models"]),
            content_hash=payload["content_hash"],
            origin=SchemaOrigin(payload["origin"]),
            read_credential_binding_hash=payload["read_credential_binding_hash"],
            read_principal_hash=payload["read_principal_hash"],
            read_permission_hash=payload["read_permission_hash"],
            read_context_hash=payload["read_context_hash"],
            connection_target_hash=payload["connection_target_hash"],
            last_checked_at=(
                datetime.fromisoformat(payload["last_checked_at"])
                if payload.get("last_checked_at")
                else None
            ),
            last_checked_by=payload.get("last_checked_by"),
            pending_refresh=(
                _schema_refresh_candidate_from_payload(pending_payload)
                if pending_payload is not None
                else None
            ),
        )


def _schema_models_from_payload(value: object) -> tuple[SchemaModel, ...]:
    if not isinstance(value, list):
        raise TypeError("Stored Odoo schema models are invalid")
    return tuple(_schema_model_from_payload(model) for model in value)


def _schema_model_from_payload(value: object) -> SchemaModel:
    if not isinstance(value, dict):
        raise TypeError("Stored Odoo schema model is invalid")
    return SchemaModel(
        name=str(value["name"]),
        label=str(value["label"]),
        fields=tuple(
            _schema_field_from_payload(field) for field in value["fields"]
        ),
        unique_constraints=tuple(
            UniqueConstraintMetadata(
                name=str(item["name"]),
                definition=str(item["definition"]),
            )
            for item in value["unique_constraints"]
        ),
    )


def _schema_field_from_payload(value: object) -> SchemaField:
    if not isinstance(value, dict):
        raise TypeError("Stored Odoo schema field is invalid")
    raw_digits = value.get("digits")
    if raw_digits is None:
        digits = None
    elif isinstance(raw_digits, (list, tuple)) and len(raw_digits) == 2:
        digits = (int(raw_digits[0]), int(raw_digits[1]))
    else:
        raise TypeError("Stored Odoo schema field precision is invalid")
    return SchemaField(
        name=str(value["name"]),
        label=str(value["label"]),
        type=str(value["type"]),
        required=bool(value["required"]),
        readonly=bool(value["readonly"]),
        relation=value["relation"],
        relation_field=value["relation_field"],
        selection=tuple(tuple(item) for item in value["selection"]),
        stored=_optional_bool(value.get("stored")),
        computed=_optional_bool(value.get("computed")),
        has_inverse=_optional_bool(value.get("has_inverse")),
        related=_optional_bool(value.get("related")),
        translated=_optional_bool(value.get("translated")),
        company_dependent=_optional_bool(value.get("company_dependent")),
        searchable=_optional_bool(value.get("searchable")),
        sortable=_optional_bool(value.get("sortable")),
        exportable=_optional_bool(value.get("exportable")),
        digits=digits,
        currency_field=(
            str(value["currency_field"])
            if value.get("currency_field") is not None
            else None
        ),
        create_default_present=bool(value.get("create_default_present", False)),
        create_default_value=_create_default_from_payload(
            value.get("create_default_value")
        ),
    )


def _schema_refresh_candidate_from_payload(
    value: object,
) -> OdooSchemaRefreshCandidate:
    if not isinstance(value, dict):
        raise TypeError("Stored Odoo schema refresh candidate is invalid")
    return OdooSchemaRefreshCandidate(
        candidate_id=str(value["candidate_id"]),
        checked_at=datetime.fromisoformat(value["checked_at"]),
        checked_by=str(value["checked_by"]),
        expected_current_content_hash=str(value["expected_current_content_hash"]),
        semantic_hash=str(value["semantic_hash"]),
        connection_target_hash=str(value["connection_target_hash"]),
        policy_hash=str(value["policy_hash"]),
        connection_mode=str(value["connection_mode"]),
        database=str(value["database"]),
        odoo_version=str(value["odoo_version"]),
        models=_schema_models_from_payload(value["models"]),
        content_hash=str(value["content_hash"]),
        origin=SchemaOrigin(value["origin"]),
        read_credential_binding_hash=str(value["read_credential_binding_hash"]),
        read_principal_hash=str(value["read_principal_hash"]),
        read_permission_hash=str(value["read_permission_hash"]),
        read_context_hash=str(value["read_context_hash"]),
        change_count=int(value["change_count"]),
        changes=tuple(
            OdooSchemaChange(
                kind=str(item["kind"]),
                model_name=str(item["model_name"]),
                model_label=str(item["model_label"]),
                field_name=(
                    str(item["field_name"])
                    if item["field_name"] is not None
                    else None
                ),
                field_label=(
                    str(item["field_label"])
                    if item["field_label"] is not None
                    else None
                ),
                description=str(item["description"]),
            )
            for item in value["changes"]
        ),
    )


def _optional_bool(value: object) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise TypeError("Stored schema boolean metadata is invalid")
    return value


def _create_default_from_payload(
    value: object,
) -> bool | int | float | str | None:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise ValueError("Stored Odoo create default is invalid")


@dataclass(frozen=True, slots=True)
class MappingWorkingDraft:
    """Recoverable, potentially incomplete browser mapping state."""

    mapping_id: str
    version: int
    workspace_id: str
    base_mapping_version: int | None
    definition: MappingDefinition
    updated_at: datetime
    updated_by: str

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError("Working-draft version must be positive")
        if self.definition.mapping_id != self.mapping_id:
            raise ValueError("Working draft and definition IDs do not match")

    @property
    def content_hash(self) -> str:
        """Return the definition hash; editor metadata is not semantic content."""

        return self.definition.content_hash

    def to_json(self) -> str:
        """Serialize recoverable editor state with its semantic content hash."""

        return canonical_json(
            {
                "contract_version": WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
                "mapping_id": self.mapping_id,
                "version": self.version,
                "workspace_id": self.workspace_id,
                "base_mapping_version": self.base_mapping_version,
                "definition": self.definition.to_dict(),
                "content_hash": self.content_hash,
                "updated_at": self.updated_at.isoformat(),
                "updated_by": self.updated_by,
            }
        )

    @classmethod
    def from_json(cls, value: str) -> MappingWorkingDraft:
        """Restore editor state and reject a tampered definition hash."""

        payload = json.loads(value)
        if (
            payload.get("contract_version")
            != WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION
        ):
            raise ValueError("Stored mapping draft uses an unsupported contract")
        definition = MappingDefinition.from_dict(payload["definition"])
        if payload.get("content_hash") != definition.content_hash:
            raise ValueError("Working-draft content hash is invalid")
        return cls(
            mapping_id=str(payload["mapping_id"]),
            version=int(payload["version"]),
            workspace_id=str(payload["workspace_id"]),
            base_mapping_version=(
                int(payload["base_mapping_version"])
                if payload.get("base_mapping_version") is not None
                else None
            ),
            definition=definition,
            updated_at=datetime.fromisoformat(payload["updated_at"]),
            updated_by=str(payload["updated_by"]),
        )
