"""Collect exact protected company-context origins without another source read.

Only selected relationship columns are retained, alongside the observed record
identifiers and timestamps. Empty relationship member tuples and zero observed
rows are distinct. The caller owns the aggregate matching-candidate budget.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from sys import getsizeof
from types import MappingProxyType

from impodo.domain.odoo.company_source_projection import (
    CompanyContextRecord,
    CompanyProjectionModel,
)
from impodo.domain.odoo_provenance import (
    ODOO_ORIGIN_BATCH_MAX_ROWS,
    OdooOriginBatch,
    OdooProvenanceError,
    OdooRelationshipOriginColumn,
)
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.workspace.errors import WorkspaceError


@dataclass(frozen=True, slots=True, repr=False)
class _RelationshipProjection:
    """Index selected retained relationship facts once per captured model."""

    model: CompanyProjectionModel
    fields: tuple[tuple[int, str, str, str], ...]

    @classmethod
    def build(
        cls, model: CompanyProjectionModel, selected: tuple[str, ...]
    ) -> _RelationshipProjection:
        policy = odoo_source_policy(model.manifest.odoo_major)
        if policy is None:
            raise MigrationFoundationError(
                "Company matching source policy is unavailable"
            )
        requested = frozenset(selected)
        # An authored group already carries the operator's exact direct
        # relationship actions. Retain their facts once during the same
        # bounded source scan; do not ask for a second technical field list.
        authored = model.scope.authoring
        if authored is not None:
            requested |= frozenset(authored.admitted_relationship_fields(model.manifest.model))
        fields = tuple(
            (index, name, kind, related)
            for index, (name, kind, related, _) in enumerate(
                model.manifest.relationship_rules
            )
            if name in requested
        )
        if (
            len(fields) != len(requested)
            or len(fields) > policy.max_relationship_fields
            or any(
                kind not in policy.capture_relationship_types
                for _, _, kind, _ in fields
            )
        ):
            raise WorkspaceError(
                "Choose relationships retained in the accepted company capture"
            )
        return cls(model, fields)

    @property
    def names(self) -> tuple[str, ...]:
        """Return the selected captured field names in manifest order."""
        return tuple(name for _, name, _, _ in self.fields)

    def values(self, record: CompanyContextRecord) -> tuple[tuple[int, ...], ...]:
        if record.model is not self.model:
            raise MigrationFoundationError(
                "Company context matching origin model changed"
            )
        retained: list[tuple[int, ...]] = []
        for index, name, _, _ in self.fields:
            facts = record.relationships
            if index >= len(facts) or facts[index][0] != name:
                raise MigrationFoundationError(
                    "Company context relationship coverage changed"
                )
            retained.append(facts[index][1])
        return tuple(retained)


class _OriginPages:
    """Build bounded columnar pages while the authenticated observations stream."""

    def __init__(self, projection: _RelationshipProjection) -> None:
        self.projection = projection
        policy = odoo_source_policy(projection.model.manifest.odoo_major)
        if policy is None:
            raise MigrationFoundationError(
                "Company matching source policy is unavailable"
            )
        self.page_size = min(policy.page_size, ODOO_ORIGIN_BATCH_MAX_ROWS)
        self.maximum_rows = policy.max_rows
        self.maximum_members = policy.max_relationship_members_per_row
        self.count = 0
        self.last_id = 0
        self.identifiers: list[int] = []
        self.write_dates: list[datetime | None] = []
        self.values: tuple[list[tuple[int, ...]], ...] = tuple(
            [] for _ in projection.fields
        )
        self.pages: list[OdooOriginBatch] = []

    def add(self, record: CompanyContextRecord, ordinal: int) -> int:
        identifier = record.origin.record_id
        if (
            ordinal != self.count + 1
            or ordinal > self.maximum_rows
            or identifier <= self.last_id
        ):
            raise MigrationFoundationError(
                "Company context matching origin order changed"
            )
        members = self.projection.values(record)
        if any(len(values) > self.maximum_members for values in members):
            raise MigrationFoundationError(
                "Company context relationship member limit exceeded"
            )
        self.count = ordinal
        self.last_id = identifier
        self.identifiers.append(identifier)
        self.write_dates.append(record.origin.write_date)
        for column, values in zip(self.values, members, strict=True):
            column.append(values)
        # Conservatively charge both page-builder and immutable page containers,
        # normalized relationship member references and ID objects; a shared
        # Python object can be reused across contexts but is charged in each.
        retained = (
            2 * getsizeof((identifier, record.origin.write_date, *members))
            + getsizeof(identifier)
            + getsizeof(record.origin.write_date)
            + sum(
                2 * getsizeof(values) + len(values) * getsizeof(2**63 - 1)
                for values in members
            )
        )
        if len(self.identifiers) == self.page_size:
            self._flush()
        return retained

    def _flush(self) -> None:
        if not self.identifiers:
            return
        try:
            page = OdooOriginBatch(
                self.count - len(self.identifiers) + 1,
                tuple(self.identifiers),
                tuple(self.write_dates),
                tuple(
                    OdooRelationshipOriginColumn(name, kind, related, tuple(values))
                    for (_, name, kind, related), values in zip(
                        self.projection.fields, self.values, strict=True
                    )
                ),
            )
        except OdooProvenanceError as error:
            raise MigrationFoundationError(
                "Company context matching origin evidence is inconsistent"
            ) from error
        self.pages.append(page)
        self.identifiers.clear()
        self.write_dates.clear()
        for column in self.values:
            column.clear()

    def finish(self, expected_count: int) -> tuple[OdooOriginBatch, ...]:
        if self.count != expected_count:
            raise MigrationFoundationError(
                "Company context matching origin coverage changed"
            )
        self._flush()
        return tuple(self.pages)


class CompanyContextOriginCollector:
    """Retain one exact origin page sequence per observed context and model."""

    def __init__(self, required: Mapping[str, tuple[str, ...]]) -> None:
        self.required = required
        self._projections: dict[str, _RelationshipProjection] = {}
        self._pages: dict[tuple[str, str], _OriginPages] = {}

    def _projection(self, model: CompanyProjectionModel) -> _RelationshipProjection:
        dataset_id = model.manifest.dataset_id
        projection = self._projections.get(dataset_id)
        if projection is None:
            projection = _RelationshipProjection.build(
                model, self.required.get(dataset_id, ())
            )
            self._projections[dataset_id] = projection
        return projection

    def add(self, record: CompanyContextRecord, ordinal: int) -> int:
        """Append one actually observed row and return its budget charge."""
        model = record.model
        projection = self._projection(model)
        key = record.context.context_hash, model.manifest.dataset_id
        pages = self._pages.get(key)
        if pages is None:
            pages = _OriginPages(projection)
            self._pages[key] = pages
        return pages.add(record, ordinal)

    def origin_fields(
        self,
        models: Sequence[CompanyProjectionModel],
    ) -> Mapping[str, tuple[str, ...]]:
        """Validate retained fields for all accepted models, even empty ones."""
        accepted_ids = {model.manifest.dataset_id for model in models}
        if not set(self.required).issubset(accepted_ids):
            raise WorkspaceError(
                "Choose relationships retained in the accepted company capture"
            )
        return MappingProxyType(
            {
                model.manifest.dataset_id: self._projection(model).names
                for model in models
            }
        )

    def take(
        self, model: CompanyProjectionModel, context_hash: str, expected_count: int
    ) -> tuple[OdooOriginBatch, ...]:
        """Detach one complete origin sequence; zero observed rows has no page."""
        self._projection(model)
        pages = self._pages.pop((context_hash, model.manifest.dataset_id), None)
        if pages is None:
            if expected_count != 0:
                raise MigrationFoundationError(
                    "Company context matching origin coverage changed"
                )
            return ()
        return pages.finish(expected_count)

    def require_complete(self) -> None:
        """Ensure no observed context/model combination was omitted from inputs."""
        if self._pages:
            raise MigrationFoundationError(
                "Company matching candidate has unexpected origin rows"
            )
