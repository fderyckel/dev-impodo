"""Exercise exact typed comparison and protected relationship changes at scale."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from impodo.adapters.artifacts.local_store import LocalArtifactStore
from impodo.adapters.duckdb.odoo_saved_data_comparison import DuckDbSavedOdooSnapshotComparison
from impodo.adapters.duckdb.unit_of_work import DuckDbConnectionFactory
from impodo.application.data_version.source_snapshots import SourceSnapshotCandidateWriter
from impodo.application.odoo_saved_data_comparison import SavedOdooComparisonUnavailable, SavedOdooModelChanges
from impodo.domain.odoo_capture import odoo_column_stable_key, odoo_dataset_id
from impodo.domain.odoo_provenance import OdooOriginBatch, OdooRelationshipOriginColumn
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.source_snapshot import SourceSnapshot, SourceSnapshotColumn, SourceSnapshotSchema
from tests.support.database_probe import count_duckdb_statements

_MODEL = "x.custom.asset"
_HASH = "sha256:" + "a" * 64
_SCHEMA = SourceSnapshotSchema.create((SourceSnapshotColumn.create(
    ordinal=1, stable_key=odoo_column_stable_key(_MODEL, "measurement"),
    source_name="measurement", candidate_type="mixed",
),))


def _snapshot(artifacts, values):
    owner = str(uuid4())
    with artifacts.prepare_source_snapshot(owner) as directory:
        writer = SourceSnapshotCandidateWriter(directory, _SCHEMA, batch_rows=500)
        for start in range(0, len(values), 500):
            writer.append_columnar_page(first_row_ordinal=start+1,
                values_by_name={"measurement": values[start:start+500]})
        complete = writer.finalize()
        snapshot = SourceSnapshot.create(
            data_version_id=owner, dataset_id=odoo_dataset_id(owner, _MODEL),
            dataset_name="custom_assets", source=OdooSourceBinding(
                capture_selection_hash=_HASH, model=_MODEL, policy_hash=_HASH,
                connection_target_hash=_HASH, schema_scope_hash=_HASH,
                read_principal_hash=_HASH, read_permission_hash=_HASH, context_hash=_HASH,
            ), physical_selection_hash=_HASH, schema=_SCHEMA,
            row_count=complete.row_count, data_logical_hash=complete.data_logical_hash,
            parquet_sha256=complete.parquet_sha256, created_at=datetime.now(UTC),
        )
        artifacts.publish_source_snapshot(owner, complete.path, snapshot.parquet_storage_key,
            expected_sha256=complete.parquet_sha256)
    return snapshot


def _origins(ids, members):
    return tuple(OdooOriginBatch(
        first_row_ordinal=start+1, odoo_ids=tuple(ids[start:start+500]),
        write_dates=(None,) * len(ids[start:start+500]),
        relationships=(OdooRelationshipOriginColumn("links", "many2many", "x.related.asset", tuple(members[start:start+500])),),
    ) for start in range(0, len(ids), 500))


def test_exact_typed_values_null_blank_false_zero_and_relationship_sets(tmp_path):
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    duckdb = DuckDbConnectionFactory()
    reader = DuckDbSavedOdooSnapshotComparison(artifacts, duckdb)
    first = _snapshot(artifacts, ("removed", False, 0, None, "0", "", "untouched"))
    second = _snapshot(artifacts, (0, False, "", 0, "", "untouched", "added"))
    first_origins = _origins((1, 2, 3, 4, 5, 6, 7), ((), (), (), (), (), (17,), ()))
    second_origins = _origins((2, 3, 4, 5, 6, 7, 8), ((), (), (), (), (17, 18), (), ()))
    with count_duckdb_statements() as statements:
        result = reader.compare(_MODEL, first, second, first_origins, second_origins)
    assert result == SavedOdooModelChanges(_MODEL, added=1, changed=5, removed=1, unchanged=1)
    assert len(statements) == 1
    assert reader.compare(_MODEL, first, first, first_origins, first_origins) == SavedOdooModelChanges(_MODEL, 0, 0, 0, 7)
    with pytest.raises(SavedOdooComparisonUnavailable, match="identities are incomplete"):
        reader.compare(_MODEL, first, second, (), second_origins)
    empty = _snapshot(artifacts, ())
    assert reader.compare(_MODEL, empty, second, (), second_origins) == SavedOdooModelChanges(_MODEL, 7, 0, 0, 0)
    with duckdb.connect(Path(":memory:"), disable_temporary_storage=True) as connection:
        assert connection.execute("SELECT current_setting('temp_directory')").fetchone() == ("",)


def test_comparison_uses_one_set_query_at_source_row_limit(tmp_path):
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    reader = DuckDbSavedOdooSnapshotComparison(artifacts, DuckDbConnectionFactory())
    ids = tuple(range(1, 10_001))
    values = tuple(f"value-{identifier}" for identifier in ids)
    first = _snapshot(artifacts, values)
    second = _snapshot(artifacts, values[1:] + ("added",))
    first_origins = _origins(ids, ((),) * len(ids))
    second_origins = _origins(tuple(range(2, 10_002)), ((),) * len(ids))
    with count_duckdb_statements() as statements:
        result = reader.compare(_MODEL, first, second, first_origins, second_origins)
    assert len(statements) == 1
    assert result == SavedOdooModelChanges(_MODEL, 1, 0, 1, 9_999)
