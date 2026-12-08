"""Build bounded immutable categorical evidence from frozen source snapshots."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Protocol

from impodo.application.data_version.source_snapshots import (
    included_parent_rows_from_snapshots,
    validate_snapshot_for_dataset,
    validate_source_snapshot_path,
)
from impodo.application.shared.artifacts import (
    ArtifactStoreError,
    DataVersionSourceArtifactStore,
)
from impodo.application.shared.columnar_runtime import configure_columnar_runtime
from impodo.domain.mapping.contracts import (
    MAX_CATEGORICAL_EVIDENCE_VALUES,
    MAX_INCOMING_RELATIONSHIP_EVIDENCE_VALUES,
    MAX_VALUE_MAPPINGS,
    CategoricalCoveragePolicy,
    DatasetMapping,
    MappingDefinition,
    RelationshipMapping,
    ResolverOrigin,
    RowInclusionPolicy,
    ScalarFieldMapping,
    ScalarValueSource,
    relationship_target_fields,
)
from impodo.domain.mapping.row_inclusion import IncludedParentRows, row_is_included
from impodo.domain.mapping.scalar_values import (
    ScalarValueError,
    evaluate_scalar_mapping_value,
)
from impodo.domain.mapping.source_conditions import SourceConditionValueError
from impodo.domain.mapping.validation.evidence import (
    CategoricalCoverageEvidence,
    CategoricalFieldResult,
    CategoricalValueCount,
    MappingValidationIssue,
)
from impodo.domain.preparation.source import SourceLoadError
from impodo.domain.serialization import content_hash
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.source_snapshot import (
    SOURCE_ROW_COLUMN,
    EncodedSourceCell,
    SourceSnapshot,
    SourceSnapshotContractError,
)
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SourceDataset,
    SourceSelection,
)
from impodo.domain.workspace.errors import WorkspaceError

from .logical_source_values import LogicalSourceValues

configure_columnar_runtime()

import polars as pl

CATEGORICAL_SCAN_CONTRACT_HASH = content_hash(
    {
        "contract_version": 5,
        "input": "source_snapshot_value_columns",
        "blank": "trimmed_empty_excluded",
        "grouping": "exact_utf8_tuple",
        "maximum_distinct_values_per_field": {
            "explicit_mapping": MAX_VALUE_MAPPINGS,
            "exact_policy": MAX_CATEGORICAL_EVIDENCE_VALUES,
            "exact_incoming_relationship": (
                MAX_INCOMING_RELATIONSHIP_EVIDENCE_VALUES
            ),
        },
        "dataset_reads": "one_projected_scan",
        "derived_exact_business_key": "covered_without_physical_projection",
        "joined_values": "reviewed_narrow_projection_with_all_input_snapshot_hashes",
    }
)
CATEGORICAL_PROVIDER_SEMANTICS_HASH = content_hash(
    {
        "contract_version": 5,
        "explicit_match_choice": "str(raw).strip()",
        "exact_target_value": "evaluate_scalar_mapping_value",
        "relationship_choice": "str(raw).strip()",
        "blank_policy": "governed_separately",
        "target_reference_resolution": "deferred_to_preparation",
        "target_then_dataset": (
            "exact_or_reviewed_target_key_else_incoming_resolution"
        ),
        "conditional_selection": "ordered_first_match_with_typed_inputs",
        "conditional_blank_domain": "included",
        "constant_existing_relationship": "portable_ordered_business_reference",
        "derived_dataset_exact_business_key": (
            "covered_by_policy_with_resolution_deferred_to_preparation"
        ),
    }
)


class CategoricalSourceRepository(Protocol):
    """Read frozen source selections and their current immutable snapshots."""

    def get_source_selection(self, workspace_id: str) -> SourceSelection | None:
        """Return the physical selection used to anchor coverage evidence."""
        ...

    def get_mapping_source_selection(
        self, workspace_id: str
    ) -> SourceSelection | None:
        """Return the physical-plus-derived selection for mapping coverage."""
        ...

    def get_current_source_snapshots(
        self, workspace_id: str
    ) -> tuple[SourceSnapshot, ...]:
        """Return frozen snapshots read by ``CategoricalCoverageService.collect``."""
        ...


@dataclass
class _FrozenSourceReads:
    """Share immutable source metadata for the lifetime of one local scan."""

    sources: CategoricalSourceRepository
    workspace_id: str

    @cached_property
    def selection(self) -> SourceSelection:
        selection = self.sources.get_mapping_source_selection(self.workspace_id)
        if selection is None:
            raise WorkspaceError("Frozen source evidence is incomplete")
        return selection

    @cached_property
    def physical(self) -> SourceSelection | None:
        return self.sources.get_source_selection(self.workspace_id)

    @cached_property
    def snapshots(self) -> tuple[SourceSnapshot, ...]:
        return self.sources.get_current_source_snapshots(self.workspace_id)

    @cached_property
    def snapshots_by_dataset(self) -> dict[str, SourceSnapshot]:
        return {item.dataset_id: item for item in self.snapshots}


@dataclass(frozen=True, slots=True)
class CategoricalCoverageCollection:
    """Evidence plus deterministic validation issues produced by one scan."""

    evidence: CategoricalCoverageEvidence
    issues: tuple[MappingValidationIssue, ...]


@dataclass(frozen=True, slots=True)
class SourceIdentityIssueRow:
    """One bounded, ephemeral source row that needs identity correction."""

    row_number: int
    issue_kind: str
    display_field: str
    display_value: str
    matching_value: str


@dataclass(frozen=True, slots=True)
class SourceKeyProjection:
    """Distinct included keys with their source row counts and column names."""

    row_counts: Mapping[tuple[str | None, ...], int]
    column_names: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class _CoverageField:
    path: str
    dataset: DatasetMapping
    target_field: str
    policy: CategoricalCoveragePolicy
    source_column_keys: tuple[str, ...]
    scalar: ScalarFieldMapping | None = None
    relationship: RelationshipMapping | None = None
    target_values: frozenset[str] = frozenset()
    unsupported_reason: str | None = None

    def require_scalar(self) -> ScalarFieldMapping:
        scalar = self.scalar
        if scalar is None:
            raise WorkspaceError("Categorical coverage requires a scalar mapping")
        return scalar

    def require_relationship(self) -> RelationshipMapping:
        relationship = self.relationship
        if relationship is None:
            raise WorkspaceError(
                "Categorical coverage requires a relationship mapping"
            )
        return relationship


class CategoricalCoverageService:
    """Scan each affected source dataset once and close every v11 domain."""

    def __init__(
        self,
        sources: CategoricalSourceRepository,
        artifacts: DataVersionSourceArtifactStore,
        logical_values: LogicalSourceValues | None = None,
    ) -> None:
        self.sources = sources
        self.artifacts = artifacts
        self.logical_values = logical_values

    def included_parent_rows(
        self, workspace_id: str, datasets: tuple[DatasetMapping, ...],
    ) -> dict[str, IncludedParentRows]:
        """Read parent keys only when a mapping explicitly follows a parent."""

        return self._included_parent_rows(_FrozenSourceReads(self.sources, workspace_id), datasets)

    def _included_parent_rows(
        self, reads: _FrozenSourceReads, datasets: tuple[DatasetMapping, ...],
    ) -> dict[str, IncludedParentRows]:
        if not any(item.row_inclusion.included_parent_field for item in datasets):
            return {}
        if reads.physical is None:
            raise WorkspaceError("Frozen parent source evidence is incomplete")
        return included_parent_rows_from_snapshots(
            datasets, reads.physical, reads.snapshots, self.artifacts,
        )

    def source_value_choices(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_key: str,
    ) -> tuple[dict[str, object], ...]:
        """Return bounded choices without materializing rich source rows."""

        selection = self.sources.get_mapping_source_selection(workspace_id)
        if selection is None:
            raise WorkspaceError("Frozen source evidence is incomplete")
        dataset = next(
            (item for item in selection.datasets if item.dataset_id == dataset_id),
            None,
        )
        if dataset is None:
            raise WorkspaceError("Choose a current mapping dataset")
        if source_column_key not in {
            item.stable_key for item in dataset.columns
        }:
            raise WorkspaceError("Choose one current source column")
        physical = self.sources.get_source_selection(workspace_id)
        physical_dataset = next(
            (item for item in physical.datasets if item.dataset_id == dataset_id), None
        ) if physical else None
        if (
            self.logical_values is not None
            and physical is not None
            and (physical_dataset is None or source_column_key not in {
                item.stable_key for item in physical_dataset.columns
            })
        ):
            counts = self.logical_values.counts(
                workspace_id,
                selection,
                dataset_id,
                source_column_key,
                MAX_VALUE_MAPPINGS,
            )
        else:
            frame = self._scan_dataset(
                workspace_id, selection, dataset_id, (source_column_key,),
            )
            counts = _single_column_counts(frame, source_column_key)
        return _value_choices_from_counts(counts)

    def source_value_choices_and_blank_count(
        self, workspace_id: str, selection: SourceSelection, dataset_id: str, source_column_key: str,
        row_inclusion: RowInclusionPolicy,
        *, included_parent: IncludedParentRows | None = None,
    ) -> tuple[tuple[dict[str, object], ...], int]:
        """Keep complete populated choices and count blanks in the saved row scope."""

        keys = tuple(dict.fromkeys((source_column_key, *(
            condition.source_column_key for condition in row_inclusion.conditions
        ), *(included_parent.source_keys if included_parent else ()))))
        frame = self._scan_dataset(workspace_id, selection, dataset_id, keys)
        if included_parent is not None:
            frame = _parent_scoped_frame(frame, row_inclusion, included_parent)
        counts = _single_column_counts(frame, source_column_key)
        blank_count = 0
        try:
            for row in frame.iter_rows(named=True):
                raw = row[source_column_key]
                if (raw is None or not str(raw).strip()) and row_is_included(row_inclusion, row, included_parent):
                    blank_count += 1
        except SourceConditionValueError as error:
            raise WorkspaceError(
                "The saved row-inclusion rule cannot be evaluated on the current frozen source"
            ) from error
        return _value_choices_from_counts(counts), blank_count

    def source_identity_counts(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_key: str,
        *,
        maximum_distinct_values: int,
    ) -> tuple[tuple[str, int], ...]:
        """Return bounded exact-key counts without the quick-match UI ceiling.

        Destination identity checks compare frozen business keys automatically;
        they do not render every value for manual review.  Keeping this method
        separate prevents that read from inheriting the smaller limit used by
        the interactive value-matching control.
        """

        if maximum_distinct_values < 1:
            raise ValueError("maximum_distinct_values must be positive")
        selection = self.sources.get_mapping_source_selection(workspace_id)
        if selection is None:
            raise WorkspaceError("Frozen source evidence is incomplete")
        dataset = next(
            (item for item in selection.datasets if item.dataset_id == dataset_id),
            None,
        )
        if dataset is None:
            raise WorkspaceError("Choose a current mapping dataset")
        if source_column_key not in {
            item.stable_key for item in dataset.columns
        }:
            raise WorkspaceError("Choose one current source matching column")
        frame = self._scan_dataset(
            workspace_id,
            selection,
            dataset_id,
            (source_column_key,),
        )
        counts = _single_column_counts(frame, source_column_key)
        if len(counts) > maximum_distinct_values:
            raise WorkspaceError(
                f"{dataset.name} has {len(counts):,} distinct matching values; "
                "destination matching supports up to "
                f"{maximum_distinct_values:,}"
            )
        return tuple(
            sorted(
                counts.items(),
                key=lambda item: (item[0].casefold(), item[0]),
            )
        )

    def source_key_rows(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_key: str,
    ) -> tuple[str | None, ...]:
        """Return one bounded key column in immutable source-row order.

        This row-aligned projection is used only inside the protected Odoo
        relationship resolver. Callers must not persist the returned values.
        """

        selection = self.sources.get_mapping_source_selection(workspace_id)
        if selection is None:
            raise WorkspaceError("Frozen source evidence is incomplete")
        dataset = next(
            (item for item in selection.datasets if item.dataset_id == dataset_id),
            None,
        )
        if dataset is None or source_column_key not in {
            item.stable_key for item in dataset.columns
        }:
            raise WorkspaceError("Choose one current source matching column")
        frame = self._scan_dataset(
            workspace_id,
            selection,
            dataset_id,
            (source_column_key,),
        )
        values: list[str | None] = []
        for raw in frame.get_column(source_column_key).to_list():
            if raw is None or raw is False:
                values.append(None)
                continue
            value = str(raw).strip()
            values.append(value or None)
        return tuple(values)

    def source_key_tuples(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_keys: Sequence[str],
    ) -> tuple[tuple[str | None, ...], ...]:
        """Return a bounded row-aligned key projection for an Odoo read plan.

        The projection is deliberately exact and ephemeral. Callers may place
        it only in protected target-specific evidence, never in browser or
        portable Recipe contracts.
        """

        keys = tuple(source_column_keys)
        if not keys or len(keys) != len(set(keys)):
            raise WorkspaceError("Choose current source matching columns")
        selection = self.sources.get_mapping_source_selection(workspace_id)
        if selection is None:
            raise WorkspaceError("Frozen source evidence is incomplete")
        dataset = next(
            (item for item in selection.datasets if item.dataset_id == dataset_id),
            None,
        )
        available = (
            {item.stable_key for item in dataset.columns}
            if dataset is not None
            else set()
        )
        if dataset is None or any(key not in available for key in keys):
            raise WorkspaceError(
                "Choose current source matching columns"
            )
        frame = self._scan_dataset(workspace_id, selection, dataset_id, keys)
        result: list[tuple[str | None, ...]] = []
        for row in frame.select(keys).iter_rows():
            result.append(
                tuple(
                    None
                    if raw is None or raw is False or not str(raw).strip()
                    else str(raw).strip()
                    for raw in row
                )
            )
        return tuple(result)

    def source_condition_rows(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_keys: Sequence[str],
        *,
        include_source_numbers: bool = False,
    ) -> tuple[tuple[object, ...], ...]:
        """Project exact rule operands without identity trimming or blank coercion.

        Row rules distinguish padded text from exact text and Boolean false
        from a missing value. This protected projection must never use the
        normalized matching-key representation returned by source_key_tuples.
        """

        keys = tuple(source_column_keys)
        selection = self.sources.get_mapping_source_selection(workspace_id)
        dataset = next((item for item in selection.datasets if item.dataset_id == dataset_id), None) if selection else None
        if (
            selection is None or dataset is None or not keys
            or len(keys) != len(set(keys))
            or not set(keys).issubset(item.stable_key for item in dataset.columns)
        ):
            raise WorkspaceError("Choose current rows-to-use columns")
        if isinstance(dataset.source, OdooSourceBinding):
            frame = self._scan_dataset(
                workspace_id, selection, dataset_id, keys,
                include_source_numbers=include_source_numbers,
                include_cell_kinds=True,
            )
            return _decoded_source_condition_rows(frame, include_source_numbers=include_source_numbers)
        frame = self._scan_dataset(
            workspace_id, selection, dataset_id, keys,
            include_source_numbers=include_source_numbers,
        )
        return tuple((frame if include_source_numbers else frame.select(keys)).iter_rows())

    def source_condition_rows_at_positions(
        self, workspace_id: str, dataset_id: str,
        source_column_keys: Sequence[str], positions: Sequence[int],
    ) -> tuple[tuple[object, ...], ...]:
        """Read complete values for at most 100 frozen zero-based positions.

        Keep wide comparison rows out of the full-population Python projection.
        The positions come from an authorized current identity review, never
        from a portable row rule. Preserve the requested group/member order.
        """
        selected = tuple(positions)
        if len(selected) > 100 or any(type(position) is not int or position < 0 for position in selected):
            raise WorkspaceError("Choose at most 100 current source positions")
        if not selected:
            return ()
        selection = self.sources.get_mapping_source_selection(workspace_id)
        if selection is None:
            raise WorkspaceError("Frozen source evidence is incomplete")
        dataset = next((item for item in selection.datasets if item.dataset_id == dataset_id), None)
        keys = tuple(source_column_keys)
        if dataset is None or not keys or not set(keys).issubset(item.stable_key for item in dataset.columns):
            raise WorkspaceError("Choose current source comparison columns")
        ordered = tuple(sorted(set(selected)))
        if isinstance(dataset.source, OdooSourceBinding):
            frame = self._scan_dataset(
                workspace_id, selection, dataset_id, keys,
                source_positions=ordered, include_cell_kinds=True,
            )
            values = _decoded_source_condition_rows(frame)
        else:
            frame = self._scan_dataset(workspace_id, selection, dataset_id, keys, source_positions=ordered)
            values = tuple(frame.select(keys).iter_rows())
        if frame.height != len(ordered):
            raise WorkspaceError("Source positions no longer agree with this check")
        rows = dict(zip(ordered, values, strict=True))
        return tuple(rows[position] for position in selected)

    def source_identity_issue_rows(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_keys: Sequence[str],
        *,
        maximum_rows: int = 20,
        excluded_row_numbers: Sequence[int] = (),
    ) -> tuple[SourceIdentityIssueRow, ...]:
        """Return bounded row labels for blank or repeated matching identities.

        The projection is rendered only to an authorized data manager. Callers
        must not persist its business values in the portable matching plan.
        """

        keys = tuple(source_column_keys)
        excluded = set(excluded_row_numbers)
        if (
            not keys
            or len(keys) != len(set(keys))
            or maximum_rows < 1
            or any(not isinstance(number, int) or number < 1 for number in excluded)
        ):
            raise WorkspaceError("Choose current source matching columns")
        selection = self.sources.get_mapping_source_selection(workspace_id)
        if selection is None:
            raise WorkspaceError("Frozen source evidence is incomplete")
        dataset = next(
            (item for item in selection.datasets if item.dataset_id == dataset_id),
            None,
        )
        available = (
            {item.stable_key: item for item in dataset.columns}
            if dataset is not None
            else {}
        )
        if dataset is None or any(key not in available for key in keys):
            raise WorkspaceError("Choose current source matching columns")
        display_column = next(
            (
                column
                for preferred in ("name", "display_name")
                for column in dataset.columns
                if column.source_name.casefold() == preferred
            ),
            next(
                (
                    column
                    for column in dataset.columns
                    if column.stable_key not in keys
                ),
                None,
            ),
        )
        projected = tuple(
            dict.fromkeys(
                (
                    *keys,
                    *((display_column.stable_key,) if display_column is not None else ()),
                )
            )
        )
        frame = self._scan_dataset(
            workspace_id,
            selection,
            dataset_id,
            projected,
        )
        normalized: list[tuple[str | None, ...]] = []
        for row in frame.select(keys).iter_rows():
            normalized.append(
                tuple(
                    None
                    if raw is None or raw is False or not str(raw).strip()
                    else str(raw).strip()
                    for raw in row
                )
            )
        counts = Counter(
            values
            for index, values in enumerate(normalized, start=1)
            if index not in excluded and all(value is not None for value in values)
        )
        display_values = (
            frame.get_column(display_column.stable_key).to_list()
            if display_column is not None
            else [None] * frame.height
        )
        result: list[SourceIdentityIssueRow] = []
        for index, (values, raw_display) in enumerate(
            zip(normalized, display_values, strict=True),
            start=1,
        ):
            if index in excluded:
                continue
            issue_kind = (
                "blank"
                if any(value is None for value in values)
                else "duplicate" if counts[values] > 1 else ""
            )
            if not issue_kind:
                continue
            display_value = (
                str(raw_display).strip()
                if raw_display is not None and str(raw_display).strip()
                else f"Source row {index}"
            )
            result.append(
                SourceIdentityIssueRow(
                    row_number=index,
                    issue_kind=issue_kind,
                    display_field=(
                        display_column.source_name
                        if display_column is not None
                        else "Source record"
                    ),
                    display_value=display_value,
                    matching_value=" + ".join(value or "Blank" for value in values),
                )
            )
            if len(result) >= maximum_rows:
                break
        return tuple(result)

    def source_identity_key_tuples(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_keys: Sequence[str],
        row_inclusion: RowInclusionPolicy,
        *, included_parent: IncludedParentRows | None = None,
    ) -> tuple[tuple[str | None, ...], ...]:
        """Return identity keys for the rows included by the saved mapping.

        Identity health must describe the records the current Recipe would
        process, not every row in the frozen source. The projection remains
        exact and ephemeral: callers may persist it only in protected,
        target-specific evidence.
        """

        keys = tuple(source_column_keys)
        if not keys:
            raise WorkspaceError("Choose current source identity columns")
        return self.source_included_key_tuples(
            workspace_id,
            dataset_id,
            keys,
            row_inclusion,
            included_parent=included_parent,
        )

    def source_included_key_tuples(
        self,
        workspace_id: str,
        dataset_id: str,
        source_column_keys: Sequence[str],
        row_inclusion: RowInclusionPolicy,
        *, included_parent: IncludedParentRows | None = None,
    ) -> tuple[tuple[str | None, ...], ...]:
        """Return row-aligned keys after applying the saved row selection.

        Relationship simulation and identity health share this projection so
        both checks describe the rows the current Recipe would process. Empty
        keys are allowed for a constant relationship; one empty tuple is then
        returned for every included source row.
        """

        reads = _FrozenSourceReads(self.sources, workspace_id)
        return tuple(self._included_key_rows(
            reads, dataset_id, source_column_keys, row_inclusion, included_parent,
        ))

    def source_key_projection_counts(
        self,
        workspace_id: str,
        projections: Mapping[tuple[str, RowInclusionPolicy], tuple[str, ...]],
        datasets: tuple[DatasetMapping, ...],
    ) -> dict[tuple[str, RowInclusionPolicy], SourceKeyProjection]:
        """Count linked lookup inputs during the existing included-row scan."""

        if not projections:
            return {}
        reads = _FrozenSourceReads(self.sources, workspace_id)
        parents = (
            self._included_parent_rows(reads, datasets)
            if any(policy.included_parent_field for _, policy in projections) else {}
        )
        column_names = {
            dataset.dataset_id: {column.stable_key: column.source_name for column in dataset.columns}
            for dataset in reads.selection.datasets
        }
        result = {}
        for (dataset_id, policy), columns in projections.items():
            counts = Counter(self._included_key_rows(
                reads, dataset_id, columns, policy, parents.get(dataset_id),
            ))
            result[dataset_id, policy] = SourceKeyProjection(counts, column_names[dataset_id])
        return result

    def _included_key_rows(
        self,
        reads: _FrozenSourceReads,
        dataset_id: str,
        source_column_keys: Sequence[str],
        row_inclusion: RowInclusionPolicy,
        included_parent: IncludedParentRows | None,
    ) -> Iterator[tuple[str | None, ...]]:
        keys = tuple(source_column_keys)
        if len(keys) != len(set(keys)):
            raise WorkspaceError("Choose current source matching columns")
        selection = reads.selection
        dataset = next(
            (item for item in selection.datasets if item.dataset_id == dataset_id),
            None,
        )
        available = (
            {item.stable_key for item in dataset.columns}
            if dataset is not None
            else set()
        )
        condition_keys = tuple(
            dict.fromkeys(
                condition.source_column_key
                for condition in row_inclusion.conditions
            )
        )
        projected = tuple(dict.fromkeys((*keys, *condition_keys, *(included_parent.source_keys if included_parent else ()))))
        if dataset is None or any(key not in available for key in projected):
            raise WorkspaceError(
                "Choose current source matching columns"
            )
        scan_keys = projected
        if not scan_keys:
            if not dataset.columns:
                raise WorkspaceError("Frozen source evidence has no columns")
            scan_keys = (dataset.columns[0].stable_key,)
        frame = self._scan_dataset(
            reads.workspace_id,
            selection,
            dataset_id,
            scan_keys,
            source_reads=reads,
        )
        for row in frame.select(scan_keys).iter_rows(named=True):
            try:
                if not row_is_included(row_inclusion, row, included_parent):
                    continue
            except SourceConditionValueError as error:
                raise WorkspaceError(
                    "The saved row-inclusion rule cannot be evaluated on "
                    "the current frozen source"
                ) from error
            yield tuple(
                None
                if row[key] is None or row[key] is False or not str(row[key]).strip()
                else str(row[key]).strip()
                for key in keys
            )

    def collect(
        self,
        workspace_id: str,
        definition: MappingDefinition,
        selection: SourceSelection,
        schema: OdooSchemaCatalog,
        *, included_parents: Mapping[str, IncludedParentRows] | None = None,
    ) -> CategoricalCoverageCollection:
        """Build hash-bound evidence and blocking issues for the current mapping."""
        reads = _FrozenSourceReads(self.sources, workspace_id)
        if included_parents is None:
            included_parents = self._included_parent_rows(reads, definition.datasets)
        fields = _coverage_fields(definition, schema)
        by_dataset: dict[str, list[_CoverageField]] = {}
        for item in fields:
            by_dataset.setdefault(item.dataset.dataset_id, []).append(item)
        results: list[CategoricalFieldResult] = []
        issues: list[MappingValidationIssue] = []
        physical_selection = None
        selection_dataset_ids: set[str] = set()
        has_joined_values = False
        if by_dataset:
            physical_selection = reads.physical
            if physical_selection is None:
                raise WorkspaceError("Frozen source evidence is incomplete")
            selection_dataset_ids = {
                item.dataset_id for item in physical_selection.datasets
            }
        for dataset_id in sorted(by_dataset):
            dataset_fields = by_dataset[dataset_id]
            physical_dataset = (
                next(
                    (
                        item
                        for item in physical_selection.datasets
                        if item.dataset_id == dataset_id
                    ),
                    None,
                )
                if physical_selection is not None
                else None
            )
            supported_fields: list[_CoverageField] = []
            for item in dataset_fields:
                if item.unsupported_reason is None:
                    supported_fields.append(item)
                    continue
                results.append(_unsupported_result(item))
                issues.append(
                    _coverage_issue(
                        item,
                        "MAPPING_CATEGORICAL_RECIPE_UNSUPPORTED",
                        item.unsupported_reason,
                        "Use a supported set-based provider before publishing a recipe.",
                        severity="warning",
                    )
                )
            scan_fields: list[_CoverageField] = []
            for item in supported_fields:
                if _derived_exact_business_key(item, physical_dataset):
                    results.append(_covered_without_value_scan(item))
                    continue
                if item.source_column_keys:
                    scan_fields.append(item)
                    continue
                result, issue = _evaluate_field(item, pl.DataFrame())
                results.append(result)
                if issue is not None:
                    issues.append(issue)
            source_keys = tuple(
                sorted(
                    {
                        key
                        for item in scan_fields
                        for key in item.source_column_keys
                    }
                )
            )
            if not scan_fields:
                continue
            joined_values_supported = (
                dataset_id not in selection_dataset_ids
                and self.logical_values is not None
                and self.logical_values.supports(workspace_id, selection, dataset_id)
            )
            has_joined_values = has_joined_values or joined_values_supported
            if dataset_id not in selection_dataset_ids and not joined_values_supported:
                for item in scan_fields:
                    results.append(_unsupported_result(item))
                    issues.append(
                        _coverage_issue(
                            item,
                            "MAPPING_CATEGORICAL_RECIPE_UNSUPPORTED",
                            "Categorical evidence cannot yet scan this derived source provider.",
                            "Materialize it through a supported set-based provider before recipe use.",
                            severity="warning",
                        )
                    )
                continue
            if physical_selection is None:
                raise WorkspaceError(
                    "Categorical coverage requires a physical source selection"
                )
            gate = included_parents.get(dataset_id)
            if gate is not None:
                source_keys = tuple(dict.fromkeys((*source_keys, *gate.source_keys)))
            frame = self._scan_dataset(
                workspace_id,
                selection,
                dataset_id,
                source_keys,
                source_reads=reads,
            )
            if gate is not None:
                frame = _parent_scoped_frame(frame, dataset_fields[0].dataset.row_inclusion, gate)
            for item in scan_fields:
                result, issue = _evaluate_field(item, frame)
                results.append(result)
                if issue is not None:
                    issues.append(issue)

        snapshots = sorted(reads.snapshots, key=lambda item: item.dataset_id) if by_dataset else ()
        evidence = CategoricalCoverageEvidence(
            mapping_content_hash=definition.content_hash,
            effective_source_selection_hash=selection.content_hash,
            source_snapshot_hashes=tuple(
                {
                    "dataset_id": item.dataset_id,
                    "logical_hash": item.logical_hash,
                    "parquet_sha256": item.parquet_sha256,
                }
                for item in snapshots
                if item.dataset_id in by_dataset or has_joined_values or included_parents
            ),
            scan_contract_hash=CATEGORICAL_SCAN_CONTRACT_HASH,
            provider_and_normalization_semantics_hash=(
                CATEGORICAL_PROVIDER_SEMANTICS_HASH
            ),
            target_schema_dependency_hash=_target_dependency_hash(fields),
            # Target existence/uniqueness remains the existing, explicit
            # REFERENCE_RESOLUTION preparation check in Phase 1.
            target_reference_evidence=None,
            field_results=tuple(
                sorted(results, key=lambda item: (item.dataset_id, item.path))
            ),
        )
        return CategoricalCoverageCollection(
            evidence=evidence,
            issues=tuple(
                sorted(
                    issues,
                    key=lambda item: (item.path, item.code, item.message),
                )
            ),
        )

    def _scan_dataset(
        self,
        workspace_id: str,
        selection: SourceSelection,
        dataset_id: str,
        source_column_keys: Sequence[str],
        *, source_positions: Sequence[int] | None = None,
        include_source_numbers: bool = False,
        include_cell_kinds: bool = False,
        source_reads: _FrozenSourceReads | None = None,
    ) -> pl.DataFrame:
        reads = source_reads or _FrozenSourceReads(self.sources, workspace_id)
        physical = reads.physical
        physical_dataset = next(
            (item for item in physical.datasets if item.dataset_id == dataset_id), None
        ) if physical else None
        if (
            self.logical_values is not None
            and physical is not None
            and (physical_dataset is None or any(
                key not in {item.stable_key for item in physical_dataset.columns}
                for key in source_column_keys
            ))
        ):
            if include_cell_kinds:
                raise WorkspaceError("Exact typed Odoo values require a physical frozen source snapshot")
            if include_source_numbers and physical_dataset is None:
                raise WorkspaceError("Choose rows from a table with a frozen source file")
            requested = (*source_column_keys, SOURCE_ROW_COLUMN) if include_source_numbers else source_column_keys
            frame = self.logical_values.project(
                workspace_id, selection, dataset_id, requested,
            )
            return _select_source_positions(frame, source_positions) if source_positions is not None else frame
        if physical is not None:
            selection = physical
        dataset = next(
            (item for item in selection.datasets if item.dataset_id == dataset_id),
            None,
        )
        snapshot = reads.snapshots_by_dataset.get(dataset_id)
        if dataset is None or snapshot is None:
            raise WorkspaceError("Frozen source snapshot is incomplete")
        try:
            validate_snapshot_for_dataset(selection, dataset, snapshot)
            snapshot_columns = {
                item.stable_key: item for item in snapshot.schema.columns
            }
            if any(key not in snapshot_columns for key in source_column_keys):
                raise SourceLoadError("Source snapshot projection is incomplete")
            with self.artifacts.materialize_source_snapshot(
                selection.data_version_id,
                snapshot.parquet_storage_key,
                expected_sha256=snapshot.parquet_sha256,
            ) as path:
                snapshot_path = validate_source_snapshot_path(path, snapshot)
                if include_cell_kinds:
                    # Tagged physical pairs preserve the native type without
                    # guessing from the column's candidate type or text.
                    columns = [
                        pl.col(name)
                        for key in source_column_keys
                        for name in (snapshot_columns[key].value_column, snapshot_columns[key].kind_column)
                    ]
                else:
                    columns = [pl.col(snapshot_columns[key].value_column).alias(key) for key in source_column_keys]
                if include_source_numbers:
                    columns.insert(0, pl.col(SOURCE_ROW_COLUMN))
                query = (
                    pl.scan_parquet(snapshot_path)
                    .select(columns)
                )
                if source_positions is not None:
                    query = _select_source_positions(query, source_positions)
                return query.collect(engine="streaming")
        except (ArtifactStoreError, OSError, SourceLoadError, pl.exceptions.PolarsError) as error:
            raise WorkspaceError(
                "The frozen source snapshot could not be verified"
            ) from error


def _decoded_source_condition_rows(
    frame: pl.DataFrame, *, include_source_numbers: bool = False,
) -> tuple[tuple[object, ...], ...]:
    """Decode the existing tagged scalar contract, not a text-to-type guess."""
    offset = int(include_source_numbers)
    try:
        return tuple(
            (
                *physical[:offset],
                *(EncodedSourceCell.from_portable_dict({
                    "text": text, "kind": kind,
                }).to_python() for text, kind in zip(physical[offset::2], physical[offset + 1::2], strict=True)),
            )
            for physical in frame.iter_rows()
        )
    except (TypeError, ValueError, SourceSnapshotContractError) as error:
        raise WorkspaceError("The frozen source snapshot contains an invalid typed value") from error


def _select_source_positions[T: (pl.DataFrame, pl.LazyFrame)](frame: T, positions: Sequence[int]) -> T:
    """Filter before collection so wide rows remain bounded by the review page."""
    return frame.filter(pl.int_range(0, pl.len()).is_in(list(positions)))


def _parent_scoped_frame(
    frame: pl.DataFrame, policy: RowInclusionPolicy, gate: IncludedParentRows,
) -> pl.DataFrame:
    return frame.filter(pl.Series(
        [row_is_included(policy, row, gate) for row in frame.select(gate.source_keys).iter_rows(named=True)],
        dtype=pl.Boolean,
    ))


def _coverage_fields(
    definition: MappingDefinition,
    schema: OdooSchemaCatalog,
) -> tuple[_CoverageField, ...]:
    schema_fields = {
        (model.name, field.name): field
        for model in schema.models
        for field in model.fields
    }
    fields: list[_CoverageField] = []
    for dataset_index, dataset in enumerate(definition.datasets):
        for field_index, scalar in enumerate(dataset.fields):
            if scalar.categorical_policy is None:
                continue
            metadata = schema_fields.get((dataset.target_model, scalar.target_field))
            keys = (
                (scalar.source_column_key,)
                if scalar.source_column_key is not None
                and scalar.value_source
                in {ScalarValueSource.SOURCE, ScalarValueSource.SOURCE_WITH_FALLBACK}
                else ()
            )
            if (
                scalar.value_source is ScalarValueSource.CONDITIONAL_RULES
                and scalar.selection_rules is not None
            ):
                keys = tuple(
                    sorted(
                        {
                            condition.source_column_key
                            for rule in scalar.selection_rules.rules
                            for condition in rule.conditions
                        }
                    )
                )
            fields.append(
                _CoverageField(
                    path=f"/datasets/{dataset_index}/fields/{field_index}",
                    dataset=dataset,
                    target_field=scalar.target_field,
                    policy=scalar.categorical_policy,
                    source_column_keys=keys,
                    scalar=scalar,
                    target_values=frozenset(
                        str(value)
                        for value, _label in (
                            metadata.selection if metadata is not None else ()
                        )
                    ),
                    unsupported_reason=(
                        "This scalar provider depends on a formula or reference lookup that the categorical set evaluator does not support."
                        if scalar.reference_lookup is not None
                        or bool(scalar.transform.formula)
                        else None
                    ),
                )
            )
        for relation_index, relation in enumerate(dataset.relationships):
            if relation.categorical_policy is None:
                continue
            fields.append(
                _CoverageField(
                    path=(
                        f"/datasets/{dataset_index}/relationships/{relation_index}"
                    ),
                    dataset=dataset,
                    target_field=relation.target_field,
                    policy=relation.categorical_policy,
                    source_column_keys=relation.source_column_keys,
                    relationship=relation,
                )
            )
    return tuple(fields)


def _value_choices_from_counts(counts: Mapping[str, int]) -> tuple[dict[str, object], ...]:
    if len(counts) > MAX_VALUE_MAPPINGS:
        raise WorkspaceError("This column has too many distinct choices for quick matching")
    return tuple(
        {"value": value, "count": count}
        for value, count in sorted(counts.items(), key=lambda item: (item[0].casefold(), item[0]))
    )


def _single_column_counts(frame: pl.DataFrame, key: str) -> Counter[str]:
    return Counter(
        value
        for raw in frame.get_column(key).to_list()
        if raw is not None and (value := str(raw).strip())
    )


def _tuple_counts(
    frame: pl.DataFrame,
    keys: tuple[str, ...],
    *,
    trim_values: bool,
    include_blank: bool = False,
) -> Counter[tuple[str, ...]]:
    if not keys:
        return Counter()
    counts: Counter[tuple[str, ...]] = Counter()
    for row in frame.select(keys).iter_rows():
        values = tuple(
            ""
            if value is None
            else (str(value).strip() if trim_values else str(value))
            for value in row
        )
        if include_blank or any(value.strip() for value in values):
            counts[values] += 1
    return counts


def _evaluate_field(
    item: _CoverageField,
    frame: pl.DataFrame,
) -> tuple[CategoricalFieldResult, MappingValidationIssue | None]:
    if item.scalar is not None and not item.source_column_keys:
        raw_counts: Counter[tuple[str, ...]] = Counter()
        uncovered = _constant_scalar_uncovered(item)
        distinct = ()
    else:
        raw_counts = _tuple_counts(
            frame,
            item.source_column_keys,
            trim_values=(
                item.policy is not CategoricalCoveragePolicy.EXACT_TARGET_VALUE
            ),
            include_blank=(
                item.scalar is not None
                and item.scalar.value_source
                is ScalarValueSource.CONDITIONAL_RULES
            ),
        )
        evidence_limit = _categorical_evidence_limit(item)
        if len(raw_counts) > evidence_limit:
            return (
                _unsupported_result(item),
                _coverage_issue(
                    item,
                    "MAPPING_CATEGORICAL_DOMAIN_TOO_LARGE",
                    f"This field has {len(raw_counts)} distinct source choices; the evidence limit is {evidence_limit}.",
                    (
                        "Reduce the source domain before confirming this mapping."
                        if item.policy
                        in {
                            CategoricalCoveragePolicy.EXACT_BUSINESS_KEY,
                            CategoricalCoveragePolicy.EXACT_TARGET_VALUE,
                        }
                        else (
                            "Reduce the source domain or use one exact governed "
                            "policy instead of matching every source choice."
                        )
                    ),
                ),
            )
        distinct = tuple(
            CategoricalValueCount(values=values, count=count)
            for values, count in sorted(raw_counts.items())
            if any(value.strip() for value in values)
        )
        uncovered = _uncovered_values(item, raw_counts)
    status = "UNCOVERED" if uncovered else "COVERED"
    result = CategoricalFieldResult(
        path=item.path,
        dataset_id=item.dataset.dataset_id,
        target_field=item.target_field,
        policy=item.policy.value,
        source_column_keys=item.source_column_keys,
        distinct_values=distinct,
        uncovered_values=uncovered,
        status=status,
    )
    issue = (
        _coverage_issue(
            item,
            "MAPPING_CATEGORICAL_COVERAGE_INCOMPLETE",
            f"{len(uncovered)} source choice(s) are not covered by the declared categorical policy.",
            "Match every source choice or correct it to an exact current target value.",
        )
        if uncovered
        else None
    )
    return result, issue


def _categorical_evidence_limit(item: _CoverageField) -> int:
    """Keep authored match cardinality separate from exact-policy evidence."""

    if item.policy in {
        CategoricalCoveragePolicy.EXPLICIT_VALUE_MATCH,
        CategoricalCoveragePolicy.EXPLICIT_KEY_MATCH,
    }:
        return MAX_VALUE_MAPPINGS
    if (
        item.policy is CategoricalCoveragePolicy.EXACT_BUSINESS_KEY
        and item.relationship is not None
        and item.relationship.resolver.origin
        in {ResolverOrigin.DATASET, ResolverOrigin.TARGET_THEN_DATASET}
    ):
        return MAX_INCOMING_RELATIONSHIP_EVIDENCE_VALUES
    return MAX_CATEGORICAL_EVIDENCE_VALUES


def _constant_scalar_uncovered(item: _CoverageField) -> tuple[tuple[str, ...], ...]:
    scalar = item.require_scalar()
    try:
        proposed = evaluate_scalar_mapping_value(scalar, None)
    except ScalarValueError:
        return (("<invalid-provider-value>",),)
    if proposed is None:
        return ()
    value = str(proposed)
    return () if value in item.target_values else ((value,),)


def _uncovered_values(
    item: _CoverageField,
    raw_counts: Mapping[tuple[str, ...], int],
) -> tuple[tuple[str, ...], ...]:
    if (
        item.relationship is not None
        and item.relationship.resolver.origin
        is ResolverOrigin.TARGET_THEN_DATASET
    ):
        # Every populated key has a declared resolution path. Exact and
        # reviewed aliases try Odoo first; all remaining keys go through the
        # incoming dataset and are proven or blocked during row preparation.
        return ()
    if item.policy in {
        CategoricalCoveragePolicy.EXPLICIT_VALUE_MATCH,
        CategoricalCoveragePolicy.EXPLICIT_KEY_MATCH,
    }:
        if item.scalar is not None:
            mappings = item.scalar.value_mappings
        else:
            mappings = item.require_relationship().resolver.value_mappings
        covered = {mapping.source_value for mapping in mappings}
        if item.relationship is not None:
            covered.update(item.relationship.blank_source_values)
        uncovered_values = tuple(
            values
            for values in sorted(raw_counts)
            if len(values) != 1 or values[0] not in covered
        )
        return (*uncovered_values, *_fallback_uncovered(item))
    if item.policy is CategoricalCoveragePolicy.EXACT_BUSINESS_KEY:
        return ()
    scalar = item.require_scalar()
    uncovered: list[tuple[str, ...]] = []
    for values in sorted(raw_counts):
        try:
            proposed = evaluate_scalar_mapping_value(
                scalar,
                values[0] if values else None,
                source_values_by_key=dict(
                    zip(item.source_column_keys, values, strict=True)
                ),
            )
        except ScalarValueError:
            uncovered.append(values)
            continue
        if proposed is not None and str(proposed) not in item.target_values:
            uncovered.append(values)
    return (*uncovered, *_fallback_uncovered(item))


def _fallback_uncovered(
    item: _CoverageField,
) -> tuple[tuple[str, ...], ...]:
    scalar = item.scalar
    if (
        scalar is None
        or scalar.value_source is not ScalarValueSource.SOURCE_WITH_FALLBACK
    ):
        return ()
    try:
        proposed = evaluate_scalar_mapping_value(scalar, None)
    except ScalarValueError:
        return (("<invalid-fallback-value>",),)
    if proposed is None or str(proposed) in item.target_values:
        return ()
    return ((f"<fallback:{proposed}>",),)


def _unsupported_result(item: _CoverageField) -> CategoricalFieldResult:
    return CategoricalFieldResult(
        path=item.path,
        dataset_id=item.dataset.dataset_id,
        target_field=item.target_field,
        policy=item.policy.value,
        source_column_keys=item.source_column_keys,
        distinct_values=(),
        uncovered_values=(),
        status="UNSUPPORTED",
    )


def _derived_exact_business_key(
    item: _CoverageField,
    physical_dataset: SourceDataset | None,
) -> bool:
    """Identify a generated consumer key that has no physical Parquet column.

    Exact incoming business keys have no finite categorical domain to close:
    every populated value follows the declared dataset resolver, while
    existence and uniqueness are checked during preparation. A hierarchy's
    selected-path key is generated from the frozen source and therefore must
    not be projected directly from the physical source snapshot.
    """

    if (
        physical_dataset is None
        or item.policy is not CategoricalCoveragePolicy.EXACT_BUSINESS_KEY
        or item.relationship is None
        or item.relationship.resolver.origin is not ResolverOrigin.DATASET
    ):
        return False
    physical_keys = {column.stable_key for column in physical_dataset.columns}
    return bool(item.source_column_keys) and any(
        key not in physical_keys for key in item.source_column_keys
    )


def _covered_without_value_scan(item: _CoverageField) -> CategoricalFieldResult:
    """Record policy coverage when values are produced after source capture."""

    return CategoricalFieldResult(
        path=item.path,
        dataset_id=item.dataset.dataset_id,
        target_field=item.target_field,
        policy=item.policy.value,
        source_column_keys=item.source_column_keys,
        distinct_values=(),
        uncovered_values=(),
        status="COVERED",
    )


def _coverage_issue(
    item: _CoverageField,
    code: str,
    message: str,
    remediation: str,
    *,
    severity: str = "error",
) -> MappingValidationIssue:
    return MappingValidationIssue(
        code=code,
        severity=severity,
        path=f"{item.path}/categorical_policy",
        message=message,
        remediation=remediation,
        dataset_id=item.dataset.dataset_id,
        target_model=item.dataset.target_model,
        target_field=item.target_field,
    )


def _target_dependency_hash(fields: Sequence[_CoverageField]) -> str:
    return content_hash(
        [
            {
                "dataset_id": item.dataset.dataset_id,
                "target_model": item.dataset.target_model,
                "target_field": item.target_field,
                "policy": item.policy.value,
                "target_values": sorted(item.target_values),
                "resolver_key_fields": (
                    list(relationship_target_fields(item.relationship)[0])
                    if item.relationship is not None
                    else []
                ),
                "resolver_scope_fields": (
                    list(relationship_target_fields(item.relationship)[1])
                    if item.relationship is not None
                    else []
                ),
                "relationship_kind": (
                    item.relationship.kind
                    if item.relationship is not None
                    else None
                ),
                "related_model": (
                    item.relationship.resolver.model
                    if item.relationship is not None
                    else None
                ),
                "resolver_origin": (
                    item.relationship.resolver.origin.value
                    if item.relationship is not None
                    else None
                ),
                "resolver_dataset_id": (
                    item.relationship.resolver.dataset_id
                    if item.relationship is not None
                    else None
                ),
            }
            for item in fields
        ]
    )
