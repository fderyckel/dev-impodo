from __future__ import annotations

from collections import namedtuple
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import json
import shutil
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
from uuid import NAMESPACE_URL, uuid5

from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.adapters.duckdb.database import DuckDbWorkspaceDatabase
from impodo.adapters.duckdb.derived_entity_repository import DerivedEntityRepository
from impodo.adapters.duckdb.odoo_provenance_repository import OdooProvenanceRepository
from impodo.adapters.duckdb.workspace_state_repository import WorkspaceStateRepository
from impodo.adapters.polars_transformation import PolarsTransformationAdapter
from impodo.adapters.duckdb.preparation_session_repository import (
    PreparationSessionRepository,
)
from impodo.adapters.duckdb.schema_repository import SchemaRepository
from impodo.adapters.duckdb.source_repository import SourceRepository
from impodo.adapters.odoo.connectors import Json2Config
from impodo.adapters.odoo_source_capture import Json2OdooSourceCapture
from impodo.application.odoo_capture_publication_service import (
    OdooCapturePublicationService,
)
from impodo.application.odoo_provenance_service import OdooProvenanceService
from impodo.adapters.protected_odoo_comparison import ProtectedOdooComparisonCodec
from impodo.adapters.protected_odoo_provenance import ProtectedOdooProvenanceCodec
from impodo.application.odoo_source_capture_service import OdooSourceCaptureService
from impodo.application.workspace.preparation.bounded_preparation import (
    prepare_bounded_direct_session,
)
from impodo.application.workspace.preparation.preparation_service import (
    _verify_odoo_preparation_evidence,
    canonical_source_hashes,
)
from impodo.application.shared.artifacts import ArtifactSizeError
from impodo.adapters.artifacts.local_store import LocalArtifactStore
from impodo.domain.odoo.contracts import MetadataSnapshot
from impodo.domain.odoo_capture import (
    OdooCaptureFilterPolicy, OdooCaptureRole, OdooCaptureSelection,
)
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.odoo_source_capture import (
    OdooCaptureAccounting,
    OdooCapturePage,
    OdooSourceCaptureCancelled,
    OdooCaptureValueColumn,
)
from impodo.domain.odoo_source_policy import (
    ODOO_SOURCE_POLICY_HASH,
    odoo_source_policy_hash,
)
from impodo.domain.errors import ReadinessError
from impodo.domain.mapping.contracts import (
    DatasetMapping,
    MappingDefinition,
    MappingTargetMode,
    ScalarFieldMapping,
)
from impodo.application.workspace.odoo_capture_jobs import OdooCapturePhase
from impodo.domain.source_snapshot import SourceSnapshotColumn, SourceSnapshotSchema
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    OdooReadIdentity,
    ProtectedOdooReadContext,
    TargetFingerprint,
)
from impodo.domain.workspace.workbench import (
    WorkspaceState,
    OdooConnectionMode,
    WorkspaceStatus,
    SourceMode,
)
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.application.data_version.source_snapshots import (
    SourceSnapshotCandidateWriter,
    load_source_snapshot_table,
)
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaField,
    SchemaModel,
    SchemaOrigin,
)
from impodo.application.workspace.access import WorkspaceAccessContext


HASHES = tuple("sha256:" + digit * 64 for digit in "123456789")
DiskUsage = namedtuple("DiskUsage", "total used free")
COLUMNAR_TRANSFORMATIONS = PolarsTransformationAdapter()


def _lineage_id(kind: str, workspace_id: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"impodo-test:{kind}:{workspace_id}"))


def _data_version_id(workspace_id: str) -> str:
    return _lineage_id("data-version", workspace_id)


class _WorkspaceAccess:
    def require(self, _actor, _capability, *, workspace_id: str):
        return WorkspaceAccessContext(
            project_id=_lineage_id("project", workspace_id),
            workspace_id=workspace_id,
            data_version_id=_data_version_id(workspace_id),
            migration_run_id=_lineage_id("run", workspace_id),
        )


class OdooCapturePublicationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="impodo-ocp-"))
        self.database = DuckDbWorkspaceDatabase(self.root)
        self.artifacts = LocalArtifactStore(self.root)
        self.workspace_states = WorkspaceStateRepository(self.database)
        self.sources = SourceRepository(
            self.database,
            DerivedEntityRepository(self.database),
        )
        self.schemas = SchemaRepository(self.database)
        self.repository = OdooProvenanceRepository(
            self.database,
            self.artifacts,
            protected_root=lambda workspace_id: (
                self.root
                / "dv"
                / _data_version_id(workspace_id)
                / "protected"
            ),
        )
        self.secrets = MemorySecretStore()
        self.now = datetime.now(timezone.utc)
        self.workspace_state = _workspace_state(self.now)
        self.workspace_states.initialize_workbench(self.workspace_state, actor=LOCAL_ACTOR)
        self.schema = _schema(self.workspace_state.workspace_id, self.now)
        self.schemas.save_odoo_schema_catalog(
            self.workspace_state.workspace_id,
            self.schema,
            actor=LOCAL_ACTOR,
        )
        self.capture_selection = _selection(
            self.workspace_state.workspace_id,
            self.schema,
            self.now,
        )
        self.sources.save_odoo_capture_selection(
            self.workspace_state.workspace_id,
            self.capture_selection,
            actor=LOCAL_ACTOR,
        )
        authorization = _WorkspaceAccess()
        self.provenance = OdooProvenanceService(
            self.workspace_states,
            self.sources,
            self.repository,
            self.secrets,
            authorization,
            ProtectedOdooProvenanceCodec(),
            ProtectedOdooComparisonCodec(),
        )
        self.service = OdooCapturePublicationService(
            OdooSourceCaptureService(
                self.workspace_states,
                self.sources,
                self.schemas,
                authorization,
            ),
            self.sources,
            self.provenance,
            self.repository,
            self.artifacts,
            authorization,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_streams_values_once_and_promotes_all_current_roots(self) -> None:
        gateway = _Gateway(self.schema, self.now)
        from impodo.domain.source_snapshot import EncodedSourceCell

        with patch.object(
            EncodedSourceCell,
            "from_python",
            wraps=EncodedSourceCell.from_python,
        ) as encode_cell:
            publication = self.service.publish(
                self.workspace_state.workspace_id,
                gateway,
                actor=LOCAL_ACTOR,
            )

            self.assertEqual(encode_cell.call_count, 2)
        self.assertEqual(
            gateway.calls, ["identity", "schema", "open", "identity", "schema"]
        )
        self.assertEqual(
            publication.manifest.data_logical_hash,
            publication.source_snapshot.data_logical_hash,
        )
        self.assertEqual(
            publication.manifest.data_sha256,
            publication.source_snapshot.parquet_sha256,
        )
        self.assertEqual(
            self.repository.get_current(self.workspace_state.workspace_id),
            publication.manifest,
        )
        self.assertEqual(
            self.sources.get_source_selection(self.workspace_state.workspace_id),
            publication.source_selection,
        )
        self.assertEqual(
            self.sources.get_current_source_snapshots(self.workspace_state.workspace_id),
            (publication.source_snapshot,),
        )
        with self.artifacts.materialize_source_snapshot(
            _data_version_id(self.workspace_state.workspace_id),
            publication.source_snapshot.parquet_storage_key,
            expected_sha256=publication.source_snapshot.parquet_sha256,
        ) as path:
            table = load_source_snapshot_table(path, publication.source_snapshot)
        self.assertEqual(
            tuple(row.values["name"] for row in table.rows),
            ("Alice", "Bob"),
        )
        origins = self.provenance.read_current_origins(
            self.workspace_state.workspace_id,
            actor=LOCAL_ACTOR,
            now=self.now + timedelta(hours=1),
        )
        self.assertIsNotNone(origins)
        self.assertEqual((origins or (None, ()))[1][0].odoo_ids, (41, 42))

    def test_finite_float_survives_capture_publication_and_snapshot_read(self) -> None:
        model = self.schema.models[0]
        numeric_field = replace(
            model.fields[0],
            name="x_score",
            label="Score",
            type="float",
            required=False,
        )
        schema = replace(
            self.schema,
            models=(replace(model, fields=model.fields + (numeric_field,)),),
            content_hash=HASHES[6],
        )
        self.schemas.save_odoo_schema_catalog(
            self.workspace_state.workspace_id, schema, actor=LOCAL_ACTOR,
        )
        selection = OdooCaptureSelection.create(
            selection_id=str(uuid4()),
            version=1,
            data_version_id=_data_version_id(self.workspace_state.workspace_id),
            dataset_name="contacts",
            model="res.partner",
            field_names=("name", "x_score"),
            filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
            max_rows=10_000,
            connection_target_hash=schema.connection_target_hash,
            schema_scope_hash=schema.content_hash,
            read_principal_hash=schema.read_principal_hash,
            read_permission_hash=schema.read_permission_hash,
            context_hash=schema.read_context_hash,
            created_at=self.now,
            created_by="Data Manager",
        )
        self.sources.save_odoo_capture_selection(
            self.workspace_state.workspace_id, selection, actor=LOCAL_ACTOR,
        )

        class _FloatGateway(_Gateway):
            def open_capture(self, request, context, *, cancellation=None):
                session = super().open_capture(
                    request, context, cancellation=cancellation
                )
                session.page = replace(
                    session.page,
                    columns=session.page.columns + (
                        OdooCaptureValueColumn(
                            field_name="x_score",
                            field_type="float",
                            values=(1.25, 2.5),
                        ),
                    ),
                )
                return session

        publication = self.service.publish(
            self.workspace_state.workspace_id,
            _FloatGateway(schema, self.now),
            actor=LOCAL_ACTOR,
        )
        with self.artifacts.materialize_source_snapshot(
            _data_version_id(self.workspace_state.workspace_id),
            publication.source_snapshot.parquet_storage_key,
            expected_sha256=publication.source_snapshot.parquet_sha256,
        ) as path:
            table = load_source_snapshot_table(path, publication.source_snapshot)
        self.assertEqual(
            tuple(row.values["x_score"] for row in table.rows),
            (1.25, 2.5),
        )

    def test_wide_capture_publication_keeps_all_fields_odoo19(self) -> None:
        self._verify_wide_capture_publication(19)

    def test_wide_capture_publication_keeps_all_fields_odoo20(self) -> None:
        self._verify_wide_capture_publication(20)

    def _verify_wide_capture_publication(self, major: int) -> None:
        model = self.schema.models[0]
        names = tuple(f"x_field_{index:03d}" for index in range(182))
        schema = replace(
            self.schema, odoo_version=f"{major}.0",
            policy_hash=odoo_source_policy_hash(major),
            models=(replace(model, fields=(
                *model.fields,
                *(replace(model.fields[0], name=name, label=name) for name in names),
            )),),
            content_hash=HASHES[6],
        )
        workspace_id = self.workspace_state.workspace_id
        self.schemas.save_odoo_schema_catalog(workspace_id, schema, actor=LOCAL_ACTOR)
        selection = replace(
            _selection(workspace_id, schema, self.now),
            field_names=("name", *names), policy_hash=schema.policy_hash,
            page_size=100, content_hash="", _calculate_content_hash=True,
        )
        self.sources.save_odoo_capture_selection(workspace_id, selection, actor=LOCAL_ACTOR)

        # More than 8 MiB at the requested 100-record page size, but every
        # individual value and record fits the existing safety limits.
        ids = tuple(range(1, 104))
        stamp = self.now.strftime("%Y-%m-%d %H:%M:%S")
        repeated = "x" * 600
        calls = []

        def transport(url, headers, body, timeout, method, maximum_bytes):
            payload = json.loads(body)
            if url.endswith("/search_count"):
                return 200, str(len(ids)).encode()
            if payload["order"] == "id desc":
                return 200, json.dumps([{"id": ids[-1]}]).encode()
            after = next((operand for field, operator, operand in payload["domain"]
                          if field == "id" and operator == ">"), 0)
            page_ids = [identifier for identifier in ids if identifier > after][:payload["limit"]]
            calls.append((payload["limit"], tuple(payload["fields"])))
            rows = [
                {
                    field: (
                        identifier if field == "id" else stamp if field == "write_date"
                        else f"{identifier}:{field}:{repeated}"
                    )
                    for field in payload["fields"]
                }
                for identifier in page_ids
            ]
            return 200, json.dumps(rows, separators=(",", ":")).encode()

        adapter = Json2OdooSourceCapture(
            Json2Config(
                base_url="https://odoo.example.test", database="production",
                api_key="test-secret", retries=0,
            ),
            transport=transport,
        )

        class WideGateway(_Gateway):
            def open_capture(self, request, context, *, cancellation=None):
                return adapter.open_capture(request, context, cancellation=cancellation)

        publication = self.service.publish(
            workspace_id, WideGateway(schema, self.now), actor=LOCAL_ACTOR,
        )
        self.assertEqual([limit for limit, _ in calls], [100, 50, 50, 50])
        self.assertTrue(all(
            fields == ("id", "write_date", *selection.field_names) for _, fields in calls
        ))
        snapshot = publication.source_snapshot
        self.assertEqual(self.sources.get_current_source_snapshots(workspace_id), (snapshot,))
        self.assertEqual(self.repository.get_current(workspace_id), publication.manifest)
        with self.artifacts.materialize_source_snapshot(
            _data_version_id(workspace_id), snapshot.parquet_storage_key,
            expected_sha256=snapshot.parquet_sha256,
        ) as path:
            table = load_source_snapshot_table(path, snapshot)
        self.assertEqual(len(table.rows), len(ids))
        for identifier, row in zip(ids, table.rows, strict=True):
            self.assertEqual(
                row.values,
                {field: f"{identifier}:{field}:{repeated}" for field in selection.field_names},
            )
        origins = self.provenance.read_current_origins(
            workspace_id, actor=LOCAL_ACTOR, now=self.now + timedelta(hours=1),
        )
        self.assertIsNotNone(origins)
        self.assertEqual(tuple(
            identifier for batch in origins[1] for identifier in batch.odoo_ids
        ), ids)

    def test_two_model_capture_promotes_one_atomic_source_set(self) -> None:
        base_model = self.schema.models[0]
        multi_schema = replace(
            self.schema,
            models=(
                replace(base_model, name="product.template", label="Product"),
                replace(base_model, name="uom.uom", label="Unit of Measure"),
            ),
            content_hash=HASHES[6],
        )
        self.schemas.save_odoo_schema_catalog(
            self.workspace_state.workspace_id,
            multi_schema,
            actor=LOCAL_ACTOR,
        )
        product = _selection(
            self.workspace_state.workspace_id,
            multi_schema,
            self.now,
            model="product.template",
            dataset_name="products",
        )
        uom = _selection(
            self.workspace_state.workspace_id,
            multi_schema,
            self.now,
            model="uom.uom",
            dataset_name="units_of_measure",
        )
        self.sources.save_odoo_capture_selection(
            self.workspace_state.workspace_id,
            product,
            actor=LOCAL_ACTOR,
        )
        self.sources.save_odoo_capture_selection(
            self.workspace_state.workspace_id,
            uom,
            actor=LOCAL_ACTOR,
        )

        gateway = _Gateway(multi_schema, self.now)
        publication = self.service.publish(
            self.workspace_state.workspace_id,
            gateway,
            actor=LOCAL_ACTOR,
        )

        self.assertEqual(
            gateway.calls,
            ["identity", "schema", "open", "open", "identity", "schema"],
        )
        self.assertEqual(
            tuple(item.model for item in publication.manifests),
            ("product.template", "uom.uom"),
        )
        self.assertEqual(len(publication.source_selection.datasets), 2)
        self.assertEqual(
            self.repository.get_currents(self.workspace_state.workspace_id),
            publication.manifests,
        )
        self.assertEqual(
            {
                item.dataset_id: item
                for item in self.sources.get_current_source_snapshots(
                    self.workspace_state.workspace_id
                )
            },
            {item.dataset_id: item for item in publication.source_snapshots},
        )
        _verify_odoo_preparation_evidence(
            self.workspace_state.workspace_id,
            publication.source_selection,
            publication.source_snapshots,
            self.provenance,
            actor=LOCAL_ACTOR,
        )

    def test_empty_linked_model_publishes_an_empty_dataset(self) -> None:
        base_model = self.schema.models[0]
        category_model = replace(
            base_model, name="res.partner.category", label="Category",
        )
        schema = replace(
            self.schema,
            models=(base_model, category_model),
            content_hash=HASHES[6],
        )
        self.schemas.save_odoo_schema_catalog(
            self.workspace_state.workspace_id, schema, actor=LOCAL_ACTOR,
        )
        root = _selection(
            self.workspace_state.workspace_id, schema, self.now,
            model="res.partner", dataset_name="contacts",
        )
        linked = OdooCaptureSelection.create(
            selection_id=str(uuid4()), version=1,
            data_version_id=_data_version_id(self.workspace_state.workspace_id),
            dataset_name="categories", model="res.partner.category",
            field_names=("name",), capture_role=OdooCaptureRole.LINKED_ONLY,
            filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
            max_rows=10_000,
            connection_target_hash=schema.connection_target_hash,
            schema_scope_hash=schema.content_hash,
            read_principal_hash=schema.read_principal_hash,
            read_permission_hash=schema.read_permission_hash,
            context_hash=schema.read_context_hash,
            created_at=self.now, created_by="Data Manager",
        )
        for selection in (root, linked):
            self.sources.save_odoo_capture_selection(
                self.workspace_state.workspace_id, selection, actor=LOCAL_ACTOR,
            )

        class Gateway(_Gateway):
            def scan_origins(
                self,
                request,
                context,
                *,
                cancellation=None,
                observe_page=None,
            ):
                if request.model != "res.partner" or request.member_ids:
                    raise AssertionError("Only root membership needs a scan")
                if observe_page is not None:
                    observe_page(2, 2)
                return (OdooOriginBatch(
                    1, (41, 42), (self.now, self.now + timedelta(seconds=1)), (),
                ),)

            def open_capture(self, request, context, *, cancellation=None):
                if request.model != "res.partner":
                    raise AssertionError("An empty linked model must not be read")
                return super().open_capture(request, context, cancellation=cancellation)

        updates = []
        publication = self.service.publish(
            self.workspace_state.workspace_id, Gateway(schema, self.now),
            actor=LOCAL_ACTOR,
            progress=updates.append,
        )
        self.assertEqual(
            tuple(item.row_count for item in publication.source_selection.datasets),
            (2, 0),
        )
        self.assertEqual(tuple(item.row_count for item in publication.manifests), (2, 0))
        relationship_updates = [
            update
            for update in updates
            if update.phase is OdooCapturePhase.RECHECKING_RELATIONSHIPS
        ]
        self.assertEqual(
            [update.relationship_check_page_count for update in relationship_updates],
            [0, 1],
        )

    def test_protected_origins_can_follow_data_version_artifact_ownership(
        self,
    ) -> None:
        protected_root = self.root / "artifacts" / str(uuid4()) / "protected"
        repository = OdooProvenanceRepository(
            self.database,
            self.artifacts,
            protected_root=lambda _workspace_id: protected_root,
        )
        authorization = _WorkspaceAccess()
        provenance = OdooProvenanceService(
            self.workspace_states,
            self.sources,
            repository,
            self.secrets,
            authorization,
            ProtectedOdooProvenanceCodec(),
            ProtectedOdooComparisonCodec(),
        )
        service = OdooCapturePublicationService(
            OdooSourceCaptureService(
                self.workspace_states,
                self.sources,
                self.schemas,
                authorization,
            ),
            self.sources,
            provenance,
            repository,
            self.artifacts,
            authorization,
        )

        publication = service.publish(
            self.workspace_state.workspace_id,
            _Gateway(self.schema, self.now),
            actor=LOCAL_ACTOR,
        )

        self.assertTrue(
            (protected_root / publication.manifest.provenance_storage_key).is_file()
        )
        self.assertEqual(
            tuple(
                (
                    self.database.workspace_directory(self.workspace_state.workspace_id)
                    / "protected"
                ).rglob("*.iprv")
            ),
            (),
        )

    def test_pinned_capture_prepares_offline_without_portable_ids(self) -> None:
        gateway = _Gateway(self.schema, self.now, values=("", ""))
        publication = self.service.publish(
            self.workspace_state.workspace_id,
            gateway,
            actor=LOCAL_ACTOR,
        )
        calls_after_capture = tuple(gateway.calls)
        _verify_odoo_preparation_evidence(
            self.workspace_state.workspace_id,
            publication.source_selection,
            (publication.source_snapshot,),
            self.provenance,
            actor=LOCAL_ACTOR,
        )
        with self.assertRaisesRegex(ReadinessError, "protected Odoo capture"):
            _verify_odoo_preparation_evidence(
                self.workspace_state.workspace_id,
                publication.source_selection,
                (publication.source_snapshot,),
                None,
                actor=LOCAL_ACTOR,
            )
        definition = MappingDefinition(
            mapping_id=str(uuid4()),
            source_selection_hash=publication.source_selection.content_hash,
            schema_hash=self.schema.content_hash,
            datasets=(
                DatasetMapping(
                    dataset_id=publication.source_selection.datasets[0].dataset_id,
                    target_model="res.partner",
                    mode=MappingTargetMode.ODOO_PINNED_UPDATE,
                    fields=(
                        ScalarFieldMapping(
                            target_field="name",
                            source_column_key=(
                                publication.source_selection.datasets[0]
                                .columns[0]
                                .stable_key
                            ),
                        ),
                    ),
                    approved_write_fields=("name",),
                ),
            ),
        )

        bounded = prepare_bounded_direct_session(
            self.workspace_state,
            definition,
            1,
            publication.source_selection,
            publication.source_selection,
            (),
            self.artifacts,
            None,
            PreparationSessionRepository(self.database, self.artifacts),
            COLUMNAR_TRANSFORMATIONS,
            actor=LOCAL_ACTOR,
            source_snapshots=(publication.source_snapshot,),
        )

        self.assertEqual(tuple(gateway.calls), calls_after_capture)
        self.assertEqual(len(bounded.run.rows), 2)
        self.assertEqual(
            tuple(item.disposition.value for item in bounded.run.rows),
            ("CANDIDATE", "CANDIDATE"),
            tuple(item.issues for item in bounded.run.rows),
        )
        self.assertEqual(
            tuple(item.issues for item in bounded.run.rows),
            ((), ()),
        )
        self.assertEqual(
            canonical_source_hashes(publication.source_selection),
            {
                publication.source_selection.datasets[0].name:
                    publication.source_selection.datasets[0].source_evidence_hash
            },
        )
        portable_rows = repr(
            tuple(item.to_portable_dict() for item in bounded.run.rows)
        )
        self.assertNotIn("odoo_ids", portable_rows)
        self.assertNotIn("'id': 41", portable_rows)
        self.assertNotIn("'id': 42", portable_rows)

    def test_disk_preflight_fails_before_any_target_call(self) -> None:
        gateway = _Gateway(self.schema, self.now)
        with patch(
            "impodo.adapters.artifacts.local_store.shutil.disk_usage",
            return_value=DiskUsage(total=100, used=100, free=0),
        ):
            with self.assertRaises(ArtifactSizeError):
                self.service.publish(
                    self.workspace_state.workspace_id,
                    gateway,
                    actor=LOCAL_ACTOR,
                )

        self.assertEqual(gateway.calls, [])
        self.assertIsNone(self.repository.get_current(self.workspace_state.workspace_id))
        self.assertIsNone(self.sources.get_source_selection(self.workspace_state.workspace_id))

    def test_progress_reuses_stream_accounting_without_an_extra_read(self) -> None:
        gateway = _Gateway(self.schema, self.now)
        updates = []

        publication = self.service.publish(
            self.workspace_state.workspace_id,
            gateway,
            actor=LOCAL_ACTOR,
            progress=updates.append,
        )

        self.assertEqual(
            tuple(update.phase for update in updates),
            (
                OdooCapturePhase.VERIFYING,
                OdooCapturePhase.READING,
                OdooCapturePhase.FINALIZING,
                OdooCapturePhase.PUBLISHING,
            ),
        )
        self.assertEqual(updates[1].completed_rows, 2)
        self.assertEqual(updates[1].page_count, 1)
        self.assertEqual(updates[1].response_bytes, 100)
        self.assertEqual(updates[-1].response_bytes, 102)
        self.assertEqual(publication.page_count, 1)
        self.assertEqual(
            gateway.calls, ["identity", "schema", "open", "identity", "schema"]
        )

    def test_logical_value_root_is_page_size_invariant_for_tier_one_values(
        self,
    ) -> None:
        names = ("boolean", "text", "integer", "date", "datetime", "selection")
        schema = SourceSnapshotSchema.create(
            SourceSnapshotColumn.create(
                ordinal=index,
                stable_key=f"column:{index}",
                source_name=name,
                candidate_type=name,
            )
            for index, name in enumerate(names, start=1)
        )
        values = {
            "boolean": (False, None),
            "text": ("", "Café 東京 😀"),
            "integer": (0, 42),
            "date": (date(2026, 8, 12), None),
            "datetime": (self.now, self.now + timedelta(seconds=1)),
            "selection": ("draft", "done"),
        }
        roots = []
        for split in (False, True):
            workspace = self.root / f"page-shape-{split}"
            workspace.mkdir()
            writer = SourceSnapshotCandidateWriter(
                workspace,
                schema,
                batch_rows=500,
            )
            if split:
                for index in range(2):
                    writer.append_columnar_page(
                        first_row_ordinal=index + 1,
                        values_by_name={
                            name: (column[index],) for name, column in values.items()
                        },
                    )
            else:
                writer.append_columnar_page(
                    first_row_ordinal=1,
                    values_by_name=values,
                )
            roots.append(writer.finalize().data_logical_hash)

        self.assertEqual(roots[0], roots[1])

    def test_failed_transaction_keeps_previous_roots_and_removes_orphans(self) -> None:
        first = self.service.publish(
            self.workspace_state.workspace_id,
            _Gateway(self.schema, self.now),
            actor=LOCAL_ACTOR,
        )
        before_files = tuple(
            sorted(
                path.relative_to(self.root)
                for path in self.root.rglob("*.parquet")
            )
        )
        with patch.object(
            self.database,
            "_insert_workspace_audit",
            side_effect=RuntimeError("forced publication failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "forced publication"):
                self.service.publish(
                    self.workspace_state.workspace_id,
                    _Gateway(self.schema, self.now + timedelta(minutes=2)),
                    actor=LOCAL_ACTOR,
                )

        self.assertEqual(
            self.repository.get_current(self.workspace_state.workspace_id),
            first.manifest,
        )
        self.assertEqual(
            self.sources.get_source_selection(self.workspace_state.workspace_id),
            first.source_selection,
        )
        self.assertEqual(
            tuple(
                sorted(
                    path.relative_to(self.root)
                    for path in self.root.rglob("*.parquet")
                )
            ),
            before_files,
        )
        candidates = (
            self.root
            / "dv"
            / _data_version_id(self.workspace_state.workspace_id)
            / "protected"
            / "candidates"
        )
        self.assertEqual(tuple(candidates.glob("*")), ())

    def test_cancellation_after_a_page_publishes_nothing(self) -> None:
        checks = 0

        def cancelled() -> bool:
            nonlocal checks
            checks += 1
            return checks >= 3

        with self.assertRaises(OdooSourceCaptureCancelled):
            self.service.publish(
                self.workspace_state.workspace_id,
                _Gateway(self.schema, self.now),
                actor=LOCAL_ACTOR,
                cancellation=cancelled,
            )

        self.assertIsNone(self.repository.get_current(self.workspace_state.workspace_id))
        self.assertIsNone(self.sources.get_source_selection(self.workspace_state.workspace_id))
        self.assertEqual(
            tuple(self.root.rglob("*.parquet")),
            (),
        )


class _Gateway:
    def __init__(
        self,
        schema: OdooSchemaCatalog,
        now: datetime,
        *,
        values: tuple[str, str] = ("Alice", "Bob"),
    ) -> None:
        self.schema = schema
        self.now = now
        self.values = values
        self.calls: list[str] = []
        self.context = ProtectedOdooReadContext(
            primary_company_id=1,
            allowed_company_ids=(1,),
        )

    def probe_identity(self, request, *, cancellation=None):
        self.calls.append("identity")
        return (
            OdooReadIdentity(
                target_hash=self.schema.connection_target_hash,
                principal_hash=self.schema.read_principal_hash,
                permission_hash=self.schema.read_permission_hash,
                context_hash=self.schema.read_context_hash,
                readable_models=tuple(
                    sorted(item.name for item in self.schema.models)
                ),
                observed_at=self.now.isoformat(),
            ),
            self.context,
        )

    def probe_schema(self, request, context, *, cancellation=None):
        self.calls.append("schema")
        return MetadataSnapshot(
            fingerprint=TargetFingerprint(
                target_hash=self.schema.connection_target_hash,
                connection_mode="REMOTE",
                database="production",
                odoo_version=self.schema.odoo_version,
                snapshot_timestamp=self.now.isoformat(),
            ),
            models={
                model.name: ModelMetadata(
                    model=model.name,
                    description=model.label,
                    fields={
                        field.name: FieldMetadata(
                            name=field.name,
                            type=field.type,
                            label=field.label,
                            required=field.required,
                            readonly=field.readonly,
                            relation=field.relation,
                            relation_field=field.relation_field,
                            selection=field.selection,
                            stored=field.stored,
                            computed=field.computed,
                            has_inverse=field.has_inverse,
                            related=field.related,
                            translated=field.translated,
                            company_dependent=field.company_dependent,
                            searchable=field.searchable,
                            sortable=field.sortable,
                            exportable=field.exportable,
                            digits=field.digits,
                            currency_field=field.currency_field,
                        )
                        for field in model.fields
                    },
                )
                for model in self.schema.models
            },
        )

    def open_capture(self, request, context, *, cancellation=None):
        self.calls.append("open")
        return _Session(request, self.now, self.values)

    def count_matching(self, request, context, *, limit, cancellation=None):
        return 2

    def sample(self, request, context, *, limit, cancellation=None):
        raise AssertionError("Publication never samples live records")


class _Session:
    def __init__(
        self,
        request,
        now: datetime,
        values: tuple[str, str],
    ) -> None:
        self.page = OdooCapturePage(
            first_row_ordinal=1,
            odoo_ids=(41, 42),
            write_dates=(now, now + timedelta(seconds=1)),
            columns=(
                OdooCaptureValueColumn(
                    field_name="name",
                    field_type="char",
                    values=values,
                ),
            ),
            response_bytes=100,
            normalized_bytes=20,
        )
        self._accounting = OdooCaptureAccounting(
            high_water_id=42,
            row_count=2,
            page_count=1,
            record_request_count=2,
            response_bytes=102,
            normalized_bytes=20,
            capture_started_at=now,
            capture_finished_at=now + timedelta(seconds=2),
            consistency=request.consistency,
            target_instance_assurance=request.target_instance_assurance,
            consistency_limitation="Native pages are not one database snapshot.",
        )

    def pages(self):
        return iter((self.page,))

    @property
    def matching_rows(self):
        return 2

    @property
    def accounting(self):
        return self._accounting


def _workspace_state(now: datetime) -> WorkspaceState:
    return WorkspaceState(
        workspace_id=str(uuid4()),
        name="Odoo contacts",
        source_system="Odoo",
        source_mode=SourceMode.ODOO,
        retention_days=1,
        odoo_connection_mode=OdooConnectionMode.REMOTE,
        odoo_base_url="https://odoo.example.test",
        odoo_database="production",
        intended_models=("res.partner",),
        status=WorkspaceStatus.REGISTERED,
        registered_at=now,
        created_at=now,
        updated_at=now,
    )


def _schema(workspace_id: str, now: datetime) -> OdooSchemaCatalog:
    eligibility = dict(
        relation=None,
        relation_field=None,
        selection=(),
        stored=True,
        computed=False,
        has_inverse=False,
        related=False,
        translated=False,
        company_dependent=False,
        searchable=True,
        sortable=True,
        exportable=True,
    )
    return OdooSchemaCatalog(
        workspace_id=workspace_id,
        policy_hash=ODOO_SOURCE_POLICY_HASH,
        captured_at=now,
        captured_by="Data Manager",
        connection_mode="REMOTE",
        database="production",
        odoo_version="19.0",
        models=(
            SchemaModel(
                name="res.partner",
                label="Contact",
                fields=(
                    SchemaField(
                        name="name",
                        label="Name",
                        type="char",
                        required=True,
                        readonly=False,
                        **eligibility,
                    ),
                    SchemaField(
                        name="write_date",
                        label="Last updated",
                        type="datetime",
                        required=False,
                        readonly=True,
                        **eligibility,
                    ),
                ),
            ),
        ),
        content_hash=HASHES[1],
        origin=SchemaOrigin.LIVE_API,
        read_credential_binding_hash=HASHES[2],
        read_principal_hash=HASHES[3],
        read_permission_hash=HASHES[4],
        read_context_hash=HASHES[5],
        connection_target_hash=HASHES[0],
    )


def _selection(
    workspace_id: str,
    schema: OdooSchemaCatalog,
    now: datetime,
    *,
    model: str = "res.partner",
    dataset_name: str = "contacts",
) -> OdooCaptureSelection:
    return OdooCaptureSelection.create(
        selection_id=str(uuid4()),
        version=1,
        data_version_id=_data_version_id(workspace_id),
        dataset_name=dataset_name,
        model=model,
        field_names=("name",),
        filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
        max_rows=10_000,
        connection_target_hash=schema.connection_target_hash,
        schema_scope_hash=schema.content_hash,
        read_principal_hash=schema.read_principal_hash,
        read_permission_hash=schema.read_permission_hash,
        context_hash=schema.read_context_hash,
        created_at=now,
        created_by="Data Manager",
    )


if __name__ == "__main__":
    unittest.main()
