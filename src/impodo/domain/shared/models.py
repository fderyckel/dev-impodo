"""Target-independent domain values and deterministic serialization.

These dataclasses form the boundaries between source preparation, reference
resolution, comparison, and reporting. Portable source-side objects use
business keys instead of numeric Odoo IDs. `TargetRecord` is the deliberate
exception: it represents a target-database-specific snapshot and must be
converted before entering the portable manifest.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import (
    Iterable as IterableABC,
)
from collections.abc import Mapping
from collections.abc import (
    Mapping as MappingABC,
)
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
from typing import Any

ScalarValue = str | int | Decimal | bool | date | datetime | None


class Classification(StrEnum):
    """Possible read-only conclusions for one import candidate."""

    CREATE = "CREATE"
    UPDATE = "UPDATE"
    UNCHANGED = "UNCHANGED"
    AMBIGUOUS = "AMBIGUOUS"
    BLOCKED = "BLOCKED"


class Severity(StrEnum):
    """Whether an issue permits comparison to continue."""

    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Issue:
    """Structured validation or resolution evidence.

    `affected_count` permits repeated row-level causes to be grouped for the
    report while preserving the business impact.
    """

    code: str
    message: str
    severity: Severity = Severity.ERROR
    dataset: str | None = None
    row: int | None = None
    field: str | None = None
    affected_count: int = 1

    @property
    def blocking(self) -> bool:
        """Return whether this issue prevents a safe candidate conclusion."""

        return self.severity == Severity.ERROR


@dataclass(frozen=True, slots=True)
class InvalidPreparedValue:
    """Internal row-local rule failure passed into source preparation."""

    code: str
    message: str


@dataclass(frozen=True, slots=True)
class LogicalReference:
    """A portable reference intent awaiting resolution."""

    origin: str
    key: tuple[ScalarValue, ...]
    dataset: str | None = None
    model: str | None = None
    target_fields: tuple[str, ...] = ()
    target_scope_fields: tuple[str, ...] = ()
    scope: tuple[ScalarValue, ...] = ()
    incoming_key: tuple[ScalarValue, ...] | None = None


@dataclass(frozen=True, slots=True)
class BusinessReference:
    """A portable resolved relationship expressed through a governed key."""

    model: str
    key: tuple[ScalarValue | BusinessReference, ...]
    scope: tuple[ScalarValue | BusinessReference, ...] = ()
    target_fields: tuple[str, ...] = ()
    target_scope_fields: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PreparedRecord:
    """Canonical source candidate before/after symbolic resolution.

    `source.py` creates the record with `LogicalReference` values. `engine.py`
    returns a replaced copy containing `BusinessReference` values wherever
    resolution succeeded. Numeric target IDs never belong in this contract.
    """

    dataset: str
    source_row: int
    target_model: str
    source_identity: tuple[ScalarValue, ...]
    target_identity: tuple[ScalarValue | LogicalReference | BusinessReference, ...]
    target_scope: tuple[ScalarValue | LogicalReference | BusinessReference, ...]
    scalar_values: Mapping[str, ScalarValue]
    references: Mapping[
        str,
        LogicalReference
        | BusinessReference
        | tuple[LogicalReference | BusinessReference, ...]
        | None,
    ]
    source_trace_id: str = ""
    issues: tuple[Issue, ...] = ()

    @classmethod
    def from_canonicalized_values(
        cls,
        *,
        dataset: str,
        source_row: int,
        target_model: str,
        source_identity: tuple[ScalarValue, ...],
        target_identity: tuple[
            ScalarValue | LogicalReference | BusinessReference, ...
        ],
        target_scope: tuple[
            ScalarValue | LogicalReference | BusinessReference, ...
        ],
        scalar_values: Mapping[str, ScalarValue],
        references: Mapping[
            str,
            LogicalReference
            | BusinessReference
            | tuple[LogicalReference | BusinessReference, ...]
            | None,
        ],
        source_trace_id: str,
        issues: tuple[Issue, ...],
    ) -> PreparedRecord:
        """Build trusted typed output without invoking the generic parser again.

        Only a parity-proven transformation backend may call this constructor.
        It is intentionally allocation-only: validation and issue semantics must
        already have been applied by the compiled transformation program.
        """

        return cls(
            dataset=dataset,
            source_row=source_row,
            target_model=target_model,
            source_identity=source_identity,
            target_identity=target_identity,
            target_scope=target_scope,
            scalar_values=scalar_values,
            references=references,
            source_trace_id=source_trace_id,
            issues=issues,
        )

    @property
    def blocked(self) -> bool:
        """Return whether any attached issue has error severity."""

        return any(issue.blocking for issue in self.issues)


@dataclass(frozen=True, slots=True)
class TargetRecord:
    """Environment-specific record captured from an Odoo snapshot."""

    model: str
    odoo_id: int
    values: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class TargetFingerprint:
    """Non-secret evidence identifying one exact Odoo target capture."""

    target_hash: str
    connection_mode: str
    database: str
    odoo_version: str
    snapshot_timestamp: str
    module_versions: Mapping[str, str] = field(default_factory=dict)

    def portable_dict(self) -> dict[str, Any]:
        """Return a deterministically ordered JSON-compatible representation."""

        return {
            "target_hash": self.target_hash,
            "connection_mode": self.connection_mode,
            "database": self.database,
            "odoo_version": self.odoo_version,
            "snapshot_timestamp": self.snapshot_timestamp,
            "module_versions": dict(sorted(self.module_versions.items())),
        }


@dataclass(frozen=True, slots=True)
class OdooReadIdentity:
    """Non-secret hashes from one narrow authenticated read-identity probe.

    Raw Odoo user, group, and company identifiers are used only while building
    these hashes at the connector boundary. They do not enter this contract.
    ``permission_hash`` records the directly observed group membership and
    model-level read results; it is not a complete fingerprint of every Odoo
    ACL or record-rule definition.
    """

    target_hash: str
    principal_hash: str
    permission_hash: str
    context_hash: str
    readable_models: tuple[str, ...]
    observed_at: str


@dataclass(frozen=True, slots=True)
class ProtectedOdooReadContext:
    """Ephemeral company scope needed to reproduce one governed read.

    This value is never serialized into portable workspace contracts.  The
    persisted schema and selection retain only ``OdooReadIdentity.context_hash``.
    Presentation preferences such as language and timezone deliberately do not
    belong to this protected identity.
    """

    primary_company_id: int
    allowed_company_ids: tuple[int, ...]

    def __post_init__(self) -> None:
        companies = tuple(self.allowed_company_ids)
        if (
            self.primary_company_id <= 0
            or not companies
            or companies[0] != self.primary_company_id
            or len(companies) != len(set(companies))
            or any(value <= 0 for value in companies)
        ):
            raise ValueError("Protected Odoo read context is invalid")
        object.__setattr__(self, "allowed_company_ids", companies)


@dataclass(frozen=True, slots=True)
class OdooWriteIdentity:
    """Non-secret hashes from one closed write/read-back identity probe.

    The probe proves model-level read access for every model in the reviewed
    API scope and model-level write access only for models with reviewed write
    fields. It does not perform a write or claim record-rule access to a
    particular record.
    """

    target_hash: str
    principal_hash: str
    permission_hash: str
    context_hash: str
    readable_models: tuple[str, ...]
    writable_models: tuple[str, ...]
    observed_at: str


def same_odoo_selection_options(
    previous: tuple[tuple[str, str], ...],
    observed: tuple[tuple[str, str], ...],
) -> bool:
    """Compare choice codes and labels independently of their presentation order."""
    return Counter(previous) == Counter(observed)


@dataclass(frozen=True, slots=True)
class FieldMetadata:
    """Captured Odoo field shape needed to validate a mapping."""

    name: str
    type: str
    label: str = ""
    required: bool = False
    readonly: bool = False
    relation: str | None = None
    relation_field: str | None = None
    selection: tuple[tuple[str, str], ...] = ()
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


@dataclass(frozen=True, slots=True)
class UniqueConstraintMetadata:
    """One Odoo-declared database uniqueness rule for a model."""

    name: str
    definition: str


@dataclass(frozen=True, slots=True)
class ModelMetadata:
    """Captured metadata for one permitted Odoo model."""

    model: str
    description: str | None
    fields: Mapping[str, FieldMetadata]
    unique_constraints: tuple[UniqueConstraintMetadata, ...] = ()


@dataclass(frozen=True, slots=True)
class FieldDifference:
    """One material existing-versus-proposed field comparison."""

    dataset: str
    business_identity: tuple[Any, ...]
    business_scope: tuple[Any, ...]
    field: str
    existing: Any
    proposed: Any
    comparison_rule: str
    material: bool = True


@dataclass(frozen=True, slots=True)
class Decision:
    """Final preflight conclusion and evidence for one prepared source row."""

    dataset: str
    source_row: int
    business_identity: tuple[Any, ...]
    business_scope: tuple[Any, ...]
    classification: Classification
    target_match_count: int
    target_binding_hash: str = ""
    source_trace_id: str = ""
    differences: tuple[FieldDifference, ...] = ()
    issues: tuple[Issue, ...] = ()


@dataclass(frozen=True, slots=True)
class ReferenceResolution:
    """Grouped-ready evidence for one attempted symbolic relationship."""

    dataset: str
    field: str
    reference: LogicalReference
    status: str
    match_count: int
    target_binding_hash: str = ""
    affected_count: int = 1
    resolved_target: BusinessReference | None = None


@dataclass(frozen=True, slots=True)
class PreflightResult:
    """Canonical result from which JSON and workbook reports are generated."""

    profile_id: str
    source_hashes: Mapping[str, str]
    fingerprint: TargetFingerprint
    metadata_snapshot_hash: str | None
    record_snapshot_hash: str | None
    decisions: tuple[Decision, ...]
    reference_resolutions: tuple[ReferenceResolution, ...]
    issues: tuple[Issue, ...]
    metadata_coverage: tuple[Mapping[str, Any], ...] = ()
    _semantic_hash_cache: str = field(
        default="",
        init=False,
        repr=False,
        compare=False,
    )

    @property
    def counts(self) -> dict[str, int]:
        """Count decisions by every classification, including zero counts."""

        return {
            classification.value: sum(
                1
                for decision in self.decisions
                if decision.classification == classification
            )
            for classification in Classification
        }

    @property
    def semantic_hash(self) -> str:
        """Hash the complete portable result payload excluding the hash itself."""

        cached = self._semantic_hash_cache
        if cached:
            return cached
        payload = self.to_portable_dict(include_hash=False)
        value = "sha256:" + sha256(canonical_json_bytes(payload)).hexdigest()
        object.__setattr__(self, "_semantic_hash_cache", value)
        return value

    def to_portable_dict(self, *, include_hash: bool = True) -> dict[str, Any]:
        """Serialize the result deterministically for manifests and hashing.

        Typed decimals/dates, business references, ordered evidence, and sorted
        mappings are preserved. A final recursive guard rejects numeric Odoo
        identifiers from the portable artifact.
        """

        payload: dict[str, Any] = {
            "engine": {"name": "impodo"},
            "profile": {"id": self.profile_id},
            "source_hashes": dict(sorted(self.source_hashes.items())),
            "snapshot_hashes": {
                "metadata": self.metadata_snapshot_hash,
                "records": self.record_snapshot_hash,
            },
            "target": self.fingerprint.portable_dict(),
            "summary": self.counts,
            "decisions": [
                {
                    "dataset": decision.dataset,
                    "source_row": decision.source_row,
                    "source_trace_id": decision.source_trace_id,
                    "business_identity": portable_value(decision.business_identity),
                    "business_scope": portable_value(decision.business_scope),
                    "classification": decision.classification.value,
                    "target_match_count": decision.target_match_count,
                    "target_binding_hash": decision.target_binding_hash,
                    "differences": [
                        {
                            "dataset": difference.dataset,
                            "business_identity": portable_value(
                                difference.business_identity
                            ),
                            "business_scope": portable_value(
                                difference.business_scope
                            ),
                            "field": difference.field,
                            "existing": portable_value(difference.existing),
                            "proposed": portable_value(difference.proposed),
                            "comparison_rule": difference.comparison_rule,
                            "material": difference.material,
                        }
                        for difference in decision.differences
                    ],
                    "issues": [portable_issue(issue) for issue in decision.issues],
                }
                for decision in self.decisions
            ],
            "reference_resolutions": [
                {
                    "dataset": resolution.dataset,
                    "field": resolution.field,
                    "reference": portable_value(resolution.reference),
                    "status": resolution.status,
                    "match_count": resolution.match_count,
                    "target_binding_hash": resolution.target_binding_hash,
                    "affected_count": resolution.affected_count,
                    **(
                        {"resolved_target": portable_value(resolution.resolved_target)}
                        if resolution.resolved_target is not None
                        else {}
                    ),
                }
                for resolution in self.reference_resolutions
            ],
            "source_issues": [portable_issue(issue) for issue in self.issues],
            "metadata_coverage": [dict(item) for item in self.metadata_coverage],
        }
        if include_hash:
            payload["semantic_hash"] = self.semantic_hash
        assert_no_numeric_odoo_ids(payload)
        return payload


def portable_issue(issue: Issue) -> dict[str, Any]:
    """Convert structured issue evidence to JSON-compatible primitives."""

    return {
        "code": issue.code,
        "message": issue.message,
        "severity": issue.severity.value,
        "dataset": issue.dataset,
        "row": issue.row,
        "field": issue.field,
        "affected_count": issue.affected_count,
    }


def portable_value(value: Any) -> Any:
    """Recursively serialize typed and portable domain values.

    Decimals never pass through binary floating point, datetimes become UTC,
    sets receive canonical ordering, and business references retain keys and
    scope instead of target IDs.
    """

    if isinstance(value, Decimal):
        return {"type": "decimal", "value": format(value, "f")}
    if isinstance(value, datetime):
        normalized = value
        if normalized.tzinfo is None:
            normalized = normalized.replace(tzinfo=UTC)
        normalized = normalized.astimezone(UTC)
        return {
            "type": "datetime",
            "value": normalized.isoformat().replace("+00:00", "Z"),
        }
    if isinstance(value, date):
        return {"type": "date", "value": value.isoformat()}
    if isinstance(value, BusinessReference):
        reference = {
            "model": value.model,
            "key": portable_value(value.key),
            "scope": portable_value(value.scope),
        }
        if value.target_fields:
            reference["target_fields"] = list(value.target_fields)
        if value.target_scope_fields:
            reference["target_scope_fields"] = list(value.target_scope_fields)
        return reference
    if isinstance(value, LogicalReference):
        result: dict[str, Any] = {
            "origin": value.origin,
            "key": portable_value(value.key),
            "scope": portable_value(value.scope),
        }
        if value.dataset is not None:
            result["dataset"] = value.dataset
        if value.model is not None:
            result["model"] = value.model
        if value.target_fields:
            result["target_fields"] = list(value.target_fields)
        if value.target_scope_fields:
            result["target_scope_fields"] = list(value.target_scope_fields)
        if value.incoming_key is not None:
            result["incoming_key"] = portable_value(value.incoming_key)
        return result
    if isinstance(value, tuple):
        return [portable_value(item) for item in value]
    if isinstance(value, list):
        return [portable_value(item) for item in value]
    if isinstance(value, set | frozenset):
        rendered = [portable_value(item) for item in value]
        return sorted(rendered, key=canonical_json_text)
    if isinstance(value, MappingABC):
        return {
            str(key): portable_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    return value


def restore_portable_value(value: Any) -> Any:
    """Losslessly restore values emitted by :func:`portable_value`.

    Portable collections are restored as tuples because every collection in
    the prepared-record boundary is immutable.  Mapping shapes are recognized
    as references only when their complete key set matches the governed
    reference contracts; ordinary mappings remain ordinary mappings.
    """

    if isinstance(value, list):
        return tuple(restore_portable_value(item) for item in value)
    if not isinstance(value, MappingABC):
        return value

    keys = frozenset(str(key) for key in value)
    if keys == {"type", "value"}:
        value_type = str(value["type"])
        raw = str(value["value"])
        if value_type == "decimal":
            return Decimal(raw)
        if value_type == "date":
            return date.fromisoformat(raw)
        if value_type == "datetime":
            parsed = datetime.fromisoformat(raw)
            if parsed.tzinfo is None:
                raise ValueError("portable datetime must include a timezone")
            return parsed.astimezone(UTC)
        raise ValueError(f"unsupported portable value type: {value_type}")

    logical_keys = {"origin", "key", "scope"}
    if logical_keys.issubset(keys) and keys.issubset(
        logical_keys
        | {
            "dataset",
            "model",
            "target_fields",
            "target_scope_fields",
            "incoming_key",
        }
    ):
        restored_key = restore_portable_value(value["key"])
        restored_scope = restore_portable_value(value["scope"])
        if not isinstance(restored_key, tuple) or not isinstance(
            restored_scope, tuple
        ):
            raise ValueError("portable logical reference is invalid")
        target_fields = restore_portable_value(value.get("target_fields", ()))
        target_scope_fields = restore_portable_value(
            value.get("target_scope_fields", ())
        )
        if not isinstance(target_fields, tuple) or not isinstance(
            target_scope_fields, tuple
        ):
            raise ValueError("portable logical reference fields are invalid")
        incoming_key = restore_portable_value(value.get("incoming_key"))
        if incoming_key is not None and not isinstance(incoming_key, tuple):
            raise ValueError("portable incoming reference key is invalid")
        return LogicalReference(
            origin=str(value["origin"]),
            key=restored_key,
            dataset=(str(value["dataset"]) if value.get("dataset") else None),
            model=(str(value["model"]) if value.get("model") else None),
            target_fields=tuple(str(item) for item in target_fields),
            target_scope_fields=tuple(
                str(item) for item in target_scope_fields
            ),
            scope=restored_scope,
            incoming_key=incoming_key,
        )

    business_keys = {"model", "key", "scope"}
    if business_keys <= keys <= business_keys | {"target_fields", "target_scope_fields"}:
        restored_key = restore_portable_value(value["key"])
        restored_scope = restore_portable_value(value["scope"])
        if not isinstance(restored_key, tuple) or not isinstance(
            restored_scope, tuple
        ):
            raise ValueError("portable business reference is invalid")
        return BusinessReference(
            model=str(value["model"]),
            key=restored_key,
            scope=restored_scope,
            target_fields=tuple(str(field) for field in value.get("target_fields", ())),
            target_scope_fields=tuple(str(field) for field in value.get("target_scope_fields", ())),
        )

    return {
        str(key): restore_portable_value(item)
        for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
    }


def canonical_json_text(value: Any) -> str:
    """Return stable compact JSON text used for ordering and hashing."""

    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def canonical_json_bytes(value: Any) -> bytes:
    """Return UTF-8 bytes of `canonical_json_text`."""

    return canonical_json_text(value).encode("utf-8")


def target_identity_hash(
    *,
    connection_mode: str,
    base_url: str,
    database: str,
) -> str:
    """Bind evidence to one connection mode, endpoint, and database."""

    payload = {
        "connection_mode": connection_mode.strip().upper(),
        "base_url": base_url.strip().rstrip("/"),
        "database": database.strip(),
    }
    return "sha256:" + sha256(canonical_json_bytes(payload)).hexdigest()


def target_record_binding_hash(model: str, identifier: int) -> str:
    """Return a portable opaque binding for one target model and record.

    The numeric identifier remains inside the read/write boundary.  Snapshots
    carry only this one-way token so execution can prove that a business key
    still resolves to the exact record reviewed during preflight.
    """

    if not model or type(identifier) is not int or identifier <= 0:
        raise ValueError("target record binding input is invalid")
    return "sha256:" + sha256(
        canonical_json_bytes({"model": model, "identifier": identifier})
    ).hexdigest()


def assert_no_numeric_odoo_ids(value: Any, path: str = "$") -> None:
    """Reject target-database-specific identifiers from portable artifacts."""

    forbidden = {"odoo_id", "odoo_ids", "record_id", "record_ids"}
    pending = [(value, path)]
    while pending:
        current, current_path = pending.pop()
        current_type = type(current)
        if current_type is dict:
            for key, item in current.items():
                normalized_key = str(key).casefold()
                if normalized_key in forbidden:
                    raise ValueError(
                        "numeric Odoo identifier forbidden at "
                        f"{current_path}.{key}"
                    )
                pending.append((item, f"{current_path}.{key}"))
            continue
        if current_type is list or current_type is tuple:
            pending.extend(
                (item, f"{current_path}[{index}]")
                for index, item in enumerate(current)
            )
            continue
        if (
            current is None
            or current_type is int
            or current_type is float
            or current_type is bool
        ):
            continue
        if isinstance(current, (str, bytes)):
            continue
        if isinstance(current, MappingABC):
            for key, item in current.items():
                normalized_key = str(key).casefold()
                if normalized_key in forbidden:
                    raise ValueError(
                        "numeric Odoo identifier forbidden at "
                        f"{current_path}.{key}"
                    )
                pending.append((item, f"{current_path}.{key}"))
        elif isinstance(current, IterableABC):
            pending.extend(
                (item, f"{current_path}[{index}]")
                for index, item in enumerate(current)
            )
