"""Contracts for bounded Odoo-source selection before live record capture.

The persisted selection contains no credentials or numeric Odoo identifiers.
Exact discovery links are held only in protected evidence, separate from the
selection. ``OdooCaptureSelection`` is protected project
evidence rather than a portable export contract; later capture slices bind its
hash to row data and a separately authorized protected origin sidecar.
"""

from __future__ import annotations

import json
import re
from dataclasses import InitVar, dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from .odoo_source_policy import (
    CURRENT_ODOO_SOURCE_POLICY,
    ODOO_SOURCE_POLICY_HASH,
    READABLE_ODOO_SOURCE_POLICY_HASHES,
    capture_field_names_fit_request,
)
from .serialization import canonical_json, content_hash
from .source_binding import OdooSourceBinding, SourceOriginKind

ODOO_CAPTURE_CONTRACT_VERSION = 4
PROTECTED_FILTER_CONTRACT_VERSION = 5
RELATED_CAPTURE_CONTRACT_VERSION = 6
DISCOVERY_OMISSION_CONTRACT_VERSION = 7
MAX_APPROVED_DISCOVERY_OMISSIONS = 100
MAX_ODOO_CAPTURE_ROWS = CURRENT_ODOO_SOURCE_POLICY.max_rows
# Main record types remain deliberately small for a reviewable migration.
# Relationship preservation may add internal linked-only support plans without
# widening those roots, so the complete immutable set has its own larger bound.
MAX_ODOO_CAPTURE_ROOT_DATASETS = 10
MAX_ODOO_CAPTURE_DATASETS = 50
# Each selection binds its approved maximum page size in its own hash.
ODOO_CAPTURE_PAGE_SIZE = CURRENT_ODOO_SOURCE_POLICY.page_size
ODOO_CAPTURE_PAGE_SIZES = (10, 100, ODOO_CAPTURE_PAGE_SIZE)
ODOO_CAPTURE_FIELD_TYPES = frozenset(
    CURRENT_ODOO_SOURCE_POLICY.capture_field_types
)

_DATASET_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
_TECHNICAL_NAME = re.compile(r"[a-z_][a-z0-9_.]{0,127}")
_FIELD_NAME = re.compile(r"[a-z_][a-z0-9_]{0,127}")
_HASH = re.compile(r"sha256:[0-9a-f]{64}")


class OdooCaptureContractError(ValueError):
    """Raised when Odoo-source selection evidence is malformed or widened."""


class OdooCaptureFilterPolicy(StrEnum):
    """Current closed filter choices; arbitrary caller-supplied domains are absent."""

    ALL_MATCHING_RECORDS = "ALL_MATCHING_RECORDS"
    ACTIVE_RECORDS = "ACTIVE_RECORDS"
    ACTIVE_AND_ARCHIVED_RECORDS = "ACTIVE_AND_ARCHIVED_RECORDS"


class OdooCaptureRole(StrEnum):
    ROOT = "ROOT"
    LINKED_ONLY = "LINKED_ONLY"


class OdooCaptureConsistency(StrEnum):
    """Honest native-API consistency level implemented by the next reader slice."""

    KEYSET_HIGH_WATER_INTERVAL = "KEYSET_HIGH_WATER_INTERVAL"


class OdooCaptureFilterOperator(StrEnum):
    """Closed semantic operators translated to Odoo domains by the adapter."""

    EQUALS = "EQUALS"
    IN_SET = "IN_SET"
    ON_OR_AFTER = "ON_OR_AFTER"
    AFTER = "AFTER"
    ON_OR_BEFORE = "ON_OR_BEFORE"
    BEFORE = "BEFORE"


@dataclass(frozen=True, slots=True)
class OdooCaptureFilterClause:
    """One bounded direct-field predicate; no raw domain syntax is accepted."""

    field_name: str
    operator: OdooCaptureFilterOperator
    values: tuple[bool | int | str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "operator", OdooCaptureFilterOperator(self.operator))
        values = tuple(self.values)
        if _FIELD_NAME.fullmatch(self.field_name) is None:
            raise OdooCaptureContractError("Odoo capture filter field is invalid")
        if not values or any(
            not isinstance(value, (bool, int, str)) for value in values
        ):
            raise OdooCaptureContractError("Odoo capture filter value is invalid")
        if self.operator is OdooCaptureFilterOperator.IN_SET:
            if len(values) > CURRENT_ODOO_SOURCE_POLICY.max_filter_set_members:
                raise OdooCaptureContractError(
                    "Odoo capture filter set exceeds the current limit"
                )
        elif len(values) != 1:
            raise OdooCaptureContractError(
                "Odoo capture filter operator requires exactly one value"
            )
        object.__setattr__(self, "values", values)

    def to_dict(self) -> dict[str, object]:
        return {
            "field_name": self.field_name,
            "operator": self.operator.value,
            "values": list(self.values),
        }

    @classmethod
    def from_dict(cls, value: object) -> OdooCaptureFilterClause:
        if not isinstance(value, dict) or set(value) != {
            "field_name",
            "operator",
            "values",
        }:
            raise OdooCaptureContractError(
                "Odoo capture filter clause shape is invalid"
            )
        raw_values = value["values"]
        if not isinstance(raw_values, list):
            raise OdooCaptureContractError("Odoo capture filter values are invalid")
        return cls(
            field_name=str(value["field_name"]),
            operator=OdooCaptureFilterOperator(value["operator"]),
            values=tuple(raw_values),
        )


@dataclass(frozen=True, slots=True, order=True)
class OdooDiscoveryLink:
    """Exact protected source edge for an approved read-only discovery omission."""

    source_model: str
    source_id: int = field(repr=False)
    field_name: str
    relation_model: str
    member_id: int = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not _TECHNICAL_NAME.fullmatch(self.source_model)
            or not _TECHNICAL_NAME.fullmatch(self.relation_model)
            or not _FIELD_NAME.fullmatch(self.field_name)
            or any(type(value) is not int or not 1 <= value <= 2**63 - 1
                   for value in (self.source_id, self.member_id))
        ):
            raise OdooCaptureContractError("Protected Odoo discovery link is invalid")

    def to_dict(self) -> dict[str, str | int]:
        return {
            "source_model": self.source_model, "source_id": self.source_id,
            "field_name": self.field_name, "relation_model": self.relation_model,
            "member_id": self.member_id,
        }

    @classmethod
    def from_dict(cls, payload: object) -> OdooDiscoveryLink:
        _require_exact_keys(payload, {"source_model", "source_id", "field_name", "relation_model", "member_id"})
        if not isinstance(payload, dict):
            raise OdooCaptureContractError("Protected Odoo discovery link is invalid")
        return cls(
            source_model=str(payload["source_model"]), source_id=payload["source_id"],
            field_name=str(payload["field_name"]), relation_model=str(payload["relation_model"]),
            member_id=payload["member_id"],
        )


@dataclass(frozen=True, slots=True)
class OdooCaptureSelection:
    """One immutable, bounded Odoo-source capture plan.

    The browser can save an exact-match direct-field predicate in encrypted
    project evidence. Version 5 binds its ciphertext hash here without storing
    the predicate value. No version accepts an arbitrary Odoo domain.
    """

    selection_id: str
    version: int
    data_version_id: str
    dataset_name: str
    model: str
    field_names: tuple[str, ...]
    filter_clauses: tuple[OdooCaptureFilterClause, ...]
    filter_policy: OdooCaptureFilterPolicy
    max_rows: int
    page_size: int
    consistency: OdooCaptureConsistency
    policy_hash: str
    connection_target_hash: str
    schema_scope_hash: str
    read_principal_hash: str
    read_permission_hash: str
    context_hash: str
    created_at: datetime
    created_by: str
    content_hash: str
    contract_version: int = ODOO_CAPTURE_CONTRACT_VERSION
    protected_filter_artifact_hash: str | None = None
    capture_role: OdooCaptureRole = OdooCaptureRole.ROOT
    protected_discovery_omission_hash: str | None = None
    discovery_omission_count: int = 0
    _calculate_content_hash: InitVar[bool] = False

    def __post_init__(self, _calculate_content_hash: bool) -> None:
        if self.contract_version not in {
            ODOO_CAPTURE_CONTRACT_VERSION,
            PROTECTED_FILTER_CONTRACT_VERSION,
            RELATED_CAPTURE_CONTRACT_VERSION,
            DISCOVERY_OMISSION_CONTRACT_VERSION,
        }:
            raise OdooCaptureContractError(
                "Unsupported Odoo capture selection contract version"
            )
        object.__setattr__(self, "capture_role", OdooCaptureRole(self.capture_role))
        omission_contract = self.contract_version == DISCOVERY_OMISSION_CONTRACT_VERSION
        if self.capture_role is OdooCaptureRole.LINKED_ONLY:
            if (
                self.contract_version not in {RELATED_CAPTURE_CONTRACT_VERSION, DISCOVERY_OMISSION_CONTRACT_VERSION}
                or self.filter_clauses
                or self.protected_filter_artifact_hash is not None
                or self.filter_policy is OdooCaptureFilterPolicy.ACTIVE_RECORDS
            ):
                raise OdooCaptureContractError("Linked-only Odoo capture selection is invalid")
        elif self.contract_version == RELATED_CAPTURE_CONTRACT_VERSION:
            raise OdooCaptureContractError("Linked-only Odoo capture selection is invalid")
        if self.protected_filter_artifact_hash is not None:
            if self.filter_clauses or self.contract_version not in {PROTECTED_FILTER_CONTRACT_VERSION, DISCOVERY_OMISSION_CONTRACT_VERSION}:
                raise OdooCaptureContractError("Protected Odoo filter reference is invalid")
            _require_hash(self.protected_filter_artifact_hash, "protected filter artifact hash")
        elif self.contract_version == PROTECTED_FILTER_CONTRACT_VERSION:
            raise OdooCaptureContractError("Protected Odoo filter reference is invalid")
        if omission_contract:
            if (self.protected_discovery_omission_hash is None
                or type(self.discovery_omission_count) is not int
                or not 1 <= self.discovery_omission_count <= MAX_APPROVED_DISCOVERY_OMISSIONS):
                raise OdooCaptureContractError("Protected Odoo discovery omission reference is invalid")
            _require_hash(self.protected_discovery_omission_hash, "protected discovery omission hash")
        elif self.protected_discovery_omission_hash is not None or self.discovery_omission_count:
            raise OdooCaptureContractError("Odoo discovery omissions require protected evidence")
        for value, label in (
            (self.selection_id, "selection ID"),
            (self.data_version_id, "DataVersion ID"),
        ):
            try:
                UUID(value)
            except (AttributeError, ValueError) as error:
                raise OdooCaptureContractError(
                    f"Odoo capture {label} is invalid"
                ) from error
        if self.version < 1:
            raise OdooCaptureContractError(
                "Odoo capture selection version must be positive"
            )
        if _DATASET_NAME.fullmatch(self.dataset_name) is None:
            raise OdooCaptureContractError("Odoo capture dataset name is invalid")
        if _TECHNICAL_NAME.fullmatch(self.model) is None:
            raise OdooCaptureContractError("Odoo capture model is invalid")
        if (
            not self.field_names
            or self.field_names != tuple(sorted(set(self.field_names)))
            or any(_FIELD_NAME.fullmatch(item) is None for item in self.field_names)
            or "id" in self.field_names
            or "write_date" in self.field_names
        ):
            raise OdooCaptureContractError(
                "Odoo capture fields must be sorted, unique technical "
                "names without protected identity fields"
            )
        if not capture_field_names_fit_request(self.field_names):
            raise OdooCaptureContractError(
                f"The {self.model} field names exceed the Odoo request size limit. "
                "Choose fewer fields before saving this capture plan."
            )
        clauses = tuple(self.filter_clauses)
        if (
            len(clauses) > CURRENT_ODOO_SOURCE_POLICY.max_filter_clauses
            or tuple(sorted(clauses, key=lambda item: item.field_name)) != clauses
            or len({item.field_name for item in clauses}) != len(clauses)
            or any(item.field_name in {"id", "write_date"} for item in clauses)
            or len(
                canonical_json([item.to_dict() for item in clauses]).encode("utf-8")
            )
            > CURRENT_ODOO_SOURCE_POLICY.max_filter_bytes
        ):
            raise OdooCaptureContractError(
                "Odoo capture filters must be sorted, unique, direct, and bounded"
            )
        object.__setattr__(self, "filter_clauses", clauses)
        if not 1 <= self.max_rows <= MAX_ODOO_CAPTURE_ROWS:
            raise OdooCaptureContractError(
                f"Odoo capture row limit must be between 1 and "
                f"{MAX_ODOO_CAPTURE_ROWS}"
            )
        if self.page_size not in ODOO_CAPTURE_PAGE_SIZES:
            raise OdooCaptureContractError(
                "Odoo capture batch size must be 10, 100, or 500 records"
            )
        for value, label in (
            (self.policy_hash, "policy hash"),
            (self.connection_target_hash, "connection target hash"),
            (self.schema_scope_hash, "schema scope hash"),
            (self.read_principal_hash, "read principal hash"),
            (self.read_permission_hash, "read permission hash"),
            (self.context_hash, "context hash"),
        ):
            _require_hash(value, label)
        if self.policy_hash not in READABLE_ODOO_SOURCE_POLICY_HASHES:
            raise OdooCaptureContractError(
                "Odoo capture selection uses an unrecognized source policy"
            )
        if self.created_at.tzinfo is None:
            raise OdooCaptureContractError(
                "Odoo capture creation time must be timezone-aware"
            )
        if not self.created_by.strip() or len(self.created_by) > 256:
            raise OdooCaptureContractError("Odoo capture actor is invalid")
        expected_content_hash = content_hash(self._semantic_dict())
        if _calculate_content_hash:
            if self.content_hash:
                raise OdooCaptureContractError(
                    "New Odoo capture selection already has a content hash"
                )
            object.__setattr__(self, "content_hash", expected_content_hash)
        else:
            _require_hash(self.content_hash, "content hash")
        if self.content_hash != expected_content_hash:
            raise OdooCaptureContractError(
                "Odoo capture selection content hash is invalid"
            )

    @classmethod
    def create(
        cls,
        *,
        selection_id: str,
        version: int,
        data_version_id: str,
        dataset_name: str,
        model: str,
        field_names: tuple[str, ...],
        filter_clauses: tuple[OdooCaptureFilterClause, ...] = (),
        protected_filter_artifact_hash: str | None = None,
        capture_role: OdooCaptureRole = OdooCaptureRole.ROOT,
        filter_policy: OdooCaptureFilterPolicy,
        max_rows: int,
        page_size: int = ODOO_CAPTURE_PAGE_SIZE,
        policy_hash: str = ODOO_SOURCE_POLICY_HASH,
        connection_target_hash: str,
        schema_scope_hash: str,
        read_principal_hash: str,
        read_permission_hash: str,
        context_hash: str,
        created_at: datetime,
        created_by: str,
    ) -> OdooCaptureSelection:
        capture_role = OdooCaptureRole(capture_role)
        return cls(
            selection_id=selection_id,
            version=version,
            data_version_id=data_version_id,
            dataset_name=dataset_name,
            model=model,
            field_names=field_names,
            filter_clauses=filter_clauses,
            protected_filter_artifact_hash=protected_filter_artifact_hash,
            capture_role=capture_role,
            contract_version=(
                RELATED_CAPTURE_CONTRACT_VERSION
                if capture_role is OdooCaptureRole.LINKED_ONLY
                else (
                    PROTECTED_FILTER_CONTRACT_VERSION
                    if protected_filter_artifact_hash is not None
                    else ODOO_CAPTURE_CONTRACT_VERSION
                )
            ),
            filter_policy=filter_policy,
            max_rows=max_rows,
            page_size=page_size,
            consistency=OdooCaptureConsistency.KEYSET_HIGH_WATER_INTERVAL,
            policy_hash=policy_hash,
            connection_target_hash=connection_target_hash,
            schema_scope_hash=schema_scope_hash,
            read_principal_hash=read_principal_hash,
            read_permission_hash=read_permission_hash,
            context_hash=context_hash,
            created_at=created_at,
            created_by=created_by,
            content_hash="",
            _calculate_content_hash=True,
        )

    @property
    def source_binding(self) -> OdooSourceBinding:
        return OdooSourceBinding(
            capture_selection_hash=self.content_hash,
            model=self.model,
            connection_target_hash=self.connection_target_hash,
            schema_scope_hash=self.schema_scope_hash,
            read_principal_hash=self.read_principal_hash,
            read_permission_hash=self.read_permission_hash,
            context_hash=self.context_hash,
            policy_hash=self.policy_hash,
        )

    @property
    def dataset_id(self) -> str:
        """Return the stable project/model slot identity used by later mapping."""

        return odoo_dataset_id(self.data_version_id, self.model)

    @property
    def column_stable_keys(self) -> tuple[str, ...]:
        """Return stable technical column identities in selected-field order."""

        return tuple(
            odoo_column_stable_key(self.model, field_name)
            for field_name in self.field_names
        )

    def _semantic_dict(self) -> dict[str, object]:
        value = {
            "contract_version": self.contract_version,
            "connection_target_hash": self.connection_target_hash,
            "consistency": self.consistency.value,
            "context_hash": self.context_hash,
            "dataset_name": self.dataset_name,
            "field_names": list(self.field_names),
            "filter_clauses": [item.to_dict() for item in self.filter_clauses],
            "filter_policy": self.filter_policy.value,
            "max_rows": self.max_rows,
            "model": self.model,
            "page_size": self.page_size,
            "policy_hash": self.policy_hash,
            "data_version_id": self.data_version_id,
            "read_permission_hash": self.read_permission_hash,
            "read_principal_hash": self.read_principal_hash,
            "schema_scope_hash": self.schema_scope_hash,
            "selection_id": self.selection_id,
            "version": self.version,
        }
        if self.contract_version == PROTECTED_FILTER_CONTRACT_VERSION:
            value["protected_filter_artifact_hash"] = self.protected_filter_artifact_hash
        if self.contract_version in {RELATED_CAPTURE_CONTRACT_VERSION, DISCOVERY_OMISSION_CONTRACT_VERSION}:
            value["capture_role"] = self.capture_role.value
        if self.contract_version == DISCOVERY_OMISSION_CONTRACT_VERSION:
            value["protected_filter_artifact_hash"] = self.protected_filter_artifact_hash
            value["protected_discovery_omission_hash"] = self.protected_discovery_omission_hash
            value["discovery_omission_count"] = self.discovery_omission_count
        return value

    def to_json(self) -> str:
        return canonical_json(
            {
                **self._semantic_dict(),
                "content_hash": self.content_hash,
                "created_at": self.created_at.isoformat(),
                "created_by": self.created_by,
            }
        )

    @classmethod
    def from_json(cls, value: str) -> OdooCaptureSelection:
        try:
            payload = json.loads(value)
            contract_version = int(payload["contract_version"])
            required_keys = {
                "selection_id",
                "version",
                "data_version_id",
                "dataset_name",
                "model",
                "field_names",
                "filter_clauses",
                "filter_policy",
                "max_rows",
                "page_size",
                "consistency",
                "policy_hash",
                "connection_target_hash",
                "schema_scope_hash",
                "read_principal_hash",
                "read_permission_hash",
                "context_hash",
                "created_at",
                "created_by",
                "content_hash",
                "contract_version",
            }
            if contract_version == PROTECTED_FILTER_CONTRACT_VERSION:
                required_keys.add("protected_filter_artifact_hash")
            if contract_version in {RELATED_CAPTURE_CONTRACT_VERSION, DISCOVERY_OMISSION_CONTRACT_VERSION}:
                required_keys.add("capture_role")
            if contract_version == DISCOVERY_OMISSION_CONTRACT_VERSION:
                required_keys.update({"protected_filter_artifact_hash", "protected_discovery_omission_hash", "discovery_omission_count"})
            _require_exact_keys(
                payload,
                required_keys,
            )
            selection = cls(
                selection_id=str(payload["selection_id"]),
                version=int(payload["version"]),
                data_version_id=str(payload["data_version_id"]),
                dataset_name=str(payload["dataset_name"]),
                model=str(payload["model"]),
                field_names=tuple(str(item) for item in payload["field_names"]),
                filter_clauses=tuple(
                    OdooCaptureFilterClause.from_dict(item)
                    for item in payload["filter_clauses"]
                ),
                filter_policy=OdooCaptureFilterPolicy(payload["filter_policy"]),
                max_rows=int(payload["max_rows"]),
                page_size=int(payload["page_size"]),
                consistency=OdooCaptureConsistency(payload["consistency"]),
                policy_hash=str(payload["policy_hash"]),
                connection_target_hash=str(payload["connection_target_hash"]),
                schema_scope_hash=str(payload["schema_scope_hash"]),
                read_principal_hash=str(payload["read_principal_hash"]),
                read_permission_hash=str(payload["read_permission_hash"]),
                context_hash=str(payload["context_hash"]),
                created_at=datetime.fromisoformat(str(payload["created_at"])),
                created_by=str(payload["created_by"]),
                content_hash=str(payload["content_hash"]),
                contract_version=contract_version,
                protected_filter_artifact_hash=payload.get("protected_filter_artifact_hash"),
                capture_role=OdooCaptureRole(payload.get("capture_role", "ROOT")),
                protected_discovery_omission_hash=payload.get("protected_discovery_omission_hash"),
                discovery_omission_count=payload.get("discovery_omission_count", 0),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            if isinstance(error, OdooCaptureContractError):
                raise
            raise OdooCaptureContractError(
                "Odoo capture selection is invalid"
            ) from error
        return selection


def odoo_dataset_id(data_version_id: str, model: str, *, slot: str = "primary") -> str:
    """Derive a stable dataset identity without exposing a numeric Odoo ID."""

    try:
        UUID(data_version_id)
    except (AttributeError, ValueError) as error:
        raise OdooCaptureContractError(
            "Odoo dataset DataVersion ID is invalid"
        ) from error
    if _TECHNICAL_NAME.fullmatch(model) is None or not slot:
        raise OdooCaptureContractError("Odoo dataset binding is invalid")
    digest = content_hash(
        {
            "kind": SourceOriginKind.ODOO.value,
            "model": model,
            "data_version_id": data_version_id,
            "slot": slot,
        }
    ).removeprefix("sha256:")
    return f"dataset:{digest[:24]}"


def odoo_capture_candidate_type(field_type: str) -> str:
    """Map a qualified Odoo scalar to the shared source-column type hint."""
    return {
        "boolean": "boolean",
        "integer": "integer",
        "float": "decimal",
        "date": "date",
        "datetime": "datetime",
        "char": "string",
        "selection": "string",
        "text": "string",
    }[field_type]


def odoo_column_stable_key(model: str, field_name: str) -> str:
    """Derive a stable Odoo column key from technical names, never ordinals."""

    if (
        _TECHNICAL_NAME.fullmatch(model) is None
        or _FIELD_NAME.fullmatch(field_name) is None
    ):
        raise OdooCaptureContractError("Odoo column binding is invalid")
    digest = content_hash(
        {"field": field_name, "kind": SourceOriginKind.ODOO.value, "model": model}
    ).removeprefix("sha256:")
    return f"odoo-column:{digest[:24]}"


def odoo_capture_selection_set_hash(
    selections: tuple[OdooCaptureSelection, ...],
) -> str:
    """Bind the exact current per-model plans without inventing a parent row."""

    ordered = require_consistent_odoo_capture_selection_set(selections)
    return content_hash(
        {
            "kind": "ODOO_CAPTURE_SELECTION_SET",
            "data_version_id": ordered[0].data_version_id,
            "selections": [
                {
                    "model": item.model,
                    "selection_id": item.selection_id,
                    "version": item.version,
                    "content_hash": item.content_hash,
                }
                for item in ordered
            ],
        }
    )


def require_consistent_odoo_capture_selection_set(
    selections: tuple[OdooCaptureSelection, ...],
) -> tuple[OdooCaptureSelection, ...]:
    """Validate and order a capture set without computing a content digest."""

    ordered = tuple(sorted(selections, key=lambda item: item.model))
    if not ordered:
        raise OdooCaptureContractError(
            "Odoo capture selection set must contain at least one record type"
        )
    if len(ordered) > MAX_ODOO_CAPTURE_DATASETS:
        raise OdooCaptureContractError(
            "Odoo capture selection set exceeds the 50-record-type total limit"
        )
    root_count = sum(
        item.capture_role is OdooCaptureRole.ROOT for item in ordered
    )
    if root_count > MAX_ODOO_CAPTURE_ROOT_DATASETS:
        raise OdooCaptureContractError(
            "Odoo capture selection set exceeds the 10-main-record-type limit"
        )
    if (
        len({item.model for item in ordered}) != len(ordered)
        or len({item.dataset_name for item in ordered}) != len(ordered)
        or len({item.data_version_id for item in ordered}) != 1
        or len({item.connection_target_hash for item in ordered}) != 1
        or len({item.schema_scope_hash for item in ordered}) != 1
        or len({item.read_principal_hash for item in ordered}) != 1
        or len({item.read_permission_hash for item in ordered}) != 1
        or len({item.context_hash for item in ordered}) != 1
        or len({item.policy_hash for item in ordered}) != 1
    ):
        raise OdooCaptureContractError(
            "Odoo capture selection set is incomplete or inconsistent"
        )
    return ordered


def _require_hash(value: str, label: str) -> None:
    if _HASH.fullmatch(value) is None:
        raise OdooCaptureContractError(f"Odoo capture {label} is invalid")


def _require_exact_keys(value: object, expected: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != expected:
        raise OdooCaptureContractError(
            "Odoo capture selection fields do not match the current contract"
        )
