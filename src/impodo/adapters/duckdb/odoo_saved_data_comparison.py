"""Compare exact typed source snapshots with a bounded private ordinal join.

Protected numeric identifiers and relationship members stay in decoded memory.
Only matched ordinal pairs and relationship-change flags enter DuckDB. The
connection never spills decrypted data or compared values to temporary files.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import duckdb

from impodo.application.data_version.source_snapshots import (
    validate_source_snapshot_path,
)
from impodo.application.odoo_saved_data_comparison import (
    SavedOdooComparisonUnavailable,
    SavedOdooModelChanges,
)
from impodo.application.shared.artifacts import DataVersionSourceArtifactStore
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.source_snapshot import SOURCE_ROW_COLUMN, SourceSnapshot

from .unit_of_work import DuckDbConnectionFactory


@dataclass(frozen=True, slots=True)
class _MatchedOrdinals:
    previous: tuple[int, ...]
    current: tuple[int, ...]
    relationships_changed: tuple[bool, ...]


class DuckDbSavedOdooSnapshotComparison:
    """Count exact typed changes for one hash-checked immutable model pair."""

    def __init__(
        self,
        artifacts: DataVersionSourceArtifactStore,
        connection_factory: DuckDbConnectionFactory,
    ) -> None:
        self.artifacts = artifacts
        self.connection_factory = connection_factory

    def compare(
        self,
        model: str,
        previous: SourceSnapshot,
        current: SourceSnapshot,
        previous_origins: tuple[OdooOriginBatch, ...],
        current_origins: tuple[OdooOriginBatch, ...],
    ) -> SavedOdooModelChanges:
        """Compare all matched source rows with null-safe typed value equality."""

        if previous.schema != current.schema:
            raise SavedOdooComparisonUnavailable("The saved field coverage changed.")
        matched = _match_origins(
            previous_origins, current_origins, previous.row_count, current.row_count
        )
        pair_count = len(matched.previous)
        with ExitStack() as stack:
            paths = tuple(
                validate_source_snapshot_path(
                    stack.enter_context(
                        self.artifacts.materialize_source_snapshot(
                            snapshot.data_version_id,
                            snapshot.parquet_storage_key,
                            expected_sha256=snapshot.parquet_sha256,
                        )
                    ),
                    snapshot,
                )
                for snapshot in (previous, current)
            )
            try:
                with self.connection_factory.connect(
                    Path(":memory:"),
                    enable_external_access=True,
                    preserve_insertion_order=False,
                    disable_temporary_storage=True,
                ) as connection:
                    changed = _count_changed(
                        connection, paths, previous, current, matched
                    )
            except duckdb.Error as error:
                raise SavedOdooComparisonUnavailable(
                    "The saved comparison could not finish within its local evidence or resource limits. Both versions remain available."
                ) from error
        return SavedOdooModelChanges(
            model=model,
            added=current.row_count - pair_count,
            changed=changed,
            removed=previous.row_count - pair_count,
            unchanged=pair_count - changed,
        )


def _origin_shape(
    batches: tuple[OdooOriginBatch, ...], expected_count: int
) -> tuple[tuple[str, str, str], ...] | None:
    if not batches:
        if expected_count:
            raise SavedOdooComparisonUnavailable(
                "The protected source identities are incomplete."
            )
        return None
    shape = tuple(
        (column.field_name, column.kind, column.relation_model)
        for column in batches[0].relationships
    )
    next_ordinal = 1
    last_id = 0
    for batch in batches:
        if (
            batch.first_row_ordinal != next_ordinal
            or batch.odoo_ids[0] <= last_id
            or tuple(
                (column.field_name, column.kind, column.relation_model)
                for column in batch.relationships
            )
            != shape
        ):
            raise SavedOdooComparisonUnavailable(
                "The protected source identity or relationship coverage changed."
            )
        next_ordinal += batch.row_count
        last_id = batch.odoo_ids[-1]
    if next_ordinal - 1 != expected_count:
        raise SavedOdooComparisonUnavailable(
            "The protected source identities are incomplete."
        )
    return shape


def _origin_rows(
    batches: tuple[OdooOriginBatch, ...],
) -> Iterator[tuple[int, int, tuple[tuple[int, ...], ...]]]:
    for batch in batches:
        for index, identifier in enumerate(batch.odoo_ids):
            yield (
                identifier,
                batch.first_row_ordinal + index,
                tuple(column.values[index] for column in batch.relationships),
            )


def _match_origins(
    previous: tuple[OdooOriginBatch, ...],
    current: tuple[OdooOriginBatch, ...],
    previous_count: int,
    current_count: int,
) -> _MatchedOrdinals:
    old_shape = _origin_shape(previous, previous_count)
    new_shape = _origin_shape(current, current_count)
    if old_shape is not None and new_shape is not None and old_shape != new_shape:
        raise SavedOdooComparisonUnavailable(
            "The captured relationships changed between these versions."
        )
    older, newer = _origin_rows(previous), _origin_rows(current)
    old = next(older, None)
    new = next(newer, None)
    old_ordinals: list[int] = []
    new_ordinals: list[int] = []
    relationship_changes: list[bool] = []
    while old is not None and new is not None:
        if old[0] < new[0]:
            old = next(older, None)
        elif old[0] > new[0]:
            new = next(newer, None)
        else:
            old_ordinals.append(old[1])
            new_ordinals.append(new[1])
            relationship_changes.append(old[2] != new[2])
            old, new = next(older, None), next(newer, None)
    return _MatchedOrdinals(
        tuple(old_ordinals), tuple(new_ordinals), tuple(relationship_changes)
    )


def _count_changed(
    connection: duckdb.DuckDBPyConnection,
    paths: tuple[Path, ...],
    previous: SourceSnapshot,
    current: SourceSnapshot,
    matched: _MatchedOrdinals,
) -> int:
    # All identifiers come from the governed ordinal-derived schema, never a
    # user field name. Bind artifact paths and ordinals as SQL parameters.
    distinct = " OR ".join(
        f'a."{name}" IS DISTINCT FROM b."{name}"'
        for column in previous.schema.columns
        for name in (column.kind_column, column.value_column)
    )
    row = connection.execute(
        f'''WITH earlier AS NOT MATERIALIZED (SELECT * FROM read_parquet(?)),
                 later AS NOT MATERIALIZED (SELECT * FROM read_parquet(?)),
                 matches AS (
                    SELECT unnest(?::BIGINT[]) AS old_row,
                           unnest(?::BIGINT[]) AS new_row,
                           unnest(?::BOOLEAN[]) AS relationship_changed
                 ),
                 paired AS (
                    SELECT relationship_changed OR ({distinct}) AS changed
                    FROM matches
                    JOIN earlier a ON a."{SOURCE_ROW_COLUMN}" = old_row
                    JOIN later b ON b."{SOURCE_ROW_COLUMN}" = new_row
                 )
             SELECT (SELECT count(*) FROM earlier), (SELECT count(*) FROM later),
                    count(*), count(*) FILTER (WHERE changed)
             FROM paired''',
        [
            str(paths[0]),
            str(paths[1]),
            list(matched.previous),
            list(matched.current),
            list(matched.relationships_changed),
        ],
    ).fetchone()
    if (
        row is None
        or row[0] != previous.row_count
        or row[1] != current.row_count
        or row[2] != len(matched.previous)
    ):
        raise SavedOdooComparisonUnavailable(
            "The saved rows do not match their protected identities."
        )
    return int(row[3])
