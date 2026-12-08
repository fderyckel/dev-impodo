"""Build protected singleton matching inputs from one authenticated source scan.

The shared matcher receives exact schema and context-bound logical selection
contracts with an operation-local reader. This module does not manufacture
live source credentials, publish an ordinary selection, or admit a target.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from sys import getsizeof
from types import MappingProxyType
from uuid import UUID, uuid5

from impodo.application.data_version.company_archive_coordinator import (
    CompanyArchiveRestoreCoordinator,
)
from impodo.application.data_version.company_context_origins import (
    CompanyContextOriginCollector,
)
from impodo.application.data_version.company_context_relationship_scope import (
    CompanyMatchingRelationshipScope,
    bind_company_matching_relationship_scope,
    revalidate_company_matching_relationship_scope,
)
from impodo.application.data_version.company_source_projection import (
    AcceptedArchiveCompanyProjection,
    CompanyGroupSourceProjection,
    CompanySourceMatchingDescription,
    CompanySourceProjection,
    CompanySourceProjectionService,
)
from impodo.application.destination_matching_service import (
    DestinationMatchKeyChoice,
    destination_match_scope_candidates,
)
from impodo.domain.odoo.company_source_projection import (
    CompanyContextRecord,
    CompanyProjectionModel,
)
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.odoo_relationship_scope import OdooRelationshipScope
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    CaptureScalar,
    require_not_cancelled,
)
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.preparation.source import SourceRow
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_hash,
    require_uuid,
    utc_now,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor
from impodo.domain.workspace.business_keys import governed_transfer_identity
from impodo.domain.workspace.contracts import (
    SchemaModel,
    SourceDataset,
    SourceSelection,
    canonical_mapping_source_selection,
)
from impodo.domain.workspace.destination_matching import DESTINATION_NO_WRITE_HANDLINGS
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.portable_identity import portable_components


@dataclass(frozen=True, slots=True, repr=False)
class CompanyContextSourceSchema:
    """Exact retained model metadata for one protected source singleton."""

    models: tuple[SchemaModel, ...]
    odoo_version: str
    content_hash: str


@dataclass(frozen=True, slots=True, repr=False)
class _DatasetRows:
    projection: _ColumnProjection
    rows: tuple[tuple[CaptureScalar, ...], ...]
    _positions: Mapping[str, int] = field(init=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "_positions",
            MappingProxyType(
                {key: index for index, key in enumerate(self.projection.column_keys)}
            ),
        )

    def positions(self, keys: Sequence[str]) -> tuple[int, ...]:
        if (
            not keys
            or len(keys) != len(set(keys))
            or any(key not in self._positions for key in keys)
        ):
            raise WorkspaceError(
                "Choose scalar matching columns retained for this company context"
            )
        return tuple(self._positions[key] for key in keys)

    def require_observed_row(self, record: CompanyContextRecord, ordinal: int) -> None:
        if type(ordinal) is not int or not 1 <= ordinal <= len(self.rows):
            raise MigrationFoundationError(
                "Company context matching row coverage changed"
            )
        self.projection.require_observed_cells(record, self.rows[ordinal - 1])


@dataclass(frozen=True, slots=True, repr=False)
class CompanyContextSourceValues:
    """Protected, immutable matching operands retained for one operation view."""

    matching_workspace_id: str
    context_hash: str
    _datasets: Mapping[str, _DatasetRows]

    def _read(
        self, workspace_id: str, dataset_id: str, keys: Sequence[str]
    ) -> tuple[_DatasetRows, tuple[int, ...]]:
        if workspace_id != self.matching_workspace_id:
            raise WorkspaceError(
                "Company context matching belongs to another workspace"
            )
        dataset = self._datasets.get(dataset_id)
        if dataset is None:
            raise WorkspaceError("Choose a current company context matching dataset")
        return dataset, dataset.positions(keys)

    def require_columns(self, dataset_id: str, keys: Sequence[str]) -> None:
        """Validate retained column coverage without materializing any rows."""
        self._read(self.matching_workspace_id, dataset_id, keys)

    def _iter_full_rows(self, dataset: SourceDataset) -> Iterator[SourceRow]:
        """Expose every authenticated scalar in shared compiler row format.

        A matching-only view may not have retained all columns. Reject that
        incomplete view rather than supplying a missing field as a blank.
        Each row is a fresh dictionary; no ordinary SourceSnapshot is forged.
        """
        columns = tuple(dataset.columns)
        rows, positions = self._read(
            self.matching_workspace_id, dataset.dataset_id,
            tuple(column.stable_key for column in columns),
        )
        model = rows.projection.model
        if (
            dataset.name != model.manifest.model
            or columns != model.columns
            or dataset.row_count != len(rows.rows)
        ):
            raise WorkspaceError("Company full source row evidence changed")
        for ordinal, row in enumerate(rows.rows, 1):
            yield SourceRow(ordinal, {
                column.source_name: row[position]
                for column, position in zip(columns, positions, strict=True)
            })

    def require_preserved_by(self, expanded: CompanyContextSourceValues) -> None:
        """Ensure a full context scan preserves exact prior retained operands."""
        if (
            expanded.matching_workspace_id != self.matching_workspace_id
            or expanded.context_hash != self.context_hash
            or set(expanded._datasets) != set(self._datasets)
        ):
            raise MigrationFoundationError("Company expanded source context changed")
        for dataset_id, previous in self._datasets.items():
            current, positions = expanded._read(
                self.matching_workspace_id, dataset_id, previous.projection.column_keys
            )
            if (
                previous.projection.model != current.projection.model
                or len(previous.rows) != len(current.rows)
                or any(
                    any(
                        type(value) is not type(row[position]) or value != row[position]
                        for value, position in zip(old, positions, strict=True)
                    )
                    for old, row in zip(previous.rows, current.rows, strict=True)
                )
            ):
                raise MigrationFoundationError("Company expanded source operands changed")

    def require_observed_row(
        self, record: CompanyContextRecord, context_row_ordinal: int
    ) -> None:
        """Compare original typed retained cells to an authenticated observation."""
        dataset = self._datasets.get(record.model.manifest.dataset_id)
        if record.context.context_hash != self.context_hash or dataset is None:
            raise MigrationFoundationError(
                "Company context matching observation changed"
            )
        dataset.require_observed_row(record, context_row_ordinal)

    def source_condition_rows(
        self, workspace_id: str, dataset_id: str, source_column_keys: Sequence[str]
    ) -> tuple[tuple[object, ...], ...]:
        """Return original typed rule operands, without trimming or blank coercion."""
        dataset, positions = self._read(workspace_id, dataset_id, source_column_keys)
        return tuple(
            tuple(row[position] for position in positions) for row in dataset.rows
        )

    def source_identity_counts(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_key: str,
        *,
        maximum_distinct_values: int,
    ) -> tuple[tuple[str, int], ...]:
        """Count exact keys with the shared ordered-key normalization and cap."""
        if type(maximum_distinct_values) is not int or maximum_distinct_values < 1:
            raise ValueError("maximum_distinct_values must be positive")
        dataset, (position,) = self._read(
            workspace_id, dataset_id, (source_column_key,)
        )
        counts: Counter[str] = Counter()
        for row in dataset.rows:
            key = portable_components((row[position],))[0]
            if key:
                counts[key] += 1
                if len(counts) > maximum_distinct_values:
                    raise WorkspaceError(
                        "Company context matching exceeds the distinct key limit"
                    )
        return tuple(
            sorted(counts.items(), key=lambda item: (item[0].casefold(), item[0]))
        )

    def source_key_rows(
        self, workspace_id: str, dataset_id: str, source_column_key: str
    ) -> tuple[str | None, ...]:
        """Return one normalized key column in observed context row order."""
        dataset, (position,) = self._read(
            workspace_id, dataset_id, (source_column_key,)
        )
        return tuple(
            portable_components((row[position],))[0] or None for row in dataset.rows
        )

    def source_key_tuples(
        self, workspace_id: str, dataset_id: str, source_column_keys: Sequence[str]
    ) -> tuple[tuple[str | None, ...], ...]:
        """Return composite keys using the same portable identity components."""
        dataset, positions = self._read(workspace_id, dataset_id, source_column_keys)
        return tuple(
            tuple(
                value or None
                for value in portable_components(
                    tuple(row[position] for position in positions)
                )
            )
            for row in dataset.rows
        )


@dataclass(frozen=True, slots=True, repr=False)
class CompanyContextMatchingInput:
    """One read-only protected source view for the ordinary matching engine."""

    context_hash: str
    selection: SourceSelection
    schema: CompanyContextSourceSchema
    source_values: CompanyContextSourceValues
    source_origins: Mapping[str, tuple[OdooOriginBatch, ...]]
    source_origin_fields: Mapping[str, tuple[str, ...]]
    relationship_review: CompanyMatchingRelationshipScope

    def __repr__(self) -> str:
        """Keep protected operands and incidental memory addresses out of repr."""
        return "<CompanyContextMatchingInput protected>"

    def iter_full_rows(self, dataset_id: str) -> Iterator[SourceRow]:
        """Read complete typed rows of an exact authenticated context dataset."""
        if self.source_values.context_hash != self.context_hash:
            raise MigrationFoundationError("Company full source context changed")
        selected = next(
            (dataset for dataset in self.selection.datasets if dataset.dataset_id == dataset_id),
            None,
        )
        if selected is None:
            raise WorkspaceError("Choose a current company execution source dataset")
        return self.source_values._iter_full_rows(selected)

    @property
    def relationship_scope(self) -> OdooRelationshipScope:
        """Return only the effective capture-bound relationship review."""
        return self.relationship_review.scope

    def require_matching_choices(
        self, choices: Sequence[DestinationMatchKeyChoice]
    ) -> None:
        """Require retained keys, observed origins and explicitly reviewed scopes."""
        by_dataset = {choice.dataset_id: choice for choice in choices}
        if len(by_dataset) != len(choices) or set(by_dataset) != {
            dataset.dataset_id for dataset in self.selection.datasets
        }:
            raise WorkspaceError(
                "Choose one matching identity for each company context dataset"
            )
        models = {model.name: model for model in self.schema.models}
        scope_candidates = destination_match_scope_candidates(
            self.selection, self.schema, self.relationship_scope
        )
        for dataset in self.selection.datasets:
            choice = by_dataset[dataset.dataset_id]
            profile = governed_transfer_identity(
                models[dataset.name], odoo_version=self.schema.odoo_version
            )
            if (
                choice.destination_handling == "reference_only"
                and dataset.name not in self.relationship_review.reference_models
            ):
                raise WorkspaceError(
                    "Company reference-only matching requires an explicitly reviewed relationship scope"
                )
            if (
                dataset.name in self.relationship_review.reference_models
                and choice.destination_handling not in DESTINATION_NO_WRITE_HANDLINGS
            ):
                raise WorkspaceError(
                    "Company reviewed references must use existing destination records"
                )
            scopes = choice.scope_fields
            if profile is not None and profile.hierarchy_spec is not None:
                if scopes not in ((), profile.scope_fields):
                    raise WorkspaceError("Keep the required company hierarchy identity")
                scopes = profile.scope_fields
            retained = self.source_origin_fields[dataset.dataset_id]
            offered = {name for name, _ in scope_candidates.get(dataset.dataset_id, ())}
            if any(
                name not in retained
                or name not in offered
                or not self.relationship_review.allows(dataset.name, name)
                for name in scopes
            ):
                raise WorkspaceError(
                    "Company relationship matching requires a retained and reviewed relationship scope"
                )
            self.source_values.require_columns(
                dataset.dataset_id, choice.source_column_keys
            )
            conditions = tuple(
                dict.fromkeys(
                    condition.source_column_key
                    for condition in choice.row_inclusion.conditions
                )
            )
            if conditions:
                self.source_values.require_columns(dataset.dataset_id, conditions)


@dataclass(frozen=True, slots=True, repr=False)
class CompanyContextMatchingInputs:
    """All singleton input views from the same accepted projection receipt."""

    projection: CompanyGroupSourceProjection
    contexts: tuple[CompanyContextMatchingInput, ...]
    _by_context: Mapping[str, CompanyContextMatchingInput] = field(
        init=False, compare=False
    )

    def __post_init__(self) -> None:
        by_context = {context.context_hash: context for context in self.contexts}
        expected = tuple(
            key for key, _ in self.projection.receipt.models[0].context_row_counts
        )
        if len(by_context) != len(self.contexts) or tuple(by_context) != expected:
            raise MigrationFoundationError(
                "Company matching context views are incomplete"
            )
        if isinstance(self.projection, AcceptedArchiveCompanyProjection):
            admission = self.projection.admission
            if (
                admission is None or admission.receipt != self.projection.receipt.acceptance
                or admission.package != self.projection.package or admission.data_version != self.projection.data_version
                or any(context.source_values.matching_workspace_id != admission.coordinator.workspace_id for context in self.contexts)
            ):
                raise MigrationFoundationError("Company archive matching requires its exact admitted coordinator")
        object.__setattr__(self, "_by_context", MappingProxyType(by_context))

    @property
    def archive_coordinator(self) -> CompanyArchiveRestoreCoordinator | None:
        if isinstance(self.projection, CompanySourceProjection):
            return None
        admission = self.projection.admission
        if admission is None:
            raise MigrationFoundationError("Company archive matching coordinator is missing")
        return admission.coordinator

    @property
    def source_workspace_id(self) -> str:
        if isinstance(self.projection, CompanySourceProjection):
            return self.projection.receipt.acceptance.source_workspace_id
        admission = self.projection.admission
        if admission is None:
            raise MigrationFoundationError("Company archive matching coordinator is missing")
        return admission.source_workspace_id

    def context_for(self, context_hash: str) -> CompanyContextMatchingInput:
        """Resolve only an authenticated selected singleton, not a broad view."""
        context = self._by_context.get(context_hash)
        if context is None:
            raise WorkspaceError("Choose a current selected company matching context")
        return context


@dataclass(frozen=True, slots=True, repr=False)
class _ColumnProjection:
    model: CompanyProjectionModel
    column_keys: tuple[str, ...]
    slots: tuple[tuple[bool, int, str], ...]

    @classmethod
    def build(
        cls, model: CompanyProjectionModel, required: tuple[str, ...]
    ) -> _ColumnProjection:
        selected = frozenset(required)
        columns = tuple(
            column for column in model.columns if column.stable_key in selected
        )
        if len(columns) != len(required):
            raise WorkspaceError(
                "Choose scalar matching columns from the accepted company capture"
            )
        scoped = {
            name: index for index, name in enumerate(model.manifest.scoped_fields)
        }
        shared = {
            name: index
            for index, name in enumerate(
                column.source_name
                for column in model.columns
                if column.source_name not in scoped
            )
        }
        slots = tuple(
            (True, scoped[column.source_name], column.source_name)
            if column.source_name in scoped
            else (False, shared[column.source_name], column.source_name)
            for column in columns
        )
        return cls(model, tuple(column.stable_key for column in columns), slots)

    def row(self, record: CompanyContextRecord) -> tuple[CaptureScalar, ...]:
        if record.model is not self.model:
            raise MigrationFoundationError("Company context matching model changed")
        values: list[CaptureScalar] = []
        for scoped, index, name in self.slots:
            facts = record.observation.values if scoped else record.shared_values
            if index >= len(facts) or facts[index][0] != name:
                raise MigrationFoundationError(
                    "Company context matching scalar coverage changed"
                )
            values.append(facts[index][1])
        return tuple(values)

    def require_observed_cells(
        self, record: CompanyContextRecord, expected: tuple[CaptureScalar, ...]
    ) -> None:
        # A later authenticated scan may construct a new model object. Compare
        # immutable package/plan bindings rather than model object identity.
        if (
            record.model.source_package_hash != self.model.source_package_hash
            or record.model.acceptance_request_hash
            != self.model.acceptance_request_hash
            or record.model.manifest.plan_hash != self.model.manifest.plan_hash
            or record.model.manifest.dataset_id != self.model.manifest.dataset_id
        ):
            raise MigrationFoundationError("Company context matching model changed")
        for (scoped, index, name), expected_value in zip(
            self.slots, expected, strict=True
        ):
            facts = record.observation.values if scoped else record.shared_values
            if index >= len(facts) or facts[index][0] != name:
                raise MigrationFoundationError(
                    "Company context matching scalar coverage changed"
                )
            value = facts[index][1]
            if type(value) is not type(expected_value) or value != expected_value:
                raise MigrationFoundationError(
                    "Company context matching scalar observation changed"
                )


class _CandidateCollector:
    """Hold requested scalars and protected origins in one bounded candidate."""

    def __init__(
        self,
        required: Mapping[str, tuple[str, ...]],
        required_relationships: Mapping[str, tuple[str, ...]],
    ) -> None:
        self.required = required
        self.origins = CompanyContextOriginCollector(required_relationships)
        self.projections: dict[str, _ColumnProjection] = {}
        self.rows: dict[tuple[str, str], list[tuple[CaptureScalar, ...]]] = {}
        self.retained_bytes = 0
        self.maximum_bytes: int | None = None

    def columns(self, model: CompanyProjectionModel) -> _ColumnProjection:
        dataset_id = model.manifest.dataset_id
        projection = self.projections.get(dataset_id)
        if projection is None:
            required = self.required.get(dataset_id)
            if required is None:
                raise WorkspaceError(
                    "Retain matching columns for every accepted company dataset"
                )
            projection = _ColumnProjection.build(model, required)
            self.projections[dataset_id] = projection
        return projection

    def add(self, record: CompanyContextRecord, ordinal: int) -> None:
        model = record.model
        policy = odoo_source_policy(model.manifest.odoo_major)
        if policy is None:
            raise MigrationFoundationError(
                "Company matching source policy is unavailable"
            )
        if self.maximum_bytes is None:
            self.maximum_bytes = policy.max_snapshot_bytes
        elif self.maximum_bytes != policy.max_snapshot_bytes:
            raise MigrationFoundationError("Company matching source policy changed")
        projection = self.columns(model)
        rows = self.rows.setdefault(
            (record.context.context_hash, model.manifest.dataset_id), []
        )
        if ordinal != len(rows) + 1 or ordinal > policy.max_rows:
            raise MigrationFoundationError("Company context matching row order changed")
        row = projection.row(record)
        # Count scalar objects conservatively even when shared values happen to
        # reuse a Python reference between contexts. Include list/tuple owners.
        self.retained_bytes += (
            2 * getsizeof(row)
            + sum(getsizeof(value) for value in row)
            + self.origins.add(record, ordinal)
        )
        if self.retained_bytes > self.maximum_bytes:
            raise WorkspaceError(
                "Company matching inputs exceed the protected candidate size limit. Choose fewer matching columns or relationships, or capture fewer models."
            )
        rows.append(row)

    def take(
        self, model: CompanyProjectionModel, context_hash: str, expected_count: int
    ) -> _DatasetRows:
        projection = self.columns(model)
        rows = self.rows.pop((context_hash, model.manifest.dataset_id), [])
        if len(rows) != expected_count:
            raise MigrationFoundationError(
                "Company matching context row coverage changed"
            )
        return _DatasetRows(projection, tuple(rows))


class CompanyContextMatchingSourceService:
    """Prepare all selected singleton operands without per-company source I/O."""

    def __init__(self, projection: CompanySourceProjectionService) -> None:
        self._projection = projection

    def describe(
        self, source_workspace_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str | None = None,
    ) -> CompanySourceMatchingDescription:
        """Expose the existing accepted metadata without building matching operands."""
        return self._projection.describe(
            source_workspace_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )

    def describe_archive(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str,
    ) -> CompanySourceMatchingDescription:
        return self._projection.describe_archive(
            project_id, data_version_id, actor=actor,
            expected_acceptance_request_hash=expected_acceptance_request_hash,
        )

    def prepare(
        self,
        source_workspace_id: str,
        *,
        actor: Actor,
        matching_workspace_id: str,
        required_columns: Mapping[str, Sequence[str]],
        required_relationships: Mapping[str, Sequence[str]] | None = None,
        reviewed_relationship_scope: OdooRelationshipScope | None = None,
        checked_relationship_review: CompanyMatchingRelationshipScope | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyContextMatchingInputs:
        """Scan once and release no candidate until receipt authentication succeeds."""
        return self._prepare(
            lambda consume: self._projection.scan(source_workspace_id, actor=actor, consume_context=consume, cancellation=cancellation),
            actor=actor, matching_workspace_id=matching_workspace_id, required_columns=required_columns,
            required_relationships=required_relationships, reviewed_relationship_scope=reviewed_relationship_scope,
            checked_relationship_review=checked_relationship_review, cancellation=cancellation,
        )

    def prepare_archive(
        self, project_id: str, data_version_id: str, *, actor: Actor,
        expected_acceptance_request_hash: str, matching_workspace_id: str,
        required_columns: Mapping[str, Sequence[str]],
        required_relationships: Mapping[str, Sequence[str]] | None = None,
        reviewed_relationship_scope: OdooRelationshipScope | None = None,
        checked_relationship_review: CompanyMatchingRelationshipScope | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyContextMatchingInputs:
        """Build exact same bounded inputs from an accepted local archive coordinator."""
        return self._prepare(
            lambda consume: self._projection.scan_archive(
                project_id, data_version_id, expected_acceptance_request_hash=expected_acceptance_request_hash,
                actor=actor, consume_context=consume, cancellation=cancellation,
            ),
            actor=actor, matching_workspace_id=matching_workspace_id, required_columns=required_columns,
            required_relationships=required_relationships, reviewed_relationship_scope=reviewed_relationship_scope,
            checked_relationship_review=checked_relationship_review, cancellation=cancellation,
        )

    def _prepare(
        self, scan: Callable[[Callable[[CompanyContextRecord, int], None]], CompanyGroupSourceProjection],
        *, actor: Actor, matching_workspace_id: str, required_columns: Mapping[str, Sequence[str]],
        required_relationships: Mapping[str, Sequence[str]] | None,
        reviewed_relationship_scope: OdooRelationshipScope | None,
        checked_relationship_review: CompanyMatchingRelationshipScope | None,
        cancellation: CancellationProbe | None,
    ) -> CompanyContextMatchingInputs:
        require_uuid(matching_workspace_id, "matching_workspace_id")
        if reviewed_relationship_scope is not None and checked_relationship_review is not None:
            raise WorkspaceError("Choose one reviewed company relationship scope")
        required: dict[str, tuple[str, ...]] = {}
        for dataset_id, keys in required_columns.items():
            if (
                isinstance(keys, (str, bytes))
                or not keys
                or len(keys) != len(set(keys))
                or any(not isinstance(key, str) or not key for key in keys)
            ):
                raise WorkspaceError("Choose distinct retained scalar matching columns")
            required[dataset_id] = tuple(keys)
        if not required:
            raise WorkspaceError(
                "Choose matching columns for the accepted company datasets"
            )
        relationships: dict[str, tuple[str, ...]] = {}
        for dataset_id, names in (required_relationships or {}).items():
            if (
                isinstance(names, (str, bytes))
                or len(names) != len(set(names))
                or any(not isinstance(name, str) or not name for name in names)
            ):
                raise WorkspaceError(
                    "Choose distinct retained company relationship fields"
                )
            relationships[dataset_id] = tuple(names)
        collector = _CandidateCollector(required, relationships)
        projection = scan(collector.add)
        require_not_cancelled(cancellation)
        if set(required) != {model.manifest.dataset_id for model in projection.models}:
            raise WorkspaceError(
                "Retain matching columns for every accepted company dataset"
            )
        origin_fields = collector.origins.origin_fields(projection.models)
        relationship_review = (
            revalidate_company_matching_relationship_scope(
                projection, retained_relationships=origin_fields,
                checked=checked_relationship_review,
            )
            if checked_relationship_review is not None
            else bind_company_matching_relationship_scope(
                projection, retained_relationships=origin_fields,
                reviewed_scope=reviewed_relationship_scope,
            )
        )
        contexts = _build_views(
            projection,
            collector,
            matching_workspace_id,
            actor,
            origin_fields,
            relationship_review,
            cancellation,
        )
        if collector.rows:
            raise MigrationFoundationError(
                "Company matching candidate has unexpected context rows"
            )
        collector.origins.require_complete()
        return CompanyContextMatchingInputs(projection, contexts)


def _build_views(
    projection: CompanyGroupSourceProjection,
    collector: _CandidateCollector,
    matching_workspace_id: str,
    actor: Actor,
    origin_fields: Mapping[str, tuple[str, ...]],
    relationship_review: CompanyMatchingRelationshipScope,
    cancellation: CancellationProbe | None,
) -> tuple[CompanyContextMatchingInput, ...]:
    """Bind each context selection to its exact authenticated metadata and rows."""
    verified = projection.verified_models
    if tuple(item.manifest for item in verified) != tuple(
        model.manifest for model in projection.models
    ):
        raise MigrationFoundationError("Company matching schema evidence is incomplete")
    receipts = {item.dataset_id: item for item in projection.receipt.models}
    counts = {
        dataset_id: dict(receipt.context_row_counts)
        for dataset_id, receipt in receipts.items()
    }
    major = projection.models[0].manifest.odoo_major
    if any(
        item.schema.odoo_major != major or item.schema.model != item.manifest.model
        for item in verified
    ):
        raise MigrationFoundationError("Company matching source schema changed")
    schema_models = tuple(item.schema.to_schema_model() for item in verified)
    schema_facts = tuple(
        (
            item.manifest.dataset_id,
            item.schema.content_hash,
            item.source_binding.schema_scope_hash,
        )
        for item in verified
    )
    accepted = projection.receipt.acceptance
    projection_hash = projection.receipt.content_hash
    created_at = utc_now()
    views: list[CompanyContextMatchingInput] = []
    for context_hash, _ in projection.receipt.models[0].context_row_counts:
        require_not_cancelled(cancellation)
        datasets: list[SourceDataset] = []
        retained: dict[str, _DatasetRows] = {}
        origins: dict[str, tuple[OdooOriginBatch, ...]] = {}
        for model, item in zip(projection.models, verified, strict=True):
            dataset_id = item.manifest.dataset_id
            receipt = receipts[dataset_id]
            count = counts[dataset_id][context_hash]
            retained[dataset_id] = collector.take(model, context_hash, count)
            origins[dataset_id] = collector.origins.take(model, context_hash, count)
            binding = replace(
                item.source_binding,
                capture_selection_hash=content_hash(
                    {
                        "kind": "COMPANY_CONTEXT_MATCHING_SOURCE",
                        "projection_hash": projection_hash,
                        "plan_hash": receipt.plan_hash,
                        "dataset_id": dataset_id,
                        "context_hash": context_hash,
                        "schema_hash": item.schema.content_hash,
                        "retained_relationship_fields": origin_fields[dataset_id],
                        "relationship_review_hash": relationship_review.content_hash,
                    }
                ),
                context_hash=context_hash,
            )
            datasets.append(
                SourceDataset(
                    dataset_id, item.manifest.model, binding, count, model.columns
                )
            )
        selection = canonical_mapping_source_selection(
            SourceSelection(
                selection_id=str(
                    uuid5(
                        UUID(accepted.data_version_id),
                        f"company-context:{projection_hash}:{context_hash}",
                    )
                ),
                version=accepted.package_revision,
                data_version_id=accepted.data_version_id,
                created_at=created_at,
                created_by=actor.identity.display_name,
                datasets=tuple(datasets),
                content_hash=projection_hash,
            )
        )
        schema = CompanyContextSourceSchema(
            schema_models,
            f"{major}.0",
            content_hash(
                {
                    "kind": "COMPANY_CONTEXT_MATCHING_SCHEMA",
                    "projection_hash": projection_hash,
                    "context_hash": context_hash,
                    "odoo_major": major,
                    "models": schema_facts,
                    "relationship_review_hash": relationship_review.content_hash,
                }
            ),
        )
        require_hash(schema.content_hash, "company_context_schema_hash")
        views.append(
            CompanyContextMatchingInput(
                context_hash,
                selection,
                schema,
                CompanyContextSourceValues(
                    matching_workspace_id, context_hash, MappingProxyType(retained)
                ),
                MappingProxyType(origins),
                origin_fields,
                relationship_review,
            )
        )
    return tuple(views)
