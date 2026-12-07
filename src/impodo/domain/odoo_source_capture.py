"""Closed contracts for bounded live Odoo-source reads.

The request is built only from protected selection and schema evidence.  Pages
are columnar and page-bounded; this module deliberately defines no raw Odoo
domain, method, arbitrary context, row JSON, or per-row digest.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from uuid import UUID

from impodo.domain.odoo.field_capabilities import is_editable_scalar_projection
from impodo.domain.workspace.business_keys import recommend_business_key
from impodo.domain.workspace.contracts import OdooSchemaCatalog, SchemaField

from .odoo_capture import (
    MAX_APPROVED_DISCOVERY_OMISSIONS,
    ODOO_CAPTURE_CONTRACT_VERSION,
    ODOO_CAPTURE_FIELD_TYPES,
    ODOO_CAPTURE_PAGE_SIZES,
    OdooCaptureConsistency,
    OdooCaptureFilterClause,
    OdooCaptureFilterOperator,
    OdooCaptureFilterPolicy,
    OdooCaptureRole,
    OdooCaptureSelection,
    OdooDiscoveryLink,
)
from .odoo_provenance import OdooOriginBatch, OdooRelationshipOriginColumn
from .odoo_source_policy import (
    CURRENT_ODOO_SOURCE_POLICY,
    TargetInstanceAssurance,
    capture_field_names_fit_request,
    odoo_source_policy_from_hash,
)
from .odoo_source_scope import is_writable_related_many2one
from .serialization import canonical_json

CaptureScalar = bool | int | float | str | date | datetime | None
CancellationProbe = Callable[[], bool]
MAX_ODOO_CAPTURE_ID = 2**63 - 1

_FIELD_NAME = re.compile(r"[a-z_][a-z0-9_]{0,127}")
_MODEL_NAME = re.compile(r"[a-z_][a-z0-9_.]{0,127}")
_HASH = re.compile(r"sha256:[0-9a-f]{64}")


class OdooSourceCaptureError(RuntimeError):
    """Base error safe to show without response bodies or business values."""


class OdooSourceCaptureConfigurationError(OdooSourceCaptureError):
    """The governed request or adapter configuration is invalid."""


class OdooSourceCaptureLimitError(OdooSourceCaptureError):
    """A fixed request, value, row, page, or snapshot limit was exceeded."""


class OdooSourceCaptureResponseLimitError(OdooSourceCaptureLimitError):
    """The response cap was reached before a record page could be decoded."""


class OdooSourceCaptureRowLimitExceeded(OdooSourceCaptureLimitError):
    """One capture plan exceeded its governed per-model row limit."""

    def __init__(self, *, model: str, maximum_rows: int) -> None:
        self.model = model
        self.maximum_rows = maximum_rows
        super().__init__(
            f"Odoo relationship scan for {model} exceeds the selected row limit"
        )


class OdooSourceCaptureConsistencyError(OdooSourceCaptureError):
    """A response or end probe no longer matches the bound capture contract."""


class OdooSourceCaptureLinkedRecordsUnavailable(OdooSourceCaptureConsistencyError):
    """An exact linked-record read did not return every reviewed member.

    Member IDs are ephemeral protected evidence, used only to attribute the
    failure to the source fields. The exception message contains no IDs.
    """

    def __init__(
        self,
        *,
        model: str,
        missing_members: tuple[int, ...],
        references: tuple[tuple[str, str, int], ...] = (),
        links: tuple[OdooDiscoveryLink, ...] = (),
    ) -> None:
        self.model = model
        self.missing_members = missing_members
        self.references = references
        self.links = links
        count = len(missing_members)
        detail = ", ".join(
            f"{source}.{field} ({rows} source records)"
            for source, field, rows in references[:5]
        )
        if len(references) > 5:
            detail += f", and {len(references) - 5} more fields"
        message = (
            f"{count} linked {model} record{'s are' if count != 1 else ' is'} "
            "missing or inaccessible in Odoo."
        )
        if detail:
            message += f" Referenced by {detail}."
        super().__init__(message + " Restore read access or review the linked-data choices.")


class OdooSourceCaptureAccessRefreshRequired(
    OdooSourceCaptureConsistencyError
):
    """Saved Odoo identity evidence must be refreshed before another read."""


class OdooSourceCaptureCancelled(OdooSourceCaptureError):
    """Capture stopped at a bounded cancellation checkpoint."""


@dataclass(frozen=True, slots=True)
class OdooCaptureAssessment:
    """A current, bounded count used for explicit capture confirmation."""

    selection_hash: str
    matching_rows: int
    maximum_rows: int
    page_size: int
    observed_at: datetime

    def __post_init__(self) -> None:
        if (
            _HASH.fullmatch(self.selection_hash) is None
            or isinstance(self.matching_rows, bool)
            or not isinstance(self.matching_rows, int)
            or not 0 <= self.matching_rows <= self.maximum_rows + 1
            or self.maximum_rows != CURRENT_ODOO_SOURCE_POLICY.max_rows
            or self.page_size not in ODOO_CAPTURE_PAGE_SIZES
            or self.observed_at.tzinfo is None
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture assessment is invalid"
            )

    @property
    def exceeds_maximum(self) -> bool:
        return self.matching_rows > self.maximum_rows

    @property
    def batch_count(self) -> int | None:
        """Minimum value-page count; response limits may require smaller pages."""
        if self.exceeds_maximum:
            return None
        return (self.matching_rows + self.page_size - 1) // self.page_size


@dataclass(frozen=True, slots=True)
class OdooCaptureFieldProjection:
    """One typed direct business-value column in an exact projection."""

    name: str
    field_type: str

    def __post_init__(self) -> None:
        if (
            _FIELD_NAME.fullmatch(self.name) is None
            or self.name in {"id", "write_date"}
            or self.field_type not in ODOO_CAPTURE_FIELD_TYPES
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture projection is invalid"
            )


@dataclass(frozen=True, slots=True)
class OdooCaptureRelationshipProjection:
    """One protected relational projection between captured Odoo models."""

    name: str
    kind: str
    relation_model: str
    inverse_field: str | None = None

    def __post_init__(self) -> None:
        if (
            _FIELD_NAME.fullmatch(self.name) is None
            or self.name in {"id", "write_date"}
            or self.kind
            not in CURRENT_ODOO_SOURCE_POLICY.capture_relationship_types
            or _MODEL_NAME.fullmatch(self.relation_model) is None
            or (
                self.inverse_field is not None
                and _FIELD_NAME.fullmatch(self.inverse_field) is None
            )
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo relationship projection is invalid"
            )


@dataclass(frozen=True, slots=True)
class OdooSourceCaptureRequest:
    """Service-generated, immutable request accepted by the capture port."""

    data_version_id: str
    selection_id: str
    selection_version: int
    selection_hash: str
    policy_hash: str
    model: str
    projection: tuple[OdooCaptureFieldProjection, ...]
    filter_clauses: tuple[OdooCaptureFilterClause, ...]
    filter_policy: OdooCaptureFilterPolicy
    schema_model_names: tuple[str, ...]
    maximum_rows: int
    page_size: int
    max_sample_rows: int
    max_request_bytes: int
    max_response_bytes: int
    max_value_bytes: int
    max_row_bytes: int
    max_snapshot_bytes: int
    expected_connection_target_hash: str
    expected_schema_scope_hash: str
    expected_read_principal_hash: str
    expected_read_permission_hash: str
    expected_context_hash: str
    consistency: OdooCaptureConsistency
    target_instance_assurance: TargetInstanceAssurance
    relationship_projection: tuple[OdooCaptureRelationshipProjection, ...] = ()
    discovery_relationship_projection: tuple[OdooCaptureRelationshipProjection, ...] = ()
    capture_role: OdooCaptureRole = OdooCaptureRole.ROOT
    member_ids: tuple[int, ...] = ()
    approved_discovery_omissions: tuple[OdooDiscoveryLink, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        policy = odoo_source_policy_from_hash(self.policy_hash)
        object.__setattr__(self, "capture_role", OdooCaptureRole(self.capture_role))
        try:
            UUID(self.data_version_id)
            UUID(self.selection_id)
        except (AttributeError, ValueError) as error:
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture request identity is invalid"
            ) from error
        if (
            isinstance(self.selection_version, bool)
            or not isinstance(self.selection_version, int)
            or self.selection_version < 1
            or not isinstance(self.model, str)
            or _MODEL_NAME.fullmatch(self.model) is None
            or any(
                not isinstance(value, str) or _HASH.fullmatch(value) is None
                for value in (
                    self.selection_hash,
                    self.policy_hash,
                    self.expected_connection_target_hash,
                    self.expected_schema_scope_hash,
                    self.expected_read_principal_hash,
                    self.expected_read_permission_hash,
                    self.expected_context_hash,
                )
            )
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture request binding is invalid"
            )
        integer_limits = (
            self.maximum_rows,
            self.page_size,
            self.max_sample_rows,
            self.max_request_bytes,
            self.max_response_bytes,
            self.max_value_bytes,
            self.max_row_bytes,
            self.max_snapshot_bytes,
        )
        if any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in integer_limits
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture request limits are invalid"
            )
        if (
            policy is None
            or not isinstance(self.filter_policy, OdooCaptureFilterPolicy)
            or self.consistency
            is not OdooCaptureConsistency.KEYSET_HIGH_WATER_INTERVAL
            or self.page_size not in ODOO_CAPTURE_PAGE_SIZES
            or self.maximum_rows < 1
            or self.maximum_rows > (policy.max_rows if policy is not None else 0)
            or not 1 <= self.max_sample_rows <= (policy.max_sample_rows if policy is not None else 0)
            or not 1 <= self.max_request_bytes <= (policy.max_request_bytes if policy is not None else 0)
            or not 1 <= self.max_response_bytes <= (policy.max_response_bytes if policy is not None else 0)
            or not 1 <= self.max_value_bytes <= (policy.max_value_bytes if policy is not None else 0)
            or not 1 <= self.max_row_bytes <= (policy.max_row_bytes if policy is not None else 0)
            or not 1 <= self.max_snapshot_bytes <= (policy.max_snapshot_bytes if policy is not None else 0)
            or self.target_instance_assurance
            is not (policy.target_instance_assurance if policy is not None else None)
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture request does not match the current policy"
            )
        if policy is None:
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture request does not match the current policy"
            )
        projection = tuple(self.projection)
        if (
            not projection
            or any(
                not isinstance(item, OdooCaptureFieldProjection)
                for item in projection
            )
            or tuple(item.name for item in projection)
            != tuple(sorted({item.name for item in projection}))
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture projection must be sorted and unique"
            )
        relationships = tuple(self.relationship_projection)
        if (
            len(relationships) > policy.max_relationship_fields
            or any(
                not isinstance(item, OdooCaptureRelationshipProjection)
                for item in relationships
            )
            or tuple(item.name for item in relationships)
            != tuple(sorted({item.name for item in relationships}))
            or {item.name for item in relationships}
            & {item.name for item in projection}
            or any(item.relation_model not in self.schema_model_names for item in relationships)
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture relationship projection must be scoped and unique"
            )
        discovery = tuple(self.discovery_relationship_projection)
        if (
            len(relationships) + len(discovery) > policy.max_relationship_fields
            or any(
                not isinstance(item, OdooCaptureRelationshipProjection)
                or item.kind != "one2many"
                or item.relation_model not in self.schema_model_names
                for item in discovery
            )
            or tuple(item.name for item in discovery)
            != tuple(sorted({item.name for item in discovery}))
            or {item.name for item in discovery}
            & ({item.name for item in relationships} | {item.name for item in projection})
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo dependency projection is invalid"
            )
        if not capture_field_names_fit_request(
            (*(item.name for item in projection),
             *(item.name for item in relationships)),
            maximum_bytes=self.max_request_bytes,
        ):
            raise OdooSourceCaptureConfigurationError(
                f"The {self.model} field names exceed the Odoo request size limit. "
                "Choose fewer fields before freezing records."
            )
        clauses = tuple(self.filter_clauses)
        if (
            len(clauses) > policy.max_filter_clauses
            or any(
                not isinstance(item, OdooCaptureFilterClause) for item in clauses
            )
            or tuple(sorted(clauses, key=lambda item: item.field_name)) != clauses
            or len({item.field_name for item in clauses}) != len(clauses)
            or len(
                canonical_json([item.to_dict() for item in clauses]).encode("utf-8")
            )
            > policy.max_filter_bytes
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture request filters are invalid"
            )
        schema_model_names = tuple(self.schema_model_names)
        members = tuple(self.member_ids)
        if (
            len(members) > policy.max_filter_set_members
            or members != tuple(sorted(set(members)))
            or any(type(value) is not int or not 1 <= value <= 2**63 - 1 for value in members)
            or (members and self.capture_role is not OdooCaptureRole.LINKED_ONLY)
            or (
                self.capture_role is OdooCaptureRole.LINKED_ONLY
                and (clauses or self.filter_policy is OdooCaptureFilterPolicy.ACTIVE_RECORDS)
            )
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo linked capture membership is invalid"
            )
        if (
            not schema_model_names
            or any(
                not isinstance(item, str) or _MODEL_NAME.fullmatch(item) is None
                for item in schema_model_names
            )
            or schema_model_names != tuple(sorted(set(schema_model_names)))
            or self.model not in schema_model_names
        ):
            raise OdooSourceCaptureConfigurationError(
                "Odoo capture schema scope is invalid"
            )
        object.__setattr__(self, "projection", projection)
        object.__setattr__(self, "relationship_projection", relationships)
        object.__setattr__(self, "discovery_relationship_projection", discovery)
        approved = tuple(self.approved_discovery_omissions)
        discovery_fields = {(item.name, item.relation_model) for item in discovery}
        if (
            len(approved) > MAX_APPROVED_DISCOVERY_OMISSIONS
            or approved != tuple(sorted(set(approved)))
            or any(link.source_model != self.model or (link.field_name, link.relation_model) not in discovery_fields for link in approved)
        ):
            raise OdooSourceCaptureConfigurationError("Approved omissions must be exact discovery-only Odoo links")
        object.__setattr__(self, "approved_discovery_omissions", approved)
        object.__setattr__(self, "filter_clauses", clauses)
        object.__setattr__(self, "schema_model_names", schema_model_names)
        object.__setattr__(self, "member_ids", members)

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(item.name for item in self.projection)

    @property
    def read_field_names(self) -> tuple[str, ...]:
        """Return the exact scalar and protected relational read projection."""

        return tuple(
            sorted(
                {
                    *(item.name for item in self.projection),
                    *(item.name for item in self.relationship_projection),
                }
            )
        )

@dataclass(frozen=True, slots=True)
class OdooCaptureValueColumn:
    """One typed, page-sized source-value column."""

    field_name: str
    field_type: str
    values: tuple[CaptureScalar, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.field_name, str)
            or _FIELD_NAME.fullmatch(self.field_name) is None
            or self.field_type not in ODOO_CAPTURE_FIELD_TYPES
            or any(
                not _capture_value_matches_type(self.field_type, value)
                for value in self.values
            )
        ):
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture value column is invalid"
            )
        object.__setattr__(self, "values", tuple(self.values))


@dataclass(frozen=True, slots=True)
class OdooCaptureRelationshipColumn:
    """One page-sized protected relationship identifier column."""

    field_name: str
    kind: str
    relation_model: str
    values: tuple[tuple[int, ...], ...]

    def __post_init__(self) -> None:
        try:
            validated = OdooRelationshipOriginColumn(
                field_name=self.field_name,
                kind=self.kind,
                relation_model=self.relation_model,
                values=tuple(self.values),
            )
        except ValueError as error:
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture relationship column is invalid"
            ) from error
        object.__setattr__(self, "values", validated.values)


@dataclass(frozen=True, slots=True)
class OdooCapturePage:
    """Validated page with protected origins separated from value columns."""

    first_row_ordinal: int
    odoo_ids: tuple[int, ...]
    write_dates: tuple[datetime | None, ...]
    columns: tuple[OdooCaptureValueColumn, ...]
    response_bytes: int
    normalized_bytes: int
    relationships: tuple[OdooCaptureRelationshipColumn, ...] = ()

    def __post_init__(self) -> None:
        row_count = len(self.odoo_ids)
        if not row_count or row_count > CURRENT_ODOO_SOURCE_POLICY.page_size:
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture page is empty or exceeds the fixed page size"
            )
        relationships = tuple(self.relationships)
        if len(self.write_dates) != row_count or any(
            len(column.values) != row_count
            for column in (*self.columns, *relationships)
        ):
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture page columns have different lengths"
            )
        column_names = tuple(column.field_name for column in self.columns)
        if not column_names or column_names != tuple(sorted(set(column_names))):
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture page value columns are invalid"
            )
        relationship_names = tuple(column.field_name for column in relationships)
        if relationship_names != tuple(sorted(set(relationship_names))):
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture relationship columns are invalid"
            )
        # Reuse the protected provenance contract for the exact origin checks.
        OdooOriginBatch(
            first_row_ordinal=self.first_row_ordinal,
            odoo_ids=self.odoo_ids,
            write_dates=self.write_dates,
            relationships=tuple(
                OdooRelationshipOriginColumn(
                    field_name=column.field_name,
                    kind=column.kind,
                    relation_model=column.relation_model,
                    values=column.values,
                )
                for column in relationships
            ),
        )
        object.__setattr__(self, "relationships", relationships)
        if self.response_bytes < 1 or self.normalized_bytes < 1:
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture page accounting is invalid"
            )

    @property
    def row_count(self) -> int:
        return len(self.odoo_ids)

    @property
    def origin_batch(self) -> OdooOriginBatch:
        return OdooOriginBatch(
            first_row_ordinal=self.first_row_ordinal,
            odoo_ids=self.odoo_ids,
            write_dates=self.write_dates,
            relationships=tuple(
                OdooRelationshipOriginColumn(
                    field_name=column.field_name,
                    kind=column.kind,
                    relation_model=column.relation_model,
                    values=column.values,
                )
                for column in self.relationships
            ),
        )


@dataclass(frozen=True, slots=True)
class OdooCaptureAccounting:
    """Interval accounting after a complete capture.

    Record requests include logical response-limit retries, not internal
    transport retries. Response bytes cover completed bounded responses.
    """

    high_water_id: int
    row_count: int
    page_count: int
    record_request_count: int
    response_bytes: int
    normalized_bytes: int
    capture_started_at: datetime
    capture_finished_at: datetime
    consistency: OdooCaptureConsistency
    target_instance_assurance: TargetInstanceAssurance
    consistency_limitation: str
    read_segment_count: int = 1
    response_limit_retry_count: int = 0

    def __post_init__(self) -> None:
        if (
            self.high_water_id < 0
            or self.row_count < 0
            or self.row_count > CURRENT_ODOO_SOURCE_POLICY.max_rows
            or self.page_count < 0
            or self.page_count > self.row_count
            or not 0 <= self.response_limit_retry_count <= self.record_request_count
            or self.response_limit_retry_count > (
                (max(ODOO_CAPTURE_PAGE_SIZES).bit_length() - 1)
                * self.read_segment_count
            )
            # Older saved accounting has high-water + page calls. Current
            # accounting also includes the one bounded pre-value count call.
            or self.read_segment_count < 0
            or (
                self.read_segment_count == 0
                and (
                    self.row_count or self.page_count or self.record_request_count
                    or self.response_bytes or self.normalized_bytes
                    or self.high_water_id
                )
            )
            or (
                self.read_segment_count > 0
                and not (
                    self.page_count + self.read_segment_count
                    <= self.record_request_count - self.response_limit_retry_count
                    <= self.page_count + 2 * self.read_segment_count
                )
            )
            or (self.read_segment_count > 0 and self.response_bytes < 1)
            or self.normalized_bytes < 0
            or self.capture_started_at.tzinfo is None
            or self.capture_finished_at.tzinfo is None
            or self.capture_finished_at < self.capture_started_at
            or self.consistency
            is not OdooCaptureConsistency.KEYSET_HIGH_WATER_INTERVAL
            or self.target_instance_assurance
            is not CURRENT_ODOO_SOURCE_POLICY.target_instance_assurance
            or not self.consistency_limitation.strip()
        ):
            raise OdooSourceCaptureConsistencyError(
                "Odoo capture accounting is invalid"
            )


@dataclass(frozen=True, slots=True)
class OdooCaptureSample:
    """A bounded display preview that is never authoritative membership."""

    page: OdooCapturePage | None
    non_authoritative: bool = True


def plan_odoo_source_capture(
    selection: OdooCaptureSelection,
    schema: OdooSchemaCatalog,
    *,
    protected_filter_clauses: tuple[OdooCaptureFilterClause, ...] | None = None,
    linked_models: frozenset[str] = frozenset(),
    allowed_relationships: frozenset[tuple[str, str]] | None = None,
    reference_models: frozenset[str] = frozenset(),
    leaf_models: frozenset[str] = frozenset(),
    create_if_missing_models: frozenset[str] = frozenset(),
) -> OdooSourceCaptureRequest:
    """Build the only request shape accepted by the live capture adapter."""

    policy = odoo_source_policy_from_hash(selection.policy_hash)
    if (
        policy is None
        or selection.policy_hash != schema.policy_hash
        or selection.schema_scope_hash != schema.content_hash
        or selection.connection_target_hash != schema.connection_target_hash
        or selection.read_principal_hash != schema.read_principal_hash
        or selection.read_permission_hash != schema.read_permission_hash
        or selection.context_hash != schema.read_context_hash
    ):
        raise OdooSourceCaptureConfigurationError(
            "Odoo capture selection no longer matches the current schema evidence. "
            "Refresh Odoo details and review the capture plan."
        )
    if policy is None:
        raise OdooSourceCaptureConfigurationError(
            "Odoo capture selection no longer matches the current schema evidence. "
            "Refresh Odoo details and review the capture plan."
        )
    schema_model = next(
        (item for item in schema.models if item.name == selection.model),
        None,
    )
    if schema_model is None:
        raise OdooSourceCaptureConfigurationError(
            "Odoo capture model is outside the approved schema scope"
        )
    fields = {item.name: item for item in schema_model.fields}
    if not is_odoo_capture_write_date_field(fields.get("write_date")):
        raise OdooSourceCaptureConfigurationError(
            "Odoo capture requires eligible write_date metadata"
        )
    projection: list[OdooCaptureFieldProjection] = []
    for name in selection.field_names:
        field = fields.get(name)
        if not is_odoo_capture_value_field(field):
            raise OdooSourceCaptureConfigurationError(
                f"Odoo field {name} is not eligible for Tier-1 capture"
            )
        if field is None:
            raise OdooSourceCaptureConfigurationError(
                f"Odoo field {name} is not eligible for Tier-1 capture"
            )
        projection.append(OdooCaptureFieldProjection(name, field.type))
    selected_models = {item.name for item in schema.models}
    preserve_leaf_models = (
        (leaf_models - reference_models) | create_if_missing_models
    )
    identity = recommend_business_key(schema_model)
    identity_scope_fields = frozenset(
        identity.scope_fields if identity is not None else ()
    )

    def relationship_is_allowed(field: SchemaField) -> bool:
        if (
            schema_model.name in leaf_models
            and selection.capture_role is OdooCaptureRole.LINKED_ONLY
            and field.name in identity_scope_fields
        ):
            # A relationship-scoped business key is part of the leaf's
            # identity evidence, not optional graph expansion. Keep it even
            # when the ordinary reviewed-edge allow-list is otherwise closed.
            return True
        if (
            schema_model.name in reference_models
            and selection.capture_role is OdooCaptureRole.LINKED_ONLY
        ):
            return False
        if (
            schema_model.name in preserve_leaf_models
            and selection.capture_role is OdooCaptureRole.LINKED_ONLY
            and not field.required
            and field.name not in identity_scope_fields
        ):
            return False
        if allowed_relationships is None:
            return True
        return bool(
            (schema_model.name, field.name) in allowed_relationships
            or (
                field.relation is not None
                and field.relation_field is not None
                and (field.relation, field.relation_field)
                in allowed_relationships
            )
            or field.relation == schema_model.name
        )

    relationships = tuple(
        OdooCaptureRelationshipProjection(
            name=field.name,
            kind=field.type,
            relation_model=str(field.relation),
            inverse_field=field.relation_field,
        )
        for field in sorted(schema_model.fields, key=lambda item: item.name)
        if is_odoo_capture_relationship_field(
            field,
            selected_models=selected_models,
        )
        and relationship_is_allowed(field)
        # One2many is represented by its inverse many2one whenever both
        # captured models are present. This prevents two writers for one link.
        and field.type != "one2many"
    )
    discovery_relationships = tuple(
        OdooCaptureRelationshipProjection(
            name=field.name,
            kind=field.type,
            relation_model=str(field.relation),
            inverse_field=field.relation_field,
        )
        for field in sorted(schema_model.fields, key=lambda item: item.name)
        if is_odoo_capture_relationship_field(
            field, selected_models=selected_models
        )
        and relationship_is_allowed(field)
        and field.type == "one2many"
        and field.relation in linked_models
        and field.relation != selection.model
    )
    if selection.filter_policy is not OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS:
        active = fields.get("active")
        if (
            active is None
            or not is_odoo_capture_filter_field(active)
            or active.type != "boolean"
        ):
            raise OdooSourceCaptureConfigurationError(
                "Active/archive capture requires an eligible active field"
            )
    if selection.protected_filter_artifact_hash is not None:
        if protected_filter_clauses is None or not protected_filter_clauses:
            raise OdooSourceCaptureConfigurationError(
                "The protected Odoo source filter is required before reading records"
            )
        clauses = tuple(protected_filter_clauses)
    else:
        if protected_filter_clauses is not None:
            raise OdooSourceCaptureConfigurationError(
                "Unexpected protected Odoo source filter"
            )
        clauses = selection.filter_clauses
    if (
        len(clauses) > policy.max_filter_clauses
        or tuple(sorted(clauses, key=lambda item: item.field_name)) != clauses
        or len({item.field_name for item in clauses}) != len(clauses)
        or any(item.field_name in {"id", "write_date"} for item in clauses)
        or len(canonical_json([item.to_dict() for item in clauses]).encode("utf-8"))
        > policy.max_filter_bytes
    ):
        raise OdooSourceCaptureConfigurationError("Odoo source filters are invalid or exceed the limit")
    for clause in clauses:
        field = fields.get(clause.field_name)
        if not is_odoo_capture_filter_field(field):
            raise OdooSourceCaptureConfigurationError(
                f"Odoo filter field {clause.field_name} is not eligible"
            )
        if field is None:
            raise OdooSourceCaptureConfigurationError(
                f"Odoo filter field {clause.field_name} is not eligible"
            )
        _validate_filter_values(clause, field)
    return OdooSourceCaptureRequest(
        data_version_id=selection.data_version_id,
        selection_id=selection.selection_id,
        selection_version=selection.version,
        selection_hash=selection.content_hash,
        policy_hash=selection.policy_hash,
        model=selection.model,
        projection=tuple(projection),
        filter_clauses=clauses,
        filter_policy=selection.filter_policy,
        schema_model_names=tuple(sorted(item.name for item in schema.models)),
        maximum_rows=selection.max_rows,
        page_size=selection.page_size,
        max_sample_rows=policy.max_sample_rows,
        max_request_bytes=policy.max_request_bytes,
        max_response_bytes=policy.max_response_bytes,
        max_value_bytes=policy.max_value_bytes,
        max_row_bytes=policy.max_row_bytes,
        max_snapshot_bytes=policy.max_snapshot_bytes,
        expected_connection_target_hash=selection.connection_target_hash,
        expected_schema_scope_hash=selection.schema_scope_hash,
        expected_read_principal_hash=selection.read_principal_hash,
        expected_read_permission_hash=selection.read_permission_hash,
        expected_context_hash=selection.context_hash,
        consistency=selection.consistency,
        target_instance_assurance=policy.target_instance_assurance,
        relationship_projection=relationships,
        discovery_relationship_projection=discovery_relationships,
        capture_role=selection.capture_role,
    )


def validate_odoo_capture_selection_reference(
    selection: OdooCaptureSelection,
    schema: OdooSchemaCatalog,
) -> None:
    """Validate saved schema bindings without resolving an encrypted predicate.

    Repository admission checks the value selection, bindings and limits. It
    must not invent a relationship graph from all models in the schema: a
    linked identity can have many unrelated relationships that its reviewed
    leaf policy deliberately excludes. The sanitized request is discarded;
    every live read must plan the actual reviewed graph with the real protected
    clauses and fail closed if they are unavailable.
    """

    reference = (
        selection
        if selection.protected_filter_artifact_hash is None
        else replace(
            selection,
            contract_version=ODOO_CAPTURE_CONTRACT_VERSION,
            protected_filter_artifact_hash=None,
            protected_discovery_omission_hash=None,
            discovery_omission_count=0,
            content_hash="",
            _calculate_content_hash=True,
        )
    )
    plan_odoo_source_capture(
        reference,
        schema,
        allowed_relationships=frozenset(),
        reference_models=frozenset({selection.model}),
    )


def require_not_cancelled(probe: CancellationProbe | None) -> None:
    if probe is not None and probe():
        raise OdooSourceCaptureCancelled("Odoo source capture was cancelled")


def is_odoo_capture_value_field(field: SchemaField | None) -> bool:
    """Return whether live Odoo evidence supports bounded read-only capture.

    Odoo 19 does not expose ``compute`` as a standard ``fields_get``
    description property. Stored computed values remain valid snapshot data,
    so missing compute evidence must not be treated as a read prohibition.
    A stored, user-editable related scalar is valid read evidence (for example
    ``res.company.name``). Read-only related values remain outside this Tier-1
    surface. Searchable editable projections use Odoo's declared import surface
    in the same bound read context; known non-invertible projections stay out.
    Write eligibility is deliberately governed elsewhere.
    """

    return bool(
        field is not None
        and field.type in ODOO_CAPTURE_FIELD_TYPES
        and field.relation is None
        and (field.stored is True or is_editable_scalar_projection(field))
        and (field.related is not True or not field.readonly)
        and field.company_dependent is False
        and field.exportable is True
    )


def is_odoo_capture_filter_field(field: SchemaField | None) -> bool:
    """Return whether a capturable value has an admitted filter value type."""

    return bool(
        field is not None
        and is_odoo_capture_value_field(field)
        and field.type in {"boolean", "char", "date", "datetime", "integer", "selection", "text"}
        and field.searchable is True
    )


def is_odoo_capture_relationship_field(
    field: SchemaField | None,
    *,
    selected_models: set[str] | frozenset[str],
) -> bool:
    """Return whether a relation may enter protected capture provenance."""

    return bool(
        field is not None
        and field.type in CURRENT_ODOO_SOURCE_POLICY.capture_relationship_types
        and field.relation in selected_models
        and (
            field.related is not True
            or is_writable_related_many2one(field)
        )
        and field.company_dependent is False
        and field.exportable is True
    )


def is_odoo_capture_write_date_field(field: SchemaField | None) -> bool:
    """Return whether ``write_date`` can anchor protected capture provenance."""

    return bool(
        field is not None
        and field.type == "datetime"
        and field.relation is None
        and field.stored is True
        and field.related is not True
        and field.company_dependent is False
    )


def _validate_filter_values(
    clause: OdooCaptureFilterClause,
    field: SchemaField,
) -> None:
    range_operators = {
        OdooCaptureFilterOperator.ON_OR_AFTER,
        OdooCaptureFilterOperator.AFTER,
        OdooCaptureFilterOperator.ON_OR_BEFORE,
        OdooCaptureFilterOperator.BEFORE,
    }
    if clause.operator in range_operators and field.type not in {"date", "datetime"}:
        raise OdooSourceCaptureConfigurationError(
            "Odoo range filters require a date or datetime field"
        )
    for value in clause.values:
        if field.type == "boolean":
            valid = isinstance(value, bool)
        elif field.type == "integer":
            valid = isinstance(value, int) and not isinstance(value, bool)
        elif field.type in {"char", "text", "selection"}:
            valid = isinstance(value, str)
        elif field.type == "date":
            valid = isinstance(value, str) and _is_date(value)
        elif field.type == "datetime":
            valid = isinstance(value, str) and _is_datetime(value)
        else:
            valid = False
        if not valid:
            raise OdooSourceCaptureConfigurationError(
                f"Odoo filter value does not match field {field.name}"
            )
        if field.type == "selection" and value not in {
            item[0] for item in field.selection
        }:
            raise OdooSourceCaptureConfigurationError(
                f"Odoo selection filter value is invalid for field {field.name}"
            )


def _is_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _is_datetime(value: str) -> bool:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return parsed.tzinfo is None


def normalize_odoo_datetime(value: str) -> datetime:
    """Decode the exact Odoo UTC wire format without locale conversion."""

    try:
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError) as error:
        raise OdooSourceCaptureConsistencyError(
            "Odoo returned an invalid datetime value"
        ) from error
    return parsed.replace(tzinfo=UTC)


def require_odoo_capture_id(raw: object) -> int:
    """Decode a positive bounded Odoo record ID without coercion."""

    if (
        isinstance(raw, bool)
        or not isinstance(raw, int)
        or not 1 <= raw <= MAX_ODOO_CAPTURE_ID
    ):
        raise OdooSourceCaptureConsistencyError(
            "Odoo capture returned an invalid identifier"
        )
    return raw


def decode_odoo_capture_relationship(
    kind: str,
    raw: object,
    *,
    maximum_members: int,
) -> tuple[int, ...]:
    """Decode Odoo relation values into protected, sorted identifiers."""

    if raw is False or raw is None:
        return ()
    if kind == "many2one":
        candidate = raw[0] if isinstance(raw, (list, tuple)) and raw else raw
        return (require_odoo_capture_id(candidate),)
    if kind not in {"many2many", "one2many"} or not isinstance(raw, (list, tuple)):
        raise OdooSourceCaptureConsistencyError(
            "Odoo returned an invalid relationship value"
        )
    if len(raw) > maximum_members:
        raise OdooSourceCaptureLimitError(
            "Odoo relationship exceeds the bounded capture size"
        )
    try:
        members = tuple(sorted({require_odoo_capture_id(value) for value in raw}))
    except TypeError as error:
        raise OdooSourceCaptureConsistencyError(
            "Odoo returned an invalid relationship value"
        ) from error
    if len(members) != len(raw):
        raise OdooSourceCaptureConsistencyError(
            "Odoo returned duplicate relationship identifiers"
        )
    return members


def decode_odoo_capture_value(
    field_type: str,
    raw: object,
    *,
    maximum_bytes: int,
) -> tuple[CaptureScalar, int]:
    """Decode governed scalar wire values and their bounded normalized size."""

    if field_type == "boolean":
        if not isinstance(raw, bool):
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid boolean value"
            )
        return raw, 1
    if raw is False or raw is None:
        return None, 1
    if field_type == "integer":
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid integer value"
            )
        return raw, 8
    if field_type == "float":
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid float value"
            )
        try:
            value = float(raw)
        except OverflowError as error:
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid float value"
            ) from error
        if not math.isfinite(value):
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid float value"
            )
        return value, 8
    if field_type in {"char", "text", "selection"}:
        if not isinstance(raw, str):
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid text value"
            )
        size = len(raw.encode("utf-8"))
        if size > maximum_bytes:
            raise OdooSourceCaptureLimitError(
                "Odoo capture value exceeds the fixed byte limit"
            )
        return raw, max(1, size)
    if field_type == "date":
        if not isinstance(raw, str):
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid date value"
            )
        try:
            value = date.fromisoformat(raw)
        except ValueError as error:
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid date value"
            ) from error
        if value.isoformat() != raw:
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid date value"
            )
        return value, 4
    if field_type == "datetime":
        if not isinstance(raw, str):
            raise OdooSourceCaptureConsistencyError(
                "Odoo returned an invalid datetime value"
            )
        return normalize_odoo_datetime(raw), 8
    raise OdooSourceCaptureConsistencyError(
        "Odoo returned an unsupported capture value"
    )


def _capture_value_matches_type(field_type: str, value: CaptureScalar) -> bool:
    if value is None:
        return True
    if field_type == "boolean":
        return isinstance(value, bool)
    if field_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if field_type == "float":
        return isinstance(value, float) and math.isfinite(value)
    if field_type in {"char", "text", "selection"}:
        return isinstance(value, str)
    if field_type == "date":
        return isinstance(value, date) and not isinstance(value, datetime)
    if field_type == "datetime":
        return isinstance(value, datetime) and value.tzinfo is not None
    return False
