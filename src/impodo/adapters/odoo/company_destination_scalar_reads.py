"""Bounded protected scalar reads within an already verified matching singleton."""

from __future__ import annotations

from collections.abc import Mapping

from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.domain.execution.planner import MAX_KEYS_PER_RECORD_REQUEST
from impodo.domain.odoo.company_destination_values import (
    CompanyDestinationMembershipObservation,
    CompanyDestinationMembershipProjection,
    CompanyDestinationScalarRecord,
    destination_scalar_projection,
)
from impodo.domain.odoo.company_projection_mapping import (
    CompanyMappedProjectionContext,
    CompanyProjectionMapping,
)
from impodo.domain.odoo.company_scoped_capture import CompanyScalarValues
from impodo.domain.odoo.company_source_projection import CompanyProjectionModel
from impodo.domain.odoo.contracts import (
    ConnectorConfigurationError,
    ConnectorIncompleteResultError,
    MetadataSnapshot,
    RecordRequest,
    RecordSnapshot,
)
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    CaptureScalar,
    OdooSourceCaptureError,
    decode_odoo_capture_relationship,
    decode_odoo_capture_value,
    require_not_cancelled,
)
from impodo.domain.odoo_source_policy import OdooSourcePolicy, odoo_source_policy
from impodo.domain.shared.models import TargetRecord


def _matched_comparison_rows(
    snapshots: list[tuple[TargetRecord, ...]],
    target_ids: tuple[int, ...],
) -> dict[int, Mapping[str, object]]:
    """Index only the shared matcher's selected records; reject changed evidence."""
    expected = set(target_ids)
    matched: dict[int, Mapping[str, object]] = {}
    for snapshot in snapshots:
        for row in snapshot:
            if row.odoo_id not in expected:
                continue
            previous = matched.get(row.odoo_id)
            if previous is None:
                matched[row.odoo_id] = row.values
            else:
                if any(
                    field in previous
                    and (
                        previous[field] != value
                        or (type(previous[field]) is bool) != (type(value) is bool)
                    )
                    for field, value in row.values.items()
                ):
                    raise ConnectorIncompleteResultError(
                        "Destination scalar values changed during matching."
                    )
                matched[row.odoo_id] = {**previous, **row.values}
    if set(matched) != expected:
        raise ConnectorIncompleteResultError(
            "Scalar comparison IDs were not observed by destination matching."
        )
    return matched


def _decoded_comparison_values(
    raw: Mapping[str, object],
    fields: tuple[tuple[str, str], ...],
    policy: OdooSourcePolicy,
) -> tuple[CompanyScalarValues, int]:
    """Reuse capture normalization, including its typed blank and byte limits."""
    size = 8
    result: list[tuple[str, CaptureScalar]] = []
    try:
        for field, kind in fields:
            value, value_bytes = decode_odoo_capture_value(
                kind, raw[field], maximum_bytes=policy.max_value_bytes
            )
            result.append((field, value))
            size += value_bytes
    except (OdooSourceCaptureError, KeyError) as error:
        raise ConnectorIncompleteResultError(
            "Destination scalar comparison values are incomplete or invalid."
        ) from error
    if size > policy.max_row_bytes:
        raise ConnectorIncompleteResultError(
            "Destination scalar comparison row exceeds the bounded evidence size."
        )
    return tuple(result), size


def _require_comparison_values_unchanged(
    old: Mapping[str, object],
    fields: tuple[tuple[str, str], ...],
    values: CompanyScalarValues,
    policy: OdooSourcePolicy,
) -> None:
    """Recheck overlapping captured values when reading additional scalars."""
    try:
        for (field, kind), (_, value) in zip(fields, values, strict=True):
            if field in old:
                previous, _ = decode_odoo_capture_value(
                    kind, old[field], maximum_bytes=policy.max_value_bytes
                )
                if previous != value:
                    raise ConnectorIncompleteResultError(
                        "Destination scalar values changed during matching."
                    )
    except OdooSourceCaptureError as error:
        raise ConnectorIncompleteResultError(
            "Destination scalar comparison values are invalid."
        ) from error


def _decoded_membership(
    raw: Mapping[str, object],
    old: Mapping[str, object],
    projection: CompanyDestinationMembershipProjection | None,
    policy: OdooSourcePolicy,
) -> tuple[CompanyDestinationMembershipObservation | None, int]:
    """Keep partial membership and its retained bytes in the same read budget."""
    if projection is None:
        return None, 0
    field = projection.field_name
    if projection.unavailable_reason is not None:
        return CompanyDestinationMembershipObservation(
            field, projection.kind, None, projection.unavailable_reason
        ), 0
    try:
        members = decode_odoo_capture_relationship(
            projection.kind.value,
            raw[field],
            maximum_members=policy.max_relationship_members_per_row,
        )
        if (
            raw is not old
            and field in old
            and members
            != decode_odoo_capture_relationship(
                projection.kind.value,
                old[field],
                maximum_members=policy.max_relationship_members_per_row,
            )
        ):
            raise ConnectorIncompleteResultError(
                "Destination direct membership changed during matching."
            )
        observation = CompanyDestinationMembershipObservation(
            field, projection.kind, members
        )
    except (OdooSourceCaptureError, KeyError) as error:
        raise ConnectorIncompleteResultError(
            "Destination direct membership evidence is incomplete or invalid."
        ) from error
    # Same protected relationship offset and fixed-width IDs as capture.
    return observation, 4 + 8 * len(members)


class CompanyDestinationScalarBudget:
    """Bound a model's retained comparison evidence across all group contexts."""

    def __init__(self) -> None:
        self._usage: dict[str, tuple[int, int]] = {}

    def add(self, model: str, size: int, policy: OdooSourcePolicy) -> None:
        """Count each logical observed target row and its normalized value bytes."""
        previous_rows, previous_bytes = self._usage.get(model, (0, 0))
        rows, size = previous_rows + 1, previous_bytes + size
        if rows > policy.max_rows or size > policy.max_snapshot_bytes:
            raise ConnectorIncompleteResultError(
                "Destination scalar comparison exceeds the bounded group evidence size."
            )
        self._usage[model] = (rows, size)


class CompanyDestinationScalarReads:
    """Extend verified match snapshots without another metadata read or DB owner.

    All matching snapshots and comparison results are operation-local. Their
    caller still owns the closing access, metadata and group authority fences.
    """

    def __init__(
        self,
        mapping: CompanyProjectionMapping,
        context: CompanyMappedProjectionContext,
        models: tuple[str, ...],
        connector: Json2ReadConnector,
        cancellation: CancellationProbe | None,
        budget: CompanyDestinationScalarBudget,
    ) -> None:
        self._mapping = mapping
        self._context = context
        self._models = models
        self._connector = connector
        self._cancellation = cancellation
        self._budget = budget
        self._matching_rows: dict[str, list[tuple[TargetRecord, ...]]] = {}
        self._compared_models: set[str] = set()
        self._scalar_failed = False

    @property
    def comparison_started(self) -> bool:
        """A comparison begins only after all shared match reads are finished."""
        return self._scalar_failed or bool(self._compared_models)

    @property
    def failed(self) -> bool:
        """A failed exact read may not produce a successful session fence."""
        return self._scalar_failed

    def remember(self, records: RecordSnapshot) -> None:
        """Retain only immutable references to actual matching rows for reuse."""
        for name, rows in records.records.items():
            self._matching_rows.setdefault(name, []).append(rows)

    def clear(self) -> None:
        """Release any unused matching snapshots at the end of the singleton."""
        self._matching_rows.clear()

    def read(
        self,
        model: CompanyProjectionModel,
        target_ids: tuple[int, ...],
        metadata: MetadataSnapshot,
    ) -> tuple[CompanyDestinationScalarRecord, ...]:
        """Compare only matched IDs without another metadata request."""
        require_not_cancelled(self._cancellation)
        self._mapping.require_model(model)
        name = model.manifest.model
        policy = odoo_source_policy(self._context.odoo_major)
        if (
            self._scalar_failed
            or policy is None
            or name not in self._models
            or name in self._compared_models
            or any(type(item) is not int or item <= 0 for item in target_ids)
            or len(set(target_ids)) != len(target_ids)
            or len(target_ids) > policy.max_rows
            or len(target_ids)
            > model.manifest.context_row_counts[
                model.manifest.context_hashes.index(self._context.source.context_hash)
            ]
        ):
            raise ConnectorConfigurationError(
                "Choose exact matched destination records for scalar comparison."
            )
        # Match requests may have returned multiple exact lookup chunks. Retain
        # only their selected IDs, not an extra catalogue of candidate records.
        self._scalar_failed = True
        matching = _matched_comparison_rows(
            self._matching_rows.pop(name, []), target_ids
        )
        projection = destination_scalar_projection(model, metadata.models[name].fields)
        fields = projection.request_fields
        field_names = frozenset(fields)
        ordered_ids = tuple(sorted(matching))
        result: list[CompanyDestinationScalarRecord] = []
        # Process one exact, bounded ID batch at a time. The connector retains
        # its verified fingerprint and the final session fence checks metadata.
        for start in range(0, len(ordered_ids), MAX_KEYS_PER_RECORD_REQUEST):
            require_not_cancelled(self._cancellation)
            batch = ordered_ids[start : start + MAX_KEYS_PER_RECORD_REQUEST]
            missing = tuple(
                identifier
                for identifier in batch
                if not field_names.issubset(matching[identifier])
            )
            fresh = (
                self._read_comparison_batch(name, fields, missing, metadata)
                if missing
                else {}
            )
            for identifier in batch:
                require_not_cancelled(self._cancellation)
                old = matching[identifier]
                raw = fresh.get(identifier, old)
                values, row_bytes = _decoded_comparison_values(
                    raw, projection.fields, policy
                )
                if identifier in fresh:
                    _require_comparison_values_unchanged(
                        old, projection.fields, values, policy
                    )
                membership, membership_bytes = _decoded_membership(
                    raw, old, projection.membership, policy
                )
                row_bytes += membership_bytes
                if row_bytes > policy.max_row_bytes:
                    raise ConnectorIncompleteResultError(
                        "Destination comparison row exceeds the bounded evidence size."
                    )
                self._budget.add(name, row_bytes, policy)
                result.append(
                    CompanyDestinationScalarRecord(
                        model=name,
                        dataset_id=model.manifest.dataset_id,
                        target_id=identifier,
                        source_context_hash=self._context.source.context_hash,
                        destination_context_hash=self._context.destination_context_hash,
                        mapping_hash=self._mapping.content_hash,
                        values=values,
                        unavailable_reasons=projection.unavailable_reasons,
                        membership=membership,
                    )
                )
        self._compared_models.add(name)
        self._scalar_failed = False
        return tuple(result)

    def _read_comparison_batch(
        self,
        model: str,
        fields: tuple[str, ...],
        identifiers: tuple[int, ...],
        metadata: MetadataSnapshot,
    ) -> dict[int, Mapping[str, object]]:
        records = self._connector.get_records(
            (
                RecordRequest(
                    model,
                    fields,
                    (("id", "in", identifiers),),
                    limit=len(identifiers) + 1,
                ),
            )
        )
        rows = records.records.get(model, ())
        expected = set(fields)
        if (
            not records.complete
            or records.fingerprint != metadata.fingerprint
            or set(records.records) != {model}
            or records.requested_fields != {model: fields}
            or tuple(row.odoo_id for row in rows) != identifiers
            or any(row.model != model or set(row.values) != expected for row in rows)
        ):
            raise ConnectorIncompleteResultError(
                "Destination scalar comparison record evidence is incomplete."
            )
        return {row.odoo_id: row.values for row in rows}
