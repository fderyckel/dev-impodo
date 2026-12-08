"""Exercise native scoped integer keys across the actual protected Parquet boundary."""

from dataclasses import replace
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from impodo.adapters.artifacts.local_store import LocalArtifactStore
from impodo.application.data_version.source_snapshots import (
    SourceSnapshotCandidateWriter,
    source_snapshot_schema,
)
from impodo.application.destination_matching_service import DestinationMatchingService
from impodo.application.workspace.mapping.categorical_coverage import (
    CategoricalCoverageService,
    CategoricalSourceRepository,
)
from impodo.domain.odoo_capture import odoo_dataset_id
from impodo.domain.source_snapshot import SourceSnapshot
from impodo.domain.workspace.errors import WorkspaceError
from tests.application.workspace.test_destination_matching import BINDING_HASH
from tests.application.workspace.test_incoming_direct_scope_transfer import (
    _IncomingScope,
)


class PersistedScopedIntegerQualificationTests(TestCase):
    def _persist(self, fixture, value):
        artifacts = LocalArtifactStore(Path(self.enterContext(TemporaryDirectory())))
        fixture.rows[fixture.child.dataset_id] = tuple(
            replace(row, values={**row.values, "x_number": value})
            for row in fixture.rows[fixture.child.dataset_id]
        )
        identifiers = {
            dataset.dataset_id: odoo_dataset_id(fixture.selection.data_version_id, dataset.source.model)
            for dataset in fixture.selection.datasets
        }
        fixture.selection = replace(fixture.selection, datasets=tuple(
            replace(dataset, dataset_id=identifiers[dataset.dataset_id])
            for dataset in fixture.selection.datasets
        ))
        fixture.child, fixture.parent = fixture.selection.datasets
        fixture.rows = {identifiers[key]: rows for key, rows in fixture.rows.items()}
        fixture.origins = {identifiers[key]: origins for key, origins in fixture.origins.items()}
        fixture.choices = tuple(replace(choice, dataset_id=identifiers[choice.dataset_id]) for choice in fixture.choices)
        selection = fixture.selection
        snapshots = []
        for dataset in selection.datasets:
            schema = source_snapshot_schema(dataset)
            with artifacts.prepare_source_snapshot(selection.data_version_id) as workspace:
                writer = SourceSnapshotCandidateWriter(workspace, schema, batch_rows=16)
                writer.append_source_rows(fixture.rows[dataset.dataset_id])
                candidate = writer.finalize()
                snapshot = SourceSnapshot.create(
                    data_version_id=selection.data_version_id,
                    dataset_id=dataset.dataset_id,
                    dataset_name=dataset.name,
                    source=dataset.source,
                    physical_selection_hash=selection.content_hash,
                    schema=schema,
                    row_count=candidate.row_count,
                    data_logical_hash=candidate.data_logical_hash,
                    parquet_sha256=candidate.parquet_sha256,
                    created_at=selection.created_at,
                )
                artifacts.publish_source_snapshot(
                    selection.data_version_id,
                    candidate.path,
                    snapshot.parquet_storage_key,
                    expected_sha256=snapshot.parquet_sha256,
                )
            snapshots.append(snapshot)
        sources = Mock(spec=CategoricalSourceRepository)
        sources.get_mapping_source_selection.return_value = selection
        sources.get_source_selection.return_value = selection
        sources.get_current_source_snapshots.return_value = tuple(snapshots)
        return CategoricalCoverageService(sources, artifacts), sources

    def _match(self, fixture, service):
        return DestinationMatchingService(service).check(
            fixture.workspace,
            fixture.selection,
            fixture.schema,
            fixture.choices,
            api_key="fictional-key",
            credential_binding_hash=BINDING_HASH,
            read_identity=fixture.identity,
            reader=fixture.reader,
            recorded_by="Fictional operator",
            source_origins=fixture.origins,
            allow_scoped_integer_keys=True,
            allow_incoming_direct_scope=True,
        )

    def test_real_frozen_native_integer_reaches_shared_parent_match(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture = _IncomingScope(major, mode, all_missing=True)
                service, sources = self._persist(fixture, 17)
                key = fixture.child.columns[0].stable_key
                values = service.source_condition_rows(
                    fixture.workspace.workspace_id, fixture.child.dataset_id, (key,),
                )
                self.assertEqual(values, ((17,), (17,)))
                self.assertTrue(all(type(row[0]) is int for row in values))
                # One exact selection and one snapshot lookup, not per row.
                sources.get_mapping_source_selection.assert_called_once_with(fixture.workspace.workspace_id)
                sources.get_current_source_snapshots.assert_called_once_with(fixture.workspace.workspace_id)
                self.assertEqual(
                    service.source_condition_rows(
                        fixture.workspace.workspace_id, fixture.child.dataset_id, (key,),
                        include_source_numbers=True,
                    ), ((1, 17), (2, 17)),
                )
                self.assertEqual(
                    service.source_condition_rows_at_positions(
                        fixture.workspace.workspace_id, fixture.child.dataset_id, (key,), (1, 0, 1),
                    ), ((17,), (17,), (17,)),
                )
                plan = self._match(fixture, service)
                self.assertTrue(plan.ready)
                self.assertEqual(len(fixture.calls), 1)
                self.assertTrue(all(item.destination_create_key_count == 2 for item in plan.model_matches))

    def test_text_boolean_and_blank_cells_are_not_coerced_to_native_integer(self):
        for value in ("17", True, None):
            with self.subTest(value=value):
                fixture = _IncomingScope(20, "LOCAL", all_missing=True)
                service, _ = self._persist(fixture, value)
                key = fixture.child.columns[0].stable_key
                values = service.source_condition_rows(fixture.workspace.workspace_id, fixture.child.dataset_id, (key,))
                self.assertIs(type(values[0][0]), type(value))
                self.assertEqual(values[0][0], value)
                with self.assertRaisesRegex(WorkspaceError, "exact nonblank integer"):
                    self._match(fixture, service)
                self.assertFalse(fixture.calls)
